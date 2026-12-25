"""Pelacakan pesan bot untuk Clean App Mode & query Koleksi Saya (/koleksi).

Mixin ini berbagi self.conn dan self._lock milik DB.
"""
from __future__ import annotations

import sqlite3
import time

from .schema import _like_escape

# Batas aman di bawah batas hapus 48 jam Telegram (172800 detik).
MAX_TG_DELETE_AGE = 47 * 3600
TG_DELETE_HARD_LIMIT = 48 * 3600


class ChatHistoryMixin:
    def track_chat_message(self, chat_id: int, message_id: int,
                           kind: str = "panel", *,
                           created_at: int | None = None,
                           delete_at: int | None = None) -> None:
        if not message_id or int(message_id) <= 0:
            return
        ts = int(created_at if created_at is not None else time.time())
        self._run(
            "INSERT INTO chat_messages(chat_id,message_id,kind,created_at,"
            "delete_at) VALUES(?,?,?,?,?) "
            "ON CONFLICT(chat_id,message_id) DO UPDATE SET "
            "kind=excluded.kind, delete_at=excluded.delete_at",
            (int(chat_id), int(message_id), str(kind), ts,
             int(delete_at) if delete_at is not None else None))

    def get_chat_messages(self, chat_id: int,
                          kind: str | None = None) -> list[sqlite3.Row]:
        if kind is not None:
            return self._query(
                "SELECT * FROM chat_messages WHERE chat_id=? AND kind=? "
                "ORDER BY message_id ASC", (int(chat_id), str(kind)))
        return self._query(
            "SELECT * FROM chat_messages WHERE chat_id=? "
            "ORDER BY message_id ASC", (int(chat_id),))

    def clear_chat_messages(self, chat_id: int,
                            message_ids: list[int] | None = None) -> None:
        if message_ids is None:
            self._run("DELETE FROM chat_messages WHERE chat_id=?",
                      (int(chat_id),))
            return
        ids = [int(m) for m in message_ids if int(m) > 0]
        if not ids:
            return
        with self._lock:
            try:
                for i in range(0, len(ids), 400):
                    chunk = ids[i:i + 400]
                    ph = ",".join("?" for _ in chunk)
                    self.conn.execute(
                        f"DELETE FROM chat_messages WHERE chat_id=? "
                        f"AND message_id IN ({ph})",
                        (int(chat_id), *chunk))
                self.conn.commit()
            except Exception:
                self.conn.rollback()
                raise

    def touch_chat_idle(self, chat_id: int, idle_seconds: int,
                        now: int | None = None) -> None:
        if idle_seconds <= 0:
            return
        ts = int(now if now is not None else time.time())
        target = ts + int(idle_seconds)
        self._run(
            "UPDATE chat_messages "
            "SET delete_at=MIN(created_at+?, ?) "
            "WHERE chat_id=? AND delete_at IS NOT NULL "
            "AND created_at+? > ?",
            (MAX_TG_DELETE_AGE, target, int(chat_id), MAX_TG_DELETE_AGE, ts))

    def due_chat_messages(self, now: int | None = None,
                          limit: int = 200) -> list[sqlite3.Row]:
        ts = int(now if now is not None else time.time())
        return self._query(
            "SELECT * FROM chat_messages "
            "WHERE delete_at IS NOT NULL AND delete_at<=? "
            "ORDER BY chat_id, message_id LIMIT ?",
            (ts, int(limit)))

    def prune_expired_chat_messages(self, now: int | None = None) -> int:
        ts = int(now if now is not None else time.time())
        return self._run(
            "DELETE FROM chat_messages WHERE created_at<=?",
            (ts - TG_DELETE_HARD_LIMIT,)).rowcount

    # -- riwayat akses & pembelian untuk /koleksi ----------------------------
    def user_has_link_history(self, user_id: int, link_id: int) -> bool:
        uid, lid = int(user_id), int(link_id)
        row = self._one(
            "SELECT 1 FROM events e LEFT JOIN links l ON l.id=e.link_id "
            "WHERE e.user_id=? AND (e.link_id=? OR l.parent_link_id=?) "
            "LIMIT 1", (uid, lid, lid))
        if row is not None:
            return True
        prow = self._one(
            "SELECT 1 FROM purchases WHERE user_id=? AND link_id=? "
            "AND status='fulfilled' LIMIT 1", (uid, lid))
        return prow is not None

    def user_opened_links(self, user_id: int, *, keyword: str | None = None,
                          limit: int = 8, offset: int = 0,
                          now: int | None = None
                          ) -> tuple[list[sqlite3.Row], int]:
        ts = int(now if now is not None else time.time())
        kw = (keyword or "").strip()
        where_kw = ""
        params: list = [int(user_id), ts]
        if kw:
            pat = f"%{_like_escape(kw)}%"
            where_kw = (
                " AND (p.label LIKE ? ESCAPE '\\' "
                "OR p.alias LIKE ? ESCAPE '\\' "
                "OR p.category LIKE ? ESCAPE '\\' "
                "OR p.tags LIKE ? ESCAPE '\\' "
                "OR EXISTS (SELECT 1 FROM link_items i "
                "WHERE i.link_id=p.id AND i.caption LIKE ? ESCAPE '\\'))"
            )
            params.extend([pat] * 5)
        base_cte = (
            "SELECT p.id, p.label, p.alias, p.category, p.tags, "
            "p.price_stars, p.max_downloads, p.quota_used, "
            "MAX(e.at) AS last_at, "
            "(SELECT COUNT(*) FROM link_items i WHERE i.link_id=p.id) "
            "AS item_count, "
            "(SELECT i.caption FROM link_items i WHERE i.link_id=p.id "
            "ORDER BY i.message_id LIMIT 1) AS sample_caption "
            "FROM events e "
            "JOIN links src ON src.id=e.link_id "
            "JOIN links p ON p.id=COALESCE(src.parent_link_id, src.id) "
            "WHERE e.user_id=? AND p.revoked=0 "
            "AND (p.expires_at IS NULL OR p.expires_at>?)"
            f"{where_kw} "
            "GROUP BY p.id"
        )
        total = int(self._one(
            f"SELECT COUNT(*) FROM ({base_cte}) sub", params)[0])
        rows = self._query(
            f"{base_cte} ORDER BY last_at DESC, p.id DESC LIMIT ? OFFSET ?",
            [*params, int(limit), int(offset)])
        return rows, total

    def user_purchased_links(self, user_id: int, *, keyword: str | None = None,
                             limit: int = 8, offset: int = 0,
                             now: int | None = None
                             ) -> tuple[list[sqlite3.Row], int]:
        ts = int(now if now is not None else time.time())
        kw = (keyword or "").strip()
        where_kw = ""
        params: list = [int(user_id), ts]
        if kw:
            pat = f"%{_like_escape(kw)}%"
            where_kw = (
                " AND (l.label LIKE ? ESCAPE '\\' "
                "OR l.alias LIKE ? ESCAPE '\\' "
                "OR l.category LIKE ? ESCAPE '\\' "
                "OR l.tags LIKE ? ESCAPE '\\' "
                "OR EXISTS (SELECT 1 FROM link_items i "
                "WHERE i.link_id=l.id AND i.caption LIKE ? ESCAPE '\\'))"
            )
            params.extend([pat] * 5)
        base_cte = (
            "SELECT l.id, l.label, l.alias, l.category, l.tags, "
            "l.price_stars, MAX(pu.at) AS last_at, "
            "b.max_downloads, b.quota_used, b.expires_at AS bound_expires_at, "
            "(SELECT COUNT(*) FROM link_items i WHERE i.link_id=l.id) "
            "AS item_count, "
            "(SELECT i.caption FROM link_items i WHERE i.link_id=l.id "
            "ORDER BY i.message_id LIMIT 1) AS sample_caption "
            "FROM purchases pu "
            "JOIN links l ON l.id=pu.link_id "
            "LEFT JOIN links b ON b.id=pu.bound_link_id "
            "WHERE pu.user_id=? AND pu.status='fulfilled' "
            "AND pu.link_id IS NOT NULL AND l.revoked=0 "
            "AND (b.id IS NULL OR (b.revoked=0 "
            "AND (b.expires_at IS NULL OR b.expires_at>?)))"
            f"{where_kw} "
            "GROUP BY l.id"
        )
        total = int(self._one(
            f"SELECT COUNT(*) FROM ({base_cte}) sub", params)[0])
        rows = self._query(
            f"{base_cte} ORDER BY last_at DESC, l.id DESC LIMIT ? OFFSET ?",
            [*params, int(limit), int(offset)])
        return rows, total
