"""Maintenance berkala: heartbeat, cleanup, sweeper, dan preflight.

Cleanup membersihkan auto-delete, reservasi yatim, retensi, dan
pembayaran pending yang belum ter-fulfill.
"""
from __future__ import annotations

import asyncio
import logging
import pathlib

from pyrogram.enums import ChatMemberStatus, ChatType
from pyrogram.errors import FloodWait

from .. import __version__
from ..parsing import CARD_SEP, PERMANENT_DELETE_ERRORS, md_escape
from ..tokens import format_duration, hash_token, new_token
from ..services.clean_chat import process_idle_clean_once
from ..services.forcesub import required_now
from ..services.payments import parse_payload, verify_purchase
from ..services.vip import process_vip_maintenance
from .broadcast import _report_broadcast_done

log = logging.getLogger("muse-and-i")


# -- cleanup, heartbeat, preflight -----------------------------------------------------
def touch_heartbeat(ctx):
    try:
        heartbeat = pathlib.Path(ctx.workdir) / "heartbeat"
        heartbeat.write_text(str(int(ctx.now())))
    except OSError:
        log.exception("gagal menulis heartbeat")


async def process_cleanup_once(ctx) -> None:
    # Heartbeat ditulis di AKHIR putaran sukses (lihat bawah), bukan
    # di awal: cleanup yang macet harus terlihat unhealthy.
    if ctx.cfg.expiry_reminder_hours > 0:
        for row in ctx.db.expiring_links(
                ctx.cfg.expiry_reminder_hours * 3600, now=int(ctx.now())):
            name = md_escape(row["label"] or row["alias"]
                             or f"link #{row['id']}")
            try:
                await ctx.app.send_message(
                    row["created_by"],
                    f"⏳ **{name}** akan kedaluwarsa dalam "
                    f"{format_duration(row['expires_at'] - int(ctx.now()))} "
                    f"(sudah diunduh {row['downloads']}x). Perpanjang "
                    "dengan `/extend <link> 7d` bila masih perlu.")
            except Exception:
                log.exception("pengingat kedaluwarsa gagal untuk "
                              "link %s", row["id"])
            finally:
                # Ditandai apa pun hasilnya: tidak ada retry spam 30 detik.
                ctx.db.mark_expiry_reminded(row["id"])
    for row in ctx.db.due_deliveries(now=int(ctx.now()), limit=100):
        try:
            await ctx.app.delete_messages(row["chat_id"], row["message_id"])
            ctx.db.clear_delivery(row["chat_id"], row["message_id"])
        except FloodWait as e:
            delay = min(int(e.value), 900) + 5
            # FloodWait tidak membakar attempt (konsisten broadcast):
            # dead-letter hanya untuk kegagalan sungguhan.
            ctx.db.fail_delivery(row["chat_id"], row["message_id"],
                             delay, now=int(ctx.now()),
                             count_attempt=False)
            log.warning("auto-delete %s/%s FloodWait %ss, "
                        "dijadwal ulang tanpa membakar attempt",
                        row["chat_id"], row["message_id"], e.value)
            # FloodWait global: jangan tidur di loop dan jangan
            # lanjut memukul API; sisa delivery putaran berikutnya.
            break
        except Exception as e:
            permanent = type(e).__name__ in PERMANENT_DELETE_ERRORS
            delay = 30 * (2 ** min(row["attempts"], 6))
            dead = ctx.db.fail_delivery(
                row["chat_id"], row["message_id"], delay,
                max_attempts=1 if permanent else 8, now=int(ctx.now()))
            if dead:
                log.warning(
                    "auto-delete %s/%s menyerah (%s): %s",
                    row["chat_id"], row["message_id"],
                    "permanen" if permanent else "batas percobaan", e)
            else:
                log.warning("auto-delete %s/%s gagal, retry %ss: %s",
                            row["chat_id"], row["message_id"], delay, e)
    # Sweeper: reservasi kuota yatim (crash di tengah kirim),
    # pembayaran pending lama, broadcast menggantung, backup yatim.
    orphaned = ctx.db.sweep_orphan_reservations(now=int(ctx.now()))
    if orphaned:
        log.info("reservasi pengiriman yatim diabort: %s", orphaned)
    for purchase in ctx.db.stale_pending_purchases(now=int(ctx.now())):
        problem = verify_purchase(ctx, purchase, purchase["user_id"])
        if problem:
            ctx.db.set_purchase_status(purchase["charge_id"], "rejected",
                                   note=f"sweeper: {problem}")
            await ctx.alarm_owner(
                f"🚨 Pembayaran pending lama ditolak sweeper: "
                f"{problem} (user {purchase['user_id']}, charge "
                f"`{purchase['charge_id']}`). Refund manual via "
                "/refund bila uang benar masuk.")
            continue
        if purchase["status"] == "received":
            ctx.db.set_purchase_status(purchase["charge_id"], "pending")
            purchase = ctx.db.get_purchase(purchase["charge_id"])
        parsed = parse_payload(ctx, purchase["payload"] or "")
        try:
            if parsed[0] == "donate":
                ctx.db.fulfill_donation(
                    purchase["charge_id"], purchase["user_id"])
            elif parsed[0] == "premium":
                fallback = (parsed[2] if parsed[2] is not None
                            else ctx.cfg.premium_days)
                days = (purchase["premium_days"]
                        if purchase["premium_days"] is not None else fallback)
                ctx.db.fulfill_premium(
                    purchase["charge_id"], purchase["user_id"], days,
                    now=int(ctx.now()))
            elif parsed[0] == "vip_all":
                days = (purchase["premium_days"]
                        if purchase["premium_days"] is not None else parsed[2])
                ctx.db.fulfill_vip_purchase(
                    purchase["charge_id"], purchase["user_id"], 0, days,
                    now=int(ctx.now()))
            elif parsed[0] == "vip_ch":
                ch = ctx.db.get_vip_channel(parsed[1])
                if not ch or not ch["active"]:
                    ctx.db.set_purchase_status(
                        purchase["charge_id"], "rejected",
                        note="sweeper: channel VIP nonaktif")
                    await ctx.alarm_owner(
                        f"🚨 Sweeper menolak pembayaran pending channel VIP "
                        f"`{parsed[1]}` dari user {purchase['user_id']}: "
                        "channel nonaktif. Refund manual via "
                        f"/refund `{purchase['charge_id']}`.")
                    continue
                days = (purchase["premium_days"]
                        if purchase["premium_days"] is not None else parsed[3])
                ctx.db.fulfill_vip_purchase(
                    purchase["charge_id"], purchase["user_id"], parsed[1],
                    days, now=int(ctx.now()))
            else:
                link = ctx.db.get_link_by_id(parsed[1])
                if not link or link["revoked"] or (
                        link["expires_at"] and link["expires_at"] <= ctx.now()):
                    ctx.db.set_purchase_status(
                        purchase["charge_id"], "rejected",
                        note="sweeper: link dicabut/kedaluwarsa")
                    await ctx.alarm_owner(
                        f"🚨 Sweeper menolak pembayaran pending link "
                        f"#{parsed[1]} dari user {purchase['user_id']}: "
                        "link dicabut/kedaluwarsa. Refund manual via "
                        f"/refund `{purchase['charge_id']}`.")
                    continue
                items = [(r["message_id"], r["file_unique_id"],
                          r["caption"])
                         for r in ctx.db.link_items(parsed[1])]
                ctx.db.fulfill_link_purchase(
                    purchase["charge_id"], parsed[1],
                    purchase["user_id"], hash_token(new_token()), items,
                    expires_at=link["expires_at"],
                    max_downloads=link["max_downloads"],
                    password_hash=link["password_hash"],
                    label=link["label"],
                    created_by=link["created_by"])
        except Exception:
            log.exception("sweeper gagal memenuhi pembayaran %s",
                          purchase["charge_id"])
            await ctx.alarm_owner(
                f"🚨 Sweeper gagal memenuhi pembayaran charge "
                f"`{purchase['charge_id']}`; perlu penanganan manual.",
                key=f"sweep-pay:{purchase['charge_id']}")
            continue
        try:
            await ctx.app.send_message(
                purchase["user_id"],
                "Pembayaranmu yang sempat tertunda sudah diproses. Silakan "
                "buka ulang link-nya, cek /premium, atau buka /vip.")
        except Exception:
            log.warning("notifikasi sweeper ke user %s gagal",
                        purchase["user_id"])
        await ctx.alarm_owner(
            f"ℹ️ Sweeper memenuhi pembayaran tertunda user "
            f"{purchase['user_id']} (charge "
            f"`{purchase['charge_id']}`).")
    await process_vip_maintenance(ctx)
    await process_idle_clean_once(ctx)
    for bid in ctx.db.broadcasts_ready_to_finish():
        if ctx.db.finish_broadcast_if_done(bid, now=int(ctx.now())):
            await _report_broadcast_done(ctx, bid)
    if ctx.now() - ctx.last_prune[0] > 86400:
        ctx.last_prune[0] = ctx.now()
        pruned = ctx.db.prune_events(ctx.cfg.events_retention_days,
                                 now=int(ctx.now()))
        if pruned:
            log.info("retensi events: %s baris lama dihapus", pruned)
        for limiter in ctx.limiters.values():
            limiter.prune()
        stale = [k for k, exp in ctx.pending_delivery_at.items()
                 if exp < ctx.now()]
        for k in stale:
            ctx.pending_delivery_at.pop(k, None)
            ctx.pending_delivery.discard(k)
            ctx.pending_delivery_basis.pop(k, None)
        stale_fsub = [k for k, (_b, _s, exp) in ctx.pending_fsub.items()
                      if exp < ctx.now()]
        for k in stale_fsub:
            ctx.pending_fsub.pop(k, None)
        stale_checkout = [k for k, (_b, exp) in ctx.pending_checkout.items()
                          if exp < ctx.now()]
        for k in stale_checkout:
            ctx.pending_checkout.pop(k, None)
        stale_vip_notify = [k for k, at in ctx.vip_decline_notified.items()
                            if ctx.now() - at > 3600]
        for k in stale_vip_notify:
            ctx.vip_decline_notified.pop(k, None)
        stale_cs = [uid for uid, s in ctx.cs_sessions.items()
                    if s.get("expires_at", 0) < ctx.now()]
        for uid in stale_cs:
            ctx.cs_sessions.pop(uid, None)
        stale_shares = [lid for lid, s in ctx.pending_shares.items()
                        if s.get("expires_at", 0) < ctx.now()]
        for lid in stale_shares:
            ctx.pending_shares.pop(lid, None)
        ctx.db.prune_retention(now=int(ctx.now()))
        for orphan in pathlib.Path(ctx.workdir).glob("backup-*.db"):
            try:
                if ctx.now() - orphan.stat().st_mtime > 86400:
                    orphan.unlink()
            except OSError:
                log.warning("gagal menghapus backup yatim %s", orphan)
    touch_heartbeat(ctx)


