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
from app.db import DB
from app.ratelimit import RateLimiter
from app.tokens import (hash_password, hash_token, new_token, parse_duration,
                        valid_token_format, verify_password)

import importlib.util

HAS_PYROGRAM = importlib.util.find_spec("pyrogram") is not None


# --------------------------------------------------------------------------
# Unit dasar
# --------------------------------------------------------------------------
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
        self.assertTrue(cfg.database_path.endswith(
            os.path.join("data", "bot.db")))
        self.assertTrue(os.path.isabs(cfg.database_path))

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


# --------------------------------------------------------------------------
# Handler tests dengan fake client Pyrogram
# --------------------------------------------------------------------------
if HAS_PYROGRAM:
    from pyrogram.enums import ChatMemberStatus
    from pyrogram.errors import FloodWait, UserNotParticipant

    from app.bot import build_client

    class FakeUser:
        def __init__(self, uid, username=None, first_name="User"):
            self.id = uid
            self.username = username or f"user{uid}"
            self.first_name = first_name

    class FakeMessage:
        _next_id = [1000]

        def __init__(self, user, text=None, chat_id=None, command=None):
            FakeMessage._next_id[0] += 1
            self.id = FakeMessage._next_id[0]
            self.from_user = user
            self.chat = types.SimpleNamespace(
                id=chat_id if chat_id is not None else user.id)
            self.text = text
            self.command = command or []
            self.caption = None
            self.media = None
            self.media_group_id = None
            self.reply_to_message = None
            self.empty = False
            self.service = None
            self.successful_payment = None
            self.payment_refunded = None
            for attr in ("document", "video", "audio", "photo", "animation",
                         "voice", "video_note", "sticker"):
                setattr(self, attr, None)
            self.replies = []
            self.documents = []
            self.photos = []
            self.edits = []

        async def reply(self, text, **kwargs):
            self.replies.append((text, kwargs))
            return FakeMessage(self.from_user, chat_id=self.chat.id)

        async def reply_document(self, document, caption=None, **kwargs):
            self.documents.append((document, caption))
            return FakeMessage(self.from_user, chat_id=self.chat.id)

        async def reply_photo(self, photo, caption=None, **kwargs):
            self.photos.append((photo, caption))
            return FakeMessage(self.from_user, chat_id=self.chat.id)

        async def edit(self, text, **kwargs):
            self.edits.append(text)
            return self

        async def copy(self, chat_id, **kwargs):
            copied = FakeMessage(self.from_user, chat_id=chat_id)
            copied.caption = self.caption
            return copied

    class FakeQuery:
        def __init__(self, user, data, message=None):
            self.from_user = user
            self.data = data
            self.message = message or FakeMessage(user)
            self.answers = []

        async def answer(self, *args, **kwargs):
            self.answers.append((args, kwargs))

    class FakeClient:
        def __init__(self, *args, **kwargs):
            self.kwargs = kwargs
            self.sent = []
            self.invoices = []
            self.copies = []
            self.deleted = []
            self.pre_checkout_answers = []
            self.refunds = []
            self.joined = {}  # user_id -> set(channel_id); absen = semua join
            self.copy_failures = {}  # message_id -> exception (sekali)
            self.delete_error = None
            self.history = []

        def on_message(self, filter_=None, group=0):
            def decorator(func):
                return func
            return decorator

        def on_callback_query(self, filter_=None):
            def decorator(func):
                return func
            return decorator

        def add_handler(self, handler):
            pass

        async def get_me(self):
            return types.SimpleNamespace(id=999, username="testbot")

        async def get_chat(self, chat_id):
            from pyrogram.enums import ChatType
            return types.SimpleNamespace(
                id=chat_id, title=f"Channel {chat_id}", type=ChatType.CHANNEL,
                # DB channel (-1001) privat; force-sub punya username.
                username=None if chat_id == -1001
                else f"chan{abs(chat_id)}")

        async def get_chat_member(self, chat_id, user_id):
            if user_id == 999:
                return types.SimpleNamespace(
                    status=ChatMemberStatus.ADMINISTRATOR, is_member=True)
            joined = self.joined.get(user_id)
            if joined is not None and chat_id not in joined:
                raise UserNotParticipant()
            return types.SimpleNamespace(
                status=ChatMemberStatus.MEMBER, is_member=True)

        async def send_message(self, chat_id, text, **kwargs):
            self.sent.append((chat_id, text))
            return FakeMessage(FakeUser(999), chat_id=chat_id)

        async def send_invoice(self, chat_id, **kwargs):
            self.invoices.append((chat_id, kwargs))
            return FakeMessage(FakeUser(999), chat_id=chat_id)

        async def copy_message(self, chat_id, from_chat_id, message_id,
                               **kwargs):
            if message_id in self.copy_failures:
                raise self.copy_failures.pop(message_id)
            self.copies.append((chat_id, from_chat_id, message_id, kwargs))
            return FakeMessage(FakeUser(999), chat_id=chat_id)

        async def delete_messages(self, chat_id, message_id):
            if self.delete_error is not None:
                raise self.delete_error
            self.deleted.append((chat_id, message_id))

        async def edit_message_text(self, chat_id, message_id, text):
            self.sent.append((chat_id, text))

        async def answer_pre_checkout_query(self, query_id, success,
                                            error=None):
            self.pre_checkout_answers.append((query_id, success, error))

        async def refund_star_payment(self, user_id, charge_id):
            self.refunds.append((user_id, charge_id))

        async def get_chat_history(self, chat_id, limit=0, offset_id=0):
            for message in self.history[:limit]:
                yield message

    def make_app(clock=None, **cfg_overrides):
        tmp = tempfile.mkdtemp()
        cfg = Config(
            api_id=1, api_hash="x", bot_token="1:x", owner_id=1,
            db_channel=-1001, admins=[2],
            database_path=os.path.join(tmp, "bot.db"),
            qr_enabled=False, **cfg_overrides)
        db = DB(":memory:")
        app = build_client(cfg, client_factory=FakeClient, db=db,
                           clock=clock)
        return app, db, cfg

    def payment_msg(user, payload, amount, charge, currency="XTR"):
        msg = FakeMessage(user)
        msg.successful_payment = types.SimpleNamespace(
            currency=currency, total_amount=amount,
            payload=payload, telegram_payment_charge_id=charge,
            provider_payment_charge_id="prov")
        return msg

    class HandlerTest(unittest.IsolatedAsyncioTestCase):
        async def test_paid_password_link_full_flow(self):
            app, db, _ = make_app(force_sub_channels=[-10])
            app.joined[3] = {-10}
            lid = db.create_link(
                hash_token(new_token()), 1, [(10, "u", "film.mp4")],
                price_stars=50, max_downloads=1,
                password_hash=hash_password("rahasia"), label="Film")
            buyer = FakeUser(3)
            # Invoice wajib menyebut password + kewajiban join channel.
            await app._open_link(FakeMessage(buyer), db.get_link_by_id(lid),
                                 buyer)
            self.assertEqual(len(app.invoices), 1)
            description = app.invoices[0][1]["description"]
            self.assertIn("berpassword", description)
            self.assertIn("join channel", description)
            # Bayar: link pribadi dibuat, password diminta, file belum kirim.
            msg = payment_msg(buyer, f"link:{lid}:50", 50, "charge-1")
            await app._handlers["paid"](app, msg)
            self.assertTrue(db.has_purchased(3, lid))
            self.assertEqual(app.copies, [])
            self.assertTrue(any("link pribadimu" in t
                                for t, _ in msg.replies))
            self.assertTrue(any("password" in t.lower()
                                for t, _ in msg.replies))
            # Redelivery pembayaran yang sama: tidak ada link/kiriman kedua.
            msg2 = payment_msg(buyer, f"link:{lid}:50", 50, "charge-1")
            await app._handlers["paid"](app, msg2)
            self.assertEqual(db.stats()["links_total"], 1)
            self.assertEqual(db.stats()["bound_links"], 1)
            self.assertEqual(app.copies, [])
            # Password benar -> file terkirim dari link pribadi.
            pw = FakeMessage(buyer, text="rahasia")
            from pyrogram import StopPropagation
            with self.assertRaises(StopPropagation):
                await app._handlers["password_reply"](app, pw)
            self.assertEqual(len(app.copies), 1)
            # Counter induk dikreditkan siklus pengiriman pembeli.
            self.assertEqual(db.get_link_by_id(lid)["downloads"], 1)

        async def test_paid_quota_is_per_buyer(self):
            app, db, _ = make_app()
            lid = db.create_link(hash_token(new_token()), 1,
                                 [(10, "u", "f")], price_stars=10,
                                 max_downloads=1, label="Ebook")
            for uid in (3, 4):
                msg = payment_msg(FakeUser(uid), f"link:{lid}:10", 10,
                                  f"charge-{uid}")
                await app._handlers["paid"](app, msg)
            self.assertEqual(len(app.copies), 2)
            self.assertEqual(db.get_link_by_id(lid)["downloads"], 2)
            # Pembeli pertama membuka lagi: bound mati -> ditawari beli
            # ulang (invoice baru), bukan terkunci selamanya.
            buyer = FakeUser(3)
            msg = FakeMessage(buyer)
            await app._open_link(msg, db.get_link_by_id(lid), buyer)
            self.assertEqual(len(app.copies), 2)
            self.assertEqual(len(app.invoices), 1)

        async def test_premium_redelivery_and_refund(self):
            app, db, _ = make_app()
            user = FakeUser(3)
            await app._handlers["paid"](
                app, payment_msg(user, "premium:100", 100, "p-1"))
            until = db.premium_until(3)
            self.assertTrue(db.is_premium(3))
            await app._handlers["paid"](
                app, payment_msg(user, "premium:100", 100, "p-1"))
            self.assertEqual(db.premium_until(3), until)  # tidak dobel
            msg = FakeMessage(user)
            msg.payment_refunded = types.SimpleNamespace(
                telegram_payment_charge_id="p-1")
            await app._handlers["payment_refunded"](app, msg)
            self.assertFalse(db.is_premium(3))

        async def test_payment_mismatch_recorded_and_alarmed(self):
            app, db, _ = make_app()
            user = FakeUser(3)
            msg = payment_msg(user, "premium:100", 50, "bad-1")
            await app._handlers["paid"](app, msg)
            purchase = db.get_purchase("bad-1")
            self.assertEqual(purchase["status"], "rejected")
            self.assertFalse(db.is_premium(3))
            self.assertTrue(any(chat == 1 for chat, _ in app.sent))

        async def test_catalog_idor_rejected_public_ok(self):
            app, db, _ = make_app()
            private_id = db.create_link(hash_token(new_token()), 1,
                                        [(10, "u", "rahasia")],
                                        label="Rahasia")
            public_id = db.create_link(hash_token(new_token()), 1,
                                       [(11, "v", "publik")],
                                       label="Publik", public=True)
            user = FakeUser(3)
            query = FakeQuery(user, f"open:{private_id}")
            await app._handlers["catalog_open"](app, query)
            self.assertEqual(app.copies, [])
            query2 = FakeQuery(user, f"open:{public_id}")
            await app._handlers["catalog_open"](app, query2)
            self.assertEqual(len(app.copies), 1)

        async def test_ban_matrix_and_admin_tiers(self):
            app, db, _ = make_app()
            db.set_banned(9, True)
            banned = FakeUser(9)
            for name, msg in (
                    ("start", FakeMessage(banned, text="/start")),
                    ("catalog_cmd", FakeMessage(banned)),
                    ("premium_cmd", FakeMessage(banned)),
                    ("help_cmd", FakeMessage(banned))):
                await app._handlers[name](app, msg)
            query = FakeQuery(banned, "buy_premium")
            await app._handlers["buy_premium_button"](app, query)
            self.assertEqual(app.invoices, [])
            self.assertEqual(app.copies, [])
            # Admin non-owner tidak bisa backup/export/ban admin.
            admin = FakeUser(2)
            for name in ("backup_cmd", "export_cmd"):
                msg = FakeMessage(admin)
                await app._handlers[name](app, msg)
                self.assertTrue(any("owner" in t for t, _ in msg.replies),
                                name)
                self.assertEqual(msg.documents, [])
            msg = FakeMessage(admin, command=["ban", "1"])
            await app._handlers["ban"](app, msg)
            self.assertFalse(db.is_banned(1))
            # Admin ter-ban ditolak semua perintah admin.
            db.set_banned(2, True)
            msg = FakeMessage(admin)
            await app._handlers["menu_cmd"](app, msg)
            self.assertTrue(any("dicabut" in t for t, _ in msg.replies))
            msg = FakeMessage(admin, text="halo")
            msg.media = object()
            await app._handlers["admin_upload"](app, msg)
            self.assertTrue(any("dicabut" in t for t, _ in msg.replies))

        async def test_owner_backup_works(self):
            app, db, _ = make_app()
            owner = FakeUser(1)
            msg = FakeMessage(owner)
            await app._handlers["backup_cmd"](app, msg)
            self.assertEqual(len(msg.documents), 1)
            self.assertIn("SHA-256", msg.documents[0][1])

        async def test_force_sub_assignment_survives_rotation(self):
            t0 = 259200 * 1000  # periode rotasi persis: pool [-10,-11]
            clock = [float(t0)]
            app, db, cfg = make_app(
                clock=lambda: clock[0],
                force_sub_pool=[-10, -11, -12, -13], force_sub_active=2,
                force_sub_rotate_days=3, force_sub_mode="balanced",
                force_sub_recheck_hours=6, force_sub_lock_days=30)
            user_id = 3
            app.joined[user_id] = {-10, -11}
            self.assertEqual(await app._force_sub_ok(user_id), [])
            # 4 hari kemudian rotasi sudah pindah ke [-12,-13], tetapi
            # assignment lama (30 hari) tetap yang ditagih.
            clock[0] = t0 + 4 * 86400
            self.assertEqual(await app._force_sub_ok(user_id), [])
            # Channel fixed baru langsung ditagih walau assignment berlaku.
            cfg.force_sub_fixed = [-99]
            self.assertEqual(await app._force_sub_ok(user_id), [-99])
            app.joined[user_id].add(-99)
            self.assertEqual(await app._force_sub_ok(user_id), [])
            # Setelah assignment berakhir, channel periode berjalan ditagih.
            clock[0] = t0 + 34 * 86400
            missing = await app._force_sub_ok(user_id)
            self.assertTrue(missing)
            self.assertNotIn(-10, missing)

        async def test_force_sub_loose_no_recheck_until_assignment_end(self):
            t0 = 259200 * 1000
            clock = [float(t0)]
            app, db, cfg = make_app(
                clock=lambda: clock[0],
                force_sub_pool=[-10, -11, -12, -13], force_sub_active=2,
                force_sub_rotate_days=3, force_sub_mode="loose",
                force_sub_lock_days=30)
            app.joined[3] = {-10, -11}
            self.assertEqual(await app._force_sub_ok(3), [])
            app.joined[3] = set()  # left semua channel
            clock[0] = t0 + 10 * 86400
            self.assertEqual(await app._force_sub_ok(3), [])

        async def test_deliver_partial_journal_retry_only_failed(self):
            app, db, _ = make_app()
            lid = db.create_link(hash_token(new_token()), 1,
                                 [(10, "u", "a"), (11, "v", "b")],
                                 max_downloads=1)
            app.copy_failures[11] = RuntimeError("gagal")
            user = FakeUser(3)
            msg = FakeMessage(user)
            await app._open_link(msg, db.get_link_by_id(lid), user)
            self.assertEqual(len(app.copies), 1)
            # Parsial MENGONSUMSI kuota (jurnal), bukan mengembalikan.
            self.assertEqual(db.get_link_by_id(lid)["downloads"], 1)
            # Retry hanya mengirim item yang gagal, tanpa kuota baru.
            msg2 = FakeMessage(user)
            await app._open_link(msg2, db.get_link_by_id(lid), user)
            self.assertEqual([c[2] for c in app.copies], [10, 11])
            # Siklus lengkap: buka lagi kena kuota habis.
            msg3 = FakeMessage(user)
            await app._open_link(msg3, db.get_link_by_id(lid), user)
            self.assertEqual(len(app.copies), 2)
            self.assertTrue(any("Kuota" in t for t, _ in msg3.replies))

        async def test_deliver_zero_sent_returns_quota(self):
            app, db, _ = make_app()
            lid = db.create_link(hash_token(new_token()), 1,
                                 [(10, "u", "a")], max_downloads=1)
            app.copy_failures[10] = RuntimeError("gagal")
            user = FakeUser(3)
            await app._open_link(FakeMessage(user),
                                 db.get_link_by_id(lid), user)
            self.assertEqual(db.get_link_by_id(lid)["downloads"], 0)
            await app._open_link(FakeMessage(user),
                                 db.get_link_by_id(lid), user)
            self.assertEqual(len(app.copies), 1)

        async def test_broadcast_queue_resume_and_floodwait(self):
            app, db, _ = make_app()
            db.upsert_user(3, "a", "A")
            db.upsert_user(4, "b", "B")
            bid = db.create_broadcast(1, "text", "halo", None, None, [3, 4])
            db.mark_recipient(bid, 3, "sent")
            processed = await app._process_broadcast_batch()
            self.assertEqual(processed, 1)  # hanya user 4, tanpa duplikat
            self.assertEqual(db.broadcast_progress(bid)["sent"], 2)
            # FloodWait: penerima tetap pending dengan jadwal retry.
            bid2 = db.create_broadcast(1, "copy", None, -1001, 77, [3])
            app.copy_failures[77] = FloodWait(120)
            await app._process_broadcast_batch()
            row = db.next_broadcast_recipients(now=int(time.time()) + 1000)
            self.assertEqual(len(row), 1)
            self.assertEqual(row[0]["broadcast_id"], bid2)

        async def test_cleanup_delivery_backoff_and_dead_letter(self):
            app, db, _ = make_app()
            past = int(time.time()) - 10
            db.schedule_delete(3, 50, past)
            app.delete_error = RuntimeError("sementara")
            await app._process_cleanup_once()
            rows = db.due_deliveries(now=int(time.time()) + 10000)
            self.assertEqual(rows[0]["attempts"], 1)

            class MessageIdInvalid(Exception):
                pass
            db.schedule_delete(3, 51, past)
            app.delete_error = MessageIdInvalid()
            await app._process_cleanup_once()
            remaining = [r["message_id"] for r in
                         db.due_deliveries(now=int(time.time()) + 100000)]
            self.assertNotIn(51, remaining)

        async def test_pre_checkout_rejects_already_bought(self):
            app, db, _ = make_app()
            lid = db.create_link(hash_token(new_token()), 1,
                                 [(10, "u", "f")], price_stars=50)
            db.record_payment_received("c1", 3, lid, 50, "XTR",
                                       f"link:{lid}:50")
            db.fulfill_link_purchase(
                "c1", lid, 3, hash_token(new_token()), [(10, "u", "f")],
                None, None, None, "F", 1)
            query = types.SimpleNamespace(
                id="q1", payload=f"link:{lid}:50",
                from_user=FakeUser(3), total_amount=50, currency="XTR")
            await app._handlers["pre_checkout"](app, query)
            self.assertEqual(app.pre_checkout_answers[0][1], False)

        async def test_album_becomes_one_link(self):
            app, db, _ = make_app()
            admin = FakeUser(1)
            for _ in range(3):
                msg = FakeMessage(admin)
                msg.media = object()
                msg.media_group_id = "album-1"
                await app._handlers["admin_upload"](app, msg)
            await asyncio.sleep(2.3)
            self.assertEqual(db.stats()["links_total"], 1)
            self.assertEqual(db.stats()["files"], 3)

    class FaseAFRegressionTest(unittest.IsolatedAsyncioTestCase):
        async def test_skip_updates_false_and_preflight(self):
            app, db, _ = make_app(force_sub_channels=[-10])
            self.assertIs(app.kwargs.get("skip_updates"), False)
            await app._preflight()  # DB privat CHANNEL + bot admin fsub

        async def test_real_pyrofork_payment_contract(self):
            from pyrogram.types import (PaymentRefunded, PreCheckoutQuery,
                                        SuccessfulPayment, User)
            app, db, _ = make_app()
            lid = db.create_link(hash_token(new_token()), 1,
                                 [(10, "u", "f")], price_stars=50)
            buyer = User(id=3, first_name="B", username="buyer")
            query = PreCheckoutQuery(
                id="q-real", from_user=buyer, currency="XTR",
                total_amount=50, payload=f"link:{lid}:50")
            await app._handlers["pre_checkout"](app, query)
            self.assertEqual(app.pre_checkout_answers[-1][1], True)
            msg = FakeMessage(FakeUser(3))
            msg.successful_payment = SuccessfulPayment(
                currency="XTR", total_amount=50,
                payload=f"link:{lid}:50",
                telegram_payment_charge_id="real-1",
                provider_payment_charge_id="prov")
            await app._handlers["paid"](app, msg)
            self.assertTrue(db.has_active_purchase(3, lid))
            self.assertEqual(len(app.copies), 1)
            refund_msg = FakeMessage(FakeUser(3))
            refund_msg.payment_refunded = PaymentRefunded(
                user=buyer, currency="XTR", total_amount=50,
                telegram_payment_charge_id="real-1",
                provider_payment_charge_id="prov",
                payload=f"link:{lid}:50")
            await app._handlers["payment_refunded"](app, refund_msg)
            self.assertFalse(db.has_active_purchase(3, lid))

        async def test_admin_password_not_double_processed(self):
            from pyrogram import StopPropagation
            app, db, _ = make_app()
            lid = db.create_link(
                hash_token(new_token()), 1, [(10, "u", "f")],
                password_hash=hash_password("rahasia"))
            admin = FakeUser(1)
            await app._open_link(FakeMessage(admin),
                                 db.get_link_by_id(lid), admin)
            pw = FakeMessage(admin, text="rahasia")
            with self.assertRaises(StopPropagation):
                await app._handlers["password_reply"](app, pw)
            # Tidak ada link baru dari teks password.
            self.assertEqual(db.stats()["links_total"], 1)

        async def test_revoke_cascade_and_extend_bound(self):
            app, db, _ = make_app()
            expires = int(time.time()) + 86400
            lid = db.create_link(hash_token(new_token()), 1,
                                 [(10, "u", "f")], price_stars=10,
                                 expires_at=expires)
            await app._handlers["paid"](
                app, payment_msg(FakeUser(3), f"link:{lid}:10", 10, "rc-1"))
            bound = db.bound_link_for_purchase(3, lid)
            self.assertEqual(bound["parent_link_id"], lid)
            db.extend_by_id(lid, 86400)
            self.assertGreater(
                db.get_link_by_id(bound["id"])["expires_at"], expires)
            changed, buyers = db.revoke_cascade(lid)
            self.assertTrue(changed)
            self.assertEqual(buyers, [3])
            self.assertTrue(db.get_link_by_id(bound["id"])["revoked"])
            self.assertFalse(db.has_active_purchase(3, lid))

        async def test_rebuy_after_bound_quota_dead(self):
            app, db, _ = make_app()
            lid = db.create_link(hash_token(new_token()), 1,
                                 [(10, "u", "f")], price_stars=10,
                                 max_downloads=1)
            await app._handlers["paid"](
                app, payment_msg(FakeUser(3), f"link:{lid}:10", 10, "rb-1"))
            self.assertFalse(db.has_active_purchase(3, lid))
            # Beli lagi diizinkan pre-checkout.
            query = types.SimpleNamespace(
                id="q-rb", payload=f"link:{lid}:10",
                from_user=FakeUser(3), total_amount=10, currency="XTR")
            await app._handlers["pre_checkout"](app, query)
            self.assertEqual(app.pre_checkout_answers[-1][1], True)
            await app._handlers["paid"](
                app, payment_msg(FakeUser(3), f"link:{lid}:10", 10, "rb-2"))
            self.assertEqual(len(app.copies), 2)

        async def test_resume_unverified_received_rejected(self):
            app, db, _ = make_app()
            lid = db.create_link(hash_token(new_token()), 1,
                                 [(10, "u", "f")], price_stars=50)
            # Baris received jumlah salah (simulasi crash sebelum verify).
            db.record_payment_received("bad-resume", 3, lid, 5, "XTR",
                                       f"link:{lid}:50")
            user = FakeUser(3)
            msg = FakeMessage(user)
            await app._open_link(msg, db.get_link_by_id(lid), user)
            self.assertEqual(db.get_purchase("bad-resume")["status"],
                             "rejected")
            self.assertEqual(app.copies, [])

        async def test_fulfill_after_refund_rejected_and_premium_interval(self):
            db = DB(":memory:")
            db.upsert_user(9, "b", "B")
            db.record_payment_received("x1", 9, None, 100, "XTR",
                                       "premium:100", premium_days=30)
            db.mark_refunded("x1")
            with self.assertRaises(ValueError):
                db.fulfill_premium("x1", 9, 30)
            # Refund premium lama tidak memotong premium baru.
            now = int(time.time())
            db.record_payment_received("old", 9, None, 100, "XTR",
                                       "premium:100", premium_days=30)
            db.fulfill_premium("old", 9, 30, now=now - 40 * 86400)
            db.record_payment_received("new", 9, None, 100, "XTR",
                                       "premium:100", premium_days=30)
            until, _ = db.fulfill_premium("new", 9, 30, now=now)
            db.mark_refunded("old", now=now)
            self.assertEqual(db.premium_until(9), until)
            self.assertTrue(db.is_premium(9))

        async def test_password_lockout(self):
            db = DB(":memory:")
            lid = db.create_link(hash_token(new_token()), 1,
                                 [(1, "u", "f")],
                                 password_hash=hash_password("rahasia"))
            locked = 0
            for uid in range(100, 120):
                _n, locked = db.record_password_guess(lid, uid)
            self.assertGreater(locked, time.time())
            self.assertGreater(db.password_locked_until(lid), time.time())

        async def test_admin_tier_own_links_only(self):
            app, db, _ = make_app()
            owner_link = db.create_link(hash_token(new_token()), 1,
                                        [(10, "u", "f")], alias="milikowner")
            admin = FakeUser(2)
            msg = FakeMessage(admin, command=["revoke", "milikowner"])
            await app._handlers["revoke"](app, msg)
            self.assertFalse(db.get_link_by_id(owner_link)["revoked"])
            self.assertTrue(any("miliknya" in t or "buatannya" in t
                                for t, _ in msg.replies))
            # Broadcast khusus owner.
            msg = FakeMessage(admin, text="/broadcast halo",
                              command=["broadcast", "halo"])
            await app._handlers["broadcast"](app, msg)
            self.assertTrue(any("owner" in t for t, _ in msg.replies))

        async def test_broadcast_zero_recipients_and_floodwait_no_burn(self):
            app, db, _ = make_app()
            bid = db.create_broadcast(1, "text", "halo", None, None, [])
            await app._process_broadcast_batch()
            self.assertIsNotNone(db.get_broadcast(bid)["done_at"])
            db.upsert_user(3, "a", "A")
            bid2 = db.create_broadcast(1, "copy", None, -1001, 77, [3])
            app.copy_failures[77] = FloodWait(120)
            await app._process_broadcast_batch()
            row = db.next_broadcast_recipients(
                now=int(time.time()) + 1000)[0]
            self.assertEqual(row["broadcast_id"], bid2)
            self.assertEqual(row["attempts"], 0)  # FloodWait tak membakar

        async def test_inline_only_user_not_broadcast_recipient(self):
            db = DB(":memory:")
            db.upsert_user(5, "inline", "I", started=False)
            db.upsert_user(6, "chat", "C", started=True)
            self.assertEqual(db.all_user_ids(), [6])
            self.assertFalse(db.user_broadcastable(5))

        async def test_schema_future_and_migration_v2_bound(self):
            with tempfile.TemporaryDirectory() as tmp:
                path = os.path.join(tmp, "bot.db")
                conn = sqlite3.connect(path)
                conn.executescript(
                    "CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);"
                    "INSERT INTO meta VALUES('schema_version','99');")
                conn.commit(); conn.close()
                with self.assertRaises(RuntimeError):
                    DB(path)
            with tempfile.TemporaryDirectory() as tmp:
                path = os.path.join(tmp, "bot.db")
                db = DB(path)
                lid = db.create_link(hash_token(new_token()), 1,
                                     [(1, "u", "f")], price_stars=10)
                db.record_payment_received("m1", 3, lid, 10, "XTR",
                                           f"link:{lid}:10")
                bound_id, _ = db.fulfill_link_purchase(
                    "m1", lid, 3, hash_token(new_token()), [(1, "u", "f")],
                    None, None, None, "F", 1)
                # Simulasikan v2: hapus parent + turunkan versi.
                db.conn.execute(
                    "UPDATE links SET parent_link_id=NULL WHERE id=?",
                    (bound_id,))
                db.conn.execute(
                    "UPDATE meta SET value='2' WHERE key='schema_version'")
                db.conn.commit(); db.close()
                db = DB(path)
                self.assertEqual(
                    db.get_link_by_id(bound_id)["parent_link_id"], lid)
                db.close()

        async def test_catalog_umum_vs_general_and_alias_rules(self):
            from app.bot import parse_options
            db = DB(":memory:")
            db.create_link(hash_token(new_token()), 1, [(1, "u", "f")],
                           label="UmumAsli", category="Umum", public=True)
            db.create_link(hash_token(new_token()), 1, [(2, "v", "g")],
                           label="TanpaKategori", public=True)
            cats = {(c["name"], c["general"]): c["n"]
                    for c in db.catalog_categories()}
            self.assertEqual(cats[("Umum", 0)], 1)
            self.assertEqual(cats[("Umum", 1)], 1)
            self.assertEqual(
                [r["label"] for r in db.catalog_links(
                    category="Umum", general=True)], ["TanpaKategori"])
            with self.assertRaises(ValueError):
                parse_options(["--alias", "12345"])
            with self.assertRaises(ValueError):
                parse_options(["--password", "abc"])
            with self.assertRaises(ValueError):
                db.create_link(hash_token(new_token()), 1, [])

        async def test_heartbeat_future_rejected(self):
            from app import healthcheck
            with tempfile.TemporaryDirectory() as tmp:
                dbpath = os.path.join(tmp, "bot.db")
                with mock.patch.dict(os.environ,
                                     {"DATABASE_PATH": dbpath}):
                    pathlib.Path(tmp, "heartbeat").write_text(
                        str(int(time.time()) + 3600))
                    self.assertEqual(healthcheck.main(), 1)
                    pathlib.Path(tmp, "heartbeat").write_text(
                        str(int(time.time())))
                    self.assertEqual(healthcheck.main(), 0)

        async def test_dedup_claim_update(self):
            db = DB(":memory:")
            self.assertTrue(db.claim_update("m:1:2:genlink"))
            self.assertFalse(db.claim_update("m:1:2:genlink"))

        async def test_sweeper_rejects_revoked_and_expired_pending_purchase(self):
            app, db, _ = make_app()
            now_ts = int(time.time())
            # Link dicabut sebelum sweeper jalan.
            lid_revoked = db.create_link(
                hash_token(new_token()), 1, [(10, "u1", "f1")],
                price_stars=50, expires_at=now_ts + 3600)
            db.record_payment_received(
                "sw-rev", 3, lid_revoked, 50, "XTR",
                f"link:{lid_revoked}:50")
            db.set_purchase_status("sw-rev", "pending")
            db.revoke_cascade(lid_revoked)
            db._run("UPDATE purchases SET at=? WHERE charge_id='sw-rev'",
                    (now_ts - 700,))
            # Link kedaluwarsa sebelum sweeper jalan.
            lid_exp = db.create_link(
                hash_token(new_token()), 1, [(11, "u2", "f2")],
                price_stars=50, expires_at=now_ts - 10)
            db.record_payment_received(
                "sw-exp", 4, lid_exp, 50, "XTR",
                f"link:{lid_exp}:50")
            db.set_purchase_status("sw-exp", "pending")
            db._run("UPDATE purchases SET at=? WHERE charge_id='sw-exp'",
                    (now_ts - 700,))
            await app._process_cleanup_once()
            p_rev = db.get_purchase("sw-rev")
            p_exp = db.get_purchase("sw-exp")
            self.assertEqual(p_rev["status"], "rejected")
            self.assertIsNone(p_rev["bound_link_id"])
            self.assertEqual(p_exp["status"], "rejected")
            self.assertIsNone(p_exp["bound_link_id"])

        async def test_force_sub_emptied_pool_stops_enforcing_old_assignment(self):
            from pyrogram.enums import ChatMemberStatus
            app, db, _ = make_app(
                force_sub_fixed=[-1002], force_sub_pool=[])
            now_ts = int(time.time())
            db.set_force_sub_pass(
                77, [-10099], now_ts - 10, now_ts + 86400 * 20,
                fixed_channels=[-1002])

            async def fake_member(ch, uid):
                if ch == -1002:
                    return types.SimpleNamespace(
                        status=ChatMemberStatus.MEMBER, is_member=True)
                return types.SimpleNamespace(
                    status=ChatMemberStatus.LEFT, is_member=False)

            app.get_chat_member = fake_member
            missing = await app._force_sub_ok(77)
            self.assertEqual(missing, [])

        async def test_reserve_delivery_resume_checks_revoked_and_expired(self):
            db = DB(":memory:")
            now_ts = int(time.time())
            lid = db.create_link(
                hash_token(new_token()), 1,
                [(20, "u2", "c1"), (21, "u3", "c2")],
                expires_at=now_ts + 3600)
            self.assertEqual(db.reserve_delivery(lid, 55, now=now_ts), "new")
            db.mark_delivery_item(lid, 55, 20, "sent", now=now_ts)
            db.finish_delivery(lid, 55, complete=False, now=now_ts)
            # Link masih aktif -> tetap resume.
            self.assertEqual(
                db.reserve_delivery(lid, 55, now=now_ts), "resume")
            # Link kedaluwarsa -> expired.
            self.assertEqual(
                db.reserve_delivery(lid, 55, now=now_ts + 7200), "expired")
            # Link dicabut -> missing.
            db.revoke_by_id(lid)
            self.assertEqual(
                db.reserve_delivery(lid, 55, now=now_ts), "missing")

        async def test_password_reply_preserves_catalog_basis(self):
            from pyrogram import StopPropagation
            app, db, _ = make_app()
            lid = db.create_link(
                hash_token(new_token()), 1, [(10, "u", "f")],
                password_hash=hash_password("rahasia"), public=True)
            user = FakeUser(3)
            await app._open_link(
                FakeMessage(user), db.get_link_by_id(lid), user,
                basis="catalog")
            # Admin tarik link dari katalog sebelum user memasukkan password.
            db.set_public(lid, False)
            pw = FakeMessage(user, text="rahasia")
            with self.assertRaises(StopPropagation):
                await app._handlers["password_reply"](app, pw)
            self.assertEqual(app.copies, [])

    class Gelombang1RegressionTest(unittest.IsolatedAsyncioTestCase):
        """Regresi audit Gelombang 1: /batch owner-only, quota_used,
        claim-first pembayaran, sesi password persisten, lock delivery,
        token sebelum alias."""

        async def test_batch_owner_only(self):
            app, db, _ = make_app()
            admin = FakeUser(2)  # admin non-owner
            msg = FakeMessage(admin, command=["batch", "1", "501",
                                              "--public"])
            await app._handlers["batch"](app, msg)
            self.assertTrue(any("owner" in t for t, _ in msg.replies))
            self.assertEqual(db.stats()["links_total"], 0)
            # Owner tetap bisa.
            owner = FakeUser(1)
            for mid in (10, 11):
                m = FakeMessage(owner)
                m.id = mid
                app.history.append(m)
            msg = FakeMessage(owner, command=["batch", "10", "11"])
            await app._handlers["batch"](app, msg)
            self.assertEqual(db.stats()["links_total"], 1)
            self.assertEqual(db.stats()["files"], 2)
            from app.bot import HELP_TEXT
            self.assertGreater(HELP_TEXT.index("/batch"),
                               HELP_TEXT.index("**Owner saja**"))

        async def test_admin_test_does_not_burn_once_quota(self):
            app, db, _ = make_app()
            lid = db.create_link(hash_token(new_token()), 1,
                                 [(10, "u", "f")], max_downloads=1)
            owner, user, user2 = FakeUser(1), FakeUser(3), FakeUser(4)
            await app._open_link(FakeMessage(owner),
                                 db.get_link_by_id(lid), owner)
            row = db.get_link_by_id(lid)
            self.assertEqual((row["downloads"], row["quota_used"]), (1, 0))
            await app._open_link(FakeMessage(user),
                                 db.get_link_by_id(lid), user)
            self.assertEqual(len(app.copies), 2)  # penerima sah dapat
            row = db.get_link_by_id(lid)
            self.assertEqual((row["downloads"], row["quota_used"]), (2, 1))
            msg = FakeMessage(user2)
            await app._open_link(msg, db.get_link_by_id(lid), user2)
            self.assertEqual(len(app.copies), 2)  # kuota kini habis
            self.assertTrue(any("Kuota" in t for t, _ in msg.replies))

        async def test_paid_public_max1_stays_in_catalog(self):
            app, db, _ = make_app()
            lid = db.create_link(hash_token(new_token()), 1,
                                 [(10, "u", "f")], price_stars=50,
                                 max_downloads=1, label="Ebook",
                                 public=True)
            for uid in (3, 4):  # dua pembeli berurutan
                await app._handlers["paid"](
                    app, payment_msg(FakeUser(uid), f"link:{lid}:50", 50,
                                     f"charge-{uid}"))
                # --max = kuota per pembeli: katalog tidak boleh hilang
                # setelah pembeli pertama.
                self.assertEqual(
                    [r["id"] for r in db.catalog_links()], [lid])
                self.assertTrue(db.catalog_eligible(
                    db.get_link_by_id(lid)))
            self.assertEqual(len(app.copies), 2)
            parent = db.get_link_by_id(lid)
            self.assertEqual(
                (parent["downloads"], parent["quota_used"]), (2, 0))

        def test_quota_migration_v3_backfill(self):
            with tempfile.TemporaryDirectory() as tmp:
                path = os.path.join(tmp, "bot.db")
                db = DB(path)
                free = db.create_link(hash_token(new_token()), 1,
                                      [(1, "u", "f")], max_downloads=5)
                paid = db.create_link(hash_token(new_token()), 1,
                                      [(2, "v", "g")], price_stars=50,
                                      max_downloads=1)
                bound = db.create_link(hash_token(new_token()), 1,
                                       [(2, "v", "g")], max_downloads=1,
                                       bound_user_id=9,
                                       parent_link_id=paid)
                db._run("UPDATE links SET downloads=3, quota_used=99 "
                        "WHERE id=?", (free,))
                db._run("UPDATE links SET downloads=7, quota_used=99 "
                        "WHERE id=?", (paid,))
                db._run("UPDATE links SET downloads=1, quota_used=99 "
                        "WHERE id=?", (bound,))
                db._run("UPDATE meta SET value='3' "
                        "WHERE key='schema_version'")
                db.close()
                db = DB(path)  # migrasi v3 -> v4
                self.assertEqual(db.get_link_by_id(free)["quota_used"], 3)
                self.assertEqual(db.get_link_by_id(paid)["quota_used"], 0)
                self.assertEqual(db.get_link_by_id(bound)["quota_used"], 1)
                db.close()

        def test_abort_returns_quota_only_if_counted(self):
            db = DB(":memory:")
            lid = db.create_link(hash_token(new_token()), 1,
                                 [(1, "u", "f")], max_downloads=1)
            self.assertEqual(
                db.reserve_delivery(lid, 1, count_quota=False), "new")
            db.abort_delivery(lid, 1)
            row = db.get_link_by_id(lid)
            self.assertEqual((row["downloads"], row["quota_used"]), (0, 0))
            self.assertEqual(
                db.reserve_delivery(lid, 3, count_quota=True), "new")
            db.abort_delivery(lid, 3)
            row = db.get_link_by_id(lid)
            self.assertEqual((row["downloads"], row["quota_used"]), (0, 0))

        async def test_payment_handlers_not_claim_first(self):
            app, db, _ = make_app()
            self.assertNotIn("paid", app._mutating_handlers)
            self.assertNotIn("payment_refunded", app._mutating_handlers)
            self.assertIn("genlink", app._mutating_handlers)
            self.assertIn("batch", app._mutating_handlers)

        async def test_password_session_survives_restart(self):
            from pyrogram import StopPropagation
            app, db, cfg = make_app()
            lid = db.create_link(
                hash_token(new_token()), 1, [(10, "u", "f")],
                password_hash=hash_password("rahasia"))
            admin = FakeUser(1)
            await app._open_link(FakeMessage(admin),
                                 db.get_link_by_id(lid), admin)
            self.assertEqual(len(db.pending_passwords(1)), 1)
            # Restart: client baru, database yang sama.
            app2 = build_client(cfg, client_factory=FakeClient, db=db)
            # Password salah pun dikonsumsi, bukan ter-upload.
            pw = FakeMessage(admin, text="salah123")
            with self.assertRaises(StopPropagation):
                await app2._handlers["password_reply"](app2, pw)
            self.assertEqual(db.stats()["links_total"], 1)
            self.assertEqual(app2.copies, [])
            # Password benar: file terkirim, tidak ada link baru.
            pw = FakeMessage(admin, text="rahasia")
            with self.assertRaises(StopPropagation):
                await app2._handlers["password_reply"](app2, pw)
            self.assertEqual(len(app2.copies), 1)
            self.assertEqual(db.stats()["links_total"], 1)
            self.assertEqual(db.pending_passwords(1), [])

        async def test_expired_password_session_not_uploaded(self):
            from pyrogram import StopPropagation
            app, db, _ = make_app()
            lid = db.create_link(
                hash_token(new_token()), 1, [(10, "u", "f")],
                password_hash=hash_password("rahasia"))
            db.set_pending_password(1, lid, "token",
                                    int(time.time()) - 60)
            pw = FakeMessage(FakeUser(1), text="rahasia")
            with self.assertRaises(StopPropagation):
                await app._handlers["password_reply"](app, pw)
            self.assertTrue(any("kedaluwarsa" in t for t, _ in pw.replies))
            self.assertEqual(db.stats()["links_total"], 1)
            self.assertEqual(app.copies, [])

        async def test_concurrent_deliver_once_not_duplicated(self):
            app, db, _ = make_app()
            lid = db.create_link(hash_token(new_token()), 1,
                                 [(10, "u", "f")], max_downloads=1)
            orig_copy = app.copy_message

            async def slow_copy(chat_id, from_chat_id, message_id,
                                **kwargs):
                await asyncio.sleep(0.05)
                return await orig_copy(chat_id, from_chat_id, message_id,
                                       **kwargs)
            app.copy_message = slow_copy
            user = FakeUser(3)
            msg1, msg2 = FakeMessage(user), FakeMessage(user)
            await asyncio.gather(
                app._open_link(msg1, db.get_link_by_id(lid), user),
                app._open_link(msg2, db.get_link_by_id(lid), user))
            self.assertEqual(len(app.copies), 1)
            row = db.get_link_by_id(lid)
            self.assertEqual((row["downloads"], row["quota_used"]), (1, 1))
            replies = [t for m in (msg1, msg2) for t, _ in m.replies]
            self.assertTrue(any("Kuota" in t for t in replies))

        async def test_alias_case_variant_cannot_hijack_token(self):
            app, db, _ = make_app()
            token = "AbCdEfGhIjKlMnOpQrStUvWx"
            lid = db.create_link(hash_token(token), 1, [(10, "u", "asli")])
            hijack = db.create_link(hash_token(new_token()), 2,
                                    [(11, "v", "bajakan")],
                                    alias=token.lower())
            user = FakeUser(3)
            msg = FakeMessage(user, text=f"/start {token}")
            await app._handlers["start"](app, msg)
            self.assertEqual([c[2] for c in app.copies], [10])
            # /revoke dengan token asli mencabut link asli, bukan alias.
            owner = FakeUser(1)
            msg = FakeMessage(owner, command=["revoke", token])
            await app._handlers["revoke"](app, msg)
            self.assertTrue(db.get_link_by_id(lid)["revoked"])
            self.assertFalse(db.get_link_by_id(hijack)["revoked"])


    class Gelombang2RegressionTest(unittest.IsolatedAsyncioTestCase):
        """Regresi audit Gelombang 2: FloodWait deliver, race
        cancel_broadcast, assigned force-sub vs pool, limiter password,
        FloodWait auto-delete, premium_days di payload."""

        async def test_deliver_floodwait_breaks_not_hammers(self):
            app, db, _ = make_app()
            lid = db.create_link(hash_token(new_token()), 1,
                                 [(10, "u", "a"), (11, "v", "b"),
                                  (12, "w", "c")], max_downloads=1)
            app.copy_failures[11] = FloodWait(60)
            user = FakeUser(3)
            msg = FakeMessage(user)
            await app._open_link(msg, db.get_link_by_id(lid), user)
            # Item 10 terkirim, 11 FloodWait -> berhenti, 12 tidak dicoba.
            self.assertEqual([c[2] for c in app.copies], [10])
            self.assertTrue(any("membatasi" in t for t, _ in msg.replies))
            # Retry mengirim sisa saja, kuota tidak dipotong lagi.
            await app._open_link(FakeMessage(user),
                                 db.get_link_by_id(lid), user)
            self.assertEqual([c[2] for c in app.copies], [10, 11, 12])
            row = db.get_link_by_id(lid)
            self.assertEqual((row["downloads"], row["quota_used"]), (1, 1))

        async def test_deliver_floodwait_first_item_quota_returned(self):
            app, db, _ = make_app()
            lid = db.create_link(hash_token(new_token()), 1,
                                 [(10, "u", "a"), (11, "v", "b")],
                                 max_downloads=1)
            app.copy_failures[10] = FloodWait(60)
            user = FakeUser(3)
            msg = FakeMessage(user)
            await app._open_link(msg, db.get_link_by_id(lid), user)
            self.assertEqual(app.copies, [])
            self.assertTrue(any("tidak terpotong" in t
                                for t, _ in msg.replies))
            row = db.get_link_by_id(lid)
            self.assertEqual((row["downloads"], row["quota_used"]), (0, 0))

        async def test_cancel_broadcast_stops_inflight_batch(self):
            app, db, _ = make_app()
            for uid in (3, 4, 5):
                db.upsert_user(uid, f"u{uid}", "U")
            bid = db.create_broadcast(1, "text", "halo", None, None,
                                      [3, 4, 5], progress_chat_id=1,
                                      progress_message_id=99)
            sent = []

            async def send_then_cancel(chat_id, text, **kwargs):
                sent.append(chat_id)
                db.cancel_broadcast(bid)
                return FakeMessage(FakeUser(999), chat_id=chat_id)
            app.send_message = send_then_cancel
            await app._process_broadcast_batch()
            self.assertEqual(sent, [3])  # sisa batch tidak dikirim
            progress = db.broadcast_progress(bid)
            self.assertEqual(progress["pending"], 0)
            self.assertEqual(progress["cancelled"], 2)
            self.assertIsNotNone(db.get_broadcast(bid)["done_at"])

        def test_mark_recipient_cannot_resurrect_cancelled(self):
            db = DB(":memory:")
            bid = db.create_broadcast(1, "text", "halo", None, None, [3])
            self.assertTrue(db.cancel_broadcast(bid))
            # FloodWait/transient yang dicatat setelah cancel:
            self.assertFalse(db.mark_recipient(
                bid, 3, "pending", delay_seconds=60,
                error="FloodWait", count_attempt=False))
            self.assertEqual(db.broadcast_progress(bid)["cancelled"], 1)
            self.assertEqual(db.broadcast_progress(bid)["pending"], 0)
            self.assertIn(bid, db.broadcasts_ready_to_finish())

        async def test_force_sub_assigned_removed_from_pool(self):
            t0 = 259200 * 1000
            clock = [float(t0)]
            app, db, cfg = make_app(
                clock=lambda: clock[0],
                force_sub_pool=[-10, -11, -12, -13], force_sub_active=2,
                force_sub_rotate_days=3, force_sub_mode="balanced",
                force_sub_recheck_hours=6, force_sub_lock_days=30)
            app.joined[3] = {-10}  # belum join -11
            db.set_force_sub_pass(3, [-10, -11], t0 - 10,
                                  t0 + 20 * 86400, fixed_channels=[])
            # Owner mengeluarkan -11 dari pool: tidak ditagih lagi.
            cfg.force_sub_pool = [-10, -12, -13]
            self.assertEqual(await app._force_sub_ok(3), [])

        async def test_password_command_like_rejected(self):
            from app.bot import parse_options
            for bad in ("/premium", "/catalog", "/backup",
                        "/premium@botku", "/start"):
                with self.assertRaises(ValueError, msg=bad):
                    parse_options(["--password", bad])
            opts = parse_options(["--password", "/premiumxyz1"])
            self.assertEqual(opts["password"], "/premiumxyz1")
            opts = parse_options(["--password", "rahasia123"])
            self.assertEqual(opts["password"], "rahasia123")

        async def test_password_burst_rate_limited(self):
            from pyrogram import StopPropagation
            app, db, _ = make_app()
            lid = db.create_link(
                hash_token(new_token()), 1, [(10, "u", "f")],
                password_hash=hash_password("rahasia"))
            user = FakeUser(3)
            await app._open_link(FakeMessage(user),
                                 db.get_link_by_id(lid), user)
            msgs = [FakeMessage(user, text=f"salah{i}") for i in range(8)]
            results = await asyncio.gather(
                *(app._handlers["password_reply"](app, m) for m in msgs),
                return_exceptions=True)
            self.assertTrue(all(isinstance(r, StopPropagation)
                                for r in results))
            # Maksimal 5 verifikasi PBKDF2 dari burst 8; sisanya limiter.
            self.assertLessEqual(db.password_guess_count_user(3), 5)
            replies = [t for m in msgs for t, _ in m.replies]
            self.assertTrue(any("Terlalu banyak percobaan" in t
                                for t in replies))

        async def test_autodelete_floodwait_no_burn(self):
            app, db, _ = make_app()
            db.schedule_delete(3, 50, int(time.time()) - 10)
            app.delete_error = FloodWait(120)
            await app._process_cleanup_once()
            row = db._one("SELECT * FROM deliveries WHERE chat_id=3 "
                          "AND message_id=50")
            self.assertIsNotNone(row)  # tidak dead-letter
            self.assertEqual(row["attempts"], 0)
            self.assertGreater(row["next_try"], int(time.time()))
            # Flood berulang tetap tidak membakar attempt.
            db._run("UPDATE deliveries SET next_try=0 WHERE chat_id=3")
            await app._process_cleanup_once()
            row = db._one("SELECT * FROM deliveries WHERE chat_id=3 "
                          "AND message_id=50")
            self.assertIsNotNone(row)
            self.assertEqual(row["attempts"], 0)

        async def test_premium_days_from_invoice_payload(self):
            app, db, cfg = make_app()
            self.assertEqual((cfg.premium_price_stars, cfg.premium_days),
                             (100, 30))
            user = FakeUser(3)
            await app._handlers["premium_cmd"](
                app, FakeMessage(user, command=["premium"]))
            payload = app.invoices[0][1]["payload"]
            self.assertEqual(payload, "premium:100:30")
            # Owner mengubah durasi setelah invoice terbit: pembeli
            # tetap menerima 30 hari yang dijanjikan invoice.
            cfg.premium_days = 7
            await app._handlers["paid"](
                app, payment_msg(user, payload, 100, "p-days"))
            self.assertGreater(db.premium_until(3),
                               int(time.time()) + 29 * 86400)
            # Payload lama tanpa days tetap diterima (durasi konfigurasi).
            user2 = FakeUser(4)
            await app._handlers["paid"](
                app, payment_msg(user2, "premium:100", 100, "p-legacy"))
            until2 = db.premium_until(4)
            self.assertGreater(until2, int(time.time()) + 6 * 86400)
            self.assertLess(until2, int(time.time()) + 8 * 86400)


    class BatchABRegressionTest(unittest.IsolatedAsyncioTestCase):
        """Regresi laporan Neon Batch A (#1-#5) + Batch B (#6-#10)."""

        def _partial(self, db, lid, uid, updated_at, sent_items=()):
            db._run(
                "INSERT INTO delivery_reservations(link_id,user_id,state,"
                "quota_counted,counter_counted,reserved_at,updated_at) "
                "VALUES(?,?,'partial',1,1,?,?)",
                (lid, uid, updated_at, updated_at))
            for mid in sent_items:
                db.mark_delivery_item(lid, uid, mid, "sent",
                                      now=updated_at)

        async def test_quota_exhausted_rejected_before_gates(self):
            app, db, _ = make_app(
                force_sub_channels=[-1002], ads_enabled=True,
                ads_links=["https://example.com"], ads_count=1)
            lid = db.create_link(
                hash_token(new_token()), 1, [(10, "u", "f")],
                max_downloads=1,
                password_hash=hash_password("rahasia"))
            db._run("UPDATE links SET quota_used=1, downloads=1 "
                    "WHERE id=?", (lid,))
            user = FakeUser(3)  # belum join force-sub
            msg = FakeMessage(user)
            await app._open_link(msg, db.get_link_by_id(lid), user)
            self.assertTrue(any("Kuota" in t for t, _ in msg.replies))
            self.assertEqual(db.pending_passwords(3), [])
            self.assertEqual(app.copies, [])

        async def test_quota_partial_retry_and_catalog_retry(self):
            app, db, _ = make_app()
            lid = db.create_link(hash_token(new_token()), 1,
                                 [(10, "u", "a"), (11, "v", "b")],
                                 max_downloads=1, public=True)
            db._run("UPDATE links SET quota_used=1, downloads=1 "
                    "WHERE id=?", (lid,))
            now_ts = int(time.time())
            self._partial(db, lid, 3, now_ts, sent_items=[10])
            user = FakeUser(3)
            await app._open_link(FakeMessage(user),
                                 db.get_link_by_id(lid), user,
                                 basis="catalog")
            self.assertEqual([c[2] for c in app.copies], [11])

        async def test_single_password_session_and_cancel(self):
            from pyrogram import StopPropagation
            app, db, _ = make_app()
            lid1 = db.create_link(
                hash_token(new_token()), 1, [(10, "u", "a")],
                password_hash=hash_password("rahasia1"))
            lid2 = db.create_link(
                hash_token(new_token()), 1, [(11, "v", "b")],
                password_hash=hash_password("rahasia2"))
            admin = FakeUser(1)
            await app._open_link(FakeMessage(admin),
                                 db.get_link_by_id(lid1), admin)
            await app._open_link(FakeMessage(admin),
                                 db.get_link_by_id(lid2), admin)
            sessions = db.pending_passwords(1)
            self.assertEqual([s["link_id"] for s in sessions], [lid2])
            pw = FakeMessage(admin, text="rahasia2")
            with self.assertRaises(StopPropagation):
                await app._handlers["password_reply"](app, pw)
            self.assertEqual(db.pending_passwords(1), [])
            # Teks admin berikutnya ter-upload, tidak terhisap zombie.
            before = db.stats()["links_total"]
            await app._handlers["admin_upload"](
                app, FakeMessage(admin, text="catatan biasa"))
            self.assertEqual(db.stats()["links_total"], before + 1)
            # /cancel membersihkan sesi.
            await app._open_link(FakeMessage(admin),
                                 db.get_link_by_id(lid1), admin)
            self.assertEqual(len(db.pending_passwords(1)), 1)
            msg = FakeMessage(admin, text="/cancel", command=["cancel"])
            await app._handlers["cancel_cmd"](app, msg)
            self.assertEqual(db.pending_passwords(1), [])
            self.assertTrue(any("dibatalkan" in t for t, _ in msg.replies))

        def test_host_env_generic_vars_do_not_block_start(self):
            base = {"API_ID": "123", "API_HASH": "a" * 32,
                    "BOT_TOKEN": "123456789:" + "A" * 35,
                    "OWNER_ID": "1", "DB_CHANNEL": "-100123"}
            host = {**base, "DATABASE_URL": "postgres://x",
                    "API_KEY": "xxx", "DB_HOST": "localhost",
                    "ADMIN_EMAIL": "a@b.c"}
            with mock.patch.dict(os.environ, host, clear=True):
                cfg = Config.from_env()
            self.assertEqual(cfg.owner_id, 1)
            # Typo prefix khas bot di os.environ tetap ditolak.
            with mock.patch.dict(os.environ,
                                 {**base, "FORCE_SUB_MOD": "strict"},
                                 clear=True):
                with self.assertRaises(SystemExit):
                    Config.from_env()
            # Typo apa pun di file .env ditolak dan disebut namanya.
            with tempfile.TemporaryDirectory() as tmp:
                env_file = os.path.join(tmp, ".env")
                with open(env_file, "w") as f:
                    f.write("OWNR_ID=1\nAPI_HSH=abc\n")
                with mock.patch.dict(os.environ, base, clear=True):
                    with self.assertRaises(SystemExit) as ctx:
                        Config.from_env(env_file=env_file)
                self.assertIn("OWNR_ID", str(ctx.exception))

        def test_partial_ttl_bound_alive_and_prune(self):
            from app.db import PARTIAL_DELIVERY_TTL_SECONDS
            db = DB(":memory:")
            now_ts = int(time.time())
            bound = db.create_link(hash_token(new_token()), 1,
                                   [(10, "u", "f")], max_downloads=1,
                                   bound_user_id=3)
            db._run("UPDATE links SET quota_used=1 WHERE id=?", (bound,))
            old = now_ts - PARTIAL_DELIVERY_TTL_SECONDS - 60
            self._partial(db, bound, 3, old, sent_items=[10])
            self.assertFalse(db.has_partial_delivery(bound, 3,
                                                     now=now_ts))
            self.assertFalse(db.bound_alive(db.get_link_by_id(bound),
                                            now=now_ts))
            out = db.prune_retention(now=now_ts)
            self.assertEqual(out["partial_reservations"], 1)
            self.assertIsNone(db._one(
                "SELECT 1 FROM delivery_reservations WHERE link_id=?",
                (bound,)))
            self.assertIsNone(db._one(
                "SELECT 1 FROM delivery_journal WHERE link_id=?",
                (bound,)))
            # Partial segar pada link revoked ikut dibersihkan prune.
            lid = db.create_link(hash_token(new_token()), 1,
                                 [(11, "v", "g")], max_downloads=1)
            self._partial(db, lid, 4, now_ts, sent_items=[11])
            db.revoke_by_id(lid)
            out = db.prune_retention(now=now_ts)
            self.assertEqual(out["partial_reservations"], 1)

        async def test_revoked_mid_delivery_no_orphan_reservation(self):
            app, db, _ = make_app()
            lid = db.create_link(hash_token(new_token()), 1,
                                 [(10, "u", "a"), (11, "v", "b")])
            orig_copy = app.copy_message

            async def copy_then_revoke(chat_id, from_chat_id, message_id,
                                       **kwargs):
                result = await orig_copy(chat_id, from_chat_id,
                                         message_id, **kwargs)
                db.revoke_by_id(lid)
                return result
            app.copy_message = copy_then_revoke
            user = FakeUser(3)
            await app._open_link(FakeMessage(user),
                                 db.get_link_by_id(lid), user)
            self.assertEqual([c[2] for c in app.copies], [10])
            self.assertIsNone(db._one(
                "SELECT 1 FROM delivery_reservations WHERE link_id=?",
                (lid,)))
            self.assertIsNone(db._one(
                "SELECT 1 FROM delivery_journal WHERE link_id=?", (lid,)))

        async def test_album_task_tracked_until_store_done(self):
            clock = [1000000.0]
            app, db, _ = make_app(clock=lambda: clock[0])
            admin = FakeUser(1)
            msg = FakeMessage(admin)
            msg.media = object()
            msg.media_group_id = "album-x"
            orig_copy = msg.copy

            async def slow_copy(chat_id):
                await asyncio.sleep(0.3)
                return await orig_copy(chat_id)
            msg.copy = slow_copy
            await app._handlers["admin_upload"](app, msg)
            clock[0] += 5  # lewati masa quiet flush_album
            await asyncio.sleep(0.05)
            self.assertEqual(len(app._active_album_tasks), 1)
            await asyncio.gather(*list(app._active_album_tasks))
            self.assertEqual(len(app._active_album_tasks), 0)
            self.assertEqual(db.stats()["links_total"], 1)

        async def test_banned_mid_delivery_stops(self):
            app, db, _ = make_app()
            lid = db.create_link(hash_token(new_token()), 1,
                                 [(10, "u", "a"), (11, "v", "b"),
                                  (12, "w", "c")])
            orig_copy = app.copy_message

            async def copy_then_ban(chat_id, from_chat_id, message_id,
                                    **kwargs):
                result = await orig_copy(chat_id, from_chat_id,
                                         message_id, **kwargs)
                db.set_banned(3, True, banned_by=1)
                return result
            app.copy_message = copy_then_ban
            user = FakeUser(3)
            await app._open_link(FakeMessage(user),
                                 db.get_link_by_id(lid), user)
            self.assertEqual([c[2] for c in app.copies], [10])
            self.assertIsNone(db._one(
                "SELECT 1 FROM delivery_reservations WHERE link_id=?",
                (lid,)))

        async def test_broadcast_copy_source_gone_aborts(self):
            app, db, _ = make_app()
            for uid in (3, 4, 5, 6, 7):
                db.upsert_user(uid, f"u{uid}", "U")
            bid = db.create_broadcast(1, "copy", None, -1001, 77,
                                      [3, 4, 5, 6, 7],
                                      progress_chat_id=1,
                                      progress_message_id=99)

            class MessageIdInvalid(Exception):
                pass
            app.copy_failures[77] = MessageIdInvalid("gone")
            await app._process_broadcast_batch()
            progress = db.broadcast_progress(bid)
            self.assertEqual(progress["failed"], 1)
            self.assertEqual(progress["cancelled"], 4)
            self.assertEqual(progress["pending"], 0)
            self.assertTrue(any("dibatalkan" in t
                                for _chat, t in app.sent))

        async def test_genlink_multiword_options_shlex(self):
            app, db, _ = make_app()
            admin = FakeUser(1)
            source = FakeMessage(admin)
            source.media = object()
            msg = FakeMessage(
                admin,
                text='/genlink --label "Ebook Bisnis 2026" '
                     '--category "Film Action" --public',
                command=["genlink", "--label", '"Ebook', "Bisnis",
                         '2026"', "--category", '"Film', 'Action"',
                         "--public"])
            msg.reply_to_message = source
            await app._handlers["genlink"](app, msg)
            row = db._one("SELECT * FROM links ORDER BY id DESC LIMIT 1")
            self.assertEqual(row["label"], "Ebook Bisnis 2026")
            self.assertEqual(row["category"], "Film Action")
            self.assertEqual(row["public"], 1)
            bad = FakeMessage(admin, text='/genlink --label "tidak tutup',
                              command=["genlink"])
            bad.reply_to_message = source
            await app._handlers["genlink"](app, bad)
            self.assertTrue(any("kutip" in t for t, _ in bad.replies))

        async def test_banned_by_rules_and_stats_scope(self):
            app, db, _ = make_app()
            admin, owner = FakeUser(2), FakeUser(1)

            async def cmd(user, name, target):
                msg = FakeMessage(user, command=[name, str(target)])
                await app._handlers["ban"](app, msg)
                return msg
            await cmd(admin, "ban", 3)
            self.assertTrue(db.is_banned(3))
            self.assertEqual(db.banned_by(3), 2)
            await cmd(admin, "unban", 3)  # ban buatannya sendiri
            self.assertFalse(db.is_banned(3))
            self.assertIsNone(db.banned_by(3))
            await cmd(owner, "ban", 4)
            msg = await cmd(admin, "unban", 4)  # ban owner: ditolak
            self.assertTrue(db.is_banned(4))
            db.set_banned(5, True)  # legacy banned_by NULL
            await cmd(admin, "unban", 5)
            self.assertTrue(db.is_banned(5))
            await cmd(owner, "unban", 5)
            self.assertFalse(db.is_banned(5))
            # Premium & pembeli tidak bisa diban admin non-owner.
            db.upsert_user(6, "p", "P")
            db._run("UPDATE users SET premium_until=? WHERE user_id=6",
                    (int(time.time()) + 86400,))
            await cmd(admin, "ban", 6)
            self.assertFalse(db.is_banned(6))
            db.record_payment_received("c-buyer", 7, None, 100, "XTR",
                                       "premium:100:30")
            db._run("UPDATE purchases SET status='fulfilled' "
                    "WHERE charge_id='c-buyer'")
            await cmd(admin, "ban", 7)
            self.assertFalse(db.is_banned(7))
            # Statistik admin non-owner: hanya link sendiri.
            db.create_link(hash_token(new_token()), 1, [(10, "u", "a")])
            db.create_link(hash_token(new_token()), 2, [(11, "v", "b")])
            msg = FakeMessage(admin, command=["stats"])
            await app._handlers["stats"](app, msg)
            text = msg.replies[0][0]
            self.assertIn("milikmu", text)
            self.assertNotIn("Stars", text)
            msg = FakeMessage(admin, command=["users"])
            await app._handlers["stats"](app, msg)
            self.assertTrue(any("khusus owner" in t
                                for t, _ in msg.replies))
            query = FakeQuery(admin, "menu:stats")
            await app._handlers["menu_button"](app, query)
            text = query.message.replies[0][0]
            self.assertIn("milikmu", text)
            self.assertNotIn("Stars", text)

        async def test_strict_respects_assignment_lock(self):
            t0 = 259200 * 1000
            clock = [float(t0)]
            app, db, _cfg = make_app(
                clock=lambda: clock[0],
                force_sub_pool=[-10, -11, -12, -13], force_sub_active=2,
                force_sub_rotate_days=3, force_sub_mode="strict",
                force_sub_lock_days=30)
            app.joined[3] = {-10, -11}
            self.assertEqual(await app._force_sub_ok(3), [])
            clock[0] = t0 + 4 * 86400  # rotasi pindah ke -12,-13
            self.assertEqual(await app._force_sub_ok(3), [])
            app.joined[3] = {-10}  # left assignment: strict realtime
            self.assertEqual(await app._force_sub_ok(3), [-11])

        def test_chmod_existing_parent_untouched(self):
            with tempfile.TemporaryDirectory() as tmp:
                parent = os.path.join(tmp, "shared")
                os.makedirs(parent)
                os.chmod(parent, 0o755)
                db = DB(os.path.join(parent, "bot.db"))
                db.close()
                self.assertEqual(
                    os.stat(parent).st_mode & 0o777, 0o755)
                fresh = os.path.join(tmp, "fresh")
                db = DB(os.path.join(fresh, "bot.db"))
                db.close()
                self.assertEqual(os.stat(fresh).st_mode & 0o777, 0o700)

        def test_windows_lock_fallback(self):
            import app.db as db_module
            calls = []

            class FakeMsvcrt:
                LK_NBLCK = 2

                @staticmethod
                def locking(fd, mode, nbytes):
                    calls.append((mode, nbytes))
                    if len(calls) > 1:
                        raise OSError("locked")
            with tempfile.TemporaryDirectory() as tmp:
                path = os.path.join(tmp, "bot.db")
                with mock.patch.object(db_module, "fcntl", None), \
                        mock.patch.object(db_module, "msvcrt",
                                          FakeMsvcrt):
                    db = DB(path)
                    with self.assertRaises(RuntimeError):
                        DB(path)
                    db.close()
            self.assertEqual(calls[0], (2, 1))


if __name__ == "__main__":
    unittest.main()
