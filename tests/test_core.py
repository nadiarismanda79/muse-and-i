import os
import sys
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.db import DB
from app.ratelimit import RateLimiter
from app.tokens import (hash_password, hash_token, new_token, parse_duration,
                        valid_token_format, verify_password)


class TokenTest(unittest.TestCase):
    def test_token_roundtrip(self):
        t = new_token()
        self.assertTrue(valid_token_format(t))
        self.assertNotEqual(t, hash_token(t))
        self.assertEqual(hash_token(t), hash_token(t))

    def test_password(self):
        h = hash_password("rahasia")
        self.assertTrue(verify_password("rahasia", h))
        self.assertFalse(verify_password("salah", h))

    def test_duration(self):
        self.assertEqual(parse_duration("7d"), 7 * 86400)
        self.assertEqual(parse_duration("12h"), 12 * 3600)
        self.assertIsNone(parse_duration("never"))
        with self.assertRaises(ValueError):
            parse_duration("besok")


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
        self.assertTrue(self.db.extend(hash_token(token), 86400))
        self.assertTrue(self.db.revoke(hash_token(token)))
        self.assertFalse(self.db.revoke(hash_token(token)))

    def test_users_and_ban(self):
        self.db.upsert_user(7, "user", "User")
        self.assertEqual(self.db.user_count(), 1)
        self.db.set_banned(7, True)
        self.assertTrue(self.db.is_banned(7))
        self.assertEqual(self.db.all_user_ids(), [])


class RateLimitTest(unittest.TestCase):
    def test_bucket(self):
        rl = RateLimiter(capacity=2, refill_per_second=0.01)
        self.assertTrue(rl.allow(1))
        self.assertTrue(rl.allow(1))
        self.assertFalse(rl.allow(1))
        self.assertTrue(rl.allow(2))


if __name__ == "__main__":
    unittest.main()


class Phase1Test(unittest.TestCase):
    def test_rotation_cycles_through_pool(self):
        from app.rotation import active_pool_channels, required_channels
        pool = list(range(10))
        day = 86400
        seen = [active_pool_channels(pool, 2, 3, now=d * day) for d in (0, 3, 6, 9, 12)]
        self.assertEqual(seen[0], [0, 1])
        self.assertEqual(seen[1], [2, 3])
        self.assertEqual(sorted(c for pair in seen for c in pair), pool)
        # periode sama -> hasil sama (restart-safe)
        self.assertEqual(active_pool_channels(pool, 2, 3, now=day),
                         active_pool_channels(pool, 2, 3, now=2 * day))
        self.assertEqual(required_channels([-1], pool, 2, 3, [], now=0), [-1, 0, 1])
        self.assertEqual(required_channels([], [], 2, 3, [5, 6]), [5, 6])

    def test_alias_and_force_sub_pass(self):
        db = DB(":memory:")
        lid = db.create_link(hash_token(new_token()), 1, [(1, "u", "f")],
                             alias="Ebook-Bisnis")
        self.assertEqual(db.get_link_by_alias("ebook-bisnis")["id"], lid)
        self.assertTrue(db.alias_taken("EBOOK-BISNIS"))
        db.set_force_sub_pass(42, [1, 2], int(time.time()) + 3600)
        row = db.get_force_sub_pass(42)
        self.assertEqual(row["channels"], "1,2")
        db.clear_force_sub_pass(42)
        self.assertIsNone(db.get_force_sub_pass(42))

    def test_expiring_links(self):
        db = DB(":memory:")
        db.create_link(hash_token(new_token()), 1, [(1, "u", "f")],
                       expires_at=int(time.time()) + 3600)
        rows = db.expiring_links(24 * 3600)
        self.assertEqual(len(rows), 1)
        db.mark_expiry_reminded(rows[0]["id"])
        self.assertEqual(db.expiring_links(24 * 3600), [])


