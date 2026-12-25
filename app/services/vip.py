"""Channel Private VIP Hybrid: Join-Request Gate, auto-approve/decline,
throttled conversion DM, pengingat H-1, dan auto-kick (soft/permanen).

Semua link invite dibuat dengan creates_join_request=True sehingga link
yang disebar ke orang lain tetap tidak berguna tanpa entitlement aktif.
"""
from __future__ import annotations

import logging

from pyrogram.errors import FloodWait, UserNotParticipant
from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from ..parsing import (CARD_SEP, format_expiry_date, md_escape,
                       parse_plans_spec)
from ..rich_ui import RichButton, build_rich_doc, build_rich_table
from ..storage.schema import LIFETIME_UNTIL, is_lifetime
from ..tokens import format_duration

log = logging.getLogger("muse-and-i")


def effective_until(ctx, user_id: int, channel_id: int) -> int:
    """Masa berlaku efektif user pada suatu channel VIP.
    Admin/owner selalu LIFETIME_UNTIL; user diban selalu 0."""
    if ctx.db.is_banned(user_id):
        return 0
    if user_id in ctx.cfg.admin_ids:
        return LIFETIME_UNTIL
    return ctx.db.effective_vip_until(
        user_id, channel_id,
        include_premium=ctx.cfg.premium_includes_vip_channels,
        now=int(ctx.now()))


def has_access(ctx, user_id: int, channel_id: int) -> bool:
    return effective_until(ctx, user_id, channel_id) > int(ctx.now())


async def ensure_invite_link(ctx, channel_id: int) -> str | None:
    """Pastikan channel VIP memiliki invite link creates_join_request=True."""
    ch = ctx.db.get_vip_channel(channel_id)
    if ch and ch["invite_link"]:
        return ch["invite_link"]
    link = await ctx.app.create_chat_invite_link(
        channel_id, name="VIP Auto-Approve", creates_join_request=True)
    url = getattr(link, "invite_link", None)
    if url and ch:
        ctx.db.update_vip_channel(
            channel_id, invite_link=url, now=int(ctx.now()))
    return url


async def kick_member(ctx, channel_id: int, user_id: int,
                      permanent: bool = False) -> str:
    """Keluarkan user dari channel VIP.
    permanent=False -> soft-kick (ban + unban) supaya bisa gabung lagi.
    permanent=True  -> ban permanen (/ban).
    FloodWait diteruskan ke pemanggil agar loop berhenti."""
    if user_id in ctx.cfg.admin_ids:
        return "skipped_admin"
    now = int(ctx.now())
    try:
        await ctx.app.ban_chat_member(channel_id, user_id)
        if not permanent:
            await ctx.app.unban_chat_member(channel_id, user_id)
    except FloodWait:
        raise
    except UserNotParticipant:
        ctx.db.set_vip_member_status(channel_id, user_id, "left", now=now)
        return "left"
    status = "banned" if permanent else "kicked"
    ctx.db.set_vip_member_status(channel_id, user_id, status, now=now)
    return status


async def enforce_user_vip_access(ctx, user_id: int,
                                  permanent: bool = False) -> int:
    """Cabut akses channel VIP user secara instan (saat refund atau /ban).
    Return jumlah channel tempat user berhasil dikeluarkan."""
    if user_id in ctx.cfg.admin_ids:
        return 0
    kicked = 0
    now = int(ctx.now())
    for channel_id in ctx.db.user_active_vip_channels(user_id):
        if not permanent and effective_until(ctx, user_id, channel_id) > now:
            continue
        try:
            res = await kick_member(
                ctx, channel_id, user_id, permanent=permanent)
            if res in ("kicked", "banned"):
                kicked += 1
        except FloodWait as e:
            log.warning(
                "FloodWait %ss saat mengeluarkan user %s dari %s",
                e.value, user_id, channel_id)
            break
        except Exception:
            log.exception(
                "gagal mengeluarkan user %s dari channel VIP %s",
                user_id, channel_id)
            await ctx.alarm_owner(
                f"🚨 Gagal mengeluarkan user `{user_id}` dari channel VIP "
                f"`{channel_id}`. Pastikan bot masih admin dengan izin "
                "Ban Users.",
                key=f"vip-kick:{channel_id}:{user_id}")
    return kicked


def _min_price(plans_str: str) -> int | None:
    try:
        plans = parse_plans_spec(plans_str, allow_alltime=True)
        return min(price for _days, price in plans)
    except ValueError:
        return None


