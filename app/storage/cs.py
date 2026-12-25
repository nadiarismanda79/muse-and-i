"""Pelacakan kuota harian bantuan AI CS (/tanya) di SQLite.

Mixin ini berbagi self.conn dan self._lock milik DB.
"""
from __future__ import annotations


class CsMixin:
    def cs_daily_count(self, user_id: int, day: str) -> int:
        row = self._one(
            "SELECT count FROM cs_usage WHERE user_id=? AND day=?",
            (int(user_id), day))
        return int(row[0]) if row else 0

    def cs_consume_daily(self, user_id: int, day: str,
                         limit: int) -> tuple[bool, int]:
        """Atomik cek + naikkan pemakaian harian.
        Return (diizinkan, sisa_kuota)."""
        user_id = int(user_id)
        limit = int(limit)
        with self._lock:
            try:
                self.conn.execute("BEGIN IMMEDIATE")
                row = self.conn.execute(
                    "SELECT count FROM cs_usage WHERE user_id=? AND day=?",
                    (user_id, day)).fetchone()
                used = int(row[0]) if row else 0
                if used >= limit:
                    self.conn.commit()
                    return False, 0
                new_used = used + 1
                self.conn.execute(
                    "INSERT INTO cs_usage(user_id,day,count) VALUES(?,?,?) "
                    "ON CONFLICT(user_id,day) DO UPDATE SET "
                    "count=excluded.count",
                    (user_id, day, new_used))
                self.conn.commit()
                return True, max(0, limit - new_used)
            except Exception:
                self.conn.rollback()
                raise
