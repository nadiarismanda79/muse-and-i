"""Handler Koleksi Saya (/koleksi, /riwayat) & Bersihkan Layar (/clean).

Opsi A (Pro-Monetisasi):
- Semua user dapat melihat dan mencari riwayat konten yang pernah dibuka
  maupun pembelian berbayar mereka.
- User Premium langsung menerima kirim ulang 1-klik (tanpa join/sponsor).
- User Gratis tetap melewati cek force-sub/sponsor seperti biasa.
- Link yang sudah dicabut, kedaluwarsa, atau habis kuota (--once) tetap ditolak.
"""
from __future__ import annotations

import logging
import time

from pyrogram import filters
from pyrogram.types import Message

from ..parsing import CARD_SEP
from ..rich_ui import RichButton, build_rich_doc, build_rich_table
from ..services.clean_chat import clean_user_chat
from ..services.delivery import open_link

log = logging.getLogger("muse-and-i")
HISTORY_PAGE_SIZE = 6


def _row_title(row) -> str:
    title = (row["label"] or row["alias"] or row["sample_caption"]
             or f"Link #{row['id']}")
    clean = " ".join(str(title).split()).strip()
    return (clean[:26] + "...") if len(clean) > 29 else clean


def _fmt_short_date(ts: int | None) -> str:
    if not ts:
        return "-"
    return time.strftime("%d %b", time.localtime(int(ts)))


def _status_label(row, tab: str, now: int) -> str:
    if tab == "bought":
        if row["bound_expires_at"] and int(row["bound_expires_at"]) <= now:
            return "Kedaluwarsa"
        if row["max_downloads"] is not None \
                and int(row["quota_used"] or 0) >= int(row["max_downloads"]):
            return "Kuota habis"
        return "Siap dibuka"
    if (not row["price_stars"] and row["max_downloads"] is not None
            and int(row["quota_used"] or 0) >= int(row["max_downloads"])):
        return "Kuota habis"
    return _fmt_short_date(row["last_at"])


