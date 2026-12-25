"""Test suite untuk Clean App Mode (v9), Koleksi Saya (/koleksi), /clean,
LOG_CHANNEL, dan perbaikan escape @username pada notifikasi owner.
"""
import importlib.util
import os
import sys
import tempfile
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.config import Config
from app.db import DB, SCHEMA_VERSION
from app.parsing import parse_options
from app.services.clean_chat import clean_user_chat, process_idle_clean_once
from app.tokens import hash_token, new_token

HAS_PYROGRAM = importlib.util.find_spec("pyrogram") is not None

try:
    from helpers import FakeMessage, FakeQuery, FakeUser, make_app, payment_msg
except ImportError:
    from tests.helpers import (FakeMessage, FakeQuery, FakeUser, make_app,
                               payment_msg)

if HAS_PYROGRAM:
    from pyrogram.errors import FloodWait

DECORATIVE_EMOJIS = (
    "🚀", "🔥", "💎", "⚡", "👑", "📚", "🛠", "📣",
    "🎬", "🔒", "🌐", "⭐", "🔴", "🟢", "⌛", "💡",
    "📖", "🔗", "📊", "🔎", "🎁", "🎉", "💰",
)


def _base_env(extra: dict | None = None) -> dict:
    env = {
        "API_ID": "12345",
        "API_HASH": "a" * 32,
        "BOT_TOKEN": "123456:" + "A" * 35,
        "OWNER_ID": "1",
        "DB_CHANNEL": "-1001",
    }
    if extra:
        env.update(extra)
    return env


class CleanModeSchemaAndConfigTest(unittest.TestCase):
    def test_schema_v8_migrates_to_v9(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "bot.db")
            db = DB(path)
            db._run("UPDATE meta SET value='8' WHERE key='schema_version'")
            db.close()

            db2 = DB(path)
            ver = db2._one(
                "SELECT value FROM meta WHERE key='schema_version'")[0]
            self.assertEqual(int(ver), SCHEMA_VERSION)
            self.assertEqual(SCHEMA_VERSION, 9)
            tables = {
                r[0] for r in db2.conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'")
            }
            self.assertIn("chat_messages", tables)
            db2.close()

    def test_config_defaults_and_validations(self):
        with mock.patch.dict(os.environ, _base_env(), clear=True):
            cfg = Config.from_env()
        self.assertEqual(cfg.idle_clean_minutes, 60)
        self.assertTrue(cfg.single_active_panel)
        self.assertIsNone(cfg.log_channel)

        # Valid boundaries
        for v in ("0", "5", "60", "2760"):
            with mock.patch.dict(
                os.environ, _base_env({"IDLE_CLEAN_MINUTES": v}), clear=True
            ):
                self.assertEqual(Config.from_env().idle_clean_minutes, int(v))

        # Invalid IDLE_CLEAN_MINUTES
        for bad in ("1", "4", "2761", "-1"):
            with mock.patch.dict(
                os.environ, _base_env({"IDLE_CLEAN_MINUTES": bad}), clear=True
            ):
                with self.assertRaises(SystemExit):
                    Config.from_env()

        # LOG_CHANNEL cannot equal DB_CHANNEL or invalid format
        for bad in ("-1001", "12345", "@mylog"):
            with mock.patch.dict(
                os.environ, _base_env({"LOG_CHANNEL": bad}), clear=True
            ):
                with self.assertRaises(SystemExit):
                    Config.from_env()

        # Reserved aliases
        for reserved in ("koleksi", "riwayat"):
            with self.assertRaises(ValueError):
                parse_options(["--alias", reserved])