async def handle_join_request(ctx, _, request) -> None:
    """Gerbang tunggal ChatJoinRequest untuk semua channel private VIP."""
    chat = getattr(request, "chat", None)
    user = getattr(request, "from_user", None)
    if chat is None or user is None:
        return
    ch = ctx.db.get_vip_channel(chat.id)
    if ch is None:
        return  # bukan channel VIP yang dikelola bot
    ctx.touch(user, started=False)
    now = int(ctx.now())
    channel_id = int(ch["channel_id"])
    if ctx.db.is_banned(user.id):
        try:
            await ctx.app.decline_chat_join_request(channel_id, user.id)
        except Exception:
            log.exception("decline join ban user %s gagal", user.id)
        return
    until = effective_until(ctx, user.id, channel_id)
    if until > now and (ch["active"] or user.id in ctx.cfg.admin_ids):
        try:
            await ctx.app.approve_chat_join_request(channel_id, user.id)
        except Exception:
            log.exception(
                "approve join user %s di %s gagal", user.id, channel_id)
            await ctx.alarm_owner(
                f"🚨 Gagal menyetujui permintaan masuk user `{user.id}` ke "
                f"channel VIP `{channel_id}`. Periksa izin admin bot.",
                key=f"vip-approve:{channel_id}")
            return
        if user.id not in ctx.cfg.admin_ids:
            ctx.db.record_vip_member(
                channel_id, user.id, status="member", now=now)
        return
    # Tidak punya akses aktif (atau channel sudah nonaktif): tolak seketika.
    try:
        await ctx.app.decline_chat_join_request(channel_id, user.id)
    except Exception:
        log.exception(
            "decline join user %s di %s gagal", user.id, channel_id)
    if not ch["active"]:
        return
    key = (user.id, channel_id)
    last_sent = ctx.vip_decline_notified.get(key, 0.0)
    if ctx.now() - last_sent < 600:
        return
    ctx.vip_decline_notified[key] = ctx.now()
    name = md_escape(ch["name"])
    min_p = _min_price(ch["plans"])
    buttons: list[list[RichButton]] = []
    trows = []
    if min_p is not None:
        trows.append([f"Khusus {ch['name']}", f"mulai {min_p} Stars"])
        buttons.append([RichButton(
            f"Beli {ch['name'][:18]} · mulai {min_p} Stars",
            callback_data=f"vip_view:{channel_id}", style="primary")])
    if ctx.cfg.vip_all_access_plans:
        trows.append(["All-Access", "Semua channel VIP"])
        buttons.append([RichButton(
            "All-Access Semua Channel", callback_data="vip_all")])
    trows.append(["All-in-One /premium", "Bebas join, sponsor & fitur VIP"])
    buttons.append([RichButton(
        "All-in-One Premium", callback_data="buy_premium",
        style=None if min_p is not None else "primary")])
    fallback = (
        f"**Akses Channel VIP Ditolak**\n"
        f"{CARD_SEP}\n"
        f"Akses ditolak karena akunmu belum memiliki langganan aktif untuk "
        f"**{name}**.\n\n"
        "Ketik /premium atau pilih paket di bawah untuk masuk otomatis.\n"
        f"{CARD_SEP}\n"
        "Setelah pembayaran selesai, tap Request to Join dan bot akan "
        "menyetujui secara otomatis."
    )
    html_doc = build_rich_doc(
        title="Akses Channel VIP Ditolak",
        intro=(f"Akses ditolak karena akunmu belum memiliki langganan aktif "
               f"untuk {ch['name']}. Ketik /premium atau pilih paket di bawah:"),
        table_html=build_rich_table(["Pilihan", "Cakupan"], trows),
        footer="Setelah pembayaran selesai, tap Request to Join untuk persetujuan otomatis.")
    try:
        await ctx.ui.push_rich(
            ctx.app, user.id, html_doc, fallback, buttons=buttons)
    except Exception:
        log.warning(
            "gagal mengirim penawaran VIP ke user %s (ditolak di %s)",
            user.id, channel_id)


