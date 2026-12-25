"""Katalog publik dan ekspor/backup database.

Mixin ini berbagi self.conn dan self._lock milik DB;
semua penulisan tetap lewat _run yang rollback saat exception.
"""
from __future__ import annotations

import os
import sqlite3
import time

from .schema import _like_escape


class CatalogMixin:
    # katalog -------------------------------------------------------------
    # Publik HANYA bila public=1 eksplisit; kategori/tag murni metadata.
    # Link kuota-habis, kedaluwarsa, dicabut, dan link pribadi pembeli
    # tidak pernah tampil.

    _CATALOG_WHERE = ("revoked=0 AND bound_user_id IS NULL AND public=1 "
                      "AND (expires_at IS NULL OR expires_at>?) "
                      # Link berbayar: --max adalah kuota per pembeli
                      # (di bound link), bukan kuota induk — counter
                      # induk tidak boleh menyembunyikannya dari katalog.
                      "AND (price_stars IS NOT NULL "
                      "OR max_downloads IS NULL "
                      "OR quota_used<max_downloads)")

    def catalog_eligible(self, link, now=None) -> bool:
        if not link:
            return False
        now = now or int(time.time())
        return bool(
            link["public"] and not link["revoked"]
            and link["bound_user_id"] is None
            and (link["expires_at"] is None or link["expires_at"] > now)
            and (link["price_stars"] is not None
                 or link["max_downloads"] is None
                 or link["quota_used"] < link["max_downloads"]))

    def catalog_categories(self, now=None):
        # Kategori bernama "Umum" TIDAK menyatu dengan tanpa-kategori:
        # kolom general membedakannya.
        return self._query(
            f"SELECT COALESCE(MIN(category),'Umum') AS name, COUNT(*) AS n, "
            f"(category IS NULL) AS general FROM links "
            f"WHERE {self._CATALOG_WHERE} "
            f"GROUP BY (category IS NULL), LOWER(category) "
            f"ORDER BY n DESC, name",
            (now if now is not None else int(time.time()),))

    def _catalog_filter(self, category, general, keyword, now):
        sql = f"SELECT * FROM links WHERE {self._CATALOG_WHERE}"
        params = [now if now is not None else int(time.time())]
        if general:
            sql += " AND category IS NULL"
        elif category:
            sql += " AND LOWER(category)=LOWER(?)"
            params.append(category)
        if keyword:
            pattern = f"%{_like_escape(keyword)}%"
            sql += (" AND (label LIKE ? ESCAPE '\\' OR alias LIKE ? "
                    "ESCAPE '\\' OR category LIKE ? ESCAPE '\\' "
                    "OR EXISTS (SELECT 1 FROM link_items i "
                    "WHERE i.link_id=links.id AND i.caption LIKE ? "
                    "ESCAPE '\\') "
                    "OR (',' || LOWER(COALESCE(tags,'')) || ',') "
                    "LIKE ? ESCAPE '\\')")
            params += [pattern] * 4
            params.append(f"%,{_like_escape(keyword.lower())},%")
        return sql, params

    def catalog_links(self, category=None, keyword=None, limit=20, offset=0,
                      now=None, general=False):
        sql, params = self._catalog_filter(category, general, keyword, now)
        sql += " ORDER BY downloads DESC, id DESC LIMIT ? OFFSET ?"
        params += [limit, offset]
        return self._query(sql, params)

    def catalog_count(self, category=None, keyword=None, now=None,
                      general=False) -> int:
        sql, params = self._catalog_filter(category, general, keyword, now)
        sql = sql.replace("SELECT *", "SELECT COUNT(*)", 1)
        return self._one(sql, params)[0]

    def catalog_export_page(self, after_id=0, limit=1000, now=None):
        """Keyset pagination untuk export: stabil walau downloads
        berubah di tengah ekspor."""
        return self._query(
            f"SELECT * FROM links WHERE {self._CATALOG_WHERE} "
            f"AND id>? ORDER BY id LIMIT ?",
            (now if now is not None else int(time.time()), after_id,
             limit))

    def backup_to(self, dest: str):
        """VACUUM INTO lewat koneksi terpisah read-only: lock utama
        tidak dipegang selama backup, bot tidak beku."""
        if self.path == ":memory:":
            with self._lock:
                self.conn.rollback()
                self.conn.execute("VACUUM INTO ?", (dest,))
        else:
            uri = "file:" + self.path.replace("?", "%3f") + "?mode=ro"
            conn = sqlite3.connect(uri, uri=True, timeout=30)
            try:
                conn.execute("PRAGMA busy_timeout=30000")
                conn.execute("VACUUM INTO ?", (dest,))
            finally:
                conn.close()
        try:
            os.chmod(dest, 0o600)
        except OSError:
            pass
