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
try:
    import msvcrt
except ImportError:  # POSIX
    msvcrt = None

SCHEMA_VERSION = 5

# Batas hidup retry pengiriman parsial: lewat ini reservasi partial
# dianggap selesai (pembeli boleh beli ulang, baris dibersihkan prune).
PARTIAL_DELIVERY_TTL_SECONDS = 7 * 86400

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS users(
  user_id INTEGER PRIMARY KEY, username TEXT, first_name TEXT,
  banned INTEGER NOT NULL DEFAULT 0, joined_at INTEGER NOT NULL,
  blocked INTEGER NOT NULL DEFAULT 0, premium_until INTEGER,
  started_bot INTEGER NOT NULL DEFAULT 0, banned_by INTEGER);
CREATE TABLE IF NOT EXISTS links(
  id INTEGER PRIMARY KEY AUTOINCREMENT, token_hash TEXT UNIQUE NOT NULL,
  created_by INTEGER NOT NULL, created_at INTEGER NOT NULL,
  expires_at INTEGER, max_downloads INTEGER, downloads INTEGER NOT NULL DEFAULT 0,
  quota_used INTEGER NOT NULL DEFAULT 0,
  password_hash TEXT, revoked INTEGER NOT NULL DEFAULT 0, label TEXT,
  alias TEXT, public INTEGER NOT NULL DEFAULT 0, category TEXT, tags TEXT,
  price_stars INTEGER, bound_user_id INTEGER,
  expiry_reminded INTEGER NOT NULL DEFAULT 0,
  parent_link_id INTEGER, password_locked_until INTEGER);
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
  currency TEXT, payload TEXT, provider_charge_id TEXT, note TEXT,
  premium_from INTEGER);
CREATE TABLE IF NOT EXISTS broadcasts(
  id INTEGER PRIMARY KEY AUTOINCREMENT, created_by INTEGER NOT NULL,
  kind TEXT NOT NULL, text TEXT, source_chat_id INTEGER,
  source_message_id INTEGER, created_at INTEGER NOT NULL, done_at INTEGER,
  progress_chat_id INTEGER, progress_message_id INTEGER,
  cancelled_at INTEGER, sent_count INTEGER, failed_count INTEGER);
CREATE TABLE IF NOT EXISTS delivery_reservations(
  link_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
  state TEXT NOT NULL DEFAULT 'reserved',
  quota_counted INTEGER NOT NULL DEFAULT 1,
  counter_counted INTEGER NOT NULL DEFAULT 0,
  reserved_at INTEGER NOT NULL, updated_at INTEGER NOT NULL,
  PRIMARY KEY(link_id, user_id));
CREATE TABLE IF NOT EXISTS delivery_journal(
  link_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
  message_id INTEGER NOT NULL, state TEXT NOT NULL DEFAULT 'sent',
  attempts INTEGER NOT NULL DEFAULT 0, updated_at INTEGER NOT NULL,
  PRIMARY KEY(link_id, user_id, message_id));
