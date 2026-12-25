"""Akun pengguna, ban, dan pass force-subscribe.

Mixin ini berbagi self.conn dan self._lock milik DB;
semua penulisan tetap lewat _run yang rollback saat exception.
"""
from __future__ import annotations

import time


class UsersMixin:
    def upsert_user(self, user_id, username, first_name, started=True):
        """Catat user; tulis DB hanya bila ada yang berubah (inline query
        terpicu per ketikan — fsync per ketikan membekukan event loop).
        started=False untuk interaksi yang bukan chat privat (inline/
        callback): user seperti itu belum tentu bisa di-DM broadcast."""
        with self._lock:
            row = self.conn.execute(
                "SELECT username, first_name, blocked, started_bot "
                "FROM users WHERE user_id=?", (user_id,)).fetchone()
            if row and row["username"] == username \
                    and row["first_name"] == first_name \
                    and not row["blocked"] \
                    and (row["started_bot"] or not started):
                return
            try:
                self.conn.execute(
                    "INSERT INTO users(user_id,username,first_name,banned,"
                    "joined_at,started_bot) VALUES(?,?,?,0,?,?) "
                    "ON CONFLICT(user_id) DO UPDATE SET "
                    "username=excluded.username, "
                    "first_name=excluded.first_name, blocked=0, "
                    "started_bot=MAX(started_bot, excluded.started_bot)",
                    (user_id, username, first_name, int(time.time()),
                     1 if started else 0))
                self.conn.commit()
            except Exception:
                self.conn.rollback()
                raise

    def user_broadcastable(self, user_id) -> bool:
        row = self._one(
            "SELECT banned, blocked, started_bot FROM users "
            "WHERE user_id=?", (user_id,))
        return bool(row and not row["banned"] and not row["blocked"]
                    and row["started_bot"])

    def is_banned(self, user_id) -> bool:
        row = self._one("SELECT banned FROM users WHERE user_id=?", (user_id,))
        return bool(row and row["banned"])

    def set_banned(self, user_id, banned: bool, banned_by=None):
        # banned_by dicatat saat ban, dikosongkan saat unban. Ban lama
        # (banned=1, banned_by NULL) diperlakukan sebagai ban owner/legacy.
        self._run(
            "INSERT INTO users(user_id,banned,banned_by,joined_at) "
            "VALUES(?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET "
            "banned=excluded.banned, banned_by=excluded.banned_by",
            (user_id, int(banned),
             banned_by if banned else None, int(time.time())))

    def banned_by(self, user_id):
        row = self._one(
            "SELECT banned_by FROM users WHERE user_id=? AND banned=1",
            (user_id,))
        return row[0] if row else None

    def has_fulfilled_purchase(self, user_id) -> bool:
        return self._one(
            "SELECT 1 FROM purchases WHERE user_id=? "
            "AND status='fulfilled'", (user_id,)) is not None

    def remove_user(self, user_id):
        # Jangan hapus baris: premium_until & catatan ban harus bertahan.
        self._run("UPDATE users SET blocked=1 WHERE user_id=?", (user_id,))

    def all_user_ids(self) -> list[int]:
        return [r[0] for r in self._query(
            "SELECT user_id FROM users WHERE banned=0 AND blocked=0 "
            "AND started_bot=1")]

    def user_count(self) -> int:
        return self._one("SELECT COUNT(*) FROM users")[0]

    # force-subscribe passes ---------------------------------------------

    def get_force_sub_pass(self, user_id):
        return self._one(
            "SELECT * FROM force_sub_passes WHERE user_id=?", (user_id,))

    def set_force_sub_pass(self, user_id, channels, recheck_until,
                           assignment_until, fixed_channels=()):
        joined = ",".join(str(c) for c in channels)
        fixed_joined = ",".join(str(c) for c in fixed_channels)
        row = self.get_force_sub_pass(user_id)
        passed_at = row["passed_at"] if row and row["channels"] == joined \
            else int(time.time())
        self._run(
            "INSERT OR REPLACE INTO force_sub_passes"
            "(user_id,channels,passed_at,valid_until,recheck_until,"
            "assignment_until,fixed_channels) VALUES(?,?,?,?,?,?,?)",
            (user_id, joined, passed_at, int(recheck_until),
             int(recheck_until), int(assignment_until), fixed_joined))

    def clear_force_sub_pass(self, user_id):
        self._run("DELETE FROM force_sub_passes WHERE user_id=?", (user_id,))