@unittest.skipUnless(HAS_PYROGRAM, "pyrogram tidak terpasang")
class CleanChatAndHistoryHandlerTest(unittest.IsolatedAsyncioTestCase):
    async def test_single_active_panel_and_sliding_idle_clean(self):
        now = [1_000_000.0]
        app, db, _ = make_app(
            clock=lambda: now[0],
            idle_clean_minutes=60,
            single_active_panel=True,
        )
        u = FakeUser(10, username="mildred_george")
        m1 = FakeMessage(u, text="/start", command=["start"])
        await app._handlers["start"](app, m1)
        panels = db.get_chat_messages(10, kind="panel")
        self.assertEqual(len(panels), 1)
        first_panel_id = panels[0]["message_id"]

        # Buka menu kedua -> panel pertama otomatis terhapus!
        m2 = FakeMessage(u, text="/help", command=["help"])
        await app._handlers["help_cmd"](app, m2)
        self.assertIn((10, first_panel_id), app.deleted)
        panels_after = db.get_chat_messages(10, kind="panel")
        self.assertEqual(len(panels_after), 1)
        second_panel_id = panels_after[0]["message_id"]

        # Kirim file video -> ikut terlacak dengan idle timer
        lid = db.create_link(
            hash_token(new_token()), 1, [(55, "uv", "video.mp4")],
            label="Video Uji")
        m_open = FakeMessage(u)
        await app._open_link(m_open, db.get_link_by_id(lid), u)
        content_rows = db.get_chat_messages(10, kind="content")
        self.assertEqual(len(content_rows), 1)

        # User aktif lagi di menit ke-30 -> sliding timer diperpanjang
        now[0] += 30 * 60
        app._ctx.touch(u, started=False)

        # Di menit ke-61: belum terhapus karena user aktif di menit ke-30!
        now[0] += 31 * 60
        app.deleted.clear()
        removed = await process_idle_clean_once(app._ctx)
        self.assertEqual(removed, 0)
        self.assertEqual(app.deleted, [])

        # Di menit ke-91 (61 menit sejak aktivitas terakhir): terhapus senyap!
        now[0] += 30 * 60
        removed2 = await process_idle_clean_once(app._ctx)
        self.assertGreaterEqual(removed2, 2)
        self.assertIn((10, second_panel_id), app.deleted)
        self.assertIn((10, content_rows[0]["message_id"]), app.deleted)
        self.assertEqual(db.get_chat_messages(10), [])

        # Pesan basi > 48 jam langsung dibuang dari DB tanpa panggilan API
        app.deleted.clear()
        db.track_chat_message(
            10, 99999, kind="content",
            created_at=int(now[0]) - 49 * 3600,
            delete_at=int(now[0]) - 10)
        await process_idle_clean_once(app._ctx)
        self.assertEqual(app.deleted, [])
        self.assertEqual(db.get_chat_messages(10), [])

    async def test_idle_clean_stops_on_floodwait_and_clean_cmd_works(self):
        now = [2_000_000.0]
        app, db, _ = make_app(
            clock=lambda: now[0],
            idle_clean_minutes=60,
            single_active_panel=True,
        )
        db.track_chat_message(
            20, 101, kind="content",
            created_at=int(now[0]), delete_at=int(now[0]) - 5)
        db.track_chat_message(
            21, 102, kind="content",
            created_at=int(now[0]), delete_at=int(now[0]) - 5)
        app.delete_error = FloodWait(value=30)
        removed = await process_idle_clean_once(app._ctx)
        self.assertEqual(removed, 0)
        # Tetap aman di DB untuk dicoba ulang nanti
        self.assertEqual(len(db.get_chat_messages(20)), 1)
        self.assertEqual(len(db.get_chat_messages(21)), 1)

        # /clean menghapus semua pesan terlacak & menampilkan 1 Menu Utama baru
        app.delete_error = None
        u = FakeUser(20)
        m_clean = FakeMessage(u, text="/clean", command=["clean"])
        await app._handlers["clean_cmd"](app, m_clean)
        self.assertIn((20, 101), app.deleted)
        self.assertEqual(len(db.get_chat_messages(20, kind="panel")), 1)
        self.assertTrue(m_clean.replies)

    async def test_koleksi_saya_opsi_a_anti_idor_search_and_paid_bound(self):
        app, db, _ = make_app(
            ads_enabled=True, ads_count=1,
            ads_links=["https://sponsor.example.com"],
            premium_includes_paid_links=False,
        )
        free_u = FakeUser(30)
        prem_u = FakeUser(31)
        db.grant_premium(31, 30, now=int(app._ctx.now()))

        # Link gratis yang dibuka free_u dan prem_u
        free_lid = db.create_link(
            hash_token(new_token()), 1, [(10, "u1", "a.mp4")],
            label="Koleksi Viral A", category="Video", tags="viral,baru")
        other_lid = db.create_link(
            hash_token(new_token()), 1, [(11, "u2", "b.mp4")],
            label="Rahasia User Lain")
        once_lid = db.create_link(
            hash_token(new_token()), 1, [(12, "u3", "c.mp4")],
            label="Sekali Pakai", max_downloads=1)
        paid_lid = db.create_link(
            hash_token(new_token()), 1, [(13, "u4", "d.mp4")],
            label="Paket VIP Eksklusif", price_stars=25, max_downloads=5)

        # Catat riwayat akses
        db.record_download(free_lid, 30)
        db.record_download(free_lid, 31)
        db.record_download(once_lid, 30)
        db._run("UPDATE links SET quota_used=1 WHERE id=?", (once_lid,))

        # Pembelian berbayar oleh free_u
        await app._handlers["paid"](
            app, payment_msg(free_u, f"link:{paid_lid}:25", 25, "chg-k1"))
        app.copies.clear()

        # Anti-IDOR: user 30 tidak boleh kirim ulang link milik orang lain
        q_idor = FakeQuery(free_u, f"hist_open:{other_lid}")
        await app._handlers["history_open_button"](app, q_idor)
        self.assertEqual(app.copies, [])
        self.assertTrue(q_idor.answers[0][1].get("show_alert"))

        # /koleksi dengan kata kunci pencarian
        m_search = FakeMessage(
            free_u, text="/koleksi viral", command=["koleksi", "viral"])
        await app._handlers["history_cmd"](app, m_search)
        self.assertIn("Koleksi Viral A", m_search.replies[0][0])
        self.assertNotIn("Sekali Pakai", m_search.replies[0][0])

        # Opsi A: user GRATIS klik Kirim Ulang -> tetap kena panel sponsor dulu
        m_hist_free = FakeMessage(free_u)
        await app._handlers["history_open_button"](
            app, FakeQuery(free_u, f"hist_open:{free_lid}",
                           message=m_hist_free))
        self.assertEqual(app.copies, [])
        self.assertTrue(any("Konten Siap Dibuka" in t
                            for t, _ in m_hist_free.replies))

        # Opsi A: user PREMIUM klik Kirim Ulang -> langsung terkirim 1-klik!
        m_hist_prem = FakeMessage(prem_u)
        await app._handlers["history_open_button"](
            app, FakeQuery(prem_u, f"hist_open:{free_lid}",
                           message=m_hist_prem))
        self.assertEqual(len(app.copies), 1)

        # Kuota --once habis tetap ditolak
        m_once = FakeMessage(free_u)
        await app._handlers["history_open_button"](
            app, FakeQuery(free_u, f"hist_open:{once_lid}", message=m_once))
        self.assertEqual(len(app.copies), 1)
        self.assertTrue(any("habis" in t.lower() for t, _ in m_once.replies))

        # Tab Pembelian VIP menampilkan paid_lid & kirim ulang tanpa tagih ulang
        m_bought = FakeMessage(free_u)
        await app._handlers["history_tab_button"](
            app, FakeQuery(free_u, "history:bought:0", message=m_bought))
        self.assertIn("Paket VIP Eksklusif", m_bought.edits[0])
        m_reopen_paid = FakeMessage(free_u)
        await app._handlers["history_open_button"](
            app, FakeQuery(free_u, f"hist_open:{paid_lid}",
                           message=m_reopen_paid))
        self.assertEqual(len(app.copies), 2)
        self.assertEqual(app.invoices, [])

        # Anti-Slop audit pada /start & /koleksi
        app._ui.recorded.clear()
        await app._handlers["start"](
            app, FakeMessage(free_u, text="/start", command=["start"]))
        await app._handlers["history_cmd"](
            app, FakeMessage(free_u, text="/koleksi", command=["koleksi"]))
        for rec in app._ui.recorded:
            styled = [b for row in rec["buttons"] for b in row
                      if b.style is not None]
            self.assertLessEqual(len(styled), 1)
            for row in rec["buttons"]:
                for b in row:
                    for e in DECORATIVE_EMOJIS:
                        self.assertNotIn(e, b.text)

    async def test_log_channel_routing_preflight_and_clean_username(self):
        app, db, _ = make_app(
            log_channel=-100888,
            notify_downloads=True,
        )
        # Preflight sukses saat bot admin + can_post_messages di LOG_CHANNEL
        await app._preflight()
        self.assertTrue(any(cid == -100888 for cid, _ in app.sent))
        app.sent.clear()

        # Unduhan baru -> masuk LOG_CHANNEL dengan username bersih (tanpa \_)
        lid = db.create_link(
            hash_token(new_token()), 1, [(10, "u", "f")], label="Tes Log")
        u = FakeUser(44, username="mildred_george")
        await app._open_link(FakeMessage(u), db.get_link_by_id(lid), u)
        self.assertEqual(len(app.sent), 1)
        target_cid, log_text = app.sent[0]
        self.assertEqual(target_cid, -100888)
        self.assertIn("@mildred_george", log_text)
        self.assertNotIn(r"\_", log_text)

        # Fallback ke owner_id bila LOG_CHANNEL gagal
        orig_send = app.send_message

        async def fail_log_only(chat_id, text, **kwargs):
            if chat_id == -100888:
                raise RuntimeError("log channel forbidden")
            return await orig_send(chat_id, text, **kwargs)

        app.send_message = fail_log_only
        app.sent.clear()
        await app._ctx.alarm_owner("tes fallback")
        self.assertEqual(app.sent, [(1, "tes fallback")])

        # Preflight gagal bila can_post_messages False
        app.bot_privileges = types.SimpleNamespace(
            can_invite_users=True, can_restrict_members=True,
            can_post_messages=False)
        with self.assertRaises(RuntimeError) as cm:
            await app._preflight()
        self.assertIn("LOG_CHANNEL", str(cm.exception))