CREATE TABLE IF NOT EXISTS processed_updates(
  update_key TEXT PRIMARY KEY, at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS password_guesses(
  link_id INTEGER NOT NULL, user_id INTEGER NOT NULL, at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS pending_passwords(
  user_id INTEGER NOT NULL, link_id INTEGER NOT NULL,
  basis TEXT NOT NULL, expires_at INTEGER NOT NULL,
  created_at INTEGER NOT NULL, PRIMARY KEY(user_id, link_id));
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
    ("users", "started_bot", "INTEGER NOT NULL DEFAULT 0"),
    ("users", "banned_by", "INTEGER"),
    ("links", "alias", "TEXT"),
    ("links", "public", "INTEGER NOT NULL DEFAULT 0"),
    ("links", "category", "TEXT"),
    ("links", "tags", "TEXT"),
    ("links", "price_stars", "INTEGER"),
    ("links", "bound_user_id", "INTEGER"),
    ("links", "expiry_reminded", "INTEGER NOT NULL DEFAULT 0"),
    ("links", "parent_link_id", "INTEGER"),
    ("links", "password_locked_until", "INTEGER"),
    ("links", "quota_used", "INTEGER NOT NULL DEFAULT 0"),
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
    ("purchases", "premium_from", "INTEGER"),
    ("broadcasts", "cancelled_at", "INTEGER"),
    ("broadcasts", "sent_count", "INTEGER"),
    ("broadcasts", "failed_count", "INTEGER"),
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
CREATE INDEX IF NOT EXISTS idx_links_parent ON links(parent_link_id);
CREATE INDEX IF NOT EXISTS idx_guesses_link ON password_guesses(link_id, at);
CREATE INDEX IF NOT EXISTS idx_guesses_user ON password_guesses(user_id, at);
CREATE INDEX IF NOT EXISTS idx_purchases_status ON purchases(status, at);
CREATE INDEX IF NOT EXISTS idx_processed_at ON processed_updates(at);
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
        self.conn = None
        try:
            if path != ":memory:":
                parent = os.path.dirname(path) or "."
                try:
                    existed = os.path.isdir(parent)
                    os.makedirs(parent, exist_ok=True)
                    if not existed:
                        # Folder yang baru dibuat bot: kunci 0700.
                        # Folder lama milik bersama tidak diubah izinnya.
                        try:
                            os.chmod(parent, 0o700)
                        except OSError:
                            pass
                except OSError as e:
                    raise RuntimeError(
                        f"Folder database {parent!r} tidak bisa dibuat/"
                        f"diakses ({e}). Periksa DATABASE_PATH dan izin "
                        "foldernya — di Docker hanya /app/data (volume) "
                        "yang bisa ditulis user bot.") from e
                self._acquire_instance_lock(path)
            try:
                self.conn = sqlite3.connect(path, check_same_thread=False)
            except sqlite3.Error as e:
                raise RuntimeError(
                    f"Database {path!r} tidak bisa dibuka ({e}). Periksa "
                    "DATABASE_PATH dan izin file/foldernya.") from e
            self.conn.row_factory = sqlite3.Row
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA busy_timeout=5000")
            self.conn.execute("PRAGMA foreign_keys=ON")
            # FULL: transaksi pembayaran tidak hilang saat listrik mati.
            self.conn.execute("PRAGMA synchronous=FULL")
            self._migrate(force_sub_lock_days)
        except BaseException:
            # Migrasi/init gagal: jangan bocorkan koneksi + flock.
            try:
                if self.conn is not None:
                    self.conn.rollback()
                    self.conn.close()
            except Exception:
                pass
            if self._lock_fd is not None:
                try:
                    os.close(self._lock_fd)
                except OSError:
                    pass
                self._lock_fd = None
            raise
        if path != ":memory:":
            for suffix in ("", "-wal", "-shm", ".lock"):
                try:
                    os.chmod(path + suffix, 0o600)
                except OSError:
                    pass

    # -- infrastruktur ---------------------------------------------------
    def _acquire_instance_lock(self, path: str):
        """Satu instance saja per database; instance kedua ditolak jelas."""
        if fcntl is None and msvcrt is None:
            return
        fd = os.open(path + ".lock", os.O_CREAT | os.O_RDWR, 0o600)
        try:
            if fcntl is not None:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            else:  # Windows: kunci 1 byte pertama (tulis dulu bila kosong)
                if os.fstat(fd).st_size == 0:
                    os.write(fd, b"\0")
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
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
        # Versi skema divalidasi SEBELUM mengubah apa pun: database dari
        # versi bot yang lebih baru tidak boleh diturunkan diam-diam.
        version = None
        if self.conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' "
                "AND name='meta'").fetchone():
            row = self.conn.execute(
                "SELECT value FROM meta WHERE key='schema_version'"
            ).fetchone()
            if row:
                try:
                    version = int(str(row[0]).strip())
                except (TypeError, ValueError):
                    raise RuntimeError(
                        f"schema_version database tidak valid: {row[0]!r}. "
                        "Database mungkin rusak atau bukan database bot ini; "
                        "pulihkan dari backup /backup terakhir.")
                if version > SCHEMA_VERSION:
                    raise RuntimeError(
                        f"Database memakai skema v{version}, bot ini hanya "
                        f"mendukung sampai v{SCHEMA_VERSION}. Jalankan bot "
                        "versi yang lebih baru, atau pulihkan backup dari "
                        "versi bot ini — database TIDAK diubah.")
                if version < 1:
                    raise RuntimeError(
                        f"schema_version database tidak valid: {version}.")
        self.conn.executescript(SCHEMA)
        for table, column, definition in _MIGRATION_COLUMNS:
            cols = {r[1] for r in self.conn.execute(f"PRAGMA table_info({table})")}
            if column not in cols:
                self.conn.execute(
                    f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
        if version is None:
            version = 1 if had_links else SCHEMA_VERSION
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
        if version < 3:
            # v3: relasi induk bound link di-backfill dari ledger pembelian.
            self.conn.execute(
                "UPDATE links SET parent_link_id=("
                "SELECT p.link_id FROM purchases p "
                "WHERE p.bound_link_id=links.id AND p.link_id IS NOT NULL "
                "ORDER BY p.id DESC LIMIT 1) "
                "WHERE bound_user_id IS NOT NULL "
                "AND parent_link_id IS NULL")
            # Interval premium lama didekati dari premium_until_after.
            self.conn.execute(
                "UPDATE purchases SET premium_from="
                "premium_until_after - premium_days * 86400 "
                "WHERE premium_from IS NULL "
                "AND premium_until_after IS NOT NULL "
                "AND premium_days IS NOT NULL")
            # User lama dianggap sudah pernah /start (perilaku broadcast
            # lama dipertahankan); user baru hasil inline tidak.
            self.conn.execute("UPDATE users SET started_bot=1")
        if version < 4:
            # v4: downloads (statistik) dipisah dari quota_used (kuota).
            # Backfill konservatif dari downloads, kecuali induk link
            # berbayar: --max di sana kuota per pembeli (di bound link),
            # counter induk hanya statistik penjualan.
            self.conn.execute(
                "UPDATE links SET quota_used=CASE "
                "WHEN bound_user_id IS NOT NULL OR price_stars IS NULL "
                "THEN downloads ELSE 0 END")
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

    # links -------------------------------------------------------------
    def create_link(self, token_hash, created_by, items, expires_at=None,
                    max_downloads=None, password_hash=None, label=None,
                    alias=None, price_stars=None, bound_user_id=None,
                    category=None, tags=None, public=False,
                    parent_link_id=None) -> int:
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
                    "parent_link_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (token_hash, created_by, int(time.time()), expires_at,
                     max_downloads, password_hash, label, alias, price_stars,
                     bound_user_id, normalize_category(category),
                     normalize_tags(tags), 1 if public else 0,
                     parent_link_id))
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
            "AND (l.price_stars IS NOT NULL OR l.max_downloads IS NULL "
            "OR l.quota_used<l.max_downloads) "
            "ORDER BY l.id DESC LIMIT 1",
            (file_unique_id, now or int(time.time())))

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

    def has_partial_delivery(self, link_id, user_id, now=None) -> bool:
        now = now if now is not None else int(time.time())
        return self._one(
            "SELECT 1 FROM delivery_reservations WHERE link_id=? "
            "AND user_id=? AND state='partial' AND updated_at>?",
            (link_id, user_id,
             now - PARTIAL_DELIVERY_TTL_SECONDS)) is not None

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
            "l.label, l.category, l.created_by, "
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
                                currency, payload, provider_charge_id=None,
                                premium_days=None):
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
                    "premium_days) VALUES(?,?,?,?,?,'received',?,?,?,?)",
                    (user_id, link_id, stars, charge_id, int(time.time()),
                     currency, payload, provider_charge_id, premium_days))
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
                # argumen days hanya fallback untuk baris lama.
                days = row["premium_days"] or days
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
                    "premium_until_after=?, premium_days=?, premium_from=? "
                    "WHERE charge_id=?",
                    (until, days, now, charge_id))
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
                self.conn.execute(
                    "UPDATE purchases SET status='refunded', fulfilled=0 "
                    "WHERE charge_id=?", (charge_id,))
                if row["premium_days"]:
                    # Hitung ulang premium dari pembelian premium lain
                    # yang masih fulfilled: refund pembelian lama tidak
                    # boleh memotong premium baru yang sah.
                    until = 0
                    for other in self.conn.execute(
                            "SELECT premium_from, premium_days, at "
                            "FROM purchases WHERE user_id=? "
                            "AND status='fulfilled' "
                            "AND premium_days IS NOT NULL "
                            "AND link_id IS NULL ORDER BY at, id",
                            (row["user_id"],)):
                        start = max(until, other["premium_from"]
                                    or other["at"] or 0)
                        until = start + other["premium_days"] * 86400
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
            "premium_users": q(
                "SELECT COUNT(*) FROM users WHERE premium_until>?", (now,)),
        }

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
