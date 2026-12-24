"""SQLite storage (stdlib only — no external database needed to deploy).

Tables: users, links, link_items, deliveries (persistent auto-delete),
events (per-link analytics).
"""
from __future__ import annotations

import os
import sqlite3
import threading
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  user_id INTEGER PRIMARY KEY, username TEXT, first_name TEXT,
  banned INTEGER NOT NULL DEFAULT 0, joined_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS links(
  id INTEGER PRIMARY KEY AUTOINCREMENT, token_hash TEXT UNIQUE NOT NULL,
  created_by INTEGER NOT NULL, created_at INTEGER NOT NULL,
  expires_at INTEGER, max_downloads INTEGER, downloads INTEGER NOT NULL DEFAULT 0,
  password_hash TEXT, revoked INTEGER NOT NULL DEFAULT 0, label TEXT);
CREATE TABLE IF NOT EXISTS link_items(
  link_id INTEGER NOT NULL REFERENCES links(id) ON DELETE CASCADE,
  message_id INTEGER NOT NULL, file_unique_id TEXT, caption TEXT,
  PRIMARY KEY(link_id, message_id));
CREATE TABLE IF NOT EXISTS deliveries(
  chat_id INTEGER NOT NULL, message_id INTEGER NOT NULL, delete_at INTEGER NOT NULL,
  PRIMARY KEY(chat_id, message_id));
