"""Handler admin/owner: menu, statistik, ban, backup, ekspor, refund.

Guard require_admin/require_owner di ctx tetap gerbangnya;
filter admin saja tidak cukup (ban bisa mencabut akses).
"""
from __future__ import annotations

import asyncio
import csv
import hashlib
import io
import logging
import pathlib
import secrets
import time

from pyrogram import filters
from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message

from ..parsing import (CARD_SEP, STARTED, build_recent_links_rich,
                       build_stats_rich, format_recent_links, format_stats,
                       md_escape, split_command_args)
from ..rich_ui import RichButton, build_rich_doc, build_rich_table
from ..services.forcesub import required_now

log = logging.getLogger("muse-and-i")


def register(ctx):
    # -- backup / export (owner-only) -------------------------------------------
    @ctx.on_message(filters.command("backup") & filters.private & ctx.admin_filter)
    async def backup_cmd(_, msg: Message):
        if not await ctx.require_owner(msg):
            return
        data_dir = pathlib.Path(ctx.cfg.database_path).parent
        dest = data_dir / (
            f"backup-{time.strftime('%Y%m%d-%H%M%S')}-"
            f"{secrets.token_hex(4)}.db")
        try:
            await asyncio.to_thread(ctx.db.backup_to, str(dest))
            dest.chmod(0o600)

            def _hash_file():
                h = hashlib.sha256()
                with open(dest, "rb") as fh:
                    for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                        h.update(chunk)
                return h.hexdigest()

            digest = await asyncio.to_thread(_hash_file)
            await msg.reply_document(
                str(dest),
                caption=(
                    f"💾 **Backup Database**\n{CARD_SEP}\n"
                    f"▸ SHA-256: `{digest}`\n"
                    f"{CARD_SEP}\n"
                    "Simpan di tempat aman (berisi data user & hash password)."
                ))
        finally:
            dest.unlink(missing_ok=True)

    @ctx.on_message(filters.command("export") & filters.private & ctx.admin_filter)
    async def export_cmd(_, msg: Message):
        if not await ctx.require_owner(msg):
            return
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(["id", "label", "alias", "category", "tags",
                         "price_stars", "downloads", "expires_at"])
        after_id, total = 0, 0
        while True:
            rows = ctx.db.catalog_export_page(after_id=after_id, limit=1000,
                                          now=int(ctx.now()))
            if not rows:
                break
            for r in rows:
                def cell(v):
                    text = "" if v is None else str(v)
                    return "'" + text if text[:1] in ("=", "+", "-", "@") \
                        else text
                writer.writerow([
                    r["id"], cell(r["label"]), cell(r["alias"]),
                    cell(r["category"]), cell(r["tags"]), r["price_stars"],
                    r["downloads"],
                    time.strftime("%Y-%m-%dT%H:%M:%S%z",
                                  time.localtime(r["expires_at"]))
                    if r["expires_at"] else ""])
                total += 1
            after_id = rows[-1]["id"]
        data = io.BytesIO(buf.getvalue().encode())
        data.name = "katalog.csv"
        await msg.reply_document(
            data,
            caption=(
                f"📊 **Ekspor Katalog (CSV)**\n{CARD_SEP}\n"
                f"▸ Total : `{total}` link publik"
            ))

    # -- menu admin ---------------------------------------------------------------
    def menu_buttons(is_owner: bool) -> list[list[RichButton]]:
        rows = [
            [RichButton("Statistik", callback_data="menu:stats",
                        style="primary"),
             RichButton("Link Terakhir", callback_data="menu:links")],
        ]
        if is_owner:
            rows.append([
                RichButton("Channel VIP", callback_data="menu:viplist"),
                RichButton("Panduan Admin", callback_data="help"),
            ])
        else:
            rows.append([
                RichButton("Panduan Admin", callback_data="help"),
            ])
        return rows

    async def show_admin_menu(msg, is_owner: bool, *,
                              edit: bool = False) -> None:
        req = required_now(ctx)
        lines = [
            "**Panel Admin**",
            CARD_SEP,
            "Kirim/forward file atau album untuk membuat link cepat.",
            "Reply file dengan `/genlink [opsi]` untuk aturan kustom.",
            "",
            f"**Force-Sub Aktif (`{ctx.cfg.force_sub_mode}`)**",
        ]
        ch_names = []
        if req:
            for ch in req:
                title = str(ch)
                try:
                    chat = await ctx.app.get_chat(ch)
                    if chat.title:
                        title = chat.title
                except Exception:
                    pass
                ch_names.append(title)
                lines.append(md_escape(title))
        else:
            lines.append("Nonaktif")
        lines.extend([
            CARD_SEP,
            "Gunakan tombol di bawah untuk memantau bot.",
        ])
        trows = [
            ["Upload cepat", "Kirim/forward file atau album"],
            ["Link kustom", "Reply file dengan /genlink [opsi]"],
            ["Force-Sub",
             f"{ctx.cfg.force_sub_mode} ({len(req)} channel)"
             if req else "Nonaktif"],
        ]
        if ch_names:
            trows.append(["Channel wajib", ", ".join(ch_names)])
        html_doc = build_rich_doc(
            title="Panel Admin",
            table_html=build_rich_table(["Pengaturan", "Status"], trows),
            footer="Pilih menu di bawah untuk memantau bot.")
        await ctx.ui.send_rich(
            msg, html_doc, "\n".join(lines),
            buttons=menu_buttons(is_owner), edit=edit)

    @ctx.on_message(filters.command("menu") & filters.private & ctx.admin_filter)
    async def menu_cmd(_, msg: Message):
        if not await ctx.require_admin(msg):
            return
        await show_admin_menu(
            msg, msg.from_user.id == ctx.cfg.owner_id, edit=False)

    @ctx.on_callback(filters.regex(r"^menu:(home|links|stats|viplist)$"))
    async def menu_button(_, query):
        await query.answer()
        if not ctx.is_admin(query.from_user.id):
            return
        is_owner = query.from_user.id == ctx.cfg.owner_id
        action = query.data.split(":", 1)[1]
        if action == "home":
            await show_admin_menu(query.message, is_owner, edit=True)
            return
        if action == "viplist":
            if not is_owner:
                await query.message.reply("Perintah ini khusus owner bot.")
                return
            if ctx.show_viplist is not None:
                await ctx.show_viplist(query.message, edit=True)
            return
        back = [[RichButton("Kembali ke Panel Admin",
                            callback_data="menu:home")]]
        if action == "stats":
            up = int(ctx.now() - STARTED)
            if is_owner:
                s = ctx.db.stats(now=int(ctx.now()))
                sales = ctx.db.sales_stats(now=int(ctx.now()))
                await ctx.ui.send_rich(
                    query.message,
                    build_stats_rich(s, sales, up, is_owner=True),
                    format_stats(s, sales, up, is_owner=True),
                    buttons=back, edit=True)
            else:
                s = ctx.db.stats(now=int(ctx.now()),
                                 created_by=query.from_user.id)
                await ctx.ui.send_rich(
                    query.message,
                    build_stats_rich(s, None, up, is_owner=False),
                    format_stats(s, None, up, is_owner=False),
                    buttons=back, edit=True)
        else:
            rows = ctx.db.recent_links(
                10, created_by=None if is_owner else query.from_user.id)
            if not rows:
                await ctx.ui.send_rich(
                    query.message,
                    build_rich_doc(title="10 Link Terakhir",
                                   intro="Belum ada link."),
                    "Belum ada link.", buttons=back, edit=True)
                return
            await ctx.ui.send_rich(
                query.message,
                build_recent_links_rich(
                    rows, int(ctx.now()), own_only=not is_owner),
                format_recent_links(
                    rows, int(ctx.now()), own_only=not is_owner),
                buttons=back, edit=True)

    @ctx.on_message(filters.command(["stats", "users"])
                & filters.private & ctx.admin_filter)
    async def stats(_, msg: Message):
        if not await ctx.require_admin(msg):
            return
        # /users dan statistik global+penjualan khusus owner; admin
        # non-owner hanya ringkasan link buatannya sendiri.
        is_owner = msg.from_user.id == ctx.cfg.owner_id
        if msg.command[0] == "users" and not is_owner:
            await msg.reply("Perintah /users khusus owner bot.")
            return
        up = int(ctx.now() - STARTED)
        if not is_owner:
            s = ctx.db.stats(now=int(ctx.now()), created_by=msg.from_user.id)
            await ctx.ui.send_rich(
                msg,
                build_stats_rich(s, None, up, is_owner=False),
                format_stats(s, None, up, is_owner=False))
            return
        s = ctx.db.stats(now=int(ctx.now()))
        sales = ctx.db.sales_stats(now=int(ctx.now()))
        await ctx.ui.send_rich(
            msg,
            build_stats_rich(s, sales, up, is_owner=True),
            format_stats(s, sales, up, is_owner=True))

    @ctx.on_message(filters.command(["ban", "unban"]) & filters.private & ctx.admin_filter,
                mutating=True)
    async def ban(_, msg: Message):
        if not await ctx.require_admin(msg):
            return
        if len(msg.command) < 2 or not msg.command[1].isdigit():
            await msg.reply(f"Pakai: `/{msg.command[0]} <user_id>`")
            return
        target = int(msg.command[1])
        if target > 2**63 - 1:
            await msg.reply("User ID tidak valid.")
            return
        banned = msg.command[0] == "ban"
        actor = msg.from_user.id
        if banned and target == ctx.cfg.owner_id:
            await msg.reply("🚫 Owner tidak bisa diban.")
            return
        if banned and target == actor:
            await msg.reply("🚫 Kamu tidak bisa memban diri sendiri.")
            return
        if target in ctx.cfg.admin_ids and actor != ctx.cfg.owner_id:
            await msg.reply(
                "🔒 Memban/meng-unban admin lain khusus owner bot.")
            return
        if actor != ctx.cfg.owner_id:
            if banned and (ctx.db.is_premium(target, now=int(ctx.now()))
                           or ctx.db.has_fulfilled_purchase(target)):
                await msg.reply(
                    "🔒 User premium/pembeli hanya bisa diban owner "
                    "bot; laporkan ke owner bila memang bermasalah.")
                return
            if not banned and ctx.db.is_banned(target) \
                    and ctx.db.banned_by(target) != actor:
                # Ban owner/admin lain/legacy (banned_by NULL) hanya
                # bisa dibuka owner atau admin yang memasangnya.
                await msg.reply(
                    "🔒 Ban ini dipasang owner/admin lain; hanya "
                    "mereka yang bisa mencabutnya.")
                return
        ctx.db.set_banned(target, banned, banned_by=actor)
        if banned:
            ctx.db.clear_force_sub_pass(target)
            if ctx.enforce_user_vip_access is not None:
                await ctx.enforce_user_vip_access(target, permanent=True)
        await msg.reply("🚫 User diban." if banned else "✅ Ban dicabut.")

    @ctx.on_message(filters.command("resetfsub") & filters.private & ctx.admin_filter,
                mutating=True)
    async def resetfsub(_, msg: Message):
        if not await ctx.require_owner(msg):
            return
        if len(msg.command) < 2 or not msg.command[1].isdigit():
            await msg.reply("Pakai: `/resetfsub <user_id>` — menghapus "
                            "assignment force-subscribe user itu.")
            return
        ctx.db.clear_force_sub_pass(int(msg.command[1]))
        await msg.reply("✅ Assignment force-subscribe user dihapus; "
                        "akses berikutnya memakai channel periode berjalan.")

    @ctx.on_message(filters.command("refund") & filters.private & ctx.admin_filter,
                mutating=True)
    async def refund_cmd(_, msg: Message):
        if not await ctx.require_owner(msg):
            return
        if len(msg.command) < 2:
            await msg.reply(
                "Pakai: `/refund <telegram_payment_charge_id>` — "
                "mengembalikan Stars dan mencabut entitlement pembelian itu.")
            return
        charge_id = msg.command[1]
        purchase = ctx.db.get_purchase(charge_id)
        if purchase is None:
            await msg.reply("Charge ID tidak ditemukan di ledger.")
            return
        if purchase["status"] == "refunded":
            await msg.reply("Pembelian itu sudah di-refund sebelumnya.")
            return
        try:
            await ctx.app.refund_star_payment(purchase["user_id"], charge_id)
        except Exception as e:
            text = f"{type(e).__name__} {e}".lower()
            if "already" in text and "refund" in text or \
                    "charge_already_refunded" in text:
                # Telegram sudah me-refund; selaraskan ledger supaya
                # entitlement benar-benar tercabut.
                ctx.db.mark_refunded(charge_id, now=int(ctx.now()))
                if ctx.enforce_user_vip_access is not None:
                    await ctx.enforce_user_vip_access(
                        purchase["user_id"], permanent=False)
                await msg.reply(
                    "↩️ Charge itu ternyata sudah di-refund di Telegram; "
                    "ledger diselaraskan dan entitlement dicabut.")
                return
            log.exception("refund_star_payment gagal untuk %s", charge_id)
            await msg.reply(
                "❌ Refund lewat Telegram gagal (charge tidak valid?). "
                "Entitlement belum dicabut; cek log bot.")
            return
        ctx.db.mark_refunded(charge_id, now=int(ctx.now()))
        if ctx.enforce_user_vip_access is not None:
            await ctx.enforce_user_vip_access(
                purchase["user_id"], permanent=False)
        await msg.reply(
            f"↩️ **Refund Selesai**\n{CARD_SEP}\n"
            f"▸ Pembeli : `{purchase['user_id']}`\n"
            f"▸ Nominal : `{purchase['stars']} Stars`\n"
            f"▸ Status  : Entitlement dicabut")

