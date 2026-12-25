"""Delivery dan gerbang otorisasi tunggal (authorize/open_link).

Semua jalur akses — token, katalog, panel, password, pembayaran —
melewati gerbang ini; handler tidak mengimplementasikan ulang aturan.
"""
from __future__ import annotations

import asyncio
import logging

from pyrogram.errors import FloodWait
from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from ..parsing import CARD_SEP, access_rich_buttons, is_video, md_escape
from ..tokens import format_duration, hash_token, valid_token_format
from .clean_chat import track_message
from .forcesub import force_sub_ok, force_sub_prompt

log = logging.getLogger("muse-and-i")


# -- pengiriman file -------------------------------------------------------
async def _deliver_once(ctx, msg, link, user=None,
                        count_quota: bool = True) -> bool:
    """Kirim file dengan jurnal per item.

    Kuota/counter direservasi atomik bersama baris reservasi.
    Pengiriman parsial mempertahankan reservasi: retry hanya
    mengirim item yang belum terkirim dan tidak memotong kuota lagi.
    Kuota hanya kembali bila nol file terkirim."""
    user = user or msg.from_user
    status = ctx.db.reserve_delivery(link["id"], user.id,
                                 count_quota=count_quota,
                                 now=int(ctx.now()))
    if status == "quota":
        await msg.reply("Kuota unduh untuk link ini sudah habis.")
        return False
    if status == "expired":
        await msg.reply("Link ini sudah kedaluwarsa.")
        return False
    if status == "missing":
        await msg.reply("Link ini tidak ditemukan atau sudah dicabut.")
        return False
    items = ctx.db.link_items(link["id"])
    already_sent = ctx.db.delivery_sent_items(link["id"], user.id)
    sent, failed = [], 0
    stopped = False
    flood_wait = 0
    for item in items:
        if item["message_id"] in already_sent:
            continue
        if ctx.db.is_banned(user.id):
            # Diban di tengah batch: sisa file tidak dikirim,
            # tanpa balasan ke user yang diban.
            failed += 1
            stopped = True
            break
        fresh = ctx.db.get_link_by_id(link["id"])
        parent = ctx.db.parent_link(fresh) if fresh else None
        if not fresh or fresh["revoked"] or (
                parent and parent["revoked"]) or (
                fresh["expires_at"] and fresh["expires_at"] <= ctx.now()):
            failed += 1
            stopped = True
            await msg.reply(
                "Link dicabut saat pengiriman berlangsung; sisa file tidak "
                "dapat dikirim.")
            break
        try:
            message = await ctx.app.copy_message(
                msg.chat.id, ctx.cfg.db_channel, item["message_id"],
                protect_content=ctx.cfg.protect_content)
        except FloodWait as e:
            # Berhenti total: terus menghantam API selama masa flood
            # hanya memperpanjang limit. Item ditandai gagal, sisa
            # item tidak dicoba; retry mengirim yang belum terkirim.
            log.warning("FloodWait %ss saat mengirim item %s",
                        e.value, item["message_id"])
            ctx.db.mark_delivery_item(link["id"], user.id,
                                  item["message_id"], "failed",
                                  now=int(ctx.now()))
            flood_wait = int(e.value or 0)
            break
        except Exception:
            log.exception("gagal mengirim item %s link %s",
                          item["message_id"], link["id"])
            ctx.db.mark_delivery_item(link["id"], user.id,
                                  item["message_id"], "failed",
                                  now=int(ctx.now()))
            failed += 1
            continue
        sent.append(message)
        ctx.db.mark_delivery_item(link["id"], user.id,
                              item["message_id"], "sent",
                              now=int(ctx.now()))
        track_message(ctx, message.chat.id, message.id, kind="content")
        delete_after = (ctx.cfg.video_auto_delete_seconds
                        if is_video(message)
                        else ctx.cfg.auto_delete_seconds)
        if delete_after > 0:
            try:
                ctx.db.schedule_delete(message.chat.id, message.id,
                                   int(ctx.now()) + delete_after)
            except Exception:
                log.exception("jadwal auto-delete gagal untuk "
                              "pesan %s", message.id)
    total_sent = len(already_sent) + len(sent)
    if flood_wait:
        failed = len(items) - total_sent
    if total_sent == 0:
        ctx.db.abort_delivery(link["id"], user.id)
        if not stopped:
            if flood_wait:
                await msg.reply(
                    "Pengiriman sementara dibatasi Telegram "
                    f"({format_duration(flood_wait)}). Coba lagi nanti, "
                    "kuotamu tetap aman.")
            else:
                await msg.reply(
                    "File gagal dikirim. Silakan coba lagi nanti — kuotamu "
                    "tidak terpotong.")
        return False
    complete = failed == 0 and total_sent >= len(items)
    try:
        ctx.db.record_download(link["id"], user.id,
                           partial=not complete)
    except Exception:
        log.exception("record_download gagal link %s", link["id"])
    # stopped (dicabut/kedaluwarsa/diban di tengah kirim): bersihkan
    # reservasi+jurnal sekarang, tidak ada retry untuk link mati.
    ctx.db.finish_delivery(link["id"], user.id,
                       complete=complete or stopped,
                       now=int(ctx.now()))
    if not complete and not stopped:
        if flood_wait:
            await msg.reply(
                "Pengiriman sementara dibatasi Telegram "
                f"({format_duration(flood_wait)}). {failed} dari "
                f"{len(items)} file belum terkirim — buka ulang link-nya "
                "nanti untuk mengambil sisanya, kuota tidak terpotong lagi.")
        else:
            await msg.reply(
                f"{failed} dari {len(items)} file belum terkirim. Buka "
                "ulang link-nya untuk mengambil sisanya — kuota tidak "
                "terpotong lagi.")
        if not flood_wait:
            await ctx.alarm_owner(
                f"⚠️ Pengiriman parsial link #{link['id']}: {failed} "
                f"dari {len(items)} item gagal (item DB channel "
                "mungkin terhapus).",
                key=f"partial:{link['id']}")
    durations = sorted({
        (ctx.cfg.video_auto_delete_seconds if is_video(m)
         else ctx.cfg.auto_delete_seconds)
        for m in sent} - {0})
    for delete_after in durations:
        await msg.reply(
            f"Catatan: sebagian file akan terhapus otomatis dalam "
            f"{format_duration(delete_after)}. Simpan sekarang jika diperlukan.")
    if ctx.cfg.notify_downloads and user.id not in ctx.cfg.admin_ids:
        ctx.notify_counts[link["id"]] = \
            ctx.notify_counts.get(link["id"], 0) + 1
        if ctx.now() - ctx.notify_last.get(link["id"], 0) >= 600:
            count = ctx.notify_counts.pop(link["id"])
            ctx.notify_last[link["id"]] = ctx.now()
            who = (f"@{user.username}" if user.username
                   else md_escape(user.first_name or str(user.id)))
            name = md_escape(link["label"] or link["alias"]
                             or f"link #{link['id']}")
            extra = f" ({count}x / 10 menit)" \
                if count > 1 else ""
            await ctx.alarm_owner(
                f"🔔 **Unduhan Baru** · **{name}** oleh {who}{extra}.")
    return True