async def cleanup_loop(ctx):
    while True:
        try:
            await process_cleanup_once(ctx)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("cleanup loop error, lanjut putaran berikut")
            ctx.cleanup_failures[0] += 1
            if ctx.cleanup_failures[0] >= 3:
                ctx.cleanup_failures[0] = 0
                await ctx.alarm_owner(
                    "⚠️ Cleanup loop gagal berulang kali; heartbeat "
                    "berhenti diperbarui. Periksa log bot.",
                    key="cleanup-loop")
        else:
            ctx.cleanup_failures[0] = 0
        await asyncio.sleep(30)


async def preflight(ctx) -> None:
    """Validasi operasional saat start; gagal jelas, bukan saat user gagal."""
    me = await ctx.app.get_me()
    ctx.username_cache["username"] = me.username
    ctx.username_cache["at"] = ctx.now()
    if me.id == ctx.cfg.owner_id or me.id in ctx.cfg.admin_ids:
        raise RuntimeError(
            "OWNER_ID/ADMINS tidak boleh berisi ID bot itu sendiri.")
    try:
        db_chat = await ctx.app.get_chat(ctx.cfg.db_channel)
        if getattr(db_chat, "type", None) != ChatType.CHANNEL:
            raise RuntimeError(
                f"DB_CHANNEL {ctx.cfg.db_channel} bukan channel "
                f"(tipe: {getattr(db_chat, 'type', '?')}). Gudang "
                "file harus channel privat.")
        if getattr(db_chat, "username", None):
            raise RuntimeError(
                f"DB_CHANNEL {ctx.cfg.db_channel} punya username publik "
                f"@{db_chat.username} — siapa pun bisa melihat "
                "gudang file. Jadikan privat / ganti channel.")
        member = await ctx.app.get_chat_member(ctx.cfg.db_channel, me.id)
        if member.status not in (ChatMemberStatus.ADMINISTRATOR,
                                 ChatMemberStatus.OWNER):
            raise RuntimeError(
                f"Bot bukan admin di DB_CHANNEL {ctx.cfg.db_channel}. "
                "Jadikan bot admin di channel database itu.")
    except RuntimeError:
        raise
    except Exception as e:
        raise RuntimeError(
            f"DB_CHANNEL {ctx.cfg.db_channel} tidak bisa diakses bot: {e}. "
            "Periksa ID channel dan jadikan bot admin di sana.") from e
    problems = []
    for ch in ctx.cfg.force_sub_all_channels:
        try:
            chat = await ctx.app.get_chat(ch)
        except Exception as e:
            problems.append(f"channel {ch} tidak bisa diakses ({e})")
            continue
        if not chat.username and ch not in ctx.cfg.force_sub_invite_links:
            problems.append(
                f"channel {ch} privat tanpa @username dan tanpa "
                "FORCE_SUB_INVITE_LINKS — pengguna tidak akan bisa join")
        try:
            member = await ctx.app.get_chat_member(ch, me.id)
            if member.status not in (ChatMemberStatus.ADMINISTRATOR,
                                     ChatMemberStatus.OWNER):
                problems.append(
                    f"bot bukan admin di channel force-sub {ch} — "
                    "keanggotaan pengguna tidak bisa dicek")
        except Exception as e:
            problems.append(
                f"keanggotaan bot di channel force-sub {ch} tidak "
                f"bisa dicek ({e}) — jadikan bot admin di sana")
    if problems:
        raise RuntimeError(
            "Konfigurasi force-subscribe bermasalah: "
            + "; ".join(problems))
    if ctx.cfg.auto_share_channels:
        share_problems = []
        active_vip_ids = {
            r["channel_id"] for r in ctx.db.list_vip_channels(active_only=True)
        }
        for ch in ctx.cfg.auto_share_channels:
            if ch == ctx.cfg.db_channel:
                share_problems.append(
                    f"channel {ch} sama dengan DB_CHANNEL")
                continue
            if ch in active_vip_ids:
                share_problems.append(
                    f"channel {ch} terdaftar sebagai channel private VIP aktif")
                continue
            try:
                chat = await ctx.app.get_chat(ch)
                if getattr(chat, "type", None) != ChatType.CHANNEL:
                    share_problems.append(
                        f"target {ch} bukan channel "
                        f"(tipe: {getattr(chat, 'type', '?')})")
                    continue
                member = await ctx.app.get_chat_member(ch, me.id)
                if member.status not in (ChatMemberStatus.ADMINISTRATOR,
                                         ChatMemberStatus.OWNER):
                    share_problems.append(
                        f"bot bukan admin di channel auto-share {ch}")
                    continue
                privs = getattr(member, "privileges", None)
                if privs is not None \
                        and getattr(privs, "can_post_messages", True) is False:
                    share_problems.append(
                        f"bot tidak punya izin Post Messages di channel {ch}")
            except Exception as e:
                share_problems.append(
                    f"channel auto-share {ch} tidak bisa diakses ({e})")
        if share_problems:
            raise RuntimeError(
                "Konfigurasi AUTO_SHARE_CHANNELS bermasalah: "
                + "; ".join(share_problems))
    if ctx.cfg.log_channel:
        try:
            lchat = await ctx.app.get_chat(ctx.cfg.log_channel)
            if getattr(lchat, "type", None) != ChatType.CHANNEL:
                raise RuntimeError(
                    f"LOG_CHANNEL {ctx.cfg.log_channel} bukan channel.")
            lmember = await ctx.app.get_chat_member(ctx.cfg.log_channel, me.id)
            if lmember.status not in (ChatMemberStatus.ADMINISTRATOR,
                                      ChatMemberStatus.OWNER):
                raise RuntimeError(
                    f"Bot bukan admin di LOG_CHANNEL {ctx.cfg.log_channel}.")
            lprivs = getattr(lmember, "privileges", None)
            if lprivs is not None \
                    and getattr(lprivs, "can_post_messages", True) is False:
                raise RuntimeError(
                    f"Bot tidak punya izin Post Messages di LOG_CHANNEL "
                    f"{ctx.cfg.log_channel}.")
        except RuntimeError:
            raise
        except Exception as e:
            raise RuntimeError(
                f"LOG_CHANNEL {ctx.cfg.log_channel} tidak bisa diakses: {e}."
            ) from e
    await _sync_bot_commands(ctx)
    touch_heartbeat(ctx)
    auto_share_info = (
        f", auto-share {ctx.cfg.auto_share_trigger}/{ctx.cfg.auto_share_strategy} "
        f"({len(ctx.cfg.auto_share_channels)} channel)"
        if ctx.cfg.auto_share_channels else ""
    )
    idle_info = (
        f", idle-clean {ctx.cfg.idle_clean_minutes}m"
        if ctx.cfg.idle_clean_minutes > 0 else ""
    )
    log.info(
        "Preflight OK: @%s, DB %s, force-sub %s (%s channel), "
        "premium %s Stars/%s hari%s%s",
        me.username, ctx.cfg.database_path, ctx.cfg.force_sub_mode,
        len(required_now(ctx)), ctx.cfg.premium_price_stars,
        ctx.cfg.premium_days, auto_share_info, idle_info)
    online_lines = [
        f"✅ **Bot @{me.username} Online** · v{__version__}",
        CARD_SEP,
        f"▸ Force-Sub : `{ctx.cfg.force_sub_mode}` "
        f"({len(required_now(ctx))} channel wajib)",
    ]
    if ctx.cfg.auto_share_channels:
        online_lines.append(
            f"▸ Auto-Share: `{ctx.cfg.auto_share_trigger}` · "
            f"`{ctx.cfg.auto_share_strategy}` "
            f"({len(ctx.cfg.auto_share_channels)} channel)")
    if ctx.cfg.idle_clean_minutes > 0:
        online_lines.append(
            f"▸ Clean Mode: `{ctx.cfg.idle_clean_minutes} menit` idle · "
            f"single-panel `{'on' if ctx.cfg.single_active_panel else 'off'}`")
    await ctx.alarm_owner("\n".join(online_lines))


