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
