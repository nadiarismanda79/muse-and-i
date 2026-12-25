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
        # Iterasi raksasa dari baris DB yang diubah tidak boleh jadi DoS.
        self.assertFalse(verify_password(
            "rahasia", "pbkdf2$999999999$00$00"))

    def test_duration(self):
        self.assertEqual(parse_duration("7d"), 7 * 86400)
        self.assertEqual(parse_duration("12h"), 12 * 3600)
        self.assertIsNone(parse_duration("never"))
        for bad in ("besok", "0", "0d", "99999w"):
            with self.assertRaises(ValueError, msg=bad):
                parse_duration(bad)


class RateLimitTest(unittest.TestCase):
    def test_bucket(self):
        rl = RateLimiter(capacity=2, refill_per_second=0.01)
        self.assertTrue(rl.allow(1))
        self.assertTrue(rl.allow(1))
        self.assertFalse(rl.allow(1))
        self.assertTrue(rl.allow(2))
        # Bucket per-aksi terpisah.
        self.assertTrue(rl.allow(1, action="catalog"))


class RotationTest(unittest.TestCase):
    def test_rotation_cycles_through_pool(self):
        from app.rotation import active_pool_channels, required_channels
        pool = list(range(10))
        day = 86400
        seen = [active_pool_channels(pool, 2, 3, now=d * day)
                for d in (0, 3, 6, 9, 12)]
        self.assertEqual(seen[0], [0, 1])
        self.assertEqual(seen[1], [2, 3])
        self.assertEqual(sorted(c for pair in seen for c in pair), pool)
        self.assertEqual(active_pool_channels(pool, 2, 3, now=day),
                         active_pool_channels(pool, 2, 3, now=2 * day))
        self.assertEqual(required_channels([-1], pool, 2, 3, [], now=0),
                         [-1, 0, 1])
        self.assertEqual(required_channels([], [], 2, 3, [5, 6]), [5, 6])