async def deliver(ctx, msg, link, user=None, count_quota: bool = True) -> bool:
    user = user or msg.from_user
    key = (link["id"], user.id)
    lock = ctx.delivery_locks.setdefault(key, asyncio.Lock())
    ctx.delivery_lock_refs[key] = ctx.delivery_lock_refs.get(key, 0) + 1
    try:
        async with lock:
            return await _deliver_once(ctx, msg, link, user=user,
                                       count_quota=count_quota)
    finally:
        ctx.delivery_lock_refs[key] -= 1
        if ctx.delivery_lock_refs[key] <= 0:
            ctx.delivery_lock_refs.pop(key, None)
            ctx.delivery_locks.pop(key, None)


# -- gerbang otorisasi terpusat --------------------------------------------
async def authorize(ctx, user, link, basis: str, password_ok: bool = False):
    """Return (keputusan, missing_channels, count_quota).

    keputusan: ok | banned | not_found | expired | bound | invoice |
               pending_purchase | force_sub | password
    """
    if ctx.db.is_banned(user.id):
        return "banned", [], True
    if not link or link["revoked"]:
        return "not_found", [], True
    parent = ctx.db.parent_link(link)
    if parent and parent["revoked"]:
        return "not_found", [], True
    if basis == "catalog" and not ctx.db.catalog_eligible(
            link, now=int(ctx.now())):
        # Pengecualian sempit: user yang sama dengan pengiriman
        # parsial masih dalam TTL boleh retry dari katalog walau
        # kuota link sudah habis (link tetap public & hidup).
        if not (link["public"] and link["bound_user_id"] is None
                and not (link["expires_at"]
                         and link["expires_at"] <= ctx.now())
                and ctx.db.has_partial_delivery(
                    link["id"], user.id, now=int(ctx.now()))):
            return "not_found", [], True
    if link["bound_user_id"] and link["bound_user_id"] != user.id:
        return "bound", [], True
    if link["expires_at"] and link["expires_at"] <= ctx.now():
        return "expired", [], True
    # Admin tidak menguras kuota link mana pun (termasuk gratis);
    # counter statistik tetap naik di deliver().
    count_quota = user.id not in ctx.cfg.admin_ids
    if link["price_stars"] and basis != "purchase":
        if user.id in ctx.cfg.admin_ids or (
                ctx.cfg.premium_includes_paid_links
                and ctx.db.is_premium(user.id, now=int(ctx.now()))):
            count_quota = False
        elif ctx.db.has_active_purchase(user.id, link["id"],
                                    now=int(ctx.now())):
            count_quota = False
        elif ctx.db.pending_purchase(user.id, link["id"]):
            return "pending_purchase", [], True
        else:
            return "invoice", [], True
    # Kuota habis ditolak di sini, sebelum force-sub/password/panel
    # sponsor — kecuali user ini punya retry parsial dalam TTL.
    if (count_quota and link["max_downloads"] is not None
            and link["quota_used"] >= link["max_downloads"]
            and (basis == "purchase" or not link["price_stars"])
            and not ctx.db.has_partial_delivery(
                link["id"], user.id, now=int(ctx.now()))):
        return "quota", [], count_quota
    missing = await force_sub_ok(ctx, user.id)
    if missing:
        return "force_sub", missing, count_quota
    if link["password_hash"] and not password_ok:
        if ctx.db.password_locked_until(link["id"]) > ctx.now():
            return "password_locked", [], count_quota
        return "password", [], count_quota
    return "ok", [], count_quota