def register(ctx):
    async def show_history_menu(msg, user_id: int, *, tab: str = "opened",
                                page: int = 0, keyword: str | None = None,
                                edit: bool = False) -> None:
        tab = "bought" if tab == "bought" else "opened"
        page = max(0, int(page))
        now = int(ctx.now())
        if tab == "bought":
            rows, total = ctx.db.user_purchased_links(
                user_id, keyword=keyword, limit=HISTORY_PAGE_SIZE,
                offset=page * HISTORY_PAGE_SIZE, now=now)
            title = "Koleksi Saya · Pembelian VIP"
            col2 = "Status"
            switch_btn = RichButton(
                "Pernah Dibuka", callback_data="history:opened:0")
        else:
            rows, total = ctx.db.user_opened_links(
                user_id, keyword=keyword, limit=HISTORY_PAGE_SIZE,
                offset=page * HISTORY_PAGE_SIZE, now=now)
            title = "Koleksi Saya · Pernah Dibuka"
            col2 = "Akses"
            switch_btn = RichButton(
                "Pembelian VIP", callback_data="history:bought:0")

        is_prem = ctx.is_premium(user_id)
        if keyword:
            title = f"{title} · {keyword[:20]}"
        footer = (
            "Akun Premium aktif: tap tombol di bawah untuk kirim ulang instan."
            if is_prem else
            "User Gratis tetap melewati verifikasi & sponsor. "
            "Cek /premium untuk kirim ulang 1-klik."
        )

        buttons: list[list[RichButton]] = []
        if not rows:
            empty_msg = (
                "Belum ada konten yang cocok dengan pencarianmu."
                if keyword else (
                    "Belum ada pembelian konten berbayar."
                    if tab == "bought"
                    else "Belum ada riwayat konten yang pernah dibuka."
                )
            )
            html_doc = build_rich_doc(
                title=title, intro=empty_msg, footer=footer)
            fallback = f"**{title}**\n{CARD_SEP}\n{empty_msg}\n{CARD_SEP}\n{footer}"
            buttons.append([switch_btn])
            buttons.append([
                RichButton("Bersihkan Layar", callback_data="clean_chat"),
                RichButton("Menu Utama", callback_data="menu_home",
                           style="primary"),
            ])
            await ctx.ui.send_rich(
                msg, html_doc, fallback, buttons=buttons, edit=edit)
            return

        trows = []
        fallback_lines = [f"**{title}**", CARD_SEP]
        for row in rows:
            name = _row_title(row)
            st = _status_label(row, tab, now)
            trows.append([name, st])
            fallback_lines.append(f"▸ {name} · {st}")
            btn_name = name[:20] + "..." if len(name) > 23 else name
            buttons.append([RichButton(
                f"Kirim Ulang: {btn_name}",
                callback_data=f"hist_open:{row['id']}")])

        total_pages = max(1, (total + HISTORY_PAGE_SIZE - 1) // HISTORY_PAGE_SIZE)
        nav: list[RichButton] = []
        if page > 0:
            nav.append(RichButton(
                "Sebelumnya", callback_data=f"history:{tab}:{page - 1}"))
        if (page + 1) * HISTORY_PAGE_SIZE < total:
            nav.append(RichButton(
                "Berikutnya", callback_data=f"history:{tab}:{page + 1}"))
        if nav:
            buttons.append(nav)
        buttons.append([
            switch_btn,
            RichButton("Bersihkan Layar", callback_data="clean_chat"),
        ])
        buttons.append([
            RichButton("Menu Utama", callback_data="menu_home",
                       style="primary"),
        ])

        fallback_lines.extend([
            CARD_SEP,
            f"Menampilkan {len(rows)} dari {total} (hal {page + 1}/{total_pages}).",
            footer,
        ])
        intro = (
            f"Menampilkan {len(rows)} dari {total} "
            f"(halaman {page + 1}/{total_pages}). "
            "Cari cepat: /koleksi kata_kunci"
        )
        html_doc = build_rich_doc(
            title=title, intro=intro,
            table_html=build_rich_table(["Konten", col2], trows),
            footer=footer)
        await ctx.ui.send_rich(
            msg, html_doc, "\n".join(fallback_lines),
            buttons=buttons, edit=edit)

    ctx.show_history_menu = show_history_menu

    @ctx.on_message(filters.command(["koleksi", "riwayat"]) & filters.private)
    async def history_cmd(_, msg: Message):
        ctx.touch(msg.from_user)
        if ctx.db.is_banned(msg.from_user.id):
            return
        if not await ctx.rate_ok(msg, "catalog"):
            return
        parts = (msg.text or "").split(maxsplit=1)
        kw = parts[1].strip() if len(parts) > 1 else None
        await show_history_menu(
            msg, msg.from_user.id, tab="opened", page=0,
            keyword=kw or None, edit=False)

    @ctx.on_callback(filters.regex(r"^history:(opened|bought):\d+$"))
    async def history_tab_button(_, query):
        ctx.touch(query.from_user, started=False)
        if ctx.db.is_banned(query.from_user.id):
            await query.answer()
            return
        if not ctx.limiters["callback"].allow(
                query.from_user.id, action="callback"):
            await query.answer("Terlalu cepat. Tunggu sebentar.", show_alert=False)
            return
        _p, tab, page_s = query.data.split(":", 2)
        await query.answer()
        await show_history_menu(
            query.message, query.from_user.id,
            tab=tab, page=int(page_s), edit=True)

    @ctx.on_callback(filters.regex(r"^hist_open:\d+$"))
    async def history_open_button(_, query):
        ctx.touch(query.from_user, started=False)
        user = query.from_user
        if ctx.db.is_banned(user.id):
            await query.answer()
            return
        if not ctx.limiters["callback"].allow(user.id, action="callback"):
            await query.answer("Terlalu cepat. Tunggu sebentar.", show_alert=False)
            return
        link_id = int(query.data.split(":", 1)[1])
        if link_id > 2**63 - 1 \
                or not ctx.db.user_has_link_history(user.id, link_id):
            await query.answer(
                "Konten ini tidak ada di riwayat akunmu.", show_alert=True)
            return
        await query.answer()
        link = ctx.db.get_link_by_id(link_id)
        await open_link(ctx, query.message, link, user, basis="history")

    @ctx.on_message(filters.command("clean") & filters.private)
    async def clean_cmd(_, msg: Message):
        ctx.touch(msg.from_user)
        if ctx.db.is_banned(msg.from_user.id):
            return
        if not await ctx.rate_ok(msg, "callback"):
            return
        await clean_user_chat(ctx, msg.chat.id)
        await ctx.show_start_menu(msg, msg.from_user, edit=False)

    @ctx.on_callback(filters.regex("^clean_chat$"))
    async def clean_chat_button(_, query):
        ctx.touch(query.from_user, started=False)
        if ctx.db.is_banned(query.from_user.id):
            await query.answer()
            return
        if not ctx.limiters["callback"].allow(
                query.from_user.id, action="callback"):
            await query.answer("Terlalu cepat. Tunggu sebentar.", show_alert=False)
            return
        deleted = await clean_user_chat(ctx, query.message.chat.id)
        await query.answer(
            f"Layar dibersihkan ({deleted} pesan dihapus)."
            if deleted else "Layar sudah bersih.")
        await ctx.show_start_menu(query.message, query.from_user, edit=False)