class Phase2Test(unittest.TestCase):
    def test_premium_and_purchase(self):
        db = DB(":memory:")
        db.upsert_user(9, "buyer", "Buyer")
        self.assertFalse(db.is_premium(9))
        until = db.grant_premium(9, 30)
        self.assertTrue(db.is_premium(9))
        until2 = db.grant_premium(9, 30)  # memperpanjang, bukan reset
        self.assertGreater(until2, until)
        lid = db.create_link(hash_token(new_token()), 1, [(1, "u", "f")],
                             price_stars=50)
        self.assertFalse(db.has_purchased(9, lid))
        self.assertEqual(db.record_purchase(9, lid, 50, "charge-1"), "new")
        self.assertEqual(db.record_purchase(9, lid, 50, "charge-1"), "pending")
        db.mark_fulfilled("charge-1")
        self.assertEqual(db.record_purchase(9, lid, 50, "charge-1"), "done")
        self.assertTrue(db.has_purchased(9, lid))
        stats = db.sales_stats()
        self.assertEqual(stats["stars"], 50)
        self.assertEqual(stats["premium_users"], 1)

    def test_bound_link(self):
        db = DB(":memory:")
        lid = db.create_link(hash_token(new_token()), 1, [(1, "u", "f")],
                             bound_user_id=9)
        row = db.conn.execute("SELECT bound_user_id FROM links WHERE id=?",
                              (lid,)).fetchone()
        self.assertEqual(row[0], 9)


class Phase3Test(unittest.TestCase):
    def test_catalog(self):
        db = DB(":memory:")
        db.create_link(hash_token(new_token()), 1, [(1, "u", "f")],
                       label="Anime HD", category="Video", tags="anime,hd")
        db.create_link(hash_token(new_token()), 1, [(2, "v", "g")],
                       label="Ebook Bisnis", category="Ebook", price_stars=50)
        db.create_link(hash_token(new_token()), 1, [(3, "w", "h")],
                       label="Pribadi", bound_user_id=9)  # tidak masuk katalog
        cats = {c["name"]: c["n"] for c in db.catalog_categories()}
        self.assertEqual(cats, {"Video": 1, "Ebook": 1})
        self.assertEqual(len(db.catalog_links(category="video")), 1)
        self.assertEqual(len(db.catalog_links(keyword="anime")), 1)
        self.assertEqual(len(db.catalog_links(keyword="bisnis")), 1)
        self.assertEqual(len(db.catalog_links()), 2)


class AuditFixTest(unittest.TestCase):
    def test_catalog_opt_in(self):
        db = DB(":memory:")
        db.create_link(hash_token(new_token()), 1, [(1, "u", "f")],
                       label="Rahasia")
        db.create_link(hash_token(new_token()), 1, [(2, "v", "g")],
                       label="Publik", public=True)
        labels = [r["label"] for r in db.catalog_links()]
        self.assertEqual(labels, ["Publik"])

    def test_quota_reserve_atomic(self):
        db = DB(":memory:")
        lid = db.create_link(hash_token(new_token()), 1, [(1, "u", "f")],
                             max_downloads=1)
        self.assertTrue(db.reserve_download(lid))
        self.assertFalse(db.reserve_download(lid))
        db.release_download(lid)
        self.assertTrue(db.reserve_download(lid))

    def test_parse_options_strict(self):
        try:
            from app.bot import parse_options
        except ImportError:
            self.skipTest("pyrogram tidak terpasang")
        with self.assertRaises(ValueError):
            parse_options(["--prce", "50"])
        with self.assertRaises(ValueError):
            parse_options(["--price", "-5"])
        with self.assertRaises(ValueError):
            parse_options(["--alias", "catalog"])
        self.assertTrue(parse_options(["--public"])["public"])

    def test_remove_user_keeps_premium(self):
        db = DB(":memory:")
        db.upsert_user(9, "b", "B")
        db.grant_premium(9, 30)
        db.remove_user(9)
        self.assertTrue(db.is_premium(9))
        self.assertEqual(db.all_user_ids(), [])

    def test_alias_case_insensitive_unique(self):
        import sqlite3
        db = DB(":memory:")
        db.create_link(hash_token(new_token()), 1, [(1, "u", "f")], alias="Foo")
        with self.assertRaises(sqlite3.IntegrityError):
            db.create_link(hash_token(new_token()), 1, [(2, "v", "g")],
                           alias="foo")
