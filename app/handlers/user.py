"""Handler pengguna umum: start, help, ping, cancel, tombol deliver.

password_reply tetap group=-1 agar teks password tidak jatuh
ke admin_upload; sesi password persisten ada di DB.
"""
from __future__ import annotations

import asyncio
import logging
import pathlib
import time

from pyrogram import ContinuePropagation, StopPropagation, filters
from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message

from .. import __version__
from ..parsing import (ALL_COMMANDS, CARD_SEP, STARTED,
                       build_user_help_rich, format_expiry_date,
                       help_text_for, user_mention)
from ..rich_ui import (RawHTML, RichButton, build_rich_doc, build_rich_table,
                       esc, html_mention)
from ..services.delivery import handle_token, open_link
from ..services.forcesub import force_sub_markup, force_sub_ok
from ..tokens import format_duration, verify_password

log = logging.getLogger("muse-and-i")


def register(ctx):
    async def show_start_menu(msg, user, *, edit: bool = False) -> None:
        buttons = [
            [RichButton("Lihat Katalog", callback_data="open_catalog",
                        style="primary"),
             RichButton("Koleksi Saya", callback_data="history:opened:0")],
            [RichButton("Channel VIP", callback_data="vip_menu"),
             RichButton("Paket Premium", callback_data="buy_premium")],
            [RichButton("Cara Beli Stars", callback_data="stars_guide"),
             RichButton("Donasi", callback_data="donate_menu")],
        ]
        if ctx.cfg.openrouter_api_key:
            buttons.append([
                RichButton("Tanya Bantuan", callback_data="cs_start"),
                RichButton("Bersihkan Layar", callback_data="clean_chat"),
            ])
            buttons.append([RichButton("Cara Pakai", callback_data="help")])
        else:
            buttons.append([
                RichButton("Cara Pakai", callback_data="help"),
                RichButton("Bersihkan Layar", callback_data="clean_chat"),
            ])
        if ctx.cfg.start_message_custom:
            fallback = ctx.cfg.start_message.replace(
                "{first_name}", user_mention(user))
            html_txt = esc(ctx.cfg.start_message).replace(
                "{first_name}", html_mention(user))
            await ctx.ui.send_styled(
                msg, html_txt, fallback, buttons=buttons, edit=edit)
            return
        rows = [
            ["Katalog", "Jelajahi koleksi file per kategori"],
            ["Channel VIP", "Akses channel private otomatis"],
            ["Premium", "Bebas join channel, sponsor & semua fitur VIP"],
            ["Cari Cepat", "Ketik @username kata_kunci di chat mana pun"],
        ]
        username = await ctx.bot_username()
        rows[3][1] = RawHTML(
            f"Ketik <code>@{esc(username)} kata_kunci</code> di chat mana pun")
        html_doc = build_rich_doc(
            title=RawHTML(f"Halo, {html_mention(user)}"),
            intro="Punya link konten? Buka langsung dan file akan dikirim ke sini.",
            table_html=build_rich_table(["Menu", "Keterangan"], rows),
            footer="Pilih menu di bawah untuk mulai.")
        fallback = ctx.cfg.start_message.replace(
            "{first_name}", user_mention(user))
        await ctx.ui.send_rich(
            msg, html_doc, fallback, buttons=buttons, edit=edit)

    ctx.show_start_menu = show_start_menu

    async def send_help_screen(msg, user_id: int, *, edit: bool = False):
        username = await ctx.bot_username()
        if ctx.is_admin(user_id):
            text = help_text_for(ctx, user_id, username)
            buttons = (
                [[RichButton("Panel Admin", callback_data="menu:home",
                             style="primary")]]
                if edit else None
            )
            await ctx.ui.send_styled(
                msg, esc(text), text, buttons=buttons, edit=edit)
            return
        paid_perk = (
            ", bebas sponsor & semua konten VIP"
            if ctx.cfg.premium_includes_paid_links else " & bebas sponsor")
        html_doc = build_user_help_rich(username, paid_perk)
        fallback = help_text_for(ctx, user_id, username)
        buttons = [[RichButton("Menu Utama", callback_data="menu_home",
                               style="primary")]]
        await ctx.ui.send_rich(
            msg, html_doc, fallback, buttons=buttons, edit=edit)

    ctx.show_start_menu = show_start_menu

    # -- perintah user ------------------------------------------------------------
    @ctx.on_message(filters.command("start") & filters.private,
                mutating=True)
    async def start(_, msg: Message):
        ctx.touch(msg.from_user)
        if ctx.db.is_banned(msg.from_user.id):
            return
        if not await ctx.rate_ok(msg, "start"):
            return
        parts = msg.text.split(maxsplit=1)
        if len(parts) > 1:
            param = parts[1].strip()
            if param == "catalog":
                await ctx.show_catalog(msg, user_id=msg.from_user.id)
            elif param == "premium":
                await ctx.show_premium_plans(msg, msg.from_user.id)
            elif param == "vip":
                await ctx.show_vip_menu(msg, msg.from_user.id)
            elif param.startswith("catalog_") and param[8:].isdigit() \
                    and int(param[8:]) <= 2**63 - 1:
                link = ctx.db.get_link_by_id(int(param[8:]))
                await open_link(ctx, msg, link, msg.from_user, basis="catalog")
            else:
                await handle_token(ctx, msg, param)
            return
        await show_start_menu(msg, msg.from_user, edit=False)

    @ctx.on_callback(filters.regex("^menu_home$"))
    async def menu_home_button(_, query):
        await query.answer()
        ctx.touch(query.from_user, started=False)
        if ctx.db.is_banned(query.from_user.id):
            return
        if not ctx.limiters["callback"].allow(
                query.from_user.id, action="callback"):
            return
        await show_start_menu(query.message, query.from_user, edit=True)

    @ctx.on_callback(filters.regex("^open_catalog$"))
    async def open_catalog_button(_, query):
        await query.answer()
        ctx.touch(query.from_user, started=False)
        if ctx.db.is_banned(query.from_user.id):
            return
        if not ctx.limiters["catalog"].allow(query.from_user.id,
                                             action="catalog"):
            await query.message.reply(
                "Terlalu cepat. Tunggu sebentar lalu coba lagi.")
            return
        await ctx.show_catalog(
            query.message, user_id=query.from_user.id, edit=True)

    @ctx.on_callback(filters.regex("^help$"))
    async def help_button(_, query):
        ctx.touch(query.from_user, started=False)
        if ctx.db.is_banned(query.from_user.id):
            await query.answer()
            return
        await send_help_screen(
            query.message, query.from_user.id, edit=True)
        await query.answer()

    @ctx.on_callback(filters.regex(r"^fsub_retry:\d+$"))
    async def fsub_retry_button(_, query):
        ctx.touch(query.from_user, started=False)
        user = query.from_user
        if ctx.db.is_banned(user.id):
            await query.answer()
            return
        if not ctx.limiters["fsub_refresh"].allow(
                user.id, action="fsub_refresh"):
            await query.answer(
                "Tunggu sebentar sebelum cek ulang ya.",
                show_alert=False)
            return
        link_id = int(query.data.split(":")[1])
        if link_id > 2**63 - 1:
            await query.answer("Sesi tidak valid.", show_alert=True)
            return
        key = (user.id, link_id)
        state = ctx.pending_fsub.get(key)
        if state is None or state[2] < ctx.now():
            ctx.pending_fsub.pop(key, None)
            await query.answer(
                "Sesi sudah berakhir. Silakan buka ulang link-nya.",
                show_alert=True)
            return
        basis, skip_ads, _exp = state
        missing = await force_sub_ok(ctx, user.id)
        if missing:
            await query.answer(
                f"Verifikasi belum selesai. Masih ada {len(missing)} channel "
                "yang harus kamu ikuti. Join dulu lalu tap lagi.",
                show_alert=True)
            markup = await force_sub_markup(
                ctx, missing, retry_link_id=link_id)
            try:
                await query.message.edit_reply_markup(markup)
            except Exception:
                pass  # MessageNotModified atau pesan lama tak bisa diedit
            return
        ctx.pending_fsub.pop(key, None)
        await query.answer("Verifikasi berhasil.")
        try:
            await query.message.delete()
        except Exception:
            try:
                await query.message.edit(
                    "✅ Verifikasi channel berhasil.", reply_markup=None)
            except Exception:
                pass
        link = ctx.db.get_link_by_id(link_id)
        await open_link(ctx, query.message, link, user,
                        basis=basis, skip_ads=skip_ads)

    @ctx.on_callback(filters.regex(r"^deliver:\d+$"))
    async def deliver_button(_, query):
        await query.answer()
        ctx.touch(query.from_user, started=False)
        if ctx.db.is_banned(query.from_user.id):
            return
        if not ctx.limiters["callback"].allow(query.from_user.id,
                                          action="callback"):
            await query.message.reply(
                "Terlalu cepat. Tunggu sebentar lalu coba lagi.")
            return
        link_id = int(query.data.split(":")[1])
        if link_id > 2**63 - 1:
            await query.message.reply("Panel tidak valid.")
            return
        key = (query.from_user.id, link_id)
        expiry = ctx.pending_delivery_at.pop(key, None)
        basis = ctx.pending_delivery_basis.pop(key, "panel")
        if key not in ctx.pending_delivery or (expiry and expiry < ctx.now()):
            ctx.pending_delivery.discard(key)
            await query.message.reply(
                "Panel sudah berakhir. Silakan buka ulang link-nya.")
            return
        ctx.pending_delivery.discard(key)
        try:
            await query.message.delete()
        except Exception:
            pass
        link = ctx.db.get_link_by_id(link_id)
        # Panel hanya terbit setelah gerbang awal lolos; basis akses
        # dipertahankan (panel katalog gagal bila link di-unpublish)
        # dan semua cek divalidasi ulang di sini.
        await open_link(ctx, query.message, link, query.from_user,
                        basis=basis, password_ok=True, skip_ads=True)

    @ctx.on_message(filters.command("help") & filters.private)
    async def help_cmd(_, msg: Message):
        ctx.touch(msg.from_user)
        if ctx.db.is_banned(msg.from_user.id):
            return
        if not await ctx.rate_ok(msg, "help"):
            return
        await send_help_screen(msg, msg.from_user.id, edit=False)

    @ctx.on_message(filters.command("ping") & filters.private)
    async def ping(_, msg: Message):
        ctx.touch(msg.from_user)
        if ctx.db.is_banned(msg.from_user.id):
            return
        if not await ctx.rate_ok(msg, "help"):
            return
        t0 = time.perf_counter()
        m = await msg.reply("Memeriksa status layanan…")
        tg_ms = int((time.perf_counter() - t0) * 1000)
        t_db = time.perf_counter()
        ctx.db._one("SELECT 1")
        db_ms = (time.perf_counter() - t_db) * 1000
        uptime = format_duration(max(0, int(ctx.now() - STARTED)))
        uid = msg.from_user.id
        is_free = False
        supporter_tag = " · Supporter" if ctx.db.is_supporter(uid) else ""
        if ctx.db.is_premium(uid, now=int(ctx.now())):
            until = ctx.db.premium_until(uid)
            status_plain = (
                f"Premium (s/d {format_expiry_date(until)}){supporter_tag}")
            footer = "Status akun Premium aktif."
        elif ctx.is_admin(uid):
            status_plain = f"Admin{supporter_tag}"
            footer = "Gunakan /menu untuk membuka panel admin."
        else:
            status_plain = f"Gratis{supporter_tag}"
            footer = "Ingin akses instan tanpa join channel & sponsor? Cek /premium."
            is_free = True
        trows = [
            ["Telegram", f"{tg_ms} ms"],
            ["Database", f"{db_ms:.1f} ms"],
            ["Uptime", uptime],
            ["Akun", status_plain],
        ]
        lines = [
            "**Status Layanan**",
            CARD_SEP,
            f"Telegram : `{tg_ms} ms`",
            f"Database : `{db_ms:.1f} ms`",
            f"Uptime   : {uptime}",
            f"Akunmu   : {status_plain}",
        ]
        if uid == ctx.cfg.owner_id:
            hb_path = pathlib.Path(ctx.workdir) / "heartbeat"
            try:
                hb_age = max(0, int(ctx.now() - int(hb_path.read_text().strip())))
                hb_info = f"{hb_age} detik lalu"
            except (OSError, ValueError):
                hb_info = "belum ada"
            trows.append([
                "Heartbeat",
                f"{hb_info} · Album aktif: {len(ctx.active_album_tasks)}"])
            lines.append(
                f"Heartbeat: {hb_info} · Album aktif: "
                f"{len(ctx.active_album_tasks)}")
        lines.extend([CARD_SEP, footer])
        html_doc = build_rich_doc(
            title="Status Layanan",
            table_html=build_rich_table(["Metrik", "Nilai"], trows),
            footer=footer)
        if is_free:
            buttons = [[
                RichButton("Upgrade Premium", callback_data="buy_premium",
                           style="primary"),
                RichButton("Donasi", callback_data="donate_menu"),
            ]]
        elif ctx.cfg.donate_amounts:
            buttons = [[RichButton("Dukung Bot (Donasi)",
                                   callback_data="donate_menu",
                                   style="primary")]]
        else:
            buttons = None
        await ctx.ui.send_rich(
            m, html_doc, "\n".join(lines), buttons=buttons, edit=True)

    @ctx.on_message(filters.command("cancel") & filters.private)
    async def cancel_cmd(_, msg: Message):
        ctx.touch(msg.from_user)
        if ctx.db.is_banned(msg.from_user.id):
            return
        cleared_pw = ctx.db.clear_pending_passwords(msg.from_user.id)
        cleared_cs = ctx.cs_sessions.pop(msg.from_user.id, None) is not None
        if cleared_pw or cleared_cs:
            await msg.reply("Sesi aktif dibatalkan.")
        else:
            await msg.reply("Tidak ada sesi aktif yang perlu dibatalkan.")

    # -- balasan password (termasuk admin) ----------------------------------------------
    @ctx.on_message(filters.private & filters.text
                & ~filters.command(ALL_COMMANDS), group=-1)
    async def password_reply(_, msg: Message):
        user_id = msg.from_user.id
        sessions = ctx.db.pending_passwords(user_id)
        if not sessions:
            if user_id in ctx.cfg.admin_ids:
                raise ContinuePropagation  # biar admin_upload yang menangani
            return
        # Sesi password ada: pesan ini DITANGANI di sini dan tidak boleh
        # diteruskan ke admin_upload (password admin pernah tersimpan
        # ke DB channel). Semua jalur keluar menaikkan StopPropagation.
        try:
            ctx.touch(msg.from_user)
            if ctx.db.is_banned(user_id):
                return
            session = sessions[0]  # sesi terbaru
            link_id = session["link_id"]
            if session["expires_at"] < ctx.now():
                ctx.db.delete_pending_password(user_id, link_id)
                await msg.reply(
                    "Sesi password sudah habis. Silakan buka ulang link-nya.")
                return
            link = ctx.db.get_link_by_id(link_id)
            locked_until = ctx.db.password_locked_until(link_id)
            if locked_until > ctx.now():
                await msg.reply(
                    "Link dikunci sementara karena terlalu banyak percobaan. "
                    "Coba lagi dalam "
                    f"{format_duration(locked_until - int(ctx.now()))}.")
                return
            if not ctx.limiters["password"].allow(user_id):
                await msg.reply(
                    "Terlalu banyak percobaan. Tunggu beberapa menit lagi.")
                return
            if ctx.db.password_guess_count_user(user_id) >= 5:
                await msg.reply(
                    "Batas percobaan tercapai. Coba lagi dalam 10 menit.")
                return
            ok = bool(link and link["password_hash"]) and \
                await asyncio.to_thread(
                    verify_password, msg.text.strip(),
                    link["password_hash"])
            if ok:
                ctx.db.delete_pending_password(user_id, link_id)
                saved_basis = session["basis"]
                ctx.db.clear_password_guesses(link_id, user_id)
                basis = saved_basis or (
                    "purchase" if link["bound_user_id"] == user_id
                    else "token")
                await open_link(ctx, msg, link, msg.from_user, basis=basis,
                                password_ok=True,
                                skip_ads=(basis == "purchase"))
            else:
                _count, new_lock = ctx.db.record_password_guess(
                    link_id, user_id, now=int(ctx.now()))
                if new_lock:
                    await ctx.alarm_owner(
                        f"🚨 Link #{link_id} dikunci 30 menit: 20 tebakan "
                        "password salah dalam 10 menit (kemungkinan "
                        "brute-force terdistribusi).",
                        key=f"pw-lock:{link_id}")
                    await msg.reply(
                        "Terlalu banyak percobaan salah. Link dikunci selama "
                        "30 menit.")
                else:
                    await msg.reply("Password salah. Silakan coba lagi.")
        finally:
            raise StopPropagation