async def process_vip_maintenance(ctx) -> dict:
    """Tugas berkala: soft-kick member yang aksesnya habis, ban member yang
    ter-ban, kirim pengingat H-1 (per user, anti-spam) termasuk Premium."""
    now = int(ctx.now())
    reminder_sec = max(0.0, float(ctx.cfg.vip_expiry_reminder_hours) * 3600)
    stats = {"kicked": 0, "banned": 0, "reminded": 0}
    reminders_by_user: dict[int, list[tuple[int, str, int]]] = {}
    kicked_by_user: dict[int, list[str]] = {}
    ch_cache = {
        int(r["channel_id"]): r
        for r in ctx.db.list_vip_channels(active_only=False)
    }

    for row in ctx.db.active_vip_members():
        uid = int(row["user_id"])
        cid = int(row["channel_id"])
        if uid in ctx.cfg.admin_ids:
            continue
        ch = ch_cache.get(cid)
        ch_name = ch["name"] if ch else f"Channel {cid}"
        if ctx.db.is_banned(uid):
            try:
                res = await kick_member(ctx, cid, uid, permanent=True)
                if res == "banned":
                    stats["banned"] += 1
            except FloodWait as e:
                log.warning("FloodWait %ss saat VIP ban maintenance", e.value)
                break
            except Exception:
                log.exception("VIP ban maintenance gagal %s/%s", cid, uid)
            continue
        until = effective_until(ctx, uid, cid)
        if until <= now:
            try:
                res = await kick_member(ctx, cid, uid, permanent=False)
                if res == "kicked":
                    stats["kicked"] += 1
                    kicked_by_user.setdefault(uid, []).append(ch_name)
            except FloodWait as e:
                log.warning(
                    "FloodWait %ss saat VIP kick maintenance", e.value)
                break
            except Exception:
                log.exception("VIP kick maintenance gagal %s/%s", cid, uid)
            continue
        if (reminder_sec > 0 and not is_lifetime(until)
                and (until - now) <= reminder_sec
                and int(row["reminded_until"] or 0) < until):
            reminders_by_user.setdefault(uid, []).append((cid, ch_name, until))

    # Kirim notifikasi member yang dikeluarkan karena masa aktif habis.
    renew_btns = [
        [RichButton("Perpanjang Channel VIP", callback_data="vip_menu",
                    style="primary")],
        [RichButton("All-in-One Premium", callback_data="buy_premium")],
    ]
    for uid, names in kicked_by_user.items():
        list_lines = "\n".join(md_escape(n) for n in names)
        fallback = (
            f"**Akses Channel VIP Berakhir**\n"
            f"{CARD_SEP}\n"
            "Masa aktif aksesmu telah berakhir sehingga kamu dikeluarkan "
            "sementara dari:\n"
            f"{list_lines}\n"
            f"{CARD_SEP}\n"
            "Kamu tidak diblokir. Perpanjang kapan saja untuk masuk "
            "kembali secara otomatis."
        )
        html_doc = build_rich_doc(
            title="Akses Channel VIP Berakhir",
            intro="Masa aktif berakhir sehingga kamu dikeluarkan sementara dari:",
            table_html=build_rich_table(
                ["Channel", "Status"], [[n, "Berakhir"] for n in names]),
            footer="Kamu tidak diblokir. Perpanjang kapan saja untuk masuk kembali otomatis.")
        try:
            await ctx.ui.push_rich(
                ctx.app, uid, html_doc, fallback, buttons=renew_btns)
        except Exception:
            log.warning("notifikasi auto-kick VIP ke user %s gagal", uid)

    # Kirim pengingat H-1 gabungan per user (anti-spam).
    for uid, entries in reminders_by_user.items():
        lines = [
            f"{md_escape(ch_name)} (s/d `{format_expiry_date(until)}`)"
            for _cid, ch_name, until in entries
        ]
        fallback = (
            f"**Akses VIP Segera Berakhir**\n"
            f"{CARD_SEP}\n"
            "Masa aktif aksesmu berakhir dalam kurang dari "
            f"{format_duration(int(reminder_sec))}:\n"
            + "\n".join(lines)
            + f"\n{CARD_SEP}\n"
            "Perpanjang sekarang agar tetap berada di dalam channel."
        )
        html_doc = build_rich_doc(
            title="Akses VIP Segera Berakhir",
            intro=f"Berakhir dalam kurang dari {format_duration(int(reminder_sec))}:",
            table_html=build_rich_table(
                ["Channel", "Berlaku s/d"],
                [[ch_name, format_expiry_date(until)]
                 for _cid, ch_name, until in entries]),
            footer="Perpanjang sekarang agar tetap berada di dalam channel.")
        try:
            await ctx.ui.push_rich(
                ctx.app, uid, html_doc, fallback, buttons=renew_btns)
            stats["reminded"] += 1
        except Exception:
            log.warning("pengingat VIP H-1 ke user %s gagal", uid)
        finally:
            for cid, _ch_name, until in entries:
                ctx.db.mark_vip_member_reminded(cid, uid, until)
            p_until = int(ctx.db.premium_until(uid) or 0)
            if p_until and not is_lifetime(p_until) \
                    and p_until - now <= reminder_sec:
                ctx.db.mark_premium_reminded(uid, p_until)

    # Pengingat H-1 untuk pengguna Premium yang belum diingatkan di atas.
    if reminder_sec > 0:
        for prow in ctx.db.expiring_premium_users(reminder_sec, now=now):
            uid = int(prow["user_id"])
            until = int(prow["premium_until"])
            if uid in ctx.cfg.admin_ids or uid in reminders_by_user:
                continue
            fallback = (
                f"**Premium Segera Berakhir**\n"
                f"{CARD_SEP}\n"
                f"Masa aktif Premium akunmu berakhir pada "
                f"`{format_expiry_date(until)}` "
                f"({format_duration(max(0, until - now))} lagi).\n"
                f"{CARD_SEP}\n"
                "Perpanjang sekarang untuk tetap menikmati akses instan "
                "tanpa hambatan."
            )
            html_doc = build_rich_doc(
                title="Premium Segera Berakhir",
                table_html=build_rich_table(
                    ["Detail", "Keterangan"],
                    [
                        ["Berlaku s/d", format_expiry_date(until)],
                        ["Sisa waktu", format_duration(max(0, until - now))],
                    ]),
                footer="Perpanjang sekarang agar akses instan tetap aktif.")
            try:
                await ctx.ui.push_rich(
                    ctx.app, uid, html_doc, fallback,
                    buttons=[[RichButton("Perpanjang Premium",
                                         callback_data="buy_premium",
                                         style="primary")]])
                stats["reminded"] += 1
            except Exception:
                log.warning("pengingat Premium H-1 ke user %s gagal", uid)
            finally:
                ctx.db.mark_premium_reminded(uid, until)
    return stats
