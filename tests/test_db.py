import asyncio
import os
import sqlite3
import sys
import pathlib
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.config import Config
from app.db import DB, PARTIAL_DELIVERY_TTL_SECONDS
from app.ratelimit import RateLimiter
from app.tokens import (hash_password, hash_token, new_token, parse_duration,
                        valid_token_format, verify_password)

import importlib.util

HAS_PYROGRAM = importlib.util.find_spec("pyrogram") is not None


class DBTest(unittest.TestCase):
    def setUp(self):
        self.db = DB(":memory:")

    def test_link_lifecycle(self):
        token = new_token()
        lid = self.db.create_link(hash_token(token), 1,
                                  [(10, "uniq1", "file laporan.pdf")],
                                  expires_at=int(time.time()) + 3600,
                                  max_downloads=2)
        link = self.db.get_link(hash_token(token))
        self.assertEqual(link["id"], lid)
        self.assertTrue(self.db.reserve_download(lid))
        self.db.record_download(lid, 42)
        self.assertEqual(self.db.get_link(hash_token(token))["downloads"], 1)
        self.assertEqual(self.db.find_by_file_unique_id("uniq1")["id"], lid)
        self.assertEqual(len(self.db.search("laporan")), 1)
        self.assertEqual(self.db.extend(hash_token(token), 86400), "extended")
        self.assertTrue(self.db.revoke(hash_token(token)))
        self.assertFalse(self.db.revoke(hash_token(token)))

    def test_extend_permanent_link_stays_permanent(self):
        lid = self.db.create_link(hash_token(new_token()), 1, [(1, "u", "f")],
                                  expires_at=None)
        self.assertEqual(self.db.extend_by_id(lid, 7 * 86400), "permanent")
        self.assertIsNone(self.db.get_link_by_id(lid)["expires_at"])
        expired = self.db.create_link(
            hash_token(new_token()), 1, [(2, "v", "g")],
            expires_at=int(time.time()) - 3600)
        self.assertEqual(self.db.extend_by_id(expired, 86400), "extended")
        self.assertGreater(self.db.get_link_by_id(expired)["expires_at"],
                           time.time())

    def test_users_and_ban(self):
        self.db.upsert_user(7, "user", "User")
        self.assertEqual(self.db.user_count(), 1)
        self.db.set_banned(7, True)
        self.assertTrue(self.db.is_banned(7))
        self.assertEqual(self.db.all_user_ids(), [])

    def test_blocked_cleared_on_interaction(self):
        self.db.upsert_user(7, "user", "User")
        self.db.remove_user(7)
        self.assertEqual(self.db.all_user_ids(), [])
        self.db.upsert_user(7, "user", "User")  # user kembali /start
        self.assertEqual(self.db.all_user_ids(), [7])

    def test_create_link_atomic_on_error(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.create_link(hash_token(new_token()), 1,
                                [(1, "u", "f")], alias="Sama")
            self.db.create_link(hash_token(new_token()), 1,
                                [(2, "v", "g")], alias="sama")
        # Link kedua yang gagal tidak meninggalkan baris yatim.
        self.assertEqual(self.db.stats()["links_total"], 1)

    def test_reserve_download_rejects_expired(self):
        lid = self.db.create_link(
            hash_token(new_token()), 1, [(1, "u", "f")],
            expires_at=int(time.time()) - 10)
        self.assertFalse(self.db.reserve_download(lid))
    def test_reserve_delivery_stale_partial_starts_new(self):
        now_ts = int(time.time())
        lid = self.db.create_link(
            hash_token(new_token()), 1,
            [(20, "u2", "c1"), (21, "u3", "c2")], max_downloads=2)
        self.assertEqual(
            self.db.reserve_delivery(lid, 55, now=now_ts), "new")
        self.db.mark_delivery_item(lid, 55, 20, "sent", now=now_ts)
        self.db.finish_delivery(lid, 55, complete=False, now=now_ts)
        # Partial basi (>TTL): tidak resume; reservasi+jurnal dibersihkan
        # dan siklus baru memotong kuota lagi.
        self.assertEqual(
            self.db.reserve_delivery(
                lid, 55, now=now_ts + PARTIAL_DELIVERY_TTL_SECONDS),
            "new")
        self.assertEqual(self.db.delivery_sent_items(lid, 55), set())
        self.assertEqual(self.db.get_link_by_id(lid)["quota_used"], 2)



class CatalogTest(unittest.TestCase):
    def setUp(self):
        self.db = DB(":memory:")

    def test_public_only_category_is_metadata(self):
        self.db.create_link(hash_token(new_token()), 1, [(1, "u", "f")],
                            label="Kategori saja", category="Video",
                            tags="anime")
        self.db.create_link(hash_token(new_token()), 1, [(2, "v", "g")],
                            label="Publik", category="video", public=True)
        self.db.create_link(hash_token(new_token()), 1, [(3, "w", "h")],
                            label="Publik2", category="VIDEO", public=True)
        labels = [r["label"] for r in self.db.catalog_links()]
        self.assertEqual(sorted(labels), ["Publik", "Publik2"])
        cats = self.db.catalog_categories()
        self.assertEqual(len(cats), 1)  # Video/video/VIDEO satu kategori
        self.assertEqual(cats[0]["n"], 2)
        self.assertEqual(
            len(self.db.catalog_links(category="ViDeO")), 2)

    def test_catalog_hides_quota_exhausted_and_bound(self):
        lid = self.db.create_link(hash_token(new_token()), 1, [(1, "u", "f")],
                                  label="Habis", public=True, max_downloads=1)
        self.db.reserve_download(lid)
        self.db.create_link(hash_token(new_token()), 1, [(2, "v", "g")],
                            label="Pribadi", public=True, bound_user_id=9)
        self.assertEqual(self.db.catalog_links(), [])
        self.assertFalse(self.db.catalog_eligible(
            self.db.get_link_by_id(lid)))

    def test_catalog_pagination_and_like_escape(self):
        for i in range(25):
            self.db.create_link(hash_token(new_token()), 1,
                                [(i + 1, f"u{i}", "f")],
                                label=f"Item {i}", public=True)
        self.assertEqual(len(self.db.catalog_links(limit=20, offset=0)), 20)
        self.assertEqual(len(self.db.catalog_links(limit=20, offset=20)), 5)
        self.assertEqual(self.db.catalog_count(), 25)
        # % bukan wildcard: tidak ada label yang mengandung % literal.
        self.assertEqual(self.db.catalog_links(keyword="%"), [])
        self.assertEqual(len(self.db.catalog_links(keyword="Item 2")), 6)


class PaymentDBTest(unittest.TestCase):
    def setUp(self):
        self.db = DB(":memory:")
        self.db.upsert_user(9, "buyer", "Buyer")

    def test_has_purchased_only_when_fulfilled(self):
        lid = self.db.create_link(hash_token(new_token()), 1, [(1, "u", "f")],
                                  price_stars=50)
        self.db.record_payment_received("c1", 9, lid, 50, "XTR",
                                        f"link:{lid}:50")
        self.assertFalse(self.db.has_purchased(9, lid))
        self.assertIsNotNone(self.db.pending_purchase(9, lid))
        bound_id, created = self.db.fulfill_link_purchase(
            "c1", lid, 9, hash_token(new_token()), [(1, "u", "f")],
            None, 1, None, "File", 1)
        self.assertTrue(created)
        self.assertTrue(self.db.has_purchased(9, lid))
        # Redelivery: bound yang sama, tidak ada link kedua.
        bound2, created2 = self.db.fulfill_link_purchase(
            "c1", lid, 9, hash_token(new_token()), [(1, "u", "f")],
            None, 1, None, "File", 1)
        self.assertEqual(bound_id, bound2)
        self.assertFalse(created2)
        # links_total hanya link non-bound; bound dihitung terpisah.
        self.assertEqual(self.db.stats()["links_total"], 1)
        self.assertEqual(self.db.stats()["bound_links"], 1)

    def test_fulfill_premium_idempotent_and_refund(self):
        self.db.record_payment_received("p1", 9, None, 100, "XTR",
                                        "premium:100")
        until, created = self.db.fulfill_premium("p1", 9, 30)
        self.assertTrue(created)
        until2, created2 = self.db.fulfill_premium("p1", 9, 30)
        self.assertEqual(until, until2)
        self.assertFalse(created2)
        self.assertTrue(self.db.is_premium(9))
        self.db.mark_refunded("p1")
        self.assertFalse(self.db.is_premium(9))
        self.assertEqual(self.db.sales_stats()["purchases"], 0)

    def test_grant_premium_concurrent(self):
        def grant():
            self.db.grant_premium(9, 30)
        threads = [threading.Thread(target=grant) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        until = self.db.premium_until(9)
        self.assertGreater(until, time.time() + 59 * 86400)

    def test_refund_revokes_bound_link(self):
        lid = self.db.create_link(hash_token(new_token()), 1, [(1, "u", "f")],
                                  price_stars=50)
        self.db.record_payment_received("c9", 9, lid, 50, "XTR",
                                        f"link:{lid}:50")
        bound_id, _ = self.db.fulfill_link_purchase(
            "c9", lid, 9, hash_token(new_token()), [(1, "u", "f")],
            None, None, None, "File", 1)
        self.db.mark_refunded("c9")
        self.assertTrue(self.db.get_link_by_id(bound_id)["revoked"])
        self.assertFalse(self.db.has_purchased(9, lid))


class MigrationTest(unittest.TestCase):
    def _old_db(self, path, alias_rows=()):
        conn = sqlite3.connect(path)
        conn.executescript("""
        CREATE TABLE users(user_id INTEGER PRIMARY KEY, username TEXT,
          first_name TEXT, banned INTEGER NOT NULL DEFAULT 0,
          joined_at INTEGER NOT NULL, blocked INTEGER NOT NULL DEFAULT 0,
          premium_until INTEGER);
        CREATE TABLE links(id INTEGER PRIMARY KEY AUTOINCREMENT,
          token_hash TEXT UNIQUE NOT NULL, created_by INTEGER NOT NULL,
          created_at INTEGER NOT NULL, expires_at INTEGER,
          max_downloads INTEGER, downloads INTEGER NOT NULL DEFAULT 0,
          password_hash TEXT, revoked INTEGER NOT NULL DEFAULT 0,
          label TEXT, alias TEXT, public INTEGER NOT NULL DEFAULT 0,
          category TEXT, tags TEXT, price_stars INTEGER,
          bound_user_id INTEGER,
          expiry_reminded INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE link_items(link_id INTEGER NOT NULL,
          message_id INTEGER NOT NULL, file_unique_id TEXT, caption TEXT,
          PRIMARY KEY(link_id, message_id));
        CREATE TABLE deliveries(chat_id INTEGER NOT NULL,
          message_id INTEGER NOT NULL, delete_at INTEGER NOT NULL,
          PRIMARY KEY(chat_id, message_id));
        CREATE TABLE events(link_id INTEGER NOT NULL,
          user_id INTEGER NOT NULL, at INTEGER NOT NULL);
        CREATE TABLE force_sub_passes(user_id INTEGER PRIMARY KEY,
          channels TEXT NOT NULL, passed_at INTEGER NOT NULL,
          valid_until INTEGER NOT NULL);
        CREATE TABLE purchases(id INTEGER PRIMARY KEY AUTOINCREMENT,
          user_id INTEGER NOT NULL, link_id INTEGER,
          stars INTEGER NOT NULL, charge_id TEXT UNIQUE,
          at INTEGER NOT NULL, fulfilled INTEGER NOT NULL DEFAULT 0);
        """)
        conn.execute(
            "INSERT INTO links(token_hash,created_by,created_at,label,"
            "category) VALUES('h1',1,0,'Lama','Video')")
        for i, alias in enumerate(alias_rows):
            conn.execute(
                "INSERT INTO links(token_hash,created_by,created_at,alias) "
                "VALUES(?,1,0,?)", (f"ha{i}", alias))
        conn.commit()
        conn.close()

    def test_old_db_migrates_and_categorized_becomes_public(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "bot.db")
            self._old_db(path)
            db = DB(path)
            row = db.get_link_by_id(1)
            self.assertEqual(row["public"], 1)
            self.assertEqual(len(db.catalog_links()), 1)
            db.close()
            # Restart: migrasi satu-kali tidak menghidupkan unpublish.
            db = DB(path)
            db.set_public(1, False)
            db.close()
            db = DB(path)
            self.assertEqual(db.get_link_by_id(1)["public"], 0)
            db.close()

    def test_alias_duplicate_old_db_clear_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "bot.db")
            self._old_db(path, alias_rows=("Foo", "foo"))
            with self.assertRaises(RuntimeError) as ctx:
                DB(path)
            self.assertIn("alias duplikat", str(ctx.exception))

    def test_backup_after_integrity_error_and_single_instance(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "bot.db")
            db = DB(path)
            db.create_link(hash_token(new_token()), 1, [(1, "u", "f")],
                           alias="Sama")
            with self.assertRaises(sqlite3.IntegrityError):
                db.create_link(hash_token(new_token()), 1, [(2, "v", "g")],
                               alias="sama")
            dest = os.path.join(tmp, "backup.db")
            db.backup_to(dest)  # dulu gagal: transaksi menggantung
            self.assertTrue(os.path.exists(dest))
            with self.assertRaises(RuntimeError):
                DB(path)  # instance kedua ditolak
            db.close()
            db2 = DB(path)
            db2.close()


if __name__ == "__main__":
    unittest.main()
