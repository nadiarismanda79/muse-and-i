"""Handler pengguna umum: start, help, ping, cancel, tombol deliver.

password_reply tetap group=-1 agar teks password tidak jatuh
ke admin_upload; sesi password persisten ada di DB.
"""
from __future__ import annotations

import asyncio
import logging
import time

from pyrogram import ContinuePropagation, StopPropagation, filters
from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message

from ..parsing import ALL_COMMANDS, HELP_TEXT, md_escape
from ..services.delivery import handle_token, open_link
from ..tokens import format_duration, verify_password

log = logging.getLogger("muse-and-i")


def register(ctx):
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
                await ctx.show_catalog(msg)
            elif param.startswith("catalog_") and param[8:].isdigit() \
                    and int(param[8:]) <= 2**63 - 1:
                link = ctx.db.get_link_by_id(int(param[8:]))
                await open_link(ctx, msg, link, msg.from_user, basis="catalog")
            else:
                await handle_token(ctx, msg, param)
            return
        await msg.reply(
            ctx.cfg.start_message.replace(
                "{first_name}",
                md_escape(msg.from_user.first_name or "teman")),
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("📖 Bantuan", callback_data="help")]]))

    @ctx.on_callback(filters.regex("^help$"))
    async def help_button(_, query):
        ctx.touch(query.from_user, started=False)
        if ctx.db.is_banned(query.from_user.id):
            await query.answer()
            return
        await query.message.reply(
            HELP_TEXT.replace("@bot", "@" + await ctx.bot_username()))
        await query.answer()

    @ctx.on_callback(filters.regex(r"^deliver:\d+$"))
    async def deliver_button(_, query):
        await query.answer()
        ctx.touch(query.from_user, started=False)
        if ctx.db.is_banned(query.from_user.id):
            return
        if not ctx.limiters["callback"].allow(query.from_user.id,
                                          action="callback"):
            await query.message.reply("🐢 Terlalu cepat, coba lagi nanti.")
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
                "⌛ Panel kedaluwarsa. Buka lagi link-nya.")
            return
        ctx.pending_delivery.discard(key)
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
        await msg.reply(
            HELP_TEXT.replace("@bot", "@" + await ctx.bot_username()))

    @ctx.on_message(filters.command("ping") & filters.private)
    async def ping(_, msg: Message):
        ctx.touch(msg.from_user)
        if ctx.db.is_banned(msg.from_user.id):
            return
        if not await ctx.rate_ok(msg, "help"):
            return
        t0 = time.time()
        m = await msg.reply("🏓 Pong!")
        await m.edit(f"🏓 Pong! `{int((time.time() - t0) * 1000)} ms`")

    @ctx.on_message(filters.command("cancel") & filters.private)
    async def cancel_cmd(_, msg: Message):
        ctx.touch(msg.from_user)
        if ctx.db.is_banned(msg.from_user.id):
            return
        if ctx.db.clear_pending_passwords(msg.from_user.id):
            await msg.reply("✅ Sesi password dibatalkan.")
        else:
            await msg.reply("Tidak ada sesi password yang aktif.")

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
                    "⌛ Sesi password kedaluwarsa. Buka lagi link-nya.")
                return
            link = ctx.db.get_link_by_id(link_id)
            locked_until = ctx.db.password_locked_until(link_id)
            if locked_until > ctx.now():
                await msg.reply(
                    "🔒 Link dikunci sementara karena terlalu banyak "
                    f"tebakan. Coba lagi dalam "
                    f"{format_duration(locked_until - int(ctx.now()))}.")
                return
            if not ctx.limiters["password"].allow(user_id):
                await msg.reply(
                    "🚫 Terlalu banyak percobaan password. "
                    "Coba lagi beberapa menit lagi.")
                return
            if ctx.db.password_guess_count_user(user_id) >= 5:
                await msg.reply(
                    "🚫 Terlalu banyak tebakan. Coba lagi 10 menit lagi.")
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
                        "🔒 Terlalu banyak tebakan salah; link dikunci "
                        "30 menit.")
                else:
                    await msg.reply("❌ Password salah.")
        finally:
            raise StopPropagation

