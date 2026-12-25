"""Penyimpanan gambar cover promo, log auto-share, dan cursor rotasi.

Mixin ini berbagi self.conn dan self._lock milik DB.
"""
from __future__ import annotations

import sqlite3
import time


def normalize_promo_category(category) -> str:
    if category is None:
        return "default"
    cleaned = " ".join(str(category).split()).strip().lower()
    return cleaned or "default"


class PromoMixin:
    def add_promo_image(self, category: str | None, source_type: str,
                        source: str, added_by: int,
                        file_unique_id: str | None = None,
                        now: int | None = None) -> tuple[int, bool]:
        """Simpan cover promo aktif; kembalikan (id, is_new)."""
        if source_type not in ("file_id", "url"):
            raise ValueError(f"source_type tidak valid: {source_type!r}")
        cat = normalize_promo_category(category)
        src = (source or "").strip()
        if not src:
            raise ValueError("source gambar tidak boleh kosong.")
        ts = int(now if now is not None else time.time())
        with self._lock:
            if file_unique_id:
                existing = self.conn.execute(
                    "SELECT id FROM promo_images WHERE active=1 "
                    "AND category=? AND file_unique_id=?",
                    (cat, file_unique_id)).fetchone()
                if existing:
                    return int(existing["id"]), False
            existing = self.conn.execute(
                "SELECT id FROM promo_images WHERE active=1 "
                "AND category=? AND source_type=? AND source=?",
                (cat, source_type, src)).fetchone()
            if existing:
                return int(existing["id"]), False
            try:
                cur = self.conn.execute(
                    "INSERT INTO promo_images("
                    "category,source_type,source,file_unique_id,"
                    "added_by,created_at,active) VALUES(?,?,?,?,?,?,1)",
                    (cat, source_type, src, file_unique_id, int(added_by), ts))
                self.conn.commit()
                return int(cur.lastrowid), True
            except Exception:
                self.conn.rollback()
                raise

    def list_promo_images(self, category: str | None = None,
                          active_only: bool = True) -> list[sqlite3.Row]:
        sql = "SELECT * FROM promo_images WHERE 1=1"
        params: list = []
        if active_only:
            sql += " AND active=1"
        if category is not None:
            sql += " AND category=?"
            params.append(normalize_promo_category(category))
        sql += " ORDER BY category ASC, id DESC"
        return self._query(sql, params)

    def delete_promo_image(self, image_id: int) -> bool:
        return self._run(
            "DELETE FROM promo_images WHERE id=?",
            (int(image_id),)).rowcount > 0

    def set_link_cover(self, link_id: int, cover_source: str | None) -> None:
        self._run(
            "UPDATE links SET cover_source=? WHERE id=?",
            (cover_source, int(link_id)))

    def record_share(self, link_id: int, channel_id: int,
                     message_id: int | None, shared_by: int,
                     now: int | None = None) -> None:
        ts = int(now if now is not None else time.time())
        self._run(
            "INSERT OR REPLACE INTO share_logs("
            "link_id,channel_id,message_id,shared_by,shared_at) "
            "VALUES(?,?,?,?,?)",
            (int(link_id), int(channel_id), message_id, int(shared_by), ts))

    def get_link_shares(self, link_id: int) -> list[sqlite3.Row]:
        return self._query(
            "SELECT * FROM share_logs WHERE link_id=? ORDER BY shared_at DESC",
            (int(link_id),))

    def next_share_rr_index(self, count: int) -> int:
        """Ambil index round-robin berikutnya secara atomik dan persisten."""
        if count <= 0:
            raise ValueError("count harus positif.")
        with self._lock:
            try:
                self.conn.execute("BEGIN IMMEDIATE")
                row = self.conn.execute(
                    "SELECT value FROM meta WHERE key='auto_share_rr_idx'"
                ).fetchone()
                try:
                    current = int(row[0]) if row else 0
                except (TypeError, ValueError):
                    current = 0
                idx = current % count
                next_val = (idx + 1) % count
                self.conn.execute(
                    "INSERT INTO meta(key,value) VALUES('auto_share_rr_idx',?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (str(next_val),))
                self.conn.commit()
                return idx
            except Exception:
                self.conn.rollback()
                raise
