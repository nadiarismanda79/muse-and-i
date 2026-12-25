"""Skema SQLite, migrasi, dan normalisasi metadata.

Skema berversi (tabel meta); database lama dimigrasi di tempat saat
start, dan migrasi pengubah perilaku hanya jalan saat naik versi.
SCHEMA_VERSION v9 menambahkan tabel chat_messages untuk Clean App Mode
(single active panel, sliding idle auto-clean, /clean) dan index riwayat.
"""
from __future__ import annotations


# Batas hidup retry pengiriman parsial: lewat ini reservasi partial
# dianggap selesai (pembeli boleh beli ulang, baris dibersihkan prune).
SCHEMA_VERSION = 9

PARTIAL_DELIVERY_TTL_SECONDS = 7 * 86400

# Sentinel masa aktif selamanya (alltime/lifetime) di SQLite.
LIFETIME_UNTIL = 9_999_999_999


def is_lifetime(ts) -> bool:
    return bool(ts is not None and int(ts) >= LIFETIME_UNTIL)

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS users(
  user_id INTEGER PRIMARY KEY, username TEXT, first_name TEXT,
  banned INTEGER NOT NULL DEFAULT 0, joined_at INTEGER NOT NULL,
  blocked INTEGER NOT NULL DEFAULT 0, premium_until INTEGER,
  started_bot INTEGER NOT NULL DEFAULT 0, banned_by INTEGER,
  premium_reminded_until INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS links(
  id INTEGER PRIMARY KEY AUTOINCREMENT, token_hash TEXT UNIQUE NOT NULL,
  created_by INTEGER NOT NULL, created_at INTEGER NOT NULL,
  expires_at INTEGER, max_downloads INTEGER, downloads INTEGER NOT NULL DEFAULT 0,
  quota_used INTEGER NOT NULL DEFAULT 0,
  password_hash TEXT, revoked INTEGER NOT NULL DEFAULT 0, label TEXT,
  alias TEXT, public INTEGER NOT NULL DEFAULT 0, category TEXT, tags TEXT,
  price_stars INTEGER, bound_user_id INTEGER,
  expiry_reminded INTEGER NOT NULL DEFAULT 0,
  parent_link_id INTEGER, password_locked_until INTEGER,
  cover_source TEXT);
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
  premium_from INTEGER, vip_channel_id INTEGER);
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
CREATE TABLE IF NOT EXISTS vip_channels(
  channel_id INTEGER PRIMARY KEY, name TEXT NOT NULL, description TEXT,
  plans TEXT NOT NULL, invite_link TEXT, active INTEGER NOT NULL DEFAULT 1,
  created_by INTEGER NOT NULL, created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS vip_access(
  user_id INTEGER NOT NULL, channel_id INTEGER NOT NULL,
  expires_at INTEGER NOT NULL, updated_at INTEGER NOT NULL,
  PRIMARY KEY(user_id, channel_id));
CREATE TABLE IF NOT EXISTS vip_members(
  channel_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
  status TEXT NOT NULL DEFAULT 'member', joined_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL, reminded_until INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY(channel_id, user_id));
CREATE TABLE IF NOT EXISTS cs_usage(
  user_id INTEGER NOT NULL, day TEXT NOT NULL,
  count INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY(user_id, day));
CREATE TABLE IF NOT EXISTS promo_images(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  category TEXT NOT NULL DEFAULT 'default',
  source_type TEXT NOT NULL,
  source TEXT NOT NULL,
  file_unique_id TEXT,
  added_by INTEGER NOT NULL,
  created_at INTEGER NOT NULL,
  active INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS share_logs(
  link_id INTEGER NOT NULL REFERENCES links(id) ON DELETE CASCADE,
  channel_id INTEGER NOT NULL,
  message_id INTEGER,
  shared_by INTEGER NOT NULL,
  shared_at INTEGER NOT NULL,
  PRIMARY KEY(link_id, channel_id));
CREATE TABLE IF NOT EXISTS chat_messages(
  chat_id INTEGER NOT NULL,
  message_id INTEGER NOT NULL,
  kind TEXT NOT NULL DEFAULT 'panel',
  created_at INTEGER NOT NULL,
  delete_at INTEGER,
  PRIMARY KEY(chat_id, message_id));
"""

# Kolom yang mungkin belum ada di database lama: (tabel, kolom, definisi)
_MIGRATION_COLUMNS = [
    ("users", "blocked", "INTEGER NOT NULL DEFAULT 0"),
    ("users", "premium_until", "INTEGER"),
    ("users", "started_bot", "INTEGER NOT NULL DEFAULT 0"),
    ("users", "banned_by", "INTEGER"),
    ("users", "premium_reminded_until", "INTEGER NOT NULL DEFAULT 0"),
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
    ("links", "cover_source", "TEXT"),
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
    ("purchases", "vip_channel_id", "INTEGER"),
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
CREATE INDEX IF NOT EXISTS idx_vip_access_exp ON vip_access(expires_at);
CREATE INDEX IF NOT EXISTS idx_vip_members_status
  ON vip_members(status, channel_id);
CREATE INDEX IF NOT EXISTS idx_purchases_vip
  ON purchases(user_id, vip_channel_id, status);
CREATE INDEX IF NOT EXISTS idx_promo_images_cat
  ON promo_images(active, category);
CREATE INDEX IF NOT EXISTS idx_chat_messages_due
  ON chat_messages(delete_at);
CREATE INDEX IF NOT EXISTS idx_chat_messages_kind
  ON chat_messages(chat_id, kind);
CREATE INDEX IF NOT EXISTS idx_events_user_at
  ON events(user_id, at);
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


class SchemaMixin:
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
