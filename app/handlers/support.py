"""Handler /stars (panduan isi Stars), /donate (dukungan sukarela),
dan /tanya (CS AI OpenRouter dengan 5 lapis anti-jailbreak).
"""
from __future__ import annotations

import logging
import time

from pyrogram import ContinuePropagation, StopPropagation, filters
from pyrogram.types import Message

from ..parsing import ALL_COMMANDS, CARD_SEP
from ..rich_ui import RichButton, build_rich_doc, build_rich_table
from ..services.cs_ai import (CS_SESSION_TTL, ask_cs_ai,
                              check_local_jailbreak)
from ..services.payments import send_donate_invoice

log = logging.getLogger("muse-and-i")

_DONATE_LABELS = (
    "Dukungan ringan",
    "Dukungan dasar",
    "Dukungan sedang",
    "Dukungan maksimal",
)


def _today_str(now_ts: float) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(int(now_ts)))


def register(ctx):
    async def show_stars_guide(msg, user_id: int, *, edit: bool = False):
        topup_rows = [
            ["Langsung di Tagihan",
             "Tap tombol Pay pada invoice. Jika saldo kurang, Telegram membuka menu isi ulang via Google Play / App Store (DANA, GoPay, OVO, ShopeePay, pulsa, atau kartu)."],
            ["Pengaturan Telegram",
             "Buka Settings -> My Stars -> Buy More Stars, lalu pilih nominal yang dibutuhkan."],
            ["@PremiumBot (Lebih Hemat)",
             "Beli lewat bot resmi @PremiumBot menggunakan kartu debit/kredit tanpa potongan biaya toko aplikasi."],
            ["Fragment (TON)",
             "Isi Stars melalui fragment.com/stars memakai wallet TON (akun wajib memiliki @username)."],
            ["Marketplace Lokal",
             "Beli Stars lewat platform top-up resmi yang mendukung QRIS, e-wallet, VA bank, atau minimarket."],
        ]
        flow_rows = [
            ["1. Pilih Paket",
             "Buka /premium (akses akun), /vip (channel private), atau link file berbayar."],
            ["2. Konfirmasi Bayar",
             "Tap Bayar Sekarang lalu selesaikan pembayaran resmi Telegram Stars."],
            ["3. Akses Instan",
             "Akses langsung aktif. Untuk Channel VIP, tap Masuk lalu kirim Request to Join untuk persetujuan otomatis."],
        ]
        html_doc = build_rich_doc(
            title="Panduan Berlangganan & Isi Stars",
            intro="Pembayaran di bot ini menggunakan Telegram Stars (saldo resmi di dalam aplikasi Telegram).",
            sections=[
                ("Cara Isi Saldo Stars",
                 build_rich_table(["Metode", "Langkah & Pembayaran"], topup_rows)),
                ("Alur Berlangganan",
                 build_rich_table(["Langkah", "Keterangan"], flow_rows)),
            ],
            footer="Saldo Stars langsung masuk setelah pembayaran berhasil dan berlaku di seluruh bot Telegram.")
        fallback = (
            f"**Panduan Berlangganan & Isi Stars**\n{CARD_SEP}\n"
            "1. Langsung di Tagihan: Tap Pay, isi via Google Play / App Store (DANA, GoPay, OVO, ShopeePay, pulsa).\n"
            "2. Settings -> My Stars -> Buy More Stars.\n"
            "3. @PremiumBot: lebih hemat tanpa potongan toko aplikasi.\n"
            "4. Fragment (fragment.com/stars) dengan wallet TON.\n"
            "5. Marketplace top-up lokal (QRIS / e-wallet / minimarket).\n\n"
            "**Alur:** Pilih paket (/premium atau /vip) -> Bayar Stars -> Akses langsung aktif.\n"
            f"{CARD_SEP}\n"
            "Pilih menu di bawah untuk melanjutkan.")
        buttons: list[list[RichButton]] = [
            [RichButton("Lihat Paket Premium", callback_data="buy_premium",
                        style="primary")],
            [RichButton("Channel VIP", callback_data="vip_menu"),
             RichButton("Buka @PremiumBot", url="https://t.me/PremiumBot")],
        ]
        if ctx.cfg.openrouter_api_key:
            buttons.append([
                RichButton("Tanya Bantuan AI", callback_data="cs_start"),
                RichButton("Menu Utama", callback_data="menu_home"),
            ])
        else:
            buttons.append([
                RichButton("Menu Utama", callback_data="menu_home")])
        await ctx.ui.send_rich(
            msg, html_doc, fallback, buttons=buttons, edit=edit)

    async def show_donate_menu(msg, *, edit: bool = False):
        amounts = ctx.cfg.donate_amounts
        if not amounts:
            html_doc = build_rich_doc(
                title="Dukungan Bot",
                intro="Fitur donasi sedang tidak diaktifkan saat ini.")
            await ctx.ui.send_rich(
                msg, html_doc, "Fitur donasi sedang tidak diaktifkan.",
                buttons=[[RichButton("Menu Utama", callback_data="menu_home")]],
                edit=edit)
            return
        trows = []
        for idx, stars in enumerate(amounts):
            label = (_DONATE_LABELS[idx] if idx < len(_DONATE_LABELS)
                     else "Dukungan sukarela")
            trows.append([f"{stars} Stars", label])
        html_doc = build_rich_doc(
            title="Dukung Bot dengan Telegram Stars",
            intro="Donasi bersifat sukarela untuk biaya operasional server (bukan pembelian paket Premium atau Channel VIP). Donatur mendapat badge Supporter di /ping.",
            table_html=build_rich_table(["Nominal", "Keterangan"], trows),
            footer="Pilih nominal di bawah. Pembayaran resmi via Telegram Stars.")
        fallback = (
            f"**Dukung Bot dengan Telegram Stars**\n{CARD_SEP}\n"
            "Donasi sukarela untuk biaya operasional server "
            "(bukan pembelian paket Premium atau Channel VIP).\n\n"
            + "\n".join(f"{s} Stars · {lbl}" for s, lbl in trows)
            + f"\n{CARD_SEP}\n"
            "Pilih nominal di bawah untuk mendukung.")
        accent_stars = amounts[1] if len(amounts) > 1 else amounts[0]
        btns: list[list[RichButton]] = []
        row: list[RichButton] = []
        for stars in amounts:
            row.append(RichButton(
                f"{stars} Stars",
                callback_data=f"buy_donate:{stars}",
                style="success" if stars == accent_stars else None))
            if len(row) == 2:
                btns.append(row)
                row = []
        if row:
            btns.append(row)
        btns.append([RichButton("Cara Beli Stars", callback_data="stars_guide"),
                     RichButton("Menu Utama", callback_data="menu_home")])
        await ctx.ui.send_rich(
            msg, html_doc, fallback, buttons=btns, edit=edit)

    async def start_cs_session(msg, user_id: int, *, edit: bool = False):
        if not ctx.cfg.openrouter_api_key:
            html_doc = build_rich_doc(
                title="Bantuan AI",
                intro="Layanan bantuan AI belum diaktifkan. Silakan buka panduan /stars untuk informasi lengkap.")
            await ctx.ui.send_rich(
                msg, html_doc,
                "Layanan bantuan AI belum diaktifkan. Cek panduan /stars.",
                buttons=[[RichButton("Panduan Stars",
                                     callback_data="stars_guide",
                                     style="primary")],
                         [RichButton("Menu Utama",
                                     callback_data="menu_home")]],
                edit=edit)
            return
        used = ctx.db.cs_daily_count(user_id, _today_str(ctx.now()))
        remaining = max(0, ctx.cfg.cs_max_daily_per_user - used)
        if remaining == 0:
            html_doc = build_rich_doc(
                title="Bantuan AI",
                intro=f"Kuota pertanyaan harianmu ({ctx.cfg.cs_max_daily_per_user}/hari) sudah habis. Silakan coba lagi besok atau buka panduan /stars.")
            await ctx.ui.send_rich(
                msg, html_doc,
                f"Kuota pertanyaan harianmu ({ctx.cfg.cs_max_daily_per_user}/hari) "
                "sudah habis. Silakan coba lagi besok atau buka /stars.",
                buttons=[[RichButton("Panduan Stars",
                                     callback_data="stars_guide",
                                     style="primary")],
                         [RichButton("Menu Utama",
                                     callback_data="menu_home")]],
                edit=edit)
            return
        ctx.cs_sessions[user_id] = {
            "expires_at": ctx.now() + CS_SESSION_TTL,
            "history": [],
        }
        html_doc = build_rich_doc(
            title="Bantuan AI Aktif",
            intro="Kirim pertanyaanmu langsung di chat seputar penggunaan bot, cara isi Telegram Stars, paket Premium, Channel VIP, atau Donasi.",
            table_html=build_rich_table(
                ["Batas", "Nilai"],
                [
                    ["Sisa kuota hari ini",
                     f"{remaining} / {ctx.cfg.cs_max_daily_per_user}"],
                    ["Maks. panjang", f"{ctx.cfg.cs_max_input_chars} karakter"],
                    ["Durasi sesi", "10 menit"],
                ]),
            footer="Ketik /cancel atau tap Selesai untuk keluar dari sesi bantuan.")
        fallback = (
            f"**Bantuan AI Aktif**\n{CARD_SEP}\n"
            "Kirim pertanyaanmu seputar penggunaan bot, cara isi Stars, "
            "Premium, Channel VIP, atau Donasi.\n"
            f"Sisa kuota hari ini: `{remaining}/{ctx.cfg.cs_max_daily_per_user}` · "
            f"Maks. `{ctx.cfg.cs_max_input_chars}` karakter.\n"
            f"{CARD_SEP}\n"
            "Ketik /cancel atau tap Selesai untuk keluar.")
        await ctx.ui.send_rich(
            msg, html_doc, fallback,
            buttons=[[RichButton("Selesai", callback_data="cs_exit")]],
            edit=edit)

    # -- commands & callbacks ----------------------------------------------
    @ctx.on_message(filters.command("stars") & filters.private)
    async def stars_cmd(_, msg: Message):
        ctx.touch(msg.from_user)
        if ctx.db.is_banned(msg.from_user.id):
            return
        if not await ctx.rate_ok(msg, "help"):
            return
        await show_stars_guide(msg, msg.from_user.id, edit=False)

    @ctx.on_callback(filters.regex("^stars_guide$"))
    async def stars_guide_button(_, query):
        await query.answer()
        ctx.touch(query.from_user, started=False)
        if ctx.db.is_banned(query.from_user.id):
            return
        if not ctx.limiters["callback"].allow(
                query.from_user.id, action="callback"):
            return
        await show_stars_guide(query.message, query.from_user.id, edit=True)

    @ctx.on_message(filters.command("donate") & filters.private)
    async def donate_cmd(_, msg: Message):
        ctx.touch(msg.from_user)
        if ctx.db.is_banned(msg.from_user.id):
            return
        if not await ctx.rate_ok(msg, "invoice"):
            return
        await show_donate_menu(msg, edit=False)

    @ctx.on_callback(filters.regex("^donate_menu$"))
    async def donate_menu_button(_, query):
        await query.answer()
        ctx.touch(query.from_user, started=False)
        if ctx.db.is_banned(query.from_user.id):
            return
        if not ctx.limiters["callback"].allow(
                query.from_user.id, action="callback"):
            return
        await show_donate_menu(query.message, edit=True)

    @ctx.on_callback(filters.regex(r"^buy_donate:\d+$"))
    async def buy_donate_button(_, query):
        ctx.touch(query.from_user, started=False)
        user = query.from_user
        if ctx.db.is_banned(user.id):
            await query.answer()
            return
        stars = int(query.data.split(":", 1)[1])
        if stars not in ctx.cfg.donate_amounts:
            await query.answer(
                "Nominal donasi tidak tersedia.", show_alert=True)
            return
        if not ctx.limiters["invoice"].allow(user.id, action="invoice"):
            await query.answer(
                "Terlalu cepat. Tunggu sebentar lalu coba lagi.",
                show_alert=True)
            return
        await query.answer()
        await send_donate_invoice(ctx, query.message.chat.id, stars=stars)

    @ctx.on_message(filters.command("tanya") & filters.private)
    async def tanya_cmd(_, msg: Message):
        ctx.touch(msg.from_user)
        if ctx.db.is_banned(msg.from_user.id):
            return
        if not await ctx.rate_ok(msg, "help"):
            return
        await start_cs_session(msg, msg.from_user.id, edit=False)

    @ctx.on_callback(filters.regex("^cs_start$"))
    async def cs_start_button(_, query):
        await query.answer()
        ctx.touch(query.from_user, started=False)
        if ctx.db.is_banned(query.from_user.id):
            return
        if not ctx.limiters["callback"].allow(
                query.from_user.id, action="callback"):
            return
        await start_cs_session(query.message, query.from_user.id, edit=True)

    @ctx.on_callback(filters.regex("^cs_exit$"))
    async def cs_exit_button(_, query):
        await query.answer("Sesi bantuan selesai.")
        ctx.cs_sessions.pop(query.from_user.id, None)
        await show_stars_guide(query.message, query.from_user.id, edit=True)

    # Didaftarkan SEBELUM links_handlers.register(ctx) agar teks CS dari
    # admin tidak jatuh ke admin_upload selama sesi /tanya aktif.
    @ctx.on_message(
        filters.private & filters.text & ~filters.command(ALL_COMMANDS))
    async def cs_reply(_, msg: Message):
        user_id = msg.from_user.id
        session = ctx.cs_sessions.get(user_id)
        if session is None:
            raise ContinuePropagation
        try:
            ctx.touch(msg.from_user)
            if ctx.db.is_banned(user_id):
                ctx.cs_sessions.pop(user_id, None)
                return
            if session.get("expires_at", 0) < ctx.now():
                ctx.cs_sessions.pop(user_id, None)
                await msg.reply(
                    "Sesi bantuan berakhir. Ketik /tanya untuk memulai lagi.")
                return
            blocked_msg = check_local_jailbreak(
                msg.text, ctx.cfg.cs_max_input_chars)
            if blocked_msg is not None:
                await msg.reply(blocked_msg)
                return
            if not ctx.limiters["cs"].allow(user_id, action="cs"):
                await msg.reply(
                    "Terlalu cepat. Tunggu sebentar sebelum bertanya lagi.")
                return
            allowed, remaining = ctx.db.cs_consume_daily(
                user_id, _today_str(ctx.now()),
                ctx.cfg.cs_max_daily_per_user)
            if not allowed:
                ctx.cs_sessions.pop(user_id, None)
                await msg.reply(
                    f"Kuota pertanyaan harianmu "
                    f"({ctx.cfg.cs_max_daily_per_user}/hari) sudah habis. "
                    "Silakan coba lagi besok atau buka /stars.")
                return
            answer, _ok = await ask_cs_ai(ctx, user_id, msg.text)
            text = (
                f"{answer}\n\n"
                f"{CARD_SEP}\n"
                f"Sisa kuota hari ini: `{remaining}/{ctx.cfg.cs_max_daily_per_user}` "
                "· Ketik /cancel untuk selesai."
            )
            await ctx.ui.send_styled(
                msg, text.replace("**", ""), text,
                buttons=[[RichButton("Selesai", callback_data="cs_exit")]])
        finally:
            raise StopPropagation
