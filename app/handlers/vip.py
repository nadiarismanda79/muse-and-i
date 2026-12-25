"""Handler Channel Private VIP Hybrid: menu /vip, checkout per-channel &
all-access, join-request gate, serta perintah CRUD owner (/vipadd, /vipedit,
/vipdel, /viplist).
"""
from __future__ import annotations

import logging
import re

from pyrogram import filters
from pyrogram.enums import ChatMemberStatus, ChatType
from pyrogram.handlers import ChatJoinRequestHandler
from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message

from ..parsing import (CARD_SEP, format_expiry_date, format_plan_duration,
                       format_plan_short, md_escape, parse_plans_spec,
                       parse_vip_channel_options, serialize_plans,
                       split_command_args)
from ..rich_ui import RawHTML, RichButton, build_rich_doc, build_rich_table, esc
from ..services.payments import (fulfill_purchase_row, plan_button_label,
                                 send_vip_all_invoice, send_vip_channel_invoice)
from ..services.vip import (effective_until, ensure_invite_link,
                            handle_join_request)
from ..storage.schema import is_lifetime

log = logging.getLogger("muse-and-i")
_CHANNEL_ID_RE = re.compile(r"^-100\d+$")


def _fmt_plans_inline(plans: list[tuple[int, int]]) -> str:
    parts = []
    for days, price in plans:
        label = "Alltime" if days == 0 else f"{days}h"
        parts.append(f"{label}: `{price} Stars`")
    return " · ".join(parts)


