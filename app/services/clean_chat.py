"""Layanan Clean App Mode: Single Active Panel, Idle Auto-Clean, & /clean.

Menjaga chat user tetap rapi seperti aplikasi:
- Panel menu lama dihapus otomatis saat panel baru dibuka (SINGLE_ACTIVE_PANEL).
- Konten (termasuk video), panel, dan prompt transisi dihapus senyap setelah
  user tidak aktif selama IDLE_CLEAN_MINUTES (sliding window, maks 47 jam
  sesuai batas 48 jam hapus Telegram).
- /clean atau tombol Bersihkan Layar menyapu semua pesan bot terlacak.
"""
from __future__ import annotations

import logging
from collections import defaultdict

from pyrogram.errors import FloodWait

from ..parsing import PERMANENT_DELETE_ERRORS
from ..storage.chat import MAX_TG_DELETE_AGE, TG_DELETE_HARD_LIMIT

log = logging.getLogger("muse-and-i")
_DELETE_CHUNK = 100


def compute_idle_delete_at(cfg, now: int) -> int | None:
    mins = int(getattr(cfg, "idle_clean_minutes", 0) or 0)
    if mins <= 0:
        return None
    return min(now + MAX_TG_DELETE_AGE, now + mins * 60)


def track_message(ctx, chat_id: int | None, message_id: int | None,
                  kind: str = "panel") -> None:
    """Catat pesan bot di chat privat untuk Single Active Panel / Idle Clean."""
    if not chat_id or not message_id or int(chat_id) <= 0 or int(message_id) <= 0:
        return
    if kind not in ("panel", "content", "transient"):
        return
    now = int(ctx.now())
    delete_at = compute_idle_delete_at(ctx.cfg, now)
    if delete_at is None and not (
            kind == "panel" and ctx.cfg.single_active_panel):
        return
    try:
        ctx.db.track_chat_message(
            int(chat_id), int(message_id), kind=kind,
            created_at=now, delete_at=delete_at)
    except Exception:
        log.exception("gagal mencatat chat_message %s/%s", chat_id, message_id)


def bump_idle_timer(ctx, user_id: int | None) -> None:
    """Perpanjang jadwal hapus pesan idle saat user kembali aktif."""
    if not user_id or int(user_id) <= 0:
        return
    mins = int(getattr(ctx.cfg, "idle_clean_minutes", 0) or 0)
    if mins <= 0:
        return
    try:
        ctx.db.touch_chat_idle(
            int(user_id), mins * 60, now=int(ctx.now()))
    except Exception:
        log.exception("gagal memperpanjang idle timer user %s", user_id)


async def _safe_batch_delete(ctx, chat_id: int,
                             msg_ids: list[int]) -> tuple[list[int], bool]:
    """Hapus pesan per batch 100. Return (id_selesai_dibersihkan, hit_flood)."""
    cleared: list[int] = []
    for i in range(0, len(msg_ids), _DELETE_CHUNK):
        chunk = [int(m) for m in msg_ids[i:i + _DELETE_CHUNK] if int(m) > 0]
        if not chunk:
            continue
        try:
            await ctx.app.delete_messages(
                chat_id, chunk[0] if len(chunk) == 1 else chunk)
            cleared.extend(chunk)
        except FloodWait as e:
            log.warning("clean chat %s kena FloodWait %ss; stop",
                        chat_id, getattr(e, "value", 0))
            return cleared, True
        except Exception as e:
            if type(e).__name__ in PERMANENT_DELETE_ERRORS:
                cleared.extend(chunk)
                continue
            # Fallback satu per satu supaya 1 pesan rusak tidak memblokir sisanya.
            for mid in chunk:
                try:
                    await ctx.app.delete_messages(chat_id, mid)
                    cleared.append(mid)
                except FloodWait as fe:
                    log.warning("clean chat %s/%s kena FloodWait %ss; stop",
                                chat_id, mid, getattr(fe, "value", 0))
                    return cleared, True
                except Exception as se:
                    if type(se).__name__ in PERMANENT_DELETE_ERRORS:
                        cleared.append(mid)
                    else:
                        log.warning("gagal hapus pesan %s/%s: %s",
                                    chat_id, mid, se)
    return cleared, False


async def on_ui_message_sent(ctx, chat_id: int, message_id: int, *,
                             edit: bool, track: str) -> None:
    """Hook dari RichUI setelah pesan berhasil dikirim atau diedit."""
    if track == "none" or not chat_id or not message_id:
        return
    chat_id, message_id = int(chat_id), int(message_id)
    if chat_id <= 0 or message_id <= 0:
        return
    if track == "panel":
        if not edit and ctx.cfg.single_active_panel:
            old_rows = ctx.db.get_chat_messages(chat_id, kind="panel")
            old_ids = [int(r["message_id"]) for r in old_rows
                       if int(r["message_id"]) != message_id]
            if old_ids:
                cleared, _flood = await _safe_batch_delete(
                    ctx, chat_id, old_ids)
                if cleared:
                    ctx.db.clear_chat_messages(chat_id, cleared)
        track_message(ctx, chat_id, message_id, kind="panel")
    else:
        track_message(ctx, chat_id, message_id, kind=track)


async def clean_user_chat(ctx, chat_id: int, *,
                          keep_ids: set[int] | None = None) -> int:
    """Hapus semua pesan bot terlacak di chat privat (dipakai /clean)."""
    rows = ctx.db.get_chat_messages(chat_id)
    if not rows:
        return 0
    keep = {int(x) for x in (keep_ids or ())}
    now = int(ctx.now())
    deletable: list[int] = []
    stale: list[int] = []
    for r in rows:
        mid = int(r["message_id"])
        if mid in keep:
            continue
        if now - int(r["created_at"]) >= MAX_TG_DELETE_AGE:
            stale.append(mid)
        else:
            deletable.append(mid)
    if stale:
        ctx.db.clear_chat_messages(chat_id, stale)
    if not deletable:
        return 0
    cleared, _flood = await _safe_batch_delete(ctx, chat_id, deletable)
    if cleared:
        ctx.db.clear_chat_messages(chat_id, cleared)
    return len(cleared)


async def process_idle_clean_once(ctx) -> int:
    """Worker berkala: hapus senyap pesan bot milik user yang idle."""
    now = int(ctx.now())
    ctx.db.prune_expired_chat_messages(now=now)
    due = ctx.db.due_chat_messages(now=now, limit=200)
    if not due:
        return 0
    by_chat: dict[int, list[int]] = defaultdict(list)
    stale_by_chat: dict[int, list[int]] = defaultdict(list)
    for r in due:
        cid = int(r["chat_id"])
        mid = int(r["message_id"])
        if now - int(r["created_at"]) >= TG_DELETE_HARD_LIMIT:
            stale_by_chat[cid].append(mid)
        else:
            by_chat[cid].append(mid)
    for cid, mids in stale_by_chat.items():
        ctx.db.clear_chat_messages(cid, mids)
    total_cleared = 0
    for cid, mids in by_chat.items():
        cleared, hit_flood = await _safe_batch_delete(ctx, cid, mids)
        if cleared:
            ctx.db.clear_chat_messages(cid, cleared)
            total_cleared += len(cleared)
        if hit_flood:
            break
    return total_cleared
