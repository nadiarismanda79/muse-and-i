"""Broadcast persisten dan antrean penerimanya.

Mixin ini berbagi self.conn dan self._lock milik DB;
semua penulisan tetap lewat _run yang rollback saat exception.
"""
from __future__ import annotations

import time


class BroadcastMixin:
    def create_broadcast(self, created_by, kind, text, source_chat_id,
                         source_message_id, recipient_ids,
                         progress_chat_id=None, progress_message_id=None) -> int:
        with self._lock:
            try:
                self.conn.execute("BEGIN IMMEDIATE")
                cur = self.conn.execute(
                    "INSERT INTO broadcasts(created_by,kind,text,"
                    "source_chat_id,source_message_id,created_at,"
                    "progress_chat_id,progress_message_id) "
                    "VALUES(?,?,?,?,?,?,?,?)",
                    (created_by, kind, text, source_chat_id,
                     source_message_id, int(time.time()),
                     progress_chat_id, progress_message_id))
                broadcast_id = cur.lastrowid
                self.conn.executemany(
                    "INSERT OR IGNORE INTO broadcast_recipients"
                    "(broadcast_id,user_id) VALUES(?,?)",
                    [(broadcast_id, uid) for uid in recipient_ids])
                self.conn.commit()
                return broadcast_id
            except Exception:
                self.conn.rollback()
                raise

    def next_broadcast_recipients(self, limit=50, now=None):
        now = now or int(time.time())
        return self._query(
            "SELECT r.*, b.kind, b.text, b.source_chat_id, "
            "b.source_message_id, b.created_by FROM broadcast_recipients r "
            "JOIN broadcasts b ON b.id=r.broadcast_id "
            "WHERE r.status='pending' AND r.next_try<=? "
            "AND b.done_at IS NULL AND b.cancelled_at IS NULL "
            "ORDER BY r.broadcast_id, r.user_id LIMIT ?", (now, limit))

    def mark_recipient(self, broadcast_id, user_id, status,
                       delay_seconds=0, error=None, now=None,
                       count_attempt=True) -> bool:
        # Baris cancelled tidak boleh dihidupkan lagi jadi pending oleh
        # hasil kirim yang dicatat setelah /cancelbroadcast (broadcast
        # menggantung selamanya karena penerima cancelled tidak pernah
        # dipilih). Pengecualian: pesan yang benar-benar terkirim
        # sebelum cancel tercatat tetap dicatat 'sent' apa adanya.
        now = now if now is not None else int(time.time())
        return self._run(
            "UPDATE broadcast_recipients SET status=?, "
            "attempts=attempts+?, next_try=?, last_error=? "
            "WHERE broadcast_id=? AND user_id=? "
            "AND (status='pending' OR (?='sent' AND status='cancelled'))",
            (status, 1 if count_attempt else 0,
             now + delay_seconds if status == "pending" else 0,
             error, broadcast_id, user_id, status)).rowcount > 0

    def is_broadcast_cancelled(self, broadcast_id) -> bool:
        row = self._one(
            "SELECT cancelled_at FROM broadcasts WHERE id=?",
            (broadcast_id,))
        return bool(row and row[0] is not None)

    def broadcast_progress(self, broadcast_id) -> dict:
        rows = self._query(
            "SELECT status, COUNT(*) AS n FROM broadcast_recipients "
            "WHERE broadcast_id=? GROUP BY status", (broadcast_id,))
        progress = {"sent": 0, "failed": 0, "pending": 0,
                    "cancelled": 0}
        for row in rows:
            progress[row["status"]] = row["n"]
        return progress

    def finish_broadcast_if_done(self, broadcast_id, now=None) -> bool:
        """True hanya bila broadcast ini yang baru saja difinalisasi
        (termasuk 0 penerima). Ringkasan disimpan supaya baris penerima
        boleh di-prune nanti."""
        progress = self.broadcast_progress(broadcast_id)
        if progress["pending"]:
            return False
        cur = self._run(
            "UPDATE broadcasts SET done_at=?, sent_count=?, "
            "failed_count=? WHERE id=? AND done_at IS NULL",
            (now if now is not None else int(time.time()),
             progress["sent"], progress["failed"] + progress["cancelled"],
             broadcast_id))
        return cur.rowcount > 0

    def broadcasts_ready_to_finish(self):
        return [r["id"] for r in self._query(
            "SELECT b.id FROM broadcasts b WHERE b.done_at IS NULL "
            "AND NOT EXISTS (SELECT 1 FROM broadcast_recipients r "
            "WHERE r.broadcast_id=b.id AND r.status='pending') "
            "ORDER BY b.id")]

    def cancel_broadcast(self, broadcast_id, now=None) -> bool:
        now = now if now is not None else int(time.time())
        with self._lock:
            try:
                self.conn.execute("BEGIN IMMEDIATE")
                cur = self.conn.execute(
                    "UPDATE broadcasts SET cancelled_at=? WHERE id=? "
                    "AND done_at IS NULL AND cancelled_at IS NULL",
                    (now, broadcast_id))
                if cur.rowcount == 0:
                    self.conn.rollback()
                    return False
                self.conn.execute(
                    "UPDATE broadcast_recipients SET status='cancelled' "
                    "WHERE broadcast_id=? AND status='pending'",
                    (broadcast_id,))
                self.conn.commit()
                return True
            except Exception:
                self.conn.rollback()
                raise

    def get_broadcast(self, broadcast_id):
        return self._one("SELECT * FROM broadcasts WHERE id=?",
                         (broadcast_id,))

    def unfinished_broadcasts(self):
        return self._query(
            "SELECT * FROM broadcasts WHERE done_at IS NULL ORDER BY id")
