"""Link, alias, item file, pencarian, dan statistik link.

Mixin ini berbagi self.conn dan self._lock milik DB;
semua penulisan tetap lewat _run yang rollback saat exception.
"""
from __future__ import annotations

import sqlite3
import time

from .schema import _like_escape, normalize_category, normalize_tags


class LinksMixin:
    def create_link(self, token_hash, created_by, items, expires_at=None,
                    max_downloads=None, password_hash=None, label=None,
                    alias=None, price_stars=None, bound_user_id=None,
                    category=None, tags=None, public=False,
                    parent_link_id=None, cover_source=None) -> int:
        """Link + item dalam SATU transaksi: tidak ada link yatim."""
        if not items:
            raise ValueError("Link tanpa item tidak bisa dibuat.")
        with self._lock:
            try:
                self.conn.execute("BEGIN IMMEDIATE")
                cur = self.conn.execute(
                    "INSERT INTO links(token_hash,created_by,created_at,"
                    "expires_at,max_downloads,password_hash,label,alias,"
                    "price_stars,bound_user_id,category,tags,public,"
                    "parent_link_id,cover_source) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (token_hash, created_by, int(time.time()), expires_at,
                     max_downloads, password_hash, label, alias, price_stars,
                     bound_user_id, normalize_category(category),
                     normalize_tags(tags), 1 if public else 0,
                     parent_link_id, cover_source))
                link_id = cur.lastrowid
                self.conn.executemany(
                    "INSERT OR IGNORE INTO link_items VALUES(?,?,?,?)",
                    [(link_id, m, u, c) for (m, u, c) in items])
                self.conn.commit()
                return link_id
            except Exception:
                self.conn.rollback()
                raise

    def get_link(self, token_hash):
        return self._one("SELECT * FROM links WHERE token_hash=?", (token_hash,))

    def get_link_by_alias(self, alias):
        if not alias:
            return None
        return self._one(
            "SELECT * FROM links WHERE alias=? COLLATE NOCASE", (alias,))

    def get_link_by_id(self, link_id):
        return self._one("SELECT * FROM links WHERE id=?", (link_id,))

    def alias_taken(self, alias) -> bool:
        return self.get_link_by_alias(alias) is not None

    def alias_shadows_token(self, alias) -> bool:
        """Alias tidak boleh sama dengan token link yang sudah ada:
        handle_token menyelesaikan alias lebih dulu, jadi alias seperti
        itu akan membajak link lama."""
        import hashlib
        return self.get_link(
            hashlib.sha256(alias.encode()).hexdigest()) is not None

    def parent_link(self, link):
        if link is None:
            return None
        parent_id = link["parent_link_id"]
        return self.get_link_by_id(parent_id) if parent_id else None

    def set_public(self, link_id, public: bool) -> bool:
        return self._run(
            "UPDATE links SET public=? WHERE id=? AND bound_user_id IS NULL",
            (1 if public else 0, link_id)).rowcount > 0

    def expiring_links(self, within_seconds, now=None, limit=100):
        now = now or int(time.time())
        return self._query(
            "SELECT * FROM links WHERE revoked=0 AND expiry_reminded=0 "
            "AND bound_user_id IS NULL "
            "AND expires_at IS NOT NULL AND expires_at>? AND expires_at<=? "
            "ORDER BY expires_at LIMIT ?",
            (now, now + within_seconds, limit))

    def mark_expiry_reminded(self, link_id):
        self._run("UPDATE links SET expiry_reminded=1 WHERE id=?", (link_id,))

    def link_items(self, link_id) -> list[sqlite3.Row]:
        return self._query(
            "SELECT * FROM link_items WHERE link_id=? ORDER BY message_id",
            (link_id,))

    def find_by_file_unique_id(self, file_unique_id, now=None):
        if not file_unique_id:
            return None
        return self._one(
            "SELECT l.* FROM links l JOIN link_items i ON i.link_id=l.id "
            "WHERE i.file_unique_id=? AND l.revoked=0 "
            "AND l.bound_user_id IS NULL "
            "AND (l.expires_at IS NULL OR l.expires_at>?) "
            "AND (l.price_stars IS NOT NULL OR l.max_downloads IS NULL "
            "OR l.quota_used<l.max_downloads) "
            "ORDER BY l.id DESC LIMIT 1",
            (file_unique_id, now or int(time.time())))

    def revoke(self, token_hash) -> bool:
        return self._run(
            "UPDATE links SET revoked=1 WHERE token_hash=? AND revoked=0",
            (token_hash,)).rowcount > 0

    def revoke_by_id(self, link_id) -> bool:
        return self._run(
            "UPDATE links SET revoked=1 WHERE id=? AND revoked=0",
            (link_id,)).rowcount > 0

    def revoke_cascade(self, link_id):
        """Cabut link + semua bound link pembelinya (termasuk bound legacy
        tanpa parent_link_id, lewat ledger purchases) dalam satu transaksi.
        Return (berhasil, [user_id pembeli terdampak])."""
        with self._lock:
            try:
                self.conn.execute("BEGIN IMMEDIATE")
                affected = [r[0] for r in self.conn.execute(
                    "SELECT DISTINCT bound_user_id FROM links WHERE "
                    "revoked=0 AND bound_user_id IS NOT NULL AND "
                    "(parent_link_id=? OR id IN (SELECT bound_link_id "
                    "FROM purchases WHERE link_id=? "
                    "AND bound_link_id IS NOT NULL))",
                    (link_id, link_id))]
                cur = self.conn.execute(
                    "UPDATE links SET revoked=1 WHERE id=? AND revoked=0",
                    (link_id,))
                changed = cur.rowcount > 0
                self.conn.execute(
                    "UPDATE links SET revoked=1 WHERE revoked=0 AND "
                    "(parent_link_id=? OR id IN (SELECT bound_link_id "
                    "FROM purchases WHERE link_id=? "
                    "AND bound_link_id IS NOT NULL))",
                    (link_id, link_id))
                self.conn.commit()
                return changed, (affected if changed else [])
            except Exception:
                self.conn.rollback()
                raise

    def extend_by_id(self, link_id, seconds: int, now=None) -> str:
        """'extended' | 'permanent' | 'missing'.

        Link permanen (expires_at NULL) TIDAK diubah menjadi kedaluwarsa.
        Link kedaluwarsa dihidupkan lagi dari sekarang.
        """
        if seconds is None or int(seconds) <= 0:
            raise ValueError("Durasi extend harus positif.")
        now = now if now is not None else int(time.time())
        with self._lock:
            try:
                self.conn.execute("BEGIN IMMEDIATE")
                row = self.conn.execute(
                    "SELECT * FROM links WHERE id=?",
                    (link_id,)).fetchone()
                if not row or row["revoked"]:
                    self.conn.rollback()
                    return "missing"
                if row["expires_at"] is None:
                    self.conn.rollback()
                    return "permanent"
                cur = self.conn.execute(
                    "UPDATE links SET expires_at=MAX(expires_at,?)+?, "
                    "expiry_reminded=0 WHERE id=? AND revoked=0",
                    (now, int(seconds), link_id))
                if cur.rowcount == 0:
                    self.conn.rollback()
                    return "missing"
                # Bound pembeli ikut diperpanjang bersama induknya.
                self.conn.execute(
                    "UPDATE links SET expires_at=MAX(expires_at,?)+?, "
                    "expiry_reminded=0 WHERE revoked=0 "
                    "AND expires_at IS NOT NULL AND (parent_link_id=? "
                    "OR id IN (SELECT bound_link_id FROM purchases "
                    "WHERE link_id=? AND bound_link_id IS NOT NULL))",
                    (now, int(seconds), link_id, link_id))
                self.conn.commit()
                return "extended"
            except Exception:
                self.conn.rollback()
                raise

    def extend(self, token_hash, seconds: int) -> str:
        row = self.get_link(token_hash)
        if not row:
            return "missing"
        return self.extend_by_id(row["id"], seconds)

    def recent_links(self, limit=10, created_by=None):
        sql = ("SELECT l.*, (SELECT COUNT(*) FROM link_items i "
               "WHERE i.link_id=l.id) AS items, "
               "(SELECT COUNT(DISTINCT user_id) FROM events e "
               "WHERE e.link_id=l.id) AS unique_users FROM links l "
               "WHERE l.bound_user_id IS NULL")
        params = []
        if created_by is not None:
            sql += " AND l.created_by=?"
            params.append(created_by)
        sql += " ORDER BY l.id DESC LIMIT ?"
        params.append(limit)
        return self._query(sql, params)

    def search(self, keyword: str, limit=10, created_by=None):
        pattern = f"%{_like_escape(keyword)}%"
        sql = (
            "SELECT l.id, l.downloads, l.expires_at, l.revoked, l.alias, "
            "l.label, l.category, l.public, l.price_stars, l.created_by, "
            "(SELECT i.caption FROM link_items i WHERE i.link_id=l.id "
            "AND i.caption LIKE ? ESCAPE '\\' ORDER BY i.message_id "
            "LIMIT 1) AS caption FROM links l "
            "WHERE l.bound_user_id IS NULL AND ("
            "l.label LIKE ? ESCAPE '\\' OR l.alias LIKE ? ESCAPE '\\' "
            "OR l.category LIKE ? ESCAPE '\\' OR l.tags LIKE ? ESCAPE '\\' "
            "OR EXISTS (SELECT 1 FROM link_items i WHERE i.link_id=l.id "
            "AND i.caption LIKE ? ESCAPE '\\'))")
        params = [pattern] * 6
        if created_by is not None:
            sql += " AND l.created_by=?"
            params.append(created_by)
        sql += " ORDER BY l.id DESC LIMIT ?"
        params.append(limit)
        return self._query(sql, params)

    def stats(self, now=None, created_by=None) -> dict:
        # created_by terisi: ringkasan link milik admin itu saja, tanpa
        # angka user/penjualan global (khusus owner).
        now = now or int(time.time())
        q = lambda s, p=(): self._one(s, p)[0]
        own = " AND created_by=?" if created_by is not None else ""
        own_p = (created_by,) if created_by is not None else ()
        return {
            "users": q("SELECT COUNT(*) FROM users"),
            "banned": q("SELECT COUNT(*) FROM users WHERE banned=1"),
            "blocked": q("SELECT COUNT(*) FROM users WHERE blocked=1"),
            # downloads = siklus pengiriman yang mengantar >=1 file,
            # dihitung di link non-bound (bound mengkredit induknya).
            "links": q(
                "SELECT COUNT(*) FROM links WHERE revoked=0 "
                "AND bound_user_id IS NULL "
                "AND (expires_at IS NULL OR expires_at>?) "
                "AND (price_stars IS NOT NULL OR max_downloads IS NULL "
                "OR quota_used<max_downloads)" + own,
                (now,) + own_p),
            "links_total": q("SELECT COUNT(*) FROM links "
                             "WHERE bound_user_id IS NULL" + own, own_p),
            "bound_links": q("SELECT COUNT(*) FROM links "
                             "WHERE bound_user_id IS NOT NULL" + own,
                             own_p),
            "downloads": q("SELECT COALESCE(SUM(downloads),0) FROM links "
                           "WHERE bound_user_id IS NULL" + own, own_p),
            "files": q("SELECT COUNT(*) FROM link_items i JOIN links l "
                       "ON l.id=i.link_id WHERE l.bound_user_id IS NULL"
                       + (" AND l.created_by=?" if own else ""), own_p),
        }
