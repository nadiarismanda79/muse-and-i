"""Broadcast persisten: antrean penerima, worker, dan laporan selesai.

Progress tersimpan di DB sehingga restart melanjutkan antrean,
bukan mengulang dari awal.
"""
from __future__ import annotations

import asyncio
import logging

from pyrogram import filters
from pyrogram.errors import FloodWait, InputUserDeactivated, UserIsBlocked
from pyrogram.types import Message

from ..parsing import CARD_SEP
from ..rich_ui import build_rich_doc, build_rich_table


log = logging.getLogger("muse-and-i")


async def _report_broadcast_done(ctx, broadcast_id: int) -> None:
    progress = ctx.db.broadcast_progress(broadcast_id)
    info = ctx.db.get_broadcast(broadcast_id)
    text = (
        f"**Broadcast #{broadcast_id} Selesai**\n"
        f"{CARD_SEP}\n"
        f"Terkirim   : `{progress['sent']}`\n"
        f"Gagal      : `{progress['failed']}`\n"
        f"Dibatalkan : `{progress['cancelled']}`"
    )
    html_doc = build_rich_doc(
        title=f"Broadcast #{broadcast_id} Selesai",
        table_html=build_rich_table(
            ["Status", "Jumlah"],
            [
                ["Terkirim", str(progress["sent"])],
                ["Gagal", str(progress["failed"])],
                ["Dibatalkan", str(progress["cancelled"])],
            ]))
    try:
        if info and info["progress_chat_id"]:
            await ctx.ui.push_rich(
                ctx.app, info["progress_chat_id"], html_doc, text,
                edit_message_id=info["progress_message_id"])
        elif info:
            await ctx.ui.push_rich(
                ctx.app, info["created_by"], html_doc, text)
    except Exception:
        log.exception("gagal melaporkan hasil broadcast")
        if info:
            await ctx.alarm_owner(text)


async def process_broadcast_batch(ctx, limit: int = 50) -> int:
    if ctx.now() < ctx.broadcast_pause_until[0]:
        return 0  # jeda FloodWait global masih berjalan
    # Finalisasi broadcast tanpa penerima pending (0 penerima, atau
    # crash sesudah penerima terakhir) supaya tidak menggantung.
    for bid in ctx.db.broadcasts_ready_to_finish():
        if ctx.db.finish_broadcast_if_done(bid, now=int(ctx.now())):
            await _report_broadcast_done(ctx, bid)
    rows = ctx.db.next_broadcast_recipients(limit=limit, now=int(ctx.now()))
    touched_broadcasts = set()
    for row in rows:
        touched_broadcasts.add(row["broadcast_id"])
        uid = row["user_id"]
        # Batch diambil sebelum cancel bisa berisi 50 penerima:
        # cek ulang per penerima, jangan kirim sisanya.
        if ctx.db.is_broadcast_cancelled(row["broadcast_id"]):
            continue
        if not ctx.db.user_broadcastable(uid):
            ctx.db.mark_recipient(row["broadcast_id"], uid, "failed",
                              error="banned/blocked/belum start",
                              now=int(ctx.now()))
            continue
        send_error = None
        try:
            if row["kind"] == "copy":
                await ctx.app.copy_message(
                    uid, row["source_chat_id"],
                    row["source_message_id"],
                    protect_content=ctx.cfg.protect_content)
            else:
                await ctx.app.send_message(uid, row["text"])
        except FloodWait as e:
            # Jeda GLOBAL: penerima ini dijadwal ulang tanpa
            # membakar attempt, batch berhenti.
            ctx.broadcast_pause_until[0] = ctx.now() + min(int(e.value), 900)
            ctx.db.mark_recipient(
                row["broadcast_id"], uid, "pending",
                delay_seconds=min(int(e.value), 900) + 5,
                error=f"FloodWait {e.value}s", now=int(ctx.now()),
                count_attempt=False)
            break
        except (UserIsBlocked, InputUserDeactivated) as e:
            send_error = ("permanent", e)
        except Exception as e:
            if row["kind"] == "copy" and type(e).__name__ in (
                    "MessageIdInvalid", "MessageEmpty"):
                # Pesan sumber terhapus: retry ke semua penerima
                # sia-sia, batalkan sisa broadcast ini.
                send_error = ("source_gone", e)
            elif type(e).__name__ in (
                    "PeerIdInvalid", "UserDeactivated", "UserIsBot",
                    "ChatIdInvalid"):
                send_error = ("permanent", e)
            else:
                send_error = ("transient", e)
        # Pencatatan hasil terpisah dari pengiriman: kegagalan catat
        # tidak menandai pending (yang menyebabkan duplikat).
        try:
            if send_error is not None \
                    and send_error[0] == "source_gone":
                ctx.db.mark_recipient(
                    row["broadcast_id"], uid, "failed",
                    error="pesan sumber broadcast tidak ditemukan",
                    now=int(ctx.now()))
                ctx.db.cancel_broadcast(row["broadcast_id"],
                                    now=int(ctx.now()))
                await ctx.alarm_owner(
                    f"🚨 Broadcast #{row['broadcast_id']} dibatalkan: "
                    "pesan sumbernya sudah terhapus/tidak ditemukan.",
                    key=f"broadcast-source:{row['broadcast_id']}")
            elif send_error is None:
                ctx.db.mark_recipient(row["broadcast_id"], uid, "sent",
                                  now=int(ctx.now()))
            elif send_error[0] == "permanent":
                if isinstance(send_error[1],
                              (UserIsBlocked, InputUserDeactivated)):
                    ctx.db.remove_user(uid)
                ctx.db.mark_recipient(row["broadcast_id"], uid, "failed",
                                  error="blocked/deactivated/invalid",
                                  now=int(ctx.now()))
            else:
                e = send_error[1]
                log.warning("broadcast ke %s gagal: %s", uid, e)
                if row["attempts"] + 1 >= 5:
                    ctx.db.mark_recipient(row["broadcast_id"], uid,
                                      "failed", error=str(e)[:200],
                                      now=int(ctx.now()))
                else:
                    ctx.db.mark_recipient(
                        row["broadcast_id"], uid, "pending",
                        delay_seconds=min(
                            60 * (2 ** row["attempts"]), 900),
                        error=str(e)[:200], now=int(ctx.now()))
        except Exception:
            log.exception("gagal mencatat hasil broadcast %s/%s; "
                          "baris dibiarkan apa adanya",
                          row["broadcast_id"], uid)
        if send_error is not None and send_error[0] == "source_gone":
            break
        await asyncio.sleep(0.05)
    for broadcast_id in touched_broadcasts:
        if ctx.db.finish_broadcast_if_done(broadcast_id, now=int(ctx.now())):
            await _report_broadcast_done(ctx, broadcast_id)
    return len(rows)