async def open_link(ctx, msg, link, user, basis: str = "token",
                    password_ok: bool = False,
                    skip_ads: bool = False) -> None:
    ctx.touch(user)
    # Pembeli yang membuka link asli diarahkan ke link pribadinya:
    # kuota berlaku di sana, bukan di link bersama. Hanya bila
    # entitlement masih hidup dan induk belum dicabut.
    if (link and link["price_stars"] and basis != "purchase"
            and not link["revoked"]
            and user.id not in ctx.cfg.admin_ids
            and not ctx.db.is_banned(user.id)):
        purchase = ctx.db.active_purchase(user.id, link["id"],
                                      now=int(ctx.now()))
        if purchase is not None:
            if purchase["bound_link_id"]:
                bound = ctx.db.get_link_by_id(purchase["bound_link_id"])
                if bound is not None:
                    await open_link(ctx, msg, bound, user,
                                    basis="purchase",
                                    password_ok=password_ok,
                                    skip_ads=True)
                    return
            else:
                # Legacy fulfilled tanpa bound: buat bound sekarang.
                await ctx.fulfill_purchase_row(msg, purchase)
                return
    decision, missing, count_quota = await authorize(ctx, 
        user, link, basis, password_ok=password_ok)
    if decision == "banned":
        return
    if decision == "not_found":
        await msg.reply("Link ini tidak ditemukan atau sudah dicabut.")
        return
    if decision == "expired":
        await msg.reply("Link ini sudah kedaluwarsa.")
        return
    if decision == "bound":
        await msg.reply("Link pribadi ini hanya dapat dibuka oleh pemiliknya.")
        return
    if decision == "quota":
        await msg.reply("Kuota unduh untuk link ini sudah habis.")
        return
    if decision == "invoice":
        if ctx.limiters["invoice"].allow(user.id, action="invoice"):
            ctx.pending_checkout[(user.id, link["id"])] = (
                basis, ctx.now() + 1800)
            await ctx.send_link_checkout(msg, link)
        else:
            await msg.reply("Terlalu cepat. Tunggu sebentar lalu coba lagi.")
        return
    if decision == "pending_purchase":
        purchase = ctx.db.pending_purchase(user.id, link["id"])
        await msg.reply("Pembayaran sebelumnya sedang dilanjutkan…")
        if purchase is not None:
            await ctx.fulfill_purchase_row(msg, purchase)
        return
    if decision == "force_sub":
        ctx.pending_fsub[(user.id, link["id"])] = (
            basis, skip_ads, ctx.now() + 1800)
        await force_sub_prompt(
            ctx, msg, missing, retry_link_id=link["id"], user=user)
        return
    if decision == "password_locked":
        until = ctx.db.password_locked_until(link["id"])
        await msg.reply(
            "Link dikunci sementara karena terlalu banyak percobaan. "
            f"Coba lagi dalam {format_duration(max(0, until - int(ctx.now())))}.")
        return
    if decision == "password":
        ctx.db.set_pending_password(user.id, link["id"], basis,
                                int(ctx.now()) + 600, now=int(ctx.now()))
        pm = await msg.reply(
            f"🔐 **Konten Dilindungi Password**\n"
            f"{CARD_SEP}\n"
            "Kirim password untuk link ini langsung di chat.\n"
            f"{CARD_SEP}\n"
            "Ketik /cancel jika ingin membatalkan.")
        track_message(ctx, getattr(getattr(pm, "chat", None), "id", None),
                      getattr(pm, "id", None), kind="transient")
        return
    await gate_or_deliver(ctx, msg, link, user=user, skip_ads=skip_ads,
                          count_quota=count_quota, basis=basis)