class ConfigTest(unittest.TestCase):
    BASE = {
        "API_ID": "123", "API_HASH": "a" * 32,
        "BOT_TOKEN": "123456789:" + "A" * 35,
        "OWNER_ID": "111", "DB_CHANNEL": "-100999",
    }

    def from_env(self, **overrides):
        env = dict(self.BASE)
        env.update(overrides)
        with mock.patch.dict(os.environ, env, clear=True):
            return Config.from_env()

    def test_valid_defaults(self):
        cfg = self.from_env()
        self.assertEqual(cfg.force_sub_mode, "balanced")
        self.assertEqual(cfg.premium_price_stars, 100)
        self.assertEqual(cfg.premium_plans, [(30, 100), (0, 250)])
        self.assertEqual(
            cfg.effective_premium_plans, [(30, 100), (0, 250)])
        self.assertFalse(cfg.premium_includes_vip_channels)
        self.assertEqual(cfg.vip_all_access_plans, [(30, 200), (0, 350)])
        self.assertEqual(cfg.donate_amounts, [10, 25, 50, 100])
        self.assertEqual(cfg.cs_max_daily_per_user, 10)
        self.assertTrue(cfg.database_path.endswith(
            os.path.join("data", "bot.db")))
        self.assertTrue(os.path.isabs(cfg.database_path))

    def test_premium_plans_parsing_and_legacy(self):
        cfg = self.from_env(PREMIUM_PLANS="30:120, 7:40; 14:75")
        self.assertEqual(cfg.premium_plans, [(7, 40), (14, 75), (30, 120)])
        # Custom legacy price/days tanpa PREMIUM_PLANS tetap dihormati.
        legacy = self.from_env(PREMIUM_DAYS="14", PREMIUM_PRICE_STARS="55")
        self.assertEqual(legacy.premium_plans, [])
        self.assertEqual(legacy.effective_premium_plans, [(14, 55)])
        # PREMIUM_PLANS kosong eksplisit -> single plan fallback.
        single = self.from_env(PREMIUM_PLANS="")
        self.assertEqual(single.effective_premium_plans, [(30, 100)])
        for bad in ("7:35,7:50", "7-35", "0:35", "7:0", "abc:35", "7:xyz"):
            with self.assertRaises(SystemExit, msg=bad):
                self.from_env(PREMIUM_PLANS=bad)

    def test_invalid_matrix_fails_fast(self):
        cases = [
            {"FORCE_SUB_MODE": "strictt"},
            {"FORCE_SUB_MODE": "strict "},  # spasi: strip -> valid, lihat bawah
            {"PREMIUM_PRICE_STARS": "-100"},
            {"PREMIUM_PRICE_STARS": "0"},
            {"PREMIUM_DAYS": "0"},
            {"FORCE_SUB_ACTIVE": "-3"},
            {"FORCE_SUB_POOL": "-1001,-1002", "FORCE_SUB_ACTIVE": "0"},
            {"FORCE_SUB_POOL": "-1001", "FORCE_SUB_ACTIVE": "2"},
            {"DATABASE_PATH": ""},
            {"DATABASE_PATH": "bot.db"},
            {"DEFAULT_LINK_TTL": "0"},
            {"DEFAULT_LINK_TTL": "besok"},
            {"OWNER_ID": "-5"},
            {"DB_CHANNEL": "12345"},
            {"API_ID": "0"},
            {"API_HASH": "REPLACE_API_HASH"},
            {"ADS_ENABLED": "true", "ADS_LINKS": ""},
            {"ADS_LINKS": "bukan-url"},
            {"ADS_COUNT": "99"},
            {"AUTO_DELETE_SECONDS": "-3600"},
            {"ADMINS": "-111"},
            {"FORCE_SUB_CHANNELS": "12345"},
            {"PROTECT_CONTENT": "mungkin"},
            # Fase D: cross-field & format kredensial.
            {"FORCE_SUB_CHANNELS": "-100999"},  # sama dengan DB_CHANNEL
            {"FORCE_SUB_POOL": "-1001", "FORCE_SUB_CHANNELS": "-1002"},
            {"FORCE_SUB_MOD": "strict"},  # typo prefix dikenal
            {"API_HASH": "bukan-hex"},
            {"BOT_TOKEN": "token-aneh"},
            {"DB_CHANNEL": "-999"},
            {"START_MESSAGE": "   "},
            {"ADS_LINKS": "https://"},
            {"FORCE_SUB_INVITE_LINKS": "-1005=https://evil.example/x"},
            {"FORCE_SUB_INVITE_LINKS": "-1005=https://t.me/+abc"},
        ]
        for case in cases:
            if case == {"FORCE_SUB_MODE": "strict "}:
                continue  # spasi ekor ditoleransi lewat strip
            with self.assertRaises(SystemExit, msg=str(case)):
                self.from_env(**case)
        self.assertEqual(
            self.from_env(FORCE_SUB_MODE=" strict ").force_sub_mode, "strict")

    def test_ads_button_text_default_and_custom(self):
        default_label = "Sponsor — kunjungi di sini"
        self.assertEqual(
            self.from_env(ADS_BUTTON_TEXT="").ads_button_text, default_label)
        self.assertEqual(
            self.from_env(ADS_BUTTON_TEXT="   ").ads_button_text, default_label)
        self.assertEqual(
            self.from_env(ADS_BUTTON_TEXT="Klik Promo Ini").ads_button_text,
            "Klik Promo Ini")
        with self.assertRaises(SystemExit):
            self.from_env(ADS_BUTTON_TEXT="x" * 101)


@unittest.skipUnless(HAS_PYROGRAM, "pyrogram tidak terpasang")
class ParseOptionsTest(unittest.TestCase):
    def test_strict_options(self):
        from app.bot import md_escape, parse_options
        for bad in (["--prce", "50"], ["--price", "-5"],
                    ["--alias", "catalog"], ["--alias", "catalog_12"],
                    ["--price", "50", "--price", "5"],
                    ["--password", "--once"],
                    ["--once", "--max", "100"],
                    ["--max", "100", "--once"],
                    ["--max", "99999999999"],
                    ["--expires", "0d"], ["--alias", "a!"]):
            with self.assertRaises(ValueError, msg=str(bad)):
                parse_options(bad)
        self.assertTrue(parse_options(["--public"])["public"])
        self.assertEqual(parse_options(["--once"])["max"], 1)
        self.assertEqual(md_escape("a_b[c](x)\\y"), r"a\_b\[c\]\(x\)\\y")


if __name__ == "__main__":
    unittest.main()
