"""Ledger pembayaran Stars, premium, dan pembelian link.

Mixin ini berbagi self.conn dan self._lock milik DB;
semua penulisan tetap lewat _run yang rollback saat exception.
"""
from __future__ import annotations

import sqlite3
import time

from .schema import LIFETIME_UNTIL, PARTIAL_DELIVERY_TTL_SECONDS


def _calc_expiry(existing: int, days: int, now: int) -> int:
    if days == 0 or existing >= LIFETIME_UNTIL:
        return LIFETIME_UNTIL
    return max(existing, now) + days * 86400


def _recompute_until(rows) -> int:
    until = 0
    for other in rows:
        if other["premium_days"] == 0:
            return LIFETIME_UNTIL
        start = max(until, other["premium_from"] or other["at"] or 0)
        until = start + other["premium_days"] * 86400
    return until


class PaymentsMixin:
    def premium_until(self, user_id):
        row = self._one(
            "SELECT premium_until FROM users WHERE user_id=?", (user_id,))
        return row[0] if row else None

    def is_premium(self, user_id, now=None) -> bool:
        until = self.premium_until(user_id)
        return bool(until and until > (now or int(time.time())))

    def grant_premium(self, user_id, days: int, now=None) -> int:
        """Satu UPDATE atomik: grant konkuren tidak saling menimpa."""
        now = now or int(time.time())
        with self._lock:
            try:
                self.conn.execute("BEGIN IMMEDIATE")
                self.conn.execute(
                    "INSERT INTO users(user_id,banned,joined_at,premium_until) "
                    "VALUES(?,0,?,?) ON CONFLICT(user_id) DO UPDATE SET "
                    "premium_until=MAX(COALESCE(premium_until,0),?)+?",
                    (user_id, now, now + days * 86400, now, days * 86400))
                until = self.conn.execute(
                    "SELECT premium_until FROM users WHERE user_id=?",
                    (user_id,)).fetchone()[0]
                self.conn.commit()
                return until
            except Exception:
                self.conn.rollback()
                raise

    def record_payment_received(self, charge_id, user_id, link_id, stars,
                                currency, payload, provider_charge_id=None,
                                premium_days=None, vip_channel_id=None):
        """Ledger: catat SEMUA pembayaran masuk sebelum verifikasi.

        Return baris purchases (status apa pun yang sudah tercatat).
        """
        with self._lock:
            try:
                if not charge_id:
                    raise ValueError("charge_id pembayaran kosong")
                self.conn.execute(
                    "INSERT INTO purchases(user_id,link_id,stars,charge_id,at,"
                    "status,currency,payload,provider_charge_id,"
                    "premium_days,vip_channel_id) "
                    "VALUES(?,?,?,?,?,'received',?,?,?,?,?)",
                    (user_id, link_id, stars, charge_id, int(time.time()),
                     currency, payload, provider_charge_id, premium_days,
                     vip_channel_id))
                self.conn.commit()
            except sqlite3.IntegrityError:
                self.conn.rollback()
        return self.get_purchase(charge_id)

    def get_purchase(self, charge_id):
        return self._one(
            "SELECT * FROM purchases WHERE charge_id=?", (charge_id,))

    def set_purchase_status(self, charge_id, status, note=None):
        self._run(
            "UPDATE purchases SET status=?, note=COALESCE(?,note), "
            "fulfilled=CASE WHEN ?='fulfilled' THEN 1 ELSE fulfilled END "
            "WHERE charge_id=?",
            (status, note, status, charge_id))

    def fulfill_premium(self, charge_id, user_id, days: int, now=None):
        """Grant premium + tandai fulfilled dalam satu transaksi.

        Redelivery charge yang sama mengembalikan premium_until_after yang
        tercatat, TANPA grant kedua. Return (until, created_bool).
        """
        now = now or int(time.time())
        with self._lock:
            try:
                self.conn.execute("BEGIN IMMEDIATE")
                row = self.conn.execute(
                    "SELECT * FROM purchases WHERE charge_id=?",
                    (charge_id,)).fetchone()
                if row is None:
                    raise ValueError(f"charge tidak tercatat: {charge_id}")
                if row["user_id"] != user_id:
                    raise ValueError("pembayaran milik user lain")
                if row["status"] in ("refunded", "rejected"):
                    raise ValueError(
                        f"pembayaran berstatus {row['status']}, "
                        "tidak bisa dipenuhi")
                if row["premium_until_after"]:
                    self.conn.commit()
                    return row["premium_until_after"], False
                # Hari premium di-snapshot saat pembayaran diterima;
                # argumen days hanya fallback untuk baris lama (0 = alltime).
                days = (row["premium_days"]
                        if row["premium_days"] is not None else days)
                cur_row = self.conn.execute(
                    "SELECT premium_until FROM users WHERE user_id=?",
                    (user_id,)).fetchone()
                existing = int(cur_row[0] or 0) if cur_row else 0
                until = _calc_expiry(existing, int(days), now)
                self.conn.execute(
                    "INSERT INTO users(user_id,banned,joined_at,premium_until) "
                    "VALUES(?,0,?,?) ON CONFLICT(user_id) DO UPDATE SET "
                    "premium_until=excluded.premium_until",
                    (user_id, now, until))
                self.conn.execute(
                    "UPDATE purchases SET status='fulfilled', fulfilled=1, "
                    "premium_until_after=?, premium_days=?, premium_from=? "
                    "WHERE charge_id=?",
                    (until, int(days), now, charge_id))
                self.conn.commit()
                return until, True
            except Exception:
                self.conn.rollback()
                raise

    def fulfill_vip_purchase(self, charge_id, user_id, channel_id: int,
                             days: int, now=None):
        """Grant akses channel VIP (channel_id=0 untuk All-Access,
        -100... untuk per-channel) + tandai fulfilled dalam satu transaksi.
        Idempoten pada charge_id; days=0 berarti Alltime (selamanya)."""
        now = int(now if now is not None else time.time())
        channel_id = int(channel_id)
        with self._lock:
            try:
                self.conn.execute("BEGIN IMMEDIATE")
                row = self.conn.execute(
                    "SELECT * FROM purchases WHERE charge_id=?",
                    (charge_id,)).fetchone()
                if row is None:
                    raise ValueError(f"charge tidak tercatat: {charge_id}")
                if row["user_id"] != user_id:
                    raise ValueError("pembayaran milik user lain")
                if row["status"] in ("refunded", "rejected"):
                    raise ValueError(
                        f"pembayaran berstatus {row['status']}, "
                        "tidak bisa dipenuhi")
                if row["premium_until_after"]:
                    self.conn.commit()
                    return row["premium_until_after"], False
                days = (row["premium_days"]
                        if row["premium_days"] is not None else days)
                cur_row = self.conn.execute(
                    "SELECT expires_at FROM vip_access "
                    "WHERE user_id=? AND channel_id=?",
                    (user_id, channel_id)).fetchone()
                existing = int(cur_row[0] or 0) if cur_row else 0
                until = _calc_expiry(existing, int(days), now)
                self.conn.execute(
                    "INSERT INTO vip_access(user_id,channel_id,expires_at,"
                    "updated_at) VALUES(?,?,?,?) "
                    "ON CONFLICT(user_id,channel_id) DO UPDATE SET "
                    "expires_at=excluded.expires_at, "
                    "updated_at=excluded.updated_at",
                    (user_id, channel_id, until, now))
                self.conn.execute(
                    "UPDATE purchases SET status='fulfilled', fulfilled=1, "
                    "premium_until_after=?, premium_days=?, premium_from=?, "
                    "vip_channel_id=? WHERE charge_id=?",
                    (until, int(days), now, channel_id, charge_id))
                self.conn.commit()
                return until, True
            except Exception:
                self.conn.rollback()
                raise

    def fulfill_link_purchase(self, charge_id, original_link_id, buyer_id,
                              token_hash, items, expires_at, max_downloads,
                              password_hash, label, created_by):
        """Buat link pribadi pembeli + tandai fulfilled, satu transaksi.

        Redelivery mengembalikan bound_link_id yang sama (created=False),
        tidak pernah membuat link pribadi kedua.
        Return (bound_link_id, created_bool).
        """
        with self._lock:
            try:
                self.conn.execute("BEGIN IMMEDIATE")
                row = self.conn.execute(
                    "SELECT * FROM purchases WHERE charge_id=?",
                    (charge_id,)).fetchone()
                if row is None:
                    raise ValueError(f"charge tidak tercatat: {charge_id}")
                if row["user_id"] != buyer_id:
                    raise ValueError("pembayaran milik user lain")
                if row["link_id"] is not None \
                        and row["link_id"] != original_link_id:
                    raise ValueError("pembayaran untuk link lain")
                if row["status"] in ("refunded", "rejected"):
                    raise ValueError(
                        f"pembayaran berstatus {row['status']}, "
                        "tidak bisa dipenuhi")
                if row["bound_link_id"]:
                    self.conn.commit()
                    return row["bound_link_id"], False
                if not items:
                    raise ValueError("Link tanpa item tidak bisa dibuat.")
                cur = self.conn.execute(
                    "INSERT INTO links(token_hash,created_by,created_at,"
                    "expires_at,max_downloads,password_hash,label,"
                    "bound_user_id,parent_link_id) "
                    "VALUES(?,?,?,?,?,?,?,?,?)",
                    (token_hash, created_by, int(time.time()), expires_at,
                     max_downloads, password_hash, label, buyer_id,
                     original_link_id))
                bound_id = cur.lastrowid
                self.conn.executemany(
                    "INSERT OR IGNORE INTO link_items VALUES(?,?,?,?)",
                    [(bound_id, m, u, c) for (m, u, c) in items])
                self.conn.execute(
                    "UPDATE purchases SET status='fulfilled', fulfilled=1, "
                    "bound_link_id=? WHERE charge_id=?",
                    (bound_id, charge_id))
                self.conn.commit()
                return bound_id, True
            except Exception:
                self.conn.rollback()
                raise

    def has_purchased(self, user_id, link_id) -> bool:
        """Hanya pembelian yang benar-benar terpenuhi."""
        return self._one(
            "SELECT 1 FROM purchases WHERE user_id=? AND link_id=? "
            "AND status='fulfilled'", (user_id, link_id)) is not None

    def bound_alive(self, bound, now=None) -> bool:
        if not bound or bound["revoked"]:
            return False
        now = now if now is not None else int(time.time())
        if bound["expires_at"] is not None and bound["expires_at"] <= now:
            return False
        if bound["max_downloads"] is not None \
                and bound["quota_used"] >= bound["max_downloads"]:
            # Kuota habis, kecuali ada siklus parsial yang belum selesai
            # dan masih dalam TTL retry (retry tidak memotong kuota).
            return self.has_partial_delivery(
                bound["id"], bound["bound_user_id"], now=now)
        return True

    def active_purchase(self, user_id, link_id, now=None):
        """Pembelian fulfilled yang entitlement-nya masih hidup:
        bound belum dicabut/kedaluwarsa/kuota habis, atau legacy
        fulfilled tanpa bound (bound dibuat saat resume)."""
        rows = self._query(
            "SELECT * FROM purchases WHERE user_id=? AND link_id=? "
            "AND status='fulfilled' ORDER BY id DESC", (user_id, link_id))
        for row in rows:
            if not row["bound_link_id"]:
                return row
            bound = self.get_link_by_id(row["bound_link_id"])
            if self.bound_alive(bound, now=now):
                return row
        return None

    def has_active_purchase(self, user_id, link_id, now=None) -> bool:
        return self.active_purchase(user_id, link_id, now=now) is not None

    def stale_pending_purchases(self, older_than_seconds=600, now=None,
                                limit=20):
        now = now if now is not None else int(time.time())
        return self._query(
            "SELECT * FROM purchases WHERE status IN ('received','pending') "
            "AND at<? ORDER BY at LIMIT ?",
            (now - older_than_seconds, limit))

    def pending_purchase(self, user_id, link_id):
        return self._one(
            "SELECT * FROM purchases WHERE user_id=? AND link_id=? "
            "AND status IN ('received','pending') ORDER BY id DESC LIMIT 1",
            (user_id, link_id))

    def pending_premium_purchase(self, user_id):
        return self._one(
            "SELECT * FROM purchases WHERE user_id=? AND link_id IS NULL "
            "AND vip_channel_id IS NULL "
            "AND (payload IS NULL OR payload LIKE 'premium:%') "
            "AND status IN ('received','pending') ORDER BY id DESC LIMIT 1",
            (user_id,))

    def fulfill_donation(self, charge_id, user_id) -> bool:
        """Tandai donasi terpenuhi secara atomik & idempoten.
        Return True bila baru dipenuhi pertama kali."""
        with self._lock:
            try:
                self.conn.execute("BEGIN IMMEDIATE")
                row = self.conn.execute(
                    "SELECT * FROM purchases WHERE charge_id=?",
                    (charge_id,)).fetchone()
                if row is None:
                    raise ValueError(f"charge tidak tercatat: {charge_id}")
                if row["user_id"] != user_id:
                    raise ValueError("pembayaran milik user lain")
                if row["status"] in ("refunded", "rejected"):
                    raise ValueError(
                        f"pembayaran berstatus {row['status']}, "
                        "tidak bisa dipenuhi")
                if row["status"] == "fulfilled":
                    self.conn.commit()
                    return False
                self.conn.execute(
                    "UPDATE purchases SET status='fulfilled', fulfilled=1 "
                    "WHERE charge_id=?", (charge_id,))
                self.conn.commit()
                return True
            except Exception:
                self.conn.rollback()
                raise

    def is_supporter(self, user_id) -> bool:
        return self._one(
            "SELECT 1 FROM purchases WHERE user_id=? "
            "AND status='fulfilled' AND payload LIKE 'donate:%' LIMIT 1",
            (int(user_id),)) is not None

    def pending_vip_purchase(self, user_id, channel_id: int):
        return self._one(
            "SELECT * FROM purchases WHERE user_id=? AND link_id IS NULL "
            "AND vip_channel_id=? AND status IN ('received','pending') "
            "ORDER BY id DESC LIMIT 1",
            (user_id, int(channel_id)))

    def bound_link_for_purchase(self, user_id, link_id):
        row = self._one(
            "SELECT bound_link_id FROM purchases WHERE user_id=? "
            "AND link_id=? AND status='fulfilled' "
            "AND bound_link_id IS NOT NULL ORDER BY id DESC LIMIT 1",
            (user_id, link_id))
        return self.get_link_by_id(row[0]) if row else None

    def mark_refunded(self, charge_id, now=None):
        """Refund mencabut entitlement. Return baris purchase atau None."""
        now = now or int(time.time())
        with self._lock:
            try:
                self.conn.execute("BEGIN IMMEDIATE")
                row = self.conn.execute(
                    "SELECT * FROM purchases WHERE charge_id=?",
                    (charge_id,)).fetchone()
                if row is None:
                    self.conn.commit()
                    return None
                if row["status"] == "refunded":
                    self.conn.commit()
                    return row
                if row["bound_link_id"]:
                    self.conn.execute(
                        "UPDATE links SET revoked=1 WHERE id=?",
                        (row["bound_link_id"],))
                self.conn.execute(
                    "UPDATE purchases SET status='refunded', fulfilled=0 "
                    "WHERE charge_id=?", (charge_id,))
                if row["vip_channel_id"] is not None:
                    # Hitung ulang akses channel VIP (per-channel atau
                    # all-access id=0) dari pembelian lain yang masih aktif.
                    others = self.conn.execute(
                        "SELECT premium_from, premium_days, at "
                        "FROM purchases WHERE user_id=? "
                        "AND vip_channel_id=? AND status='fulfilled' "
                        "AND premium_days IS NOT NULL ORDER BY at, id",
                        (row["user_id"], row["vip_channel_id"])).fetchall()
                    until = _recompute_until(others)
                    if until:
                        self.conn.execute(
                            "INSERT INTO vip_access(user_id,channel_id,"
                            "expires_at,updated_at) VALUES(?,?,?,?) "
                            "ON CONFLICT(user_id,channel_id) DO UPDATE SET "
                            "expires_at=excluded.expires_at, "
                            "updated_at=excluded.updated_at",
                            (row["user_id"], row["vip_channel_id"],
                             until, now))
                    else:
                        self.conn.execute(
                            "DELETE FROM vip_access WHERE user_id=? "
                            "AND channel_id=?",
                            (row["user_id"], row["vip_channel_id"]))
                elif row["link_id"] is None and row["premium_days"] is not None:
                    # Hitung ulang premium dari pembelian premium lain
                    # yang masih fulfilled: refund pembelian lama tidak
                    # boleh memotong premium baru yang sah.
                    others = self.conn.execute(
                        "SELECT premium_from, premium_days, at "
                        "FROM purchases WHERE user_id=? "
                        "AND status='fulfilled' "
                        "AND premium_days IS NOT NULL "
                        "AND link_id IS NULL AND vip_channel_id IS NULL "
                        "ORDER BY at, id",
                        (row["user_id"],)).fetchall()
                    until = _recompute_until(others)
                    self.conn.execute(
                        "UPDATE users SET premium_until=? WHERE user_id=?",
                        (until or None, row["user_id"]))
                self.conn.commit()
                return self.get_purchase(charge_id)
            except Exception:
                self.conn.rollback()
                raise

    def sales_stats(self, now=None) -> dict:
        now = now or int(time.time())
        q = lambda s, p=(): self._one(s, p)[0]
        return {
            "purchases": q("SELECT COUNT(*) FROM purchases "
                           "WHERE status='fulfilled'"),
            "stars": q("SELECT COALESCE(SUM(stars),0) FROM purchases "
                       "WHERE status='fulfilled'"),
            "donations_count": q(
                "SELECT COUNT(*) FROM purchases "
                "WHERE status='fulfilled' AND payload LIKE 'donate:%'"),
            "donations_stars": q(
                "SELECT COALESCE(SUM(stars),0) FROM purchases "
                "WHERE status='fulfilled' AND payload LIKE 'donate:%'"),
            "premium_users": q(
                "SELECT COUNT(*) FROM users WHERE premium_until>?", (now,)),
        }
