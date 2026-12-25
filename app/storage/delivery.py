"""Reservasi kuota/pengiriman, password, dedup, dan auto-delete.

Mixin ini berbagi self.conn dan self._lock milik DB;
semua penulisan tetap lewat _run yang rollback saat exception.
"""
from __future__ import annotations

import time

from .schema import PARTIAL_DELIVERY_TTL_SECONDS


class DeliveryMixin:
    def reserve_download(self, link_id, now=None) -> bool:
        """Reservasi kuota atomik, sekaligus menolak link kedaluwarsa."""
        return self._run(
            "UPDATE links SET downloads=downloads+1, "
            "quota_used=quota_used+1 WHERE id=? AND revoked=0 "
            "AND (expires_at IS NULL OR expires_at>?) "
            "AND (max_downloads IS NULL OR quota_used<max_downloads)",
            (link_id, now or int(time.time()))).rowcount > 0

    def release_download(self, link_id):
        self._run("UPDATE links SET downloads=MAX(downloads-1,0), "
                  "quota_used=MAX(quota_used-1,0) WHERE id=?",
                  (link_id,))

    def record_download(self, link_id, user_id, partial=False):
        self._run("INSERT INTO events(link_id,user_id,at,partial) "
                  "VALUES(?,?,?,?)",
                  (link_id, user_id, int(time.time()), 1 if partial else 0))

    # jurnal pengiriman per (link, user, item) ---------------------------

    def reserve_delivery(self, link_id, user_id, count_quota=True,
                         now=None):
        """Reservasi siklus pengiriman + kuota/counter dalam SATU
        transaksi, jadi crash di tengah tidak membakar kuota tanpa jejak.
        Return 'new' | 'resume' | 'quota' | 'expired' | 'missing'."""
        now = now if now is not None else int(time.time())
        with self._lock:
            try:
                self.conn.execute("BEGIN IMMEDIATE")
                link = self.conn.execute(
                    "SELECT * FROM links WHERE id=?",
                    (link_id,)).fetchone()
                if not link or link["revoked"]:
                    self.conn.rollback()
                    return "missing"
                parent_id = link["parent_link_id"]
                if parent_id:
                    parent = self.conn.execute(
                        "SELECT revoked FROM links WHERE id=?",
                        (parent_id,)).fetchone()
                    if parent and parent["revoked"]:
                        self.conn.rollback()
                        return "missing"
                if link["expires_at"] is not None \
                        and link["expires_at"] <= now:
                    self.conn.rollback()
                    return "expired"
                existing = self.conn.execute(
                    "SELECT * FROM delivery_reservations "
                    "WHERE link_id=? AND user_id=?",
                    (link_id, user_id)).fetchone()
                if existing and existing["state"] == "partial" \
                        and existing["updated_at"] \
                        <= now - PARTIAL_DELIVERY_TTL_SECONDS:
                    # Partial basi (>TTL) tidak dihidupkan ulang: hapus
                    # reservasi + jurnalnya, lanjut sebagai reservasi baru.
                    self.conn.execute(
                        "DELETE FROM delivery_journal WHERE link_id=? "
                        "AND user_id=?", (link_id, user_id))
                    self.conn.execute(
                        "DELETE FROM delivery_reservations WHERE link_id=? "
                        "AND user_id=?", (link_id, user_id))
                    existing = None
                if existing:
                    self.conn.execute(
                        "UPDATE delivery_reservations SET updated_at=? "
                        "WHERE link_id=? AND user_id=?",
                        (now, link_id, user_id))
                    self.conn.commit()
                    return "resume"
                if count_quota and link["max_downloads"] is not None \
                        and link["quota_used"] >= link["max_downloads"]:
                    self.conn.rollback()
                    return "quota"
                # downloads selalu naik per siklus (statistik, termasuk
                # admin/premium dan kredit induk); quota_used hanya naik
                # bila siklus ini memotong kuota link itu sendiri.
                self.conn.execute(
                    "UPDATE links SET downloads=downloads+1, "
                    "quota_used=quota_used+? WHERE id=?",
                    (1 if count_quota else 0, link_id))
                if parent_id:
                    self.conn.execute(
                        "UPDATE links SET downloads=downloads+1 "
                        "WHERE id=?", (parent_id,))
                self.conn.execute(
                    "INSERT INTO delivery_reservations(link_id,user_id,"
                    "state,quota_counted,counter_counted,reserved_at,"
                    "updated_at) VALUES(?,?,'reserved',?,1,?,?)",
                    (link_id, user_id, 1 if count_quota else 0, now, now))
                self.conn.commit()
                return "new"
            except Exception:
                self.conn.rollback()
                raise

    def delivery_sent_items(self, link_id, user_id) -> set:
        return {r[0] for r in self._query(
            "SELECT message_id FROM delivery_journal WHERE link_id=? "
            "AND user_id=? AND state='sent'", (link_id, user_id))}

    def mark_delivery_item(self, link_id, user_id, message_id, state,
                           now=None):
        now = now if now is not None else int(time.time())
        self._run(
            "INSERT INTO delivery_journal(link_id,user_id,message_id,"
            "state,attempts,updated_at) VALUES(?,?,?,?,1,?) "
            "ON CONFLICT(link_id,user_id,message_id) DO UPDATE SET "
            "state=excluded.state, attempts=attempts+1, "
            "updated_at=excluded.updated_at",
            (link_id, user_id, message_id, state, now))

    def finish_delivery(self, link_id, user_id, complete: bool,
                        now=None):
        """complete=True: siklus selesai, jurnal+reservasi dibersihkan
        (unduhan berikutnya mengirim semua lagi). complete=False (parsial
        dengan >=1 terkirim): reservasi dipertahankan, retry hanya item
        yang belum terkirim dan tidak memotong kuota lagi."""
        now = now if now is not None else int(time.time())
        with self._lock:
            try:
                self.conn.execute("BEGIN IMMEDIATE")
                if complete:
                    self.conn.execute(
                        "DELETE FROM delivery_journal WHERE link_id=? "
                        "AND user_id=?", (link_id, user_id))
                    self.conn.execute(
                        "DELETE FROM delivery_reservations WHERE link_id=? "
                        "AND user_id=?", (link_id, user_id))
                else:
                    self.conn.execute(
                        "UPDATE delivery_reservations SET state='partial',"
                        "updated_at=? WHERE link_id=? AND user_id=?",
                        (now, link_id, user_id))
                self.conn.commit()
            except Exception:
                self.conn.rollback()
                raise

    def abort_delivery(self, link_id, user_id):
        """Nol file terkirim: kuota/counter dikembalikan penuh."""
        with self._lock:
            try:
                self.conn.execute("BEGIN IMMEDIATE")
                row = self.conn.execute(
                    "SELECT * FROM delivery_reservations WHERE link_id=? "
                    "AND user_id=?", (link_id, user_id)).fetchone()
                if row:
                    link = self.conn.execute(
                        "SELECT parent_link_id FROM links WHERE id=?",
                        (link_id,)).fetchone()
                    self.conn.execute(
                        "UPDATE links SET downloads=MAX(downloads-1,0), "
                        "quota_used=MAX(quota_used-?,0) WHERE id=?",
                        (1 if row["quota_counted"] else 0, link_id))
                    if link and link["parent_link_id"]:
                        self.conn.execute(
                            "UPDATE links SET "
                            "downloads=MAX(downloads-1,0) WHERE id=?",
                            (link["parent_link_id"],))
                    self.conn.execute(
                        "DELETE FROM delivery_journal WHERE link_id=? "
                        "AND user_id=?", (link_id, user_id))
                    self.conn.execute(
                        "DELETE FROM delivery_reservations WHERE link_id=? "
                        "AND user_id=?", (link_id, user_id))
                self.conn.commit()
            except Exception:
                self.conn.rollback()
                raise

    def sweep_orphan_reservations(self, older_than_seconds=3600,
                                  now=None) -> int:
        """Reservasi 'reserved' tua tanpa satu pun item terkirim =
        crash di tengah kirim: kembalikan kuota/counter-nya."""
        now = now if now is not None else int(time.time())
        rows = self._query(
            "SELECT r.link_id, r.user_id FROM delivery_reservations r "
            "WHERE r.state='reserved' AND r.updated_at<? AND NOT EXISTS "
            "(SELECT 1 FROM delivery_journal j WHERE j.link_id=r.link_id "
            "AND j.user_id=r.user_id AND j.state='sent')",
            (now - older_than_seconds,))
        for row in rows:
            self.abort_delivery(row["link_id"], row["user_id"])
        return len(rows)

    def has_partial_delivery(self, link_id, user_id, now=None) -> bool:
        now = now if now is not None else int(time.time())
        return self._one(
            "SELECT 1 FROM delivery_reservations WHERE link_id=? "
            "AND user_id=? AND state='partial' AND updated_at>?",
            (link_id, user_id,
             now - PARTIAL_DELIVERY_TTL_SECONDS)) is not None

    # dedup update (replay offline) ---------------------------------------

    def claim_update(self, update_key: str, now=None) -> bool:
        """True bila update ini pertama kali diproses."""
        now = now if now is not None else int(time.time())
        return self._run(
            "INSERT OR IGNORE INTO processed_updates(update_key,at) "
            "VALUES(?,?)", (update_key, now)).rowcount > 0

    # password guesses / lockout -------------------------------------------

    def password_locked_until(self, link_id) -> int:
        row = self._one(
            "SELECT password_locked_until FROM links WHERE id=?",
            (link_id,))
        return (row[0] or 0) if row else 0

    def record_password_guess(self, link_id, user_id, now=None):
        """Catat tebakan salah; kunci link 30 menit pada 20 tebakan/
        10 menit (semua akun). Return (jumlah_link, terkunci_sampai)."""
        now = now if now is not None else int(time.time())
        with self._lock:
            try:
                self.conn.execute("BEGIN IMMEDIATE")
                self.conn.execute(
                    "INSERT INTO password_guesses(link_id,user_id,at) "
                    "VALUES(?,?,?)", (link_id, user_id, now))
                count = self.conn.execute(
                    "SELECT COUNT(*) FROM password_guesses "
                    "WHERE link_id=? AND at>?", (link_id, now - 600)
                ).fetchone()[0]
                locked_until = 0
                if count >= 20:
                    locked_until = now + 1800
                    self.conn.execute(
                        "UPDATE links SET password_locked_until=? "
                        "WHERE id=?", (locked_until, link_id))
                self.conn.commit()
                return count, locked_until
            except Exception:
                self.conn.rollback()
                raise

    def password_guess_count_user(self, user_id, now=None) -> int:
        now = now if now is not None else int(time.time())
        return self._one(
            "SELECT COUNT(*) FROM password_guesses WHERE user_id=? "
            "AND at>?", (user_id, now - 600))[0]

    def clear_password_guesses(self, link_id, user_id):
        self._run(
            "DELETE FROM password_guesses WHERE link_id=? AND user_id=?",
            (link_id, user_id))

    # sesi password persisten: restart/offline tidak boleh membuat
    # teks password admin jatuh ke admin_upload (ter-upload ke gudang).

    def set_pending_password(self, user_id, link_id, basis, expires_at,
                             now=None):
        # Satu sesi aktif per user: prompt baru membatalkan prompt lama,
        # jadi tidak ada sesi zombie yang membajak teks berikutnya.
        with self._lock:
            try:
                self.conn.execute("BEGIN IMMEDIATE")
                self.conn.execute(
                    "DELETE FROM pending_passwords WHERE user_id=?",
                    (user_id,))
                self.conn.execute(
                    "INSERT INTO pending_passwords(user_id,link_id,basis,"
                    "expires_at,created_at) VALUES(?,?,?,?,?)",
                    (user_id, link_id, basis, int(expires_at),
                     int(now if now is not None else time.time())))
                self.conn.commit()
            except Exception:
                self.conn.rollback()
                raise

    def clear_pending_passwords(self, user_id) -> int:
        return self._run(
            "DELETE FROM pending_passwords WHERE user_id=?",
            (user_id,)).rowcount

    def pending_passwords(self, user_id):
        return self._query(
            "SELECT * FROM pending_passwords WHERE user_id=? "
            "ORDER BY created_at DESC, expires_at DESC", (user_id,))

    def delete_pending_password(self, user_id, link_id):
        self._run(
            "DELETE FROM pending_passwords WHERE user_id=? AND link_id=?",
            (user_id, link_id))

    def prune_events(self, retention_days: int, now=None) -> int:
        if retention_days <= 0:
            return 0
        cutoff = (now if now is not None else int(time.time())) \
            - retention_days * 86400
        return self._run("DELETE FROM events WHERE at<?", (cutoff,)).rowcount

    def prune_retention(self, now=None) -> dict:
        """Bersihkan data operasional tua: dedup update >30 hari,
        tebakan password >1 hari, penerima broadcast selesai >30 hari
        (ringkasannya tersimpan di baris broadcasts), assignment
        force-sub yang sudah lama berakhir."""
        now = now if now is not None else int(time.time())
        out = {}
        out["processed_updates"] = self._run(
            "DELETE FROM processed_updates WHERE at<?",
            (now - 30 * 86400,)).rowcount
        out["password_guesses"] = self._run(
            "DELETE FROM password_guesses WHERE at<?",
            (now - 86400,)).rowcount
        # Sesi password kedaluwarsa disimpan 7 hari: teks password yang
        # tiba terlambat (offline/restart) tetap dikonsumsi sebagai
        # percobaan password, bukan ter-upload sebagai file admin.
        out["pending_passwords"] = self._run(
            "DELETE FROM pending_passwords WHERE expires_at<?",
            (now - 7 * 86400,)).rowcount
        out["broadcast_recipients"] = self._run(
            "DELETE FROM broadcast_recipients WHERE broadcast_id IN "
            "(SELECT id FROM broadcasts WHERE done_at IS NOT NULL "
            "AND done_at<?)", (now - 30 * 86400,)).rowcount
        out["force_sub_passes"] = self._run(
            "DELETE FROM force_sub_passes WHERE assignment_until IS NOT NULL "
            "AND assignment_until<?", (now - 30 * 86400,)).rowcount
        # Reservasi partial kedaluwarsa / link mati: hapus beserta
        # jurnalnya supaya tidak memblokir beli ulang selamanya.
        stale_partial = (
            "SELECT r.link_id, r.user_id FROM delivery_reservations r "
            "JOIN links l ON l.id=r.link_id WHERE r.state='partial' "
            "AND (r.updated_at<=? OR l.revoked=1 "
            "OR (l.expires_at IS NOT NULL AND l.expires_at<=?))")
        cutoff = now - PARTIAL_DELIVERY_TTL_SECONDS
        with self._lock:
            try:
                self.conn.execute("BEGIN IMMEDIATE")
                self.conn.execute(
                    "DELETE FROM delivery_journal WHERE (link_id,user_id) "
                    f"IN ({stale_partial})", (cutoff, now))
                cur = self.conn.execute(
                    "DELETE FROM delivery_reservations WHERE "
                    "(link_id,user_id) IN "
                    f"({stale_partial})", (cutoff, now))
                out["partial_reservations"] = cur.rowcount
                self.conn.commit()
            except Exception:
                self.conn.rollback()
                raise
        try:
            self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except Exception:
            pass
        return out

    # deliveries (persistent auto-delete) -------------------------------

    def schedule_delete(self, chat_id, message_id, delete_at):
        self._run(
            "INSERT OR REPLACE INTO deliveries"
            "(chat_id,message_id,delete_at,attempts,next_try) "
            "VALUES(?,?,?,0,0)", (chat_id, message_id, delete_at))

    def due_deliveries(self, now=None, limit=100):
        now = now or int(time.time())
        return self._query(
            "SELECT * FROM deliveries WHERE delete_at<=? AND next_try<=? "
            "ORDER BY delete_at LIMIT ?", (now, now, limit))

    def clear_delivery(self, chat_id, message_id):
        self._run("DELETE FROM deliveries WHERE chat_id=? AND message_id=?",
                  (chat_id, message_id))

    def fail_delivery(self, chat_id, message_id, delay_seconds,
                      max_attempts=8, now=None,
                      count_attempt=True) -> bool:
        """Catat kegagalan hapus dengan backoff. True bila dead-letter.
        count_attempt=False (FloodWait): jadwal ulang tanpa membakar
        attempt, jadi flood berulang tidak pernah dead-letter dan file
        sensitif tidak tertinggal permanen."""
        now = now or int(time.time())
        with self._lock:
            row = self.conn.execute(
                "SELECT attempts FROM deliveries WHERE chat_id=? "
                "AND message_id=?", (chat_id, message_id)).fetchone()
            if row is None:
                return True
            attempts = row[0] + (1 if count_attempt else 0)
            if attempts >= max_attempts:
                self.conn.execute(
                    "DELETE FROM deliveries WHERE chat_id=? AND message_id=?",
                    (chat_id, message_id))
                self.conn.commit()
                return True
            self.conn.execute(
                "UPDATE deliveries SET attempts=?, next_try=? "
                "WHERE chat_id=? AND message_id=?",
                (attempts, now + delay_seconds, chat_id, message_id))
            self.conn.commit()
            return False
