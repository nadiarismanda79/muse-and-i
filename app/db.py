"""SQLite storage (stdlib only — no external database needed to deploy).

Skema berversi (tabel meta). Database lama dari fase mana pun dimigrasi di
tempat saat start; migrasi satu-kali yang mengubah perilaku (link
berkategori lama menjadi public=1) hanya jalan saat naik versi, bukan
setiap restart.

Semua penulisan lewat _run/_txn yang rollback saat exception — transaksi
menggantung tidak boleh meracuni operasi berikutnya (dulu /backup gagal
setelah error DB apa pun).
"""
from __future__ import annotations

import os
import sqlite3
import threading
import time

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None

SCHEMA_VERSION = 2

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS users(
  user_id INTEGER PRIMARY KEY, username TEXT, first_name TEXT,
  banned INTEGER NOT NULL DEFAULT 0, joined_at INTEGER NOT NULL,
  blocked INTEGER NOT NULL DEFAULT 0, premium_until INTEGER);
CREATE TABLE IF NOT EXISTS links(
  id INTEGER PRIMARY KEY AUTOINCREMENT, token_hash TEXT UNIQUE NOT NULL,
  created_by INTEGER NOT NULL, created_at INTEGER NOT NULL,
  expires_at INTEGER, max_downloads INTEGER, downloads INTEGER NOT NULL DEFAULT 0,
  password_hash TEXT, revoked INTEGER NOT NULL DEFAULT 0, label TEXT,
  alias TEXT, public INTEGER NOT NULL DEFAULT 0, category TEXT, tags TEXT,
  price_stars INTEGER, bound_user_id INTEGER,
  expiry_reminded INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS link_items(
  link_id INTEGER NOT NULL REFERENCES links(id) ON DELETE CASCADE,
  message_id INTEGER NOT NULL, file_unique_id TEXT, caption TEXT,
  PRIMARY KEY(link_id, message_id));
CREATE TABLE IF NOT EXISTS deliveries(
  chat_id INTEGER NOT NULL, message_id INTEGER NOT NULL, delete_at INTEGER NOT NULL,
  attempts INTEGER NOT NULL DEFAULT 0, next_try INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY(chat_id, message_id));
CREATE TABLE IF NOT EXISTS events(
  link_id INTEGER NOT NULL, user_id INTEGER NOT NULL, at INTEGER NOT NULL,
  partial INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS force_sub_passes(
  user_id INTEGER PRIMARY KEY, channels TEXT NOT NULL,
  passed_at INTEGER NOT NULL, valid_until INTEGER NOT NULL,
  recheck_until INTEGER, assignment_until INTEGER, fixed_channels TEXT);
CREATE TABLE IF NOT EXISTS purchases(
  id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,
  link_id INTEGER, stars INTEGER NOT NULL, charge_id TEXT UNIQUE,
  at INTEGER NOT NULL, fulfilled INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'pending', bound_link_id INTEGER,
  premium_until_after INTEGER, premium_days INTEGER,
  currency TEXT, payload TEXT, provider_charge_id TEXT, note TEXT);
CREATE TABLE IF NOT EXISTS broadcasts(
  id INTEGER PRIMARY KEY AUTOINCREMENT, created_by INTEGER NOT NULL,
  kind TEXT NOT NULL, text TEXT, source_chat_id INTEGER,
  source_message_id INTEGER, created_at INTEGER NOT NULL, done_at INTEGER,
  progress_chat_id INTEGER, progress_message_id INTEGER);
CREATE TABLE IF NOT EXISTS broadcast_recipients(
  broadcast_id INTEGER NOT NULL REFERENCES broadcasts(id) ON DELETE CASCADE,
  user_id INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
  attempts INTEGER NOT NULL DEFAULT 0, next_try INTEGER NOT NULL DEFAULT 0,
  last_error TEXT, PRIMARY KEY(broadcast_id, user_id));
"""

# Kolom yang mungkin belum ada di database lama: (tabel, kolom, definisi)
_MIGRATION_COLUMNS = [
    ("users", "blocked", "INTEGER NOT NULL DEFAULT 0"),
    ("users", "premium_until", "INTEGER"),
    ("links", "alias", "TEXT"),
    ("links", "public", "INTEGER NOT NULL DEFAULT 0"),
    ("links", "category", "TEXT"),
    ("links", "tags", "TEXT"),
    ("links", "price_stars", "INTEGER"),
    ("links", "bound_user_id", "INTEGER"),
    ("links", "expiry_reminded", "INTEGER NOT NULL DEFAULT 0"),
    ("deliveries", "attempts", "INTEGER NOT NULL DEFAULT 0"),
    ("deliveries", "next_try", "INTEGER NOT NULL DEFAULT 0"),
    ("events", "partial", "INTEGER NOT NULL DEFAULT 0"),
    ("force_sub_passes", "recheck_until", "INTEGER"),
    ("force_sub_passes", "assignment_until", "INTEGER"),
    ("force_sub_passes", "fixed_channels", "TEXT"),
    ("purchases", "fulfilled", "INTEGER NOT NULL DEFAULT 0"),
    ("purchases", "status", "TEXT NOT NULL DEFAULT 'pending'"),
    ("purchases", "bound_link_id", "INTEGER"),
    ("purchases", "premium_until_after", "INTEGER"),
    ("purchases", "premium_days", "INTEGER"),
    ("purchases", "currency", "TEXT"),
    ("purchases", "payload", "TEXT"),
    ("purchases", "provider_charge_id", "TEXT"),
    ("purchases", "note", "TEXT"),
]

_INDEXES = """
CREATE INDEX IF NOT EXISTS idx_items_unique ON link_items(file_unique_id);
CREATE INDEX IF NOT EXISTS idx_deliveries_due ON deliveries(delete_at, next_try);
CREATE INDEX IF NOT EXISTS idx_events_link ON events(link_id);
CREATE INDEX IF NOT EXISTS idx_events_at ON events(at);
CREATE INDEX IF NOT EXISTS idx_links_expires ON links(expires_at);
CREATE INDEX IF NOT EXISTS idx_links_public ON links(public, category);
CREATE INDEX IF NOT EXISTS idx_purchases_user_link ON purchases(user_id, link_id);
CREATE INDEX IF NOT EXISTS idx_broadcast_due
  ON broadcast_recipients(status, next_try);
"""


def _like_escape(keyword: str) -> str:
    return (keyword.replace("\\", "\\\\").replace("%", "\\%")
            .replace("_", "\\_"))


def normalize_category(category):
    if category is None:
        return None
    category = " ".join(str(category).split()).strip()
    return category or None


def normalize_tags(tags):
    if not tags:
        return None
    seen = []
    for tag in str(tags).replace(";", ",").split(","):
        tag = tag.strip().lstrip("#").lower()
        if tag and tag not in seen:
            seen.append(tag)
    return ",".join(seen) or None


class DB:
    def __init__(self, path: str, force_sub_lock_days: int = 30):
        self.path = path
        self._lock = threading.RLock()
        self._lock_fd = None
        if path != ":memory:":
            parent = os.path.dirname(path) or "."
            os.makedirs(parent, exist_ok=True)
            self._acquire_instance_lock(path)
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA busy_timeout=5000")
        self.conn.execute("PRAGMA foreign_keys=ON")
        # FULL: transaksi pembayaran tidak hilang saat listrik mati.
        self.conn.execute("PRAGMA synchronous=FULL")
        self._migrate(force_sub_lock_days)
        if path != ":memory:":
            for suffix in ("", "-wal", "-shm"):
                try:
                    os.chmod(path + suffix, 0o600)
                except OSError:
                    pass

    # -- infrastruktur ---------------------------------------------------
    def _acquire_instance_lock(self, path: str):
        """Satu instance saja per database; instance kedua ditolak jelas."""
        if fcntl is None:
            return
        fd = os.open(path + ".lock", os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            raise RuntimeError(
                f"Database {path} sedang dipakai instance bot lain. "
                "Jalankan SATU instance saja (matikan yang lain dulu) — "
                "dua instance dengan token sama menyebabkan kiriman ganda "
                "dan pembayaran balapan.")
        self._lock_fd = fd

    def close(self):
        with self._lock:
            try:
                self.conn.close()
            finally:
                if self._lock_fd is not None:
                    os.close(self._lock_fd)
                    self._lock_fd = None

    def _migrate(self, force_sub_lock_days: int):
        had_links = self.conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='links'"
        ).fetchone() is not None
        self.conn.executescript(SCHEMA)
        for table, column, definition in _MIGRATION_COLUMNS:
            cols = {r[1] for r in self.conn.execute(f"PRAGMA table_info({table})")}
            if column not in cols:
                self.conn.execute(
                    f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
        row = self.conn.execute(
            "SELECT value FROM meta WHERE key='schema_version'").fetchone()
        version = int(row[0]) if row else (1 if had_links else SCHEMA_VERSION)
        if version < 2:
            # Keputusan katalog baru: publikasi hanya via --public eksplisit.
            # Link berkategori dari sebelum aturan ini sudah terlanjur tampil
            # di katalog, jadi dipertahankan tampil (public=1) satu kali ini.
            self.conn.execute(
                "UPDATE links SET public=1 WHERE category IS NOT NULL "
                "AND bound_user_id IS NULL")
            # Pass force-sub lama: valid_until = masa cek-ulang; assignment
            # rotasi berlaku lock_days sejak pertama lolos.
            self.conn.execute(
                "UPDATE force_sub_passes SET recheck_until=valid_until, "
                "assignment_until=passed_at + ? WHERE recheck_until IS NULL",
                (int(force_sub_lock_days) * 86400,))
            # Pembelian lama yang sudah fulfilled -> status fulfilled.
            self.conn.execute(
                "UPDATE purchases SET status='fulfilled' WHERE fulfilled=1")
        # Alias duplikat beda kapital dari era sebelum unique index:
        # gagal dengan petunjuk jelas, bukan crash-loop misterius.
        dupes = self.conn.execute(
            "SELECT lower(alias) AS a, COUNT(*) AS n FROM links "
            "WHERE alias IS NOT NULL GROUP BY a HAVING n > 1").fetchall()
        if dupes:
            names = ", ".join(r["a"] for r in dupes)
            raise RuntimeError(
                f"Database lama punya alias duplikat (beda kapital): {names}. "
                "Perbaiki manual: buka database dengan sqlite3, sisakan satu "
                "link per alias (UPDATE links SET alias=NULL WHERE id=... "
                "untuk duplikatnya), lalu jalankan bot lagi.")
        self.conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_links_alias "
            "ON links(alias COLLATE NOCASE)")
        self.conn.executescript(_INDEXES)
        self.conn.execute(
            "INSERT INTO meta(key,value) VALUES('schema_version',?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (str(SCHEMA_VERSION),))
        self.conn.commit()

    def _run(self, sql, params=()):
        with self._lock:
            try:
                cur = self.conn.execute(sql, params)
                self.conn.commit()
                return cur
            except Exception:
                self.conn.rollback()
                raise

    def _query(self, sql, params=()):
        with self._lock:
            return self.conn.execute(sql, params).fetchall()

    def _one(self, sql, params=()):
        with self._lock:
            return self.conn.execute(sql, params).fetchone()

    # users -------------------------------------------------------------
    def upsert_user(self, user_id, username, first_name):
        # Interaksi apa pun dari user = dia sudah unblock bot.
        self._run(
            "INSERT INTO users(user_id,username,first_name,banned,joined_at) "
            "VALUES(?,?,?,0,?) ON CONFLICT(user_id) DO UPDATE SET "
            "username=excluded.username, first_name=excluded.first_name, "
            "blocked=0",
            (user_id, username, first_name, int(time.time())))

    def is_banned(self, user_id) -> bool:
        row = self._one("SELECT banned FROM users WHERE user_id=?", (user_id,))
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
        return [r[0] for r in self._query(
            "SELECT user_id FROM users WHERE banned=0 AND blocked=0")]

    def user_count(self) -> int:
        return self._one("SELECT COUNT(*) FROM users")[0]

    # links -------------------------------------------------------------
    def create_link(self, token_hash, created_by, items, expires_at=None,
                    max_downloads=None, password_hash=None, label=None,
                    alias=None, price_stars=None, bound_user_id=None,
                    category=None, tags=None, public=False) -> int:
        """Link + item dalam SATU transaksi: tidak ada link yatim."""
        with self._lock:
            try:
                self.conn.execute("BEGIN IMMEDIATE")
                cur = self.conn.execute(
                    "INSERT INTO links(token_hash,created_by,created_at,"
                    "expires_at,max_downloads,password_hash,label,alias,"
                    "price_stars,bound_user_id,category,tags,public) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (token_hash, created_by, int(time.time()), expires_at,
                     max_downloads, password_hash, label, alias, price_stars,
                     bound_user_id, normalize_category(category),
                     normalize_tags(tags), 1 if public else 0))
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

    def set_public(self, link_id, public: bool) -> bool:
        return self._run(
            "UPDATE links SET public=? WHERE id=? AND bound_user_id IS NULL",
            (1 if public else 0, link_id)).rowcount > 0

    def expiring_links(self, within_seconds, now=None, limit=100):
        now = now or int(time.time())
        return self._query(
            "SELECT * FROM links WHERE revoked=0 AND expiry_reminded=0 "
            "AND expires_at IS NOT NULL AND expires_at>? AND expires_at<=? "
            "ORDER BY expires_at LIMIT ?",
            (now, now + within_seconds, limit))

    def mark_expiry_reminded(self, link_id):
        self._run("UPDATE links SET expiry_reminded=1 WHERE id=?", (link_id,))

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
            "AND (l.max_downloads IS NULL OR l.downloads<l.max_downloads) "
            "ORDER BY l.id DESC LIMIT 1",
            (file_unique_id, now or int(time.time())))

    def reserve_download(self, link_id, now=None) -> bool:
        """Reservasi kuota atomik, sekaligus menolak link kedaluwarsa."""
        return self._run(
            "UPDATE links SET downloads=downloads+1 WHERE id=? AND revoked=0 "
            "AND (expires_at IS NULL OR expires_at>?) "
            "AND (max_downloads IS NULL OR downloads<max_downloads)",
            (link_id, now or int(time.time()))).rowcount > 0

    def release_download(self, link_id):
        self._run("UPDATE links SET downloads=MAX(downloads-1,0) WHERE id=?",
                  (link_id,))

    def record_download(self, link_id, user_id, partial=False):
        self._run("INSERT INTO events(link_id,user_id,at,partial) "
                  "VALUES(?,?,?,?)",
                  (link_id, user_id, int(time.time()), 1 if partial else 0))

    def prune_events(self, retention_days: int, now=None) -> int:
        if retention_days <= 0:
            return 0
        cutoff = (now or int(time.time())) - retention_days * 86400
        return self._run("DELETE FROM events WHERE at<?", (cutoff,)).rowcount

    def revoke(self, token_hash) -> bool:
        return self._run(
            "UPDATE links SET revoked=1 WHERE token_hash=? AND revoked=0",
            (token_hash,)).rowcount > 0

    def revoke_by_id(self, link_id) -> bool:
        return self._run(
            "UPDATE links SET revoked=1 WHERE id=? AND revoked=0",
            (link_id,)).rowcount > 0

    def extend_by_id(self, link_id, seconds: int, now=None) -> str:
        """'extended' | 'permanent' | 'missing'.

        Link permanen (expires_at NULL) TIDAK diubah menjadi kedaluwarsa.
        Link kedaluwarsa dihidupkan lagi dari sekarang.
        """
        now = now or int(time.time())
        row = self.get_link_by_id(link_id)
        if not row or row["revoked"]:
            return "missing"
        if row["expires_at"] is None:
            return "permanent"
        self._run(
            "UPDATE links SET expires_at=MAX(expires_at,?)+?, "
            "expiry_reminded=0 WHERE id=? AND revoked=0",
            (now, seconds, link_id))
        return "extended"

    def extend(self, token_hash, seconds: int) -> str:
        row = self.get_link(token_hash)
        if not row:
            return "missing"
        return self.extend_by_id(row["id"], seconds)

    def recent_links(self, limit=10):
        return self._query(
            "SELECT l.*, (SELECT COUNT(*) FROM link_items i "
            "WHERE i.link_id=l.id) AS items, "
            "(SELECT COUNT(DISTINCT user_id) FROM events e "
            "WHERE e.link_id=l.id) AS unique_users FROM links l "
            "ORDER BY l.id DESC LIMIT ?", (limit,))

    def search(self, keyword: str, limit=10):
        pattern = f"%{_like_escape(keyword)}%"
        return self._query(
            "SELECT l.id, l.downloads, l.expires_at, l.revoked, l.alias, "
            "l.label, l.category, MIN(i.caption) AS caption FROM links l "
            "LEFT JOIN link_items i ON i.link_id=l.id "
            "WHERE l.bound_user_id IS NULL AND ("
            "l.label LIKE ? ESCAPE '\\' OR l.alias LIKE ? ESCAPE '\\' "
            "OR l.category LIKE ? ESCAPE '\\' OR l.tags LIKE ? ESCAPE '\\' "
            "OR i.caption LIKE ? ESCAPE '\\') "
            "GROUP BY l.id ORDER BY l.id DESC LIMIT ?",
            (pattern,) * 5 + (limit,))

    def stats(self, now=None) -> dict:
        now = now or int(time.time())
        q = lambda s, p=(): self._one(s, p)[0]
        return {
            "users": q("SELECT COUNT(*) FROM users"),
            "banned": q("SELECT COUNT(*) FROM users WHERE banned=1"),
            "blocked": q("SELECT COUNT(*) FROM users WHERE blocked=1"),
            "links": q(
                "SELECT COUNT(*) FROM links WHERE revoked=0 "
                "AND (expires_at IS NULL OR expires_at>?) "
                "AND (max_downloads IS NULL OR downloads<max_downloads)",
                (now,)),
            "links_total": q("SELECT COUNT(*) FROM links"),
            "downloads": q("SELECT COALESCE(SUM(downloads),0) FROM links"),
            "files": q("SELECT COUNT(*) FROM link_items"),
        }

    # premium & purchases (ledger pembayaran) -----------------------------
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
                                currency, payload, provider_charge_id=None):
        """Ledger: catat SEMUA pembayaran masuk sebelum verifikasi.

        Return baris purchases (status apa pun yang sudah tercatat).
        """
        with self._lock:
            try:
                self.conn.execute(
                    "INSERT INTO purchases(user_id,link_id,stars,charge_id,at,"
                    "status,currency,payload,provider_charge_id) "
                    "VALUES(?,?,?,?,?,'received',?,?,?)",
                    (user_id, link_id, stars, charge_id, int(time.time()),
                     currency, payload, provider_charge_id))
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

    def record_purchase(self, user_id, link_id, stars, charge_id) -> str:
        """Kompatibilitas: 'new' | 'pending' | 'done'."""
        row = self.record_payment_received(
            charge_id, user_id, link_id, stars, "XTR", None)
        if row["status"] == "fulfilled":
            return "done"
        if row["status"] == "received":
            self.set_purchase_status(charge_id, "pending")
            return "new"
        return "pending"

    def mark_fulfilled(self, charge_id):
        self.set_purchase_status(charge_id, "fulfilled")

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
                if row["premium_until_after"]:
                    self.conn.commit()
                    return row["premium_until_after"], False
                self.conn.execute(
                    "INSERT INTO users(user_id,banned,joined_at,premium_until) "
                    "VALUES(?,0,?,?) ON CONFLICT(user_id) DO UPDATE SET "
                    "premium_until=MAX(COALESCE(premium_until,0),?)+?",
                    (user_id, now, now + days * 86400, now, days * 86400))
                until = self.conn.execute(
                    "SELECT premium_until FROM users WHERE user_id=?",
                    (user_id,)).fetchone()[0]
                self.conn.execute(
                    "UPDATE purchases SET status='fulfilled', fulfilled=1, "
                    "premium_until_after=?, premium_days=? WHERE charge_id=?",
                    (until, days, charge_id))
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
                if row["bound_link_id"]:
                    self.conn.commit()
                    return row["bound_link_id"], False
                cur = self.conn.execute(
                    "INSERT INTO links(token_hash,created_by,created_at,"
                    "expires_at,max_downloads,password_hash,label,"
                    "bound_user_id) VALUES(?,?,?,?,?,?,?,?)",
                    (token_hash, created_by, int(time.time()), expires_at,
                     max_downloads, password_hash, label, buyer_id))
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

    def pending_purchase(self, user_id, link_id):
        return self._one(
            "SELECT * FROM purchases WHERE user_id=? AND link_id=? "
            "AND status IN ('received','pending') ORDER BY id DESC LIMIT 1",
            (user_id, link_id))

    def pending_premium_purchase(self, user_id):
        return self._one(
            "SELECT * FROM purchases WHERE user_id=? AND link_id IS NULL "
            "AND status IN ('received','pending') ORDER BY id DESC LIMIT 1",
            (user_id,))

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
                if row["premium_days"]:
                    self.conn.execute(
                        "UPDATE users SET premium_until="
                        "MAX(COALESCE(premium_until,0)-?,0) WHERE user_id=?",
                        (row["premium_days"] * 86400, row["user_id"]))
                self.conn.execute(
                    "UPDATE purchases SET status='refunded', fulfilled=0 "
                    "WHERE charge_id=?", (charge_id,))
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
            "premium_users": q(
                "SELECT COUNT(*) FROM users WHERE premium_until>?", (now,)),
        }

    # katalog -------------------------------------------------------------
    # Publik HANYA bila public=1 eksplisit; kategori/tag murni metadata.
    # Link kuota-habis, kedaluwarsa, dicabut, dan link pribadi pembeli
    # tidak pernah tampil.
    _CATALOG_WHERE = ("revoked=0 AND bound_user_id IS NULL AND public=1 "
                      "AND (expires_at IS NULL OR expires_at>?) "
                      "AND (max_downloads IS NULL OR downloads<max_downloads)")

    def catalog_eligible(self, link, now=None) -> bool:
        if not link:
            return False
        now = now or int(time.time())
        return bool(
            link["public"] and not link["revoked"]
            and link["bound_user_id"] is None
            and (link["expires_at"] is None or link["expires_at"] > now)
            and (link["max_downloads"] is None
                 or link["downloads"] < link["max_downloads"]))

    def catalog_categories(self, now=None):
        return self._query(
            f"SELECT COALESCE(MIN(category),'Umum') AS name, COUNT(*) AS n "
            f"FROM links WHERE {self._CATALOG_WHERE} "
            f"GROUP BY LOWER(COALESCE(category,'Umum')) ORDER BY n DESC",
            (now or int(time.time()),))

    def catalog_links(self, category=None, keyword=None, limit=20, offset=0,
                      now=None):
        sql = f"SELECT * FROM links WHERE {self._CATALOG_WHERE}"
        params = [now or int(time.time())]
        if category:
            sql += " AND LOWER(COALESCE(category,'Umum'))=LOWER(?)"
            params.append(category)
        if keyword:
            pattern = f"%{_like_escape(keyword)}%"
            sql += (" AND (label LIKE ? ESCAPE '\\' OR alias LIKE ? "
                    "ESCAPE '\\' OR category LIKE ? ESCAPE '\\' "
                    "OR tags LIKE ? ESCAPE '\\')")
            params += [pattern] * 4
        sql += " ORDER BY downloads DESC, id DESC LIMIT ? OFFSET ?"
        params += [limit, offset]
        return self._query(sql, params)

    def catalog_count(self, category=None, keyword=None, now=None) -> int:
        sql = f"SELECT COUNT(*) FROM links WHERE {self._CATALOG_WHERE}"
        params = [now or int(time.time())]
        if category:
            sql += " AND LOWER(COALESCE(category,'Umum'))=LOWER(?)"
            params.append(category)
        if keyword:
            pattern = f"%{_like_escape(keyword)}%"
            sql += (" AND (label LIKE ? ESCAPE '\\' OR alias LIKE ? "
                    "ESCAPE '\\' OR category LIKE ? ESCAPE '\\' "
                    "OR tags LIKE ? ESCAPE '\\')")
            params += [pattern] * 4
        return self._one(sql, params)[0]

    def backup_to(self, dest: str):
        """VACUUM INTO; panggil dari thread terpisah untuk DB besar."""
        with self._lock:
            self.conn.rollback()  # bersihkan transaksi menggantung apa pun
            self.conn.execute("VACUUM INTO ?", (dest,))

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
                      max_attempts=8, now=None) -> bool:
        """Catat kegagalan hapus dengan backoff. True bila dead-letter."""
        now = now or int(time.time())
        with self._lock:
            row = self.conn.execute(
                "SELECT attempts FROM deliveries WHERE chat_id=? "
                "AND message_id=?", (chat_id, message_id)).fetchone()
            if row is None:
                return True
            attempts = row[0] + 1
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

    # broadcast persisten --------------------------------------------------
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
            "WHERE r.status='pending' AND r.next_try<=? AND b.done_at IS NULL "
            "ORDER BY r.broadcast_id, r.user_id LIMIT ?", (now, limit))

    def mark_recipient(self, broadcast_id, user_id, status,
                       delay_seconds=0, error=None, now=None):
        now = now or int(time.time())
        self._run(
            "UPDATE broadcast_recipients SET status=?, "
            "attempts=attempts+1, next_try=?, last_error=? "
            "WHERE broadcast_id=? AND user_id=?",
            (status, now + delay_seconds if status == "pending" else 0,
             error, broadcast_id, user_id))

    def broadcast_progress(self, broadcast_id) -> dict:
        rows = self._query(
            "SELECT status, COUNT(*) AS n FROM broadcast_recipients "
            "WHERE broadcast_id=? GROUP BY status", (broadcast_id,))
        progress = {"sent": 0, "failed": 0, "pending": 0}
        for row in rows:
            progress[row["status"]] = row["n"]
        return progress

    def finish_broadcast_if_done(self, broadcast_id, now=None) -> bool:
        progress = self.broadcast_progress(broadcast_id)
        if progress["pending"]:
            return False
        self._run(
            "UPDATE broadcasts SET done_at=? WHERE id=? AND done_at IS NULL",
            (now or int(time.time()), broadcast_id))
        return True

    def get_broadcast(self, broadcast_id):
        return self._one("SELECT * FROM broadcasts WHERE id=?",
                         (broadcast_id,))

    def unfinished_broadcasts(self):
        return self._query(
            "SELECT * FROM broadcasts WHERE done_at IS NULL ORDER BY id")