async def gate_or_deliver(ctx, msg, link, user=None, skip_ads=False,
                          count_quota=True, basis="token") -> None:
    user = user or msg.from_user
    if (not skip_ads and ctx.cfg.ads_enabled and ctx.cfg.ads_links
            and ctx.cfg.ads_count > 0 and not ctx.is_premium(user.id)):
        ctx.pending_delivery.add((user.id, link["id"]))
        ctx.pending_delivery_at[(user.id, link["id"])] = ctx.now() + 600
        ctx.pending_delivery_basis[(user.id, link["id"])] = basis
        buttons = access_rich_buttons(ctx.cfg, link["id"])
        fallback = (
            f"**Konten Siap Dibuka**\n"
            f"{CARD_SEP}\n"
            "Tap tombol **Buka Konten** di bawah untuk menerima file.\n"
            f"{CARD_SEP}\n"
            "Klik Sponsor untuk membantu layanan ini tetap aktif dan gratis.")
        html_txt = (
            f"<b>Konten Siap Dibuka</b>\n"
            f"{CARD_SEP}\n"
            "Tap tombol <b>Buka Konten</b> di bawah untuk menerima file.\n"
            f"{CARD_SEP}\n"
            "Klik Sponsor untuk membantu layanan ini tetap aktif dan gratis.")
        await ctx.ui.send_styled(
            msg, html_txt, fallback, buttons=buttons, track="transient")
        return
    await deliver(ctx, msg, link, user=user, count_quota=count_quota)


async def handle_token(ctx, msg, token: str) -> None:
    # Token persis dicek SEBELUM alias: alias dicocokkan NOCASE,
    # jadi alias beda kapital dari token orang lain tidak boleh
    # membajak link aslinya.
    link = ctx.db.get_link(hash_token(token)) \
        if valid_token_format(token) else None
    if not link:
        link = ctx.db.get_link_by_alias(token)
    if not link and not valid_token_format(token):
        await msg.reply("Format link tidak valid. Periksa kembali link-nya.")
        return
    await open_link(ctx, msg, link, msg.from_user, basis="token")