CREATE TABLE IF NOT EXISTS events(
  link_id INTEGER NOT NULL, user_id INTEGER NOT NULL, at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS force_sub_passes(
  user_id INTEGER PRIMARY KEY, channels TEXT NOT NULL,
  passed_at INTEGER NOT NULL, valid_until INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS purchases(
  id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,
  link_id INTEGER, stars INTEGER NOT NULL, charge_id TEXT UNIQUE,
  at INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS idx_items_unique ON link_items(file_unique_id);
CREATE INDEX IF NOT EXISTS idx_deliveries_due ON deliveries(delete_at);
"""


class DB:
    def __init__(self, path: str):
        if path != ":memory:":
            os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        self._lock = threading.Lock()
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA busy_timeout=5000")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.executescript(SCHEMA)
        # Migrasi ringan untuk database lama (kolom baru Fase 1).
        cols = {r[1] for r in self.conn.execute("PRAGMA table_info(links)")}
        if "alias" not in cols:
            self.conn.execute("ALTER TABLE links ADD COLUMN alias TEXT")
        if "public" not in cols:
            self.conn.execute(
                "ALTER TABLE links ADD COLUMN public INTEGER NOT NULL DEFAULT 0")
        if "category" not in cols:
            self.conn.execute("ALTER TABLE links ADD COLUMN category TEXT")
        if "tags" not in cols:
            self.conn.execute("ALTER TABLE links ADD COLUMN tags TEXT")
        if "price_stars" not in cols:
            self.conn.execute("ALTER TABLE links ADD COLUMN price_stars INTEGER")
        if "bound_user_id" not in cols:
            self.conn.execute("ALTER TABLE links ADD COLUMN bound_user_id INTEGER")
        ucols = {r[1] for r in self.conn.execute("PRAGMA table_info(users)")}
        if "blocked" not in ucols:
            self.conn.execute(
                "ALTER TABLE users ADD COLUMN blocked INTEGER NOT NULL DEFAULT 0")
        if "premium_until" not in ucols:
            self.conn.execute("ALTER TABLE users ADD COLUMN premium_until INTEGER")
        if "expiry_reminded" not in cols:
            self.conn.execute(
                "ALTER TABLE links ADD COLUMN expiry_reminded INTEGER NOT NULL DEFAULT 0")
        pcols = {r[1] for r in self.conn.execute("PRAGMA table_info(purchases)")}
        if "fulfilled" not in pcols:
            self.conn.execute(
                "ALTER TABLE purchases ADD COLUMN fulfilled INTEGER NOT NULL DEFAULT 0")
        self.conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_links_alias "
            "ON links(alias COLLATE NOCASE)")
        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_events_link ON events(link_id)")
        self.conn.commit()

    def _run(self, sql, params=()):
        with self._lock:
            cur = self.conn.execute(sql, params)
            self.conn.commit()
            return cur

    # users -------------------------------------------------------------
    def upsert_user(self, user_id, username, first_name):
        self._run(
            "INSERT INTO users(user_id,username,first_name,banned,joined_at) VALUES(?,?,?,0,?) "
            "ON CONFLICT(user_id) DO UPDATE SET username=excluded.username,"
            " first_name=excluded.first_name",
            (user_id, username, first_name, int(time.time())),
        )

    def is_banned(self, user_id) -> bool:
        row = self.conn.execute(
            "SELECT banned FROM users WHERE user_id=?", (user_id,)).fetchone()
        return bool(row and row["banned"])

    def set_banned(self, user_id, banned: bool):
        self._run("INSERT INTO users(user_id,banned,joined_at) VALUES(?,?,?) "
                  "ON CONFLICT(user_id) DO UPDATE SET banned=excluded.banned",
                  (user_id, int(banned), int(time.time())))

    def remove_user(self, user_id):
        # Jangan hapus baris: premium_until & catatan ban harus bertahan.
        self._run("UPDATE users SET blocked=1 WHERE user_id=?", (user_id,))

    def mark_unblocked(self, user_id):
        self._run("UPDATE users SET blocked=0 WHERE user_id=?", (user_id,))

    def all_user_ids(self) -> list[int]:
        return [r[0] for r in self.conn.execute(
            "SELECT user_id FROM users WHERE banned=0 AND blocked=0")]

    def user_count(self) -> int:
        return self.conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]

    # links -------------------------------------------------------------
    def create_link(self, token_hash, created_by, items, expires_at=None,
                    max_downloads=None, password_hash=None, label=None,
                    alias=None, price_stars=None, bound_user_id=None,
                    category=None, tags=None, public=False) -> int:
        cur = self._run(
            "INSERT INTO links(token_hash,created_by,created_at,expires_at,"
            "max_downloads,password_hash,label,alias,price_stars,bound_user_id,"
            "category,tags,public) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (token_hash, created_by, int(time.time()), expires_at,
             max_downloads, password_hash, label, alias, price_stars,
             bound_user_id, category, tags, 1 if public else 0))
        link_id = cur.lastrowid
        with self._lock:
            try:
                self.conn.executemany(
                    "INSERT OR IGNORE INTO link_items VALUES(?,?,?,?)",
                    [(link_id, m, u, c) for (m, u, c) in items])
                self.conn.commit()
            except Exception:
                self.conn.rollback()
                self.conn.execute("DELETE FROM links WHERE id=?", (link_id,))
                self.conn.commit()
                raise
        return link_id

    def get_link(self, token_hash):
        return self.conn.execute(
            "SELECT * FROM links WHERE token_hash=?", (token_hash,)).fetchone()

    def get_link_by_alias(self, alias):
        if not alias:
            return None
        return self.conn.execute(
            "SELECT * FROM links WHERE alias=? COLLATE NOCASE", (alias,)).fetchone()

    def alias_taken(self, alias) -> bool:
        return self.get_link_by_alias(alias) is not None

    def expiring_links(self, within_seconds, now=None):
        now = now or int(time.time())
        return self.conn.execute(
            "SELECT * FROM links WHERE revoked=0 AND expiry_reminded=0 "
            "AND expires_at IS NOT NULL AND expires_at>? AND expires_at<=?",
            (now, now + within_seconds)).fetchall()

    def mark_expiry_reminded(self, link_id):
        self._run("UPDATE links SET expiry_reminded=1 WHERE id=?", (link_id,))

    # force-subscribe passes (mode balanced/loose) ----------------------
    def get_force_sub_pass(self, user_id):
        return self.conn.execute(
            "SELECT * FROM force_sub_passes WHERE user_id=?", (user_id,)).fetchone()

    def set_force_sub_pass(self, user_id, channels, valid_until):
        joined = ",".join(str(c) for c in channels)
        row = self.get_force_sub_pass(user_id)
        # Assignment sama: passed_at (awal assignment) dipertahankan supaya
        # rotasi akhirnya tetap mengenai pengguna lama setelah lock_days.
        passed_at = row["passed_at"] if row and row["channels"] == joined \
            else int(time.time())
        self._run(
            "INSERT OR REPLACE INTO force_sub_passes VALUES(?,?,?,?)",
            (user_id, joined, passed_at, int(valid_until)))

    def clear_force_sub_pass(self, user_id):
        self._run("DELETE FROM force_sub_passes WHERE user_id=?", (user_id,))

    def link_items(self, link_id) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM link_items WHERE link_id=? ORDER BY message_id",
            (link_id,)).fetchall()

    def find_by_file_unique_id(self, file_unique_id):
        if not file_unique_id:
            return None
        return self.conn.execute(
            "SELECT l.* FROM links l JOIN link_items i ON i.link_id=l.id "
            "WHERE i.file_unique_id=? AND l.revoked=0 AND l.bound_user_id IS NULL ""AND (l.expires_at IS NULL OR l.expires_at>strftime('%s','now')) ""AND (l.max_downloads IS NULL OR l.downloads<l.max_downloads) ""ORDER BY l.id DESC LIMIT 1",
            (file_unique_id,)).fetchone()

    def reserve_download(self, link_id) -> bool:
        """Reservasi kuota atomik: True bila slot berhasil diambil."""
        return self._run(
            "UPDATE links SET downloads=downloads+1 WHERE id=? AND revoked=0 "
            "AND (max_downloads IS NULL OR downloads<max_downloads)",
            (link_id,)).rowcount > 0

    def release_download(self, link_id):
        self._run("UPDATE links SET downloads=MAX(downloads-1,0) WHERE id=?",
                  (link_id,))

    def record_download(self, link_id, user_id):
        self._run("INSERT INTO events VALUES(?,?,?)",
                  (link_id, user_id, int(time.time())))

    def revoke(self, token_hash) -> bool:
        return self._run(
            "UPDATE links SET revoked=1 WHERE token_hash=? AND revoked=0",
            (token_hash,)).rowcount > 0

    def revoke_by_id(self, link_id) -> bool:
        return self._run(
            "UPDATE links SET revoked=1 WHERE id=? AND revoked=0",
            (link_id,)).rowcount > 0

    def extend_by_id(self, link_id, seconds: int) -> bool:
        now = int(time.time())
        return self._run(
            "UPDATE links SET expires_at=MAX(COALESCE(expires_at,?),?)+?, "
            "expiry_reminded=0 WHERE id=? AND revoked=0",
            (now, now, seconds, link_id)).rowcount > 0

    def extend(self, token_hash, seconds: int) -> bool:
        now = int(time.time())
        return self._run(
            "UPDATE links SET expires_at=MAX(COALESCE(expires_at,?),?)+?, expiry_reminded=0 "
            "WHERE token_hash=? AND revoked=0",
            (now, now, seconds, token_hash)).rowcount > 0

    def recent_links(self, limit=10):
        return self.conn.execute(
            "SELECT l.*, (SELECT COUNT(*) FROM link_items i WHERE i.link_id=l.id) "
            "AS items, (SELECT COUNT(DISTINCT user_id) FROM events e "
            "WHERE e.link_id=l.id) AS unique_users FROM links l "
            "ORDER BY l.id DESC LIMIT ?", (limit,)).fetchall()

    def search(self, keyword: str, limit=10):
        return self.conn.execute(
            "SELECT DISTINCT l.id, l.downloads, l.expires_at, i.caption "
            "FROM links l JOIN link_items i ON i.link_id=l.id "
            "WHERE l.revoked=0 AND i.caption LIKE ? ORDER BY l.id DESC LIMIT ?",
            (f"%{keyword}%", limit)).fetchall()

    def stats(self) -> dict:
        q = lambda s: self.conn.execute(s).fetchone()[0]
        return {
            "users": q("SELECT COUNT(*) FROM users"),
            "links": q("SELECT COUNT(*) FROM links WHERE revoked=0"),
            "downloads": q("SELECT COALESCE(SUM(downloads),0) FROM links"),
            "files": q("SELECT COUNT(*) FROM link_items"),
        }

    # premium & purchases (Fase 2: Toko) --------------------------------
    def premium_until(self, user_id):
        row = self.conn.execute(
            "SELECT premium_until FROM users WHERE user_id=?", (user_id,)).fetchone()
        return row[0] if row else None

    def is_premium(self, user_id, now=None) -> bool:
        until = self.premium_until(user_id)
        return bool(until and until > (now or int(time.time())))

    def grant_premium(self, user_id, days: int) -> int:
        now = int(time.time())
        until = max(now, self.premium_until(user_id) or now) + days * 86400
        self._run("INSERT INTO users(user_id,banned,joined_at,premium_until) "
                  "VALUES(?,0,?,?) ON CONFLICT(user_id) DO UPDATE SET "
                  "premium_until=excluded.premium_until", (user_id, now, until))
        return until

    def record_purchase(self, user_id, link_id, stars, charge_id) -> str:
        """'new' | 'pending' (sudah tercatat, belum terpenuhi) | 'done'."""
        import sqlite3 as _sq
        try:
            self._run("INSERT INTO purchases(user_id,link_id,stars,charge_id,at) "
                      "VALUES(?,?,?,?,?)",
                      (user_id, link_id, stars, charge_id, int(time.time())))
            return "new"
        except _sq.IntegrityError:
            row = self.conn.execute(
                "SELECT fulfilled FROM purchases WHERE charge_id=?",
                (charge_id,)).fetchone()
            return "done" if row and row["fulfilled"] else "pending"

    def mark_fulfilled(self, charge_id):
        self._run("UPDATE purchases SET fulfilled=1 WHERE charge_id=?",
                  (charge_id,))

    def has_purchased(self, user_id, link_id) -> bool:
        return self.conn.execute(
            "SELECT 1 FROM purchases WHERE user_id=? AND link_id=?",
            (user_id, link_id)).fetchone() is not None

    def sales_stats(self) -> dict:
        q = lambda s: self.conn.execute(s).fetchone()[0]
        return {"purchases": q("SELECT COUNT(*) FROM purchases"),
                "stars": q("SELECT COALESCE(SUM(stars),0) FROM purchases"),
                "premium_users": q(
                    "SELECT COUNT(*) FROM users WHERE premium_until>?".replace(
                        "?", str(int(time.time()))))}

    # katalog (Fase 3) ---------------------------------------------------
    _CATALOG_WHERE = ("revoked=0 AND bound_user_id IS NULL "
                      "AND (public=1 OR category IS NOT NULL) "
                      "AND (expires_at IS NULL OR expires_at>?)")

    def catalog_categories(self):
        return self.conn.execute(
            f"SELECT COALESCE(category,'Umum') AS name, COUNT(*) AS n FROM links "
            f"WHERE {self._CATALOG_WHERE} GROUP BY name ORDER BY n DESC",
            (int(time.time()),)).fetchall()

    def catalog_links(self, category=None, keyword=None, limit=20):
        sql = (f"SELECT * FROM links WHERE {self._CATALOG_WHERE}")
        params = [int(time.time())]
        if category:
            sql += " AND COALESCE(category,'Umum')=? COLLATE NOCASE"
            params.append(category)
        if keyword:
            sql += (" AND (label LIKE ? OR alias LIKE ? OR category LIKE ? "
                    "OR tags LIKE ?)")
            params += [f"%{keyword}%"] * 4
        sql += " ORDER BY downloads DESC, id DESC LIMIT ?"
        params.append(limit)
        return self.conn.execute(sql, params).fetchall()

    def get_link_by_id(self, link_id):
        return self.conn.execute("SELECT * FROM links WHERE id=?",
                                 (link_id,)).fetchone()

    def backup_to(self, dest: str):
        with self._lock:
            self.conn.execute("VACUUM INTO ?", (dest,))

    # deliveries (persistent auto-delete) -------------------------------
    def schedule_delete(self, chat_id, message_id, delete_at):
        self._run("INSERT OR REPLACE INTO deliveries VALUES(?,?,?)",
                  (chat_id, message_id, delete_at))

    def due_deliveries(self, now=None):
        return self.conn.execute(
            "SELECT * FROM deliveries WHERE delete_at<=?",
            (now or int(time.time()),)).fetchall()

    def clear_delivery(self, chat_id, message_id):
        self._run("DELETE FROM deliveries WHERE chat_id=? AND message_id=?",
                  (chat_id, message_id))