def register(ctx):
    async def _join_request_handler(client, request):
        try:
            await handle_join_request(ctx, client, request)
        except Exception:
            log.exception("vip_join_request gagal")

    ctx.handlers["vip_join_request"] = _join_request_handler
    ctx.app.add_handler(ChatJoinRequestHandler(_join_request_handler))

    async def show_vip_menu(msg, user_id: int, *, edit: bool = False) -> None:
        channels = ctx.db.list_vip_channels(active_only=True)
        if not channels:
            back = [[RichButton("Menu Utama", callback_data="menu_home")]]
            if ctx.is_admin(user_id):
                fallback = (
                    f"**Channel Private VIP**\n{CARD_SEP}\n"
                    "Belum ada channel VIP yang ditambahkan.\n"
                    f"{CARD_SEP}\n"
                    "Owner: tambahkan dengan `/vipadd -100... --plans "
                    "7:20,30:50,alltime:150 --name \"Nama Channel\"`.")
                html_doc = build_rich_doc(
                    title="Channel Private VIP",
                    intro="Belum ada channel VIP yang ditambahkan.",
                    footer=RawHTML(
                        'Owner: tambahkan dengan <code>/vipadd -100... '
                        '--plans 7:20,30:50,alltime:150 --name "Nama"</code>.'))
            else:
                fallback = (
                    f"**Channel Private VIP**\n{CARD_SEP}\n"
                    "Belum ada channel VIP tersedia saat ini.\n"
                    f"{CARD_SEP}\n"
                    "Silakan periksa kembali nanti.")
                html_doc = build_rich_doc(
                    title="Channel Private VIP",
                    intro="Belum ada channel VIP tersedia saat ini.",
                    footer="Silakan periksa kembali nanti.")
            await ctx.ui.send_rich(
                msg, html_doc, fallback, buttons=back, edit=edit)
            return
        now = int(ctx.now())
        lines = [
            "**Channel Private VIP**",
            CARD_SEP,
            "Akses eksklusif channel private dengan persetujuan otomatis.",
            "",
        ]
        trows = []
        buttons: list[list[RichButton]] = []
        accent_used = False
        for idx, ch in enumerate(channels, start=1):
            cid = int(ch["channel_id"])
            plans = parse_plans_spec(ch["plans"], allow_alltime=True)
            min_price = min(p for _d, p in plans)
            until = effective_until(ctx, user_id, cid)
            name = md_escape(ch["name"])
            if until > now:
                status_plain = (
                    "Aktif · Selamanya (Alltime)"
                    if is_lifetime(until)
                    else f"Aktif s/d {format_expiry_date(until)}")
                lines.append(f"{idx}. **{name}** · {status_plain}")
                trows.append([ch["name"], status_plain])
                invite_url = ch["invite_link"]
                if not invite_url:
                    try:
                        invite_url = await ensure_invite_link(ctx, cid)
                    except Exception:
                        log.warning(
                            "gagal membuat invite link channel VIP %s", cid)
                if invite_url:
                    btn_style = "success" if not accent_used else None
                    accent_used = True
                    buttons.append([RichButton(
                        f"Masuk: {ch['name'][:22]}", url=invite_url,
                        style=btn_style)])
            else:
                status_plain = f"mulai {min_price} Stars"
                lines.append(f"{idx}. **{name}** · {status_plain}")
                trows.append([ch["name"], status_plain])
                buttons.append([RichButton(
                    f"{ch['name'][:18]} · mulai {min_price} Stars",
                    callback_data=f"vip_view:{cid}")])
            if ch["description"]:
                lines.append(f"   {md_escape(ch['description'])}")
        lines.extend([
            "",
            CARD_SEP,
            "Pilih channel di bawah untuk masuk atau membeli akses.",
        ])
        if ctx.cfg.vip_all_access_plans:
            all_style = "primary" if not accent_used else None
            accent_used = True
            buttons.append([RichButton(
                "All-Access Semua Channel", callback_data="vip_all",
                style=all_style)])
        prem_style = "primary" if not accent_used else None
        buttons.append([RichButton(
            "All-in-One Premium", callback_data="buy_premium",
            style=prem_style)])
        buttons.append([RichButton("Cara Beli Stars", callback_data="stars_guide"),
                        RichButton("Menu Utama", callback_data="menu_home")])
        html_doc = build_rich_doc(
            title="Channel Private VIP",
            intro="Akses eksklusif channel private dengan persetujuan otomatis.",
            table_html=build_rich_table(["Channel", "Status / Harga"], trows),
            footer="Pilih channel di bawah untuk masuk atau membeli akses.")
        await ctx.ui.send_rich(
            msg, html_doc, "\n".join(lines), buttons=buttons, edit=edit)

    async def show_vip_channel_checkout(msg, user_id: int,
                                        channel_id: int, *,
                                        edit: bool = True) -> None:
        ch = ctx.db.get_vip_channel(channel_id)
        if not ch or not ch["active"]:
            await msg.reply("Channel VIP ini tidak lagi tersedia.")
            return
        plans = parse_plans_spec(ch["plans"], allow_alltime=True)
        until = effective_until(ctx, user_id, channel_id)
        now = int(ctx.now())
        name = md_escape(ch["name"])
        lines = [f"**{name}**", CARD_SEP]
        if ch["description"]:
            lines.extend([md_escape(ch["description"]), ""])
        lines.extend([
            "Akses  : Channel private (persetujuan otomatis)",
            "Paket  : " + _fmt_plans_inline(plans),
        ])
        intro = ch["description"] or "Akses channel private dengan persetujuan otomatis."
        if until > now:
            status_line = f"Aktif s/d {format_expiry_date(until)}"
            lines.append(f"Status : {status_line}")
            intro = f"{intro} (Status: {status_line})"
        lines.extend([CARD_SEP, "Pilih durasi di bawah · Pembayaran resmi via Stars."])
        trows = [
            [format_plan_duration(days), f"{price} Stars"]
            for days, price in plans
        ]
        buttons: list[list[RichButton]] = []
        if not is_lifetime(ctx.db.vip_access_until(user_id, channel_id)):
            rec_idx = next(
                (i for i, (d, _p) in enumerate(plans) if d == 30),
                len(plans) - 1)
            for idx, (days, price) in enumerate(plans):
                buttons.append([RichButton(
                    plan_button_label(days, price, idx, len(plans)),
                    callback_data=f"buy_vip_ch:{channel_id}:{days}",
                    style="success" if idx == rec_idx else None)])
        elif ch["invite_link"]:
            buttons.append([RichButton(
                f"Masuk: {ch['name'][:22]}", url=ch["invite_link"],
                style="success")])
        if ctx.cfg.vip_all_access_plans:
            buttons.append([RichButton(
                "All-Access Semua Channel", callback_data="vip_all")])
        buttons.append([RichButton("Cara Beli Stars", callback_data="stars_guide"),
                        RichButton("Kembali ke Channel VIP",
                                   callback_data="vip_menu")])
        html_doc = build_rich_doc(
            title=ch["name"],
            intro=intro,
            table_html=build_rich_table(["Durasi", "Harga"], trows),
            footer="Pembayaran resmi via Telegram Stars.")
        await ctx.ui.send_rich(
            msg, html_doc, "\n".join(lines), buttons=buttons, edit=edit)

    async def show_vip_all_checkout(msg, user_id: int, *,
                                    edit: bool = True) -> None:
        plans = ctx.cfg.vip_all_access_plans
        if not plans:
            await msg.reply("Paket All-Access Channel sedang tidak aktif.")
            return
        channels = ctx.db.list_vip_channels(active_only=True)
        all_until = ctx.db.vip_access_until(user_id, 0)
        lines = [
            "**All-Access Channel VIP**",
            CARD_SEP,
            "Akses ke seluruh Channel Private VIP (termasuk channel baru "
            "yang ditambahkan nanti).",
            "",
        ]
        if channels:
            lines.append(f"**Termasuk ({len(channels)} channel)**")
            for ch in channels[:10]:
                lines.append(md_escape(ch["name"]))
            if len(channels) > 10:
                lines.append(f"... dan {len(channels) - 10} channel lainnya")
            lines.append("")
        intro = "Akses ke seluruh Channel Private VIP, termasuk channel baru."
        if channels:
            names = ", ".join(ch["name"] for ch in channels[:6])
            extra = f" (+{len(channels) - 6} lainnya)" if len(channels) > 6 else ""
            intro = f"Termasuk: {names}{extra}."
        if all_until > int(ctx.now()):
            st = f"Status saat ini: Aktif s/d {format_expiry_date(all_until)}"
            lines.append(st)
            intro = f"{intro} {st}."
        lines.extend([
            CARD_SEP,
            "Pilih durasi di bawah · Pembayaran resmi via Telegram Stars.",
        ])
        trows = [
            [format_plan_duration(days), f"{price} Stars"]
            for days, price in plans
        ]
        buttons: list[list[RichButton]] = []
        if not is_lifetime(all_until):
            rec_idx = next(
                (i for i, (d, _p) in enumerate(plans) if d == 30),
                len(plans) - 1)
            for idx, (days, price) in enumerate(plans):
                buttons.append([RichButton(
                    plan_button_label(days, price, idx, len(plans)),
                    callback_data=f"buy_vip_all:{days}",
                    style="success" if idx == rec_idx else None)])
        buttons.append([RichButton("Cara Beli Stars", callback_data="stars_guide"),
                        RichButton("Kembali ke Channel VIP",
                                   callback_data="vip_menu")])
        html_doc = build_rich_doc(
            title="All-Access Channel VIP",
            intro=intro,
            table_html=build_rich_table(["Durasi", "Harga"], trows),
            footer="Pembayaran resmi via Telegram Stars.")
        await ctx.ui.send_rich(
            msg, html_doc, "\n".join(lines), buttons=buttons, edit=edit)

    # -- user commands & callbacks ----------------------------------------
    @ctx.on_message(filters.command("vip") & filters.private)
    async def vip_cmd(_, msg: Message):
        ctx.touch(msg.from_user)
        if ctx.db.is_banned(msg.from_user.id):
            return
        if not await ctx.rate_ok(msg, "catalog"):
            return
        await show_vip_menu(msg, msg.from_user.id)

    @ctx.on_callback(filters.regex("^vip_menu$"))
    async def vip_menu_button(_, query):
        await query.answer()
        ctx.touch(query.from_user, started=False)
        if ctx.db.is_banned(query.from_user.id):
            return
        if not ctx.limiters["catalog"].allow(
                query.from_user.id, action="catalog"):
            await query.message.reply(
                "Terlalu cepat. Tunggu sebentar lalu coba lagi.")
            return
        await show_vip_menu(query.message, query.from_user.id, edit=True)

    @ctx.on_callback(filters.regex(r"^vip_view:-100\d+$"))
    async def vip_view_button(_, query):
        await query.answer()
        ctx.touch(query.from_user, started=False)
        if ctx.db.is_banned(query.from_user.id):
            return
        if not ctx.limiters["callback"].allow(
                query.from_user.id, action="callback"):
            await query.message.reply(
                "Terlalu cepat. Tunggu sebentar lalu coba lagi.")
            return
        channel_id = int(query.data.split(":", 1)[1])
        await show_vip_channel_checkout(
            query.message, query.from_user.id, channel_id, edit=True)

    @ctx.on_callback(filters.regex("^vip_all$"))
    async def vip_all_button(_, query):
        await query.answer()
        ctx.touch(query.from_user, started=False)
        if ctx.db.is_banned(query.from_user.id):
            return
        if not ctx.limiters["callback"].allow(
                query.from_user.id, action="callback"):
            await query.message.reply(
                "Terlalu cepat. Tunggu sebentar lalu coba lagi.")
            return
        await show_vip_all_checkout(query.message, query.from_user.id, edit=True)

    @ctx.on_callback(filters.regex(r"^buy_vip_ch:-100\d+:\d+$"))
    async def buy_vip_ch_button(_, query):
        ctx.touch(query.from_user, started=False)
        user = query.from_user
        if ctx.db.is_banned(user.id):
            await query.answer()
            return
        _prefix, ch_raw, days_raw = query.data.split(":")
        channel_id, days = int(ch_raw), int(days_raw)
        pending = ctx.db.pending_vip_purchase(user.id, channel_id)
        if pending is not None:
            await query.answer()
            await query.message.reply(
                "Pembayaran sebelumnya sedang dilanjutkan…")
            await fulfill_purchase_row(ctx, query.message, pending)
            return
        if not ctx.limiters["invoice"].allow(user.id, action="invoice"):
            await query.answer(
                "Terlalu cepat. Tunggu sebentar lalu coba lagi.",
                show_alert=True)
            return
        ch = ctx.db.get_vip_channel(channel_id)
        if not ch or not ch["active"]:
            await query.answer(
                "Channel VIP ini tidak lagi tersedia.", show_alert=True)
            return
        plan_map = dict(parse_plans_spec(ch["plans"], allow_alltime=True))
        if days not in plan_map:
            await query.answer(
                "Paket ini tidak lagi tersedia.", show_alert=True)
            return
        if is_lifetime(ctx.db.vip_access_until(user.id, channel_id)):
            await query.answer(
                "Akunmu sudah memiliki akses Alltime untuk channel ini.",
                show_alert=True)
            return
        await query.answer()
        await send_vip_channel_invoice(
            ctx, query.message.chat.id, ch, days=days, price=plan_map[days])

    @ctx.on_callback(filters.regex(r"^buy_vip_all:\d+$"))
    async def buy_vip_all_button(_, query):
        ctx.touch(query.from_user, started=False)
        user = query.from_user
        if ctx.db.is_banned(user.id):
            await query.answer()
            return
        days = int(query.data.split(":", 1)[1])
        pending = ctx.db.pending_vip_purchase(user.id, 0)
        if pending is not None:
            await query.answer()
            await query.message.reply(
                "Pembayaran sebelumnya sedang dilanjutkan…")
            await fulfill_purchase_row(ctx, query.message, pending)
            return
        if not ctx.limiters["invoice"].allow(user.id, action="invoice"):
            await query.answer(
                "Terlalu cepat. Tunggu sebentar lalu coba lagi.",
                show_alert=True)
            return
        plan_map = dict(ctx.cfg.vip_all_access_plans)
        if days not in plan_map:
            await query.answer(
                "Paket All-Access ini tidak lagi tersedia.", show_alert=True)
            return
        if is_lifetime(ctx.db.vip_access_until(user.id, 0)):
            await query.answer(
                "Akunmu sudah memiliki akses All-Access VIP Alltime.",
                show_alert=True)
            return
        await query.answer()
        await send_vip_all_invoice(
            ctx, query.message.chat.id, days=days, price=plan_map[days])

    # -- owner CRUD commands ----------------------------------------------
    @ctx.on_message(
        filters.command("vipadd") & filters.private & ctx.admin_filter,
        mutating=True)
    async def vipadd(_, msg: Message):
        if not await ctx.require_owner(msg):
            return
        try:
            args = split_command_args(msg)
        except ValueError as e:
            await msg.reply(f"⚠️ {e}")
            return
        if not args or not _CHANNEL_ID_RE.match(args[0]):
            await msg.reply(
                "Pakai:\n"
                "`/vipadd -1001234567890 --plans 7:20,30:50,alltime:150 "
                "--name \"Nama Channel\" --desc \"Deskripsi\"`\n"
                "Atau 1 paket: `/vipadd -1001234567890 --price 50 --days 30` "
                "(boleh `--days alltime`).")
            return
        channel_id = int(args[0])
        if channel_id == ctx.cfg.db_channel:
            await msg.reply(
                "⛔ Channel VIP tidak boleh sama dengan `DB_CHANNEL`.")
            return
        if channel_id in ctx.cfg.force_sub_all_channels:
            await msg.reply(
                "⛔ Channel VIP tidak boleh sama dengan channel "
                "`FORCE_SUB_*`.")
            return
        try:
            opts = parse_vip_channel_options(args[1:], require_plan=True)
        except ValueError as e:
            await msg.reply(f"⚠️ {e}")
            return
        try:
            me = await ctx.app.get_me()
            chat = await ctx.app.get_chat(channel_id)
            if getattr(chat, "type", None) != ChatType.CHANNEL:
                await msg.reply(
                    f"⛔ `{channel_id}` bukan channel. Gunakan channel private.")
                return
            if getattr(chat, "username", None):
                await msg.reply(
                    f"⛔ Channel `@{chat.username}` bersifat publik. "
                    "Jadikan channel private terlebih dahulu agar link tidak "
                    "bisa dimasuki tanpa persetujuan bot.")
                return
            member = await ctx.app.get_chat_member(channel_id, me.id)
            if member.status not in (
                    ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.OWNER):
                await msg.reply(
                    "⛔ Bot belum menjadi admin di channel tersebut.")
                return
            privs = getattr(member, "privileges", None)
            if privs is not None and member.status != ChatMemberStatus.OWNER:
                if not getattr(privs, "can_invite_users", False) or \
                        not getattr(privs, "can_restrict_members", False):
                    await msg.reply(
                        "⛔ Admin bot wajib memiliki izin **Invite Users** "
                        "dan **Ban Users** (Restrict Members) di channel VIP.")
                    return
            existing = ctx.db.get_vip_channel(channel_id)
            invite_url = existing["invite_link"] if existing else None
            if not invite_url:
                link_obj = await ctx.app.create_chat_invite_link(
                    channel_id, name="VIP Auto-Approve",
                    creates_join_request=True)
                invite_url = getattr(link_obj, "invite_link", None)
        except Exception as e:
            log.exception("vipadd gagal memeriksa channel %s", channel_id)
            await msg.reply(
                f"❌ Gagal memverifikasi channel `{channel_id}`: {e}")
            return
        name = opts["name"] or getattr(chat, "title", None) or str(channel_id)
        plans_str = serialize_plans(opts["plans"])
        ctx.db.upsert_vip_channel(
            channel_id, name, opts["desc"], plans_str, invite_url,
            msg.from_user.id, now=int(ctx.now()))
        await msg.reply(
            f"✅ **Channel VIP Ditambahkan**\n"
            f"{CARD_SEP}\n"
            f"▸ Nama   : **{md_escape(name)}**\n"
            f"▸ ID     : `{channel_id}`\n"
            f"▸ Paket  : {_fmt_plans_inline(opts['plans'])}\n"
            f"▸ Link   : `{invite_url or '-'}` (Approve New Members)\n"
            f"{CARD_SEP}\n"
            "Checklist keamanan channel:\n"
            "1. Aktifkan **Restrict Saving Content** (Lindungi Konten).\n"
            "2. Cabut (**Revoke**) semua invite link lama selain link bot ini.")

    @ctx.on_message(
        filters.command("vipedit") & filters.private & ctx.admin_filter,
        mutating=True)
    async def vipedit(_, msg: Message):
        if not await ctx.require_owner(msg):
            return
        try:
            args = split_command_args(msg)
        except ValueError as e:
            await msg.reply(f"⚠️ {e}")
            return
        if not args or not _CHANNEL_ID_RE.match(args[0]):
            await msg.reply(
                "Pakai: `/vipedit -1001234567890 [--plans ...] "
                "[--price X --days Y] [--name \"Nama\"] [--desc \"Info\"]`")
            return
        channel_id = int(args[0])
        ch = ctx.db.get_vip_channel(channel_id)
        if not ch:
            await msg.reply("Channel VIP tidak ditemukan.")
            return
        try:
            opts = parse_vip_channel_options(args[1:], require_plan=False)
        except ValueError as e:
            await msg.reply(f"⚠️ {e}")
            return
        plans_str = (serialize_plans(opts["plans"])
                     if opts["plans"] is not None else None)
        if not ctx.db.update_vip_channel(
                channel_id, name=opts["name"], description=opts["desc"],
                plans_str=plans_str, now=int(ctx.now())):
            await msg.reply("Tidak ada perubahan yang diberikan.")
            return
        updated = ctx.db.get_vip_channel(channel_id)
        plans = parse_plans_spec(updated["plans"], allow_alltime=True)
        await msg.reply(
            f"✅ **Channel VIP Diperbarui**\n"
            f"{CARD_SEP}\n"
            f"▸ Nama   : **{md_escape(updated['name'])}**\n"
            f"▸ ID     : `{channel_id}`\n"
            f"▸ Paket  : {_fmt_plans_inline(plans)}")

    @ctx.on_message(
        filters.command("vipdel") & filters.private & ctx.admin_filter,
        mutating=True)
    async def vipdel(_, msg: Message):
        if not await ctx.require_owner(msg):
            return
        if len(msg.command) < 2 or not _CHANNEL_ID_RE.match(msg.command[1]):
            await msg.reply("Pakai: `/vipdel -1001234567890`")
            return
        channel_id = int(msg.command[1])
        old = ctx.db.deactivate_vip_channel(channel_id, now=int(ctx.now()))
        if not old:
            await msg.reply("Channel VIP tidak ditemukan.")
            return
        if old["invite_link"]:
            try:
                await ctx.app.revoke_chat_invite_link(
                    channel_id, old["invite_link"])
                ctx.db.update_vip_channel(
                    channel_id, invite_link="", now=int(ctx.now()))
            except Exception:
                log.warning(
                    "gagal mencabut invite link channel VIP %s", channel_id)
        await msg.reply(
            f"✅ **Channel VIP Dinonaktifkan**\n"
            f"{CARD_SEP}\n"
            f"▸ Nama   : **{md_escape(old['name'])}**\n"
            f"▸ ID     : `{channel_id}`\n"
            f"{CARD_SEP}\n"
            "Invite link bot dicabut. Riwayat transaksi pembeli tetap aman.")

    async def show_viplist(msg, *, edit: bool = False) -> None:
        rows = ctx.db.list_vip_channels(active_only=False)
        back = (
            [[RichButton("Kembali ke Panel Admin",
                         callback_data="menu:home")]]
            if edit else None
        )
        if not rows:
            fallback = (
                f"**Daftar Channel VIP**\n{CARD_SEP}\n"
                "Belum ada channel VIP terdaftar.")
            html_doc = build_rich_doc(
                title="Daftar Channel VIP",
                intro="Belum ada channel VIP terdaftar.")
            await ctx.ui.send_rich(
                msg, html_doc, fallback, buttons=back, edit=edit)
            return
        blocks = [f"**Daftar Channel VIP**\n{CARD_SEP}"]
        trows = []
        for ch in rows:
            cid = int(ch["channel_id"])
            status = "Aktif" if ch["active"] else "Nonaktif"
            plans = parse_plans_spec(ch["plans"], allow_alltime=True)
            members = ctx.db.vip_member_count(cid)
            blocks.append(
                f"**{md_escape(ch['name'])}** (`{cid}`)\n"
                f"Status : {status} · `{members}` member aktif\n"
                f"Paket  : {_fmt_plans_inline(plans)}")
            trows.append([
                RawHTML(f"<b>{esc(ch['name'])}</b><br/><code>{cid}</code>"),
                f"{status} · {members} member"])
        footer = (
            "All-Access: "
            + ", ".join(
                f"{'Alltime' if d == 0 else f'{d}h'} {p} Stars"
                for d, p in ctx.cfg.vip_all_access_plans)
            if ctx.cfg.vip_all_access_plans else None
        )
        if ctx.cfg.vip_all_access_plans:
            blocks.append(
                f"{CARD_SEP}\n"
                "All-Access: "
                + _fmt_plans_inline(ctx.cfg.vip_all_access_plans))
        html_doc = build_rich_doc(
            title="Daftar Channel VIP",
            table_html=build_rich_table(["Channel", "Status & Member"], trows),
            footer=footer)
        await ctx.ui.send_rich(
            msg, html_doc, "\n\n".join(blocks), buttons=back, edit=edit)

    @ctx.on_message(
        filters.command("viplist") & filters.private & ctx.admin_filter)
    async def viplist(_, msg: Message):
        if not await ctx.require_owner(msg):
            return
        await show_viplist(msg, edit=False)

    ctx.show_vip_menu = show_vip_menu
    ctx.show_viplist = show_viplist