async def _sync_bot_commands(ctx) -> None:
    """Sinkronkan tombol Menu bawaan Telegram sesuai role (user/admin/owner)."""
    if not hasattr(ctx.app, "set_bot_commands"):
        return
    try:
        from pyrogram.types import (BotCommand, BotCommandScopeChat,
                                    BotCommandScopeDefault)
    except Exception:
        return
    user_cmds = [
        BotCommand("start", "Mulai bot"),
        BotCommand("catalog", "Lihat katalog koleksi"),
        BotCommand("koleksi", "Koleksi & riwayat saya"),
        BotCommand("vip", "Channel Private VIP"),
        BotCommand("premium", "Paket Premium & Alltime"),
        BotCommand("stars", "Panduan beli/isi Stars"),
        BotCommand("donate", "Dukung bot (donasi)"),
        BotCommand("help", "Cara pakai"),
        BotCommand("clean", "Bersihkan layar chat"),
        BotCommand("ping", "Cek status bot"),
        BotCommand("cancel", "Batal input/sesi aktif"),
    ]
    if ctx.cfg.openrouter_api_key:
        user_cmds.insert(6, BotCommand("tanya", "Tanya bantuan AI"))
    admin_cmds = [
        *user_cmds,
        BotCommand("menu", "Panel admin"),
        BotCommand("genlink", "Buat link kustom (reply file)"),
        BotCommand("links", "10 link terakhir"),
        BotCommand("search", "Cari link"),
        BotCommand("stats", "Statistik"),
        BotCommand("extend", "Perpanjang masa aktif"),
        BotCommand("publish", "Tampilkan di katalog"),
        BotCommand("unpublish", "Tarik dari katalog"),
        BotCommand("revoke", "Cabut link"),
        BotCommand("ban", "Blokir user"),
        BotCommand("unban", "Buka blokir user"),
    ]
    owner_cmds = [
        *admin_cmds,
        BotCommand("vipadd", "Tambah channel private VIP"),
        BotCommand("vipedit", "Ubah harga/info channel VIP"),
        BotCommand("vipdel", "Nonaktifkan channel VIP"),
        BotCommand("viplist", "Daftar channel VIP"),
        BotCommand("coveradd", "Tambah cover promo DB"),
        BotCommand("coverlist", "Daftar cover promo"),
        BotCommand("coverdel", "Hapus cover promo DB"),
        BotCommand("batch", "Bundle rentang post DB"),
        BotCommand("users", "Statistik user & penjualan"),
        BotCommand("broadcast", "Kirim pengumuman massal"),
        BotCommand("cancelbroadcast", "Hentikan broadcast"),
        BotCommand("resetfsub", "Reset force-sub user"),
        BotCommand("backup", "Backup database"),
        BotCommand("export", "Ekspor katalog CSV"),
        BotCommand("refund", "Refund Telegram Stars"),
    ]
    try:
        await ctx.app.set_bot_commands(
            user_cmds, scope=BotCommandScopeDefault())
    except Exception:
        log.warning("set_bot_commands default gagal")
    for admin_id in ctx.cfg.admin_ids:
        try:
            cmds = owner_cmds if admin_id == ctx.cfg.owner_id else admin_cmds
            await ctx.app.set_bot_commands(
                cmds, scope=BotCommandScopeChat(admin_id))
        except Exception:
            log.warning("set_bot_commands chat %s gagal", admin_id)
