"""SQLite storage (stdlib only — no external database needed to deploy).

Facade publik: DB dirakit dari mixin app.storage per domain yang
berbagi satu koneksi dan satu RLock. Semua penulisan lewat _run
yang rollback saat exception.
"""
from __future__ import annotations

import os
import sqlite3
import threading

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None
try:
    import msvcrt
except ImportError:  # POSIX
    msvcrt = None

from .storage.broadcast import BroadcastMixin
from .storage.catalog import CatalogMixin
from .storage.chat import ChatHistoryMixin
from .storage.cs import CsMixin
from .storage.delivery import DeliveryMixin
from .storage.links import LinksMixin
from .storage.payments import PaymentsMixin
from .storage.promo import PromoMixin, normalize_promo_category
from .storage.schema import (LIFETIME_UNTIL, PARTIAL_DELIVERY_TTL_SECONDS,
                             SCHEMA_VERSION, SchemaMixin, is_lifetime,
                             normalize_category, normalize_tags)
from .storage.users import UsersMixin
from .storage.vip import VipMixin

__all__ = ["DB", "SCHEMA_VERSION", "PARTIAL_DELIVERY_TTL_SECONDS",
           "LIFETIME_UNTIL", "is_lifetime",
           "normalize_category", "normalize_tags", "normalize_promo_category"]


class DB(SchemaMixin, UsersMixin, LinksMixin, DeliveryMixin, PaymentsMixin,
         CatalogMixin, BroadcastMixin, VipMixin, CsMixin, PromoMixin,
         ChatHistoryMixin):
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