async def broadcast_worker(ctx):
    while True:
        try:
            async with ctx.broadcast_lock:
                processed = await process_broadcast_batch(ctx)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("broadcast worker error")
            processed = 0
            ctx.broadcast_failures[0] += 1
            if ctx.broadcast_failures[0] >= 3:
                ctx.broadcast_failures[0] = 0
                await ctx.alarm_owner(
                    "⚠️ Broadcast worker gagal berulang kali; "
                    "periksa log bot.", key="broadcast-worker")
        else:
            ctx.broadcast_failures[0] = 0
        await asyncio.sleep(1 if processed else 5)


def register(ctx):
    # -- broadcast persisten ---------------------------------------------------------
    @ctx.on_message(filters.command("broadcast") & filters.private & ctx.admin_filter,
                mutating=True)
    async def broadcast(_, msg: Message):
        if not await ctx.require_owner(msg):
            return
        source = msg.reply_to_message
        text = msg.text.split(maxsplit=1)[1] \
            if len(msg.command) > 1 else None
        if not source and not text:
            await msg.reply("Reply pesan dengan `/broadcast`, atau "
                            "`/broadcast teks`.")
            return
        users = ctx.db.all_user_ids()
        progress = await msg.reply(
            f"📣 Broadcast masuk antrean untuk {len(users)} user…")
        broadcast_id = ctx.db.create_broadcast(
            msg.from_user.id,
            kind="copy" if source else "text",
            text=None if source else text,
            source_chat_id=source.chat.id if source else None,
            source_message_id=source.id if source else None,
            recipient_ids=users,
            progress_chat_id=progress.chat.id,
            progress_message_id=progress.id)
        await ctx.ui.send_rich(
            progress,
            build_rich_doc(
                title=f"Broadcast #{broadcast_id} Berjalan",
                table_html=build_rich_table(
                    ["Detail", "Nilai"],
                    [
                        ["Target", f"{len(users)} pengguna"],
                        ["Status", "Antrean persisten (aman restart)"],
                    ]),
                footer=f"Batalkan kapan saja dengan /cancelbroadcast {broadcast_id}"),
            f"**Broadcast #{broadcast_id} Berjalan**\n"
            f"{CARD_SEP}\n"
            f"Target : `{len(users)}` pengguna\n"
            "Status : Antrean persisten (aman restart)\n"
            f"{CARD_SEP}\n"
            f"Batalkan kapan saja: `/cancelbroadcast {broadcast_id}`",
            edit=True)

    @ctx.on_message(filters.command("cancelbroadcast") & filters.private
                & ctx.admin_filter, mutating=True)
    async def cancelbroadcast(_, msg: Message):
        if not await ctx.require_owner(msg):
            return
        if len(msg.command) < 2 or not msg.command[1].isdigit() \
                or int(msg.command[1]) > 2**63 - 1:
            await msg.reply("Format: `/cancelbroadcast <id>`")
            return
        if ctx.db.cancel_broadcast(int(msg.command[1]), now=int(ctx.now())):
            await msg.reply(
                f"🛑 Broadcast #{msg.command[1]} dibatalkan; penerima "
                "yang belum terkirim dilewati.")
        else:
            await msg.reply("Broadcast tidak ditemukan/sudah selesai.")

