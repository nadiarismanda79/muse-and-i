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

try:
    from helpers import (FakeClient, FakeMessage, FakeQuery, FakeUser,
                         make_app, payment_msg)
except ImportError:  # dijalankan sebagai paket tests.*
    from tests.helpers import (FakeClient, FakeMessage, FakeQuery, FakeUser,
                               make_app, payment_msg)

if HAS_PYROGRAM:
    from pyrogram.enums import ChatMemberStatus
    from pyrogram.errors import FloodWait, UserNotParticipant

    from app.bot import build_client


if HAS_PYROGRAM:
    class HandlerTest(unittest.IsolatedAsyncioTestCase):
        async def test_paid_password_link_full_flow(self):
            app, db, _ = make_app(force_sub_channels=[-10])
            app.joined[3] = {-10}
            lid = db.create_link(
                hash_token(new_token()), 1, [(10, "u", "film.mp4")],
                price_stars=50, max_downloads=1,
                password_hash=hash_password("rahasia"), label="Film")
            buyer = FakeUser(3)
            # Lapis 1: kartu Checkout VIP (belum memanggil send_invoice).
            checkout_msg = FakeMessage(buyer)
            await app._open_link(checkout_msg, db.get_link_by_id(lid),
                                 buyer)
            self.assertEqual(app.invoices, [])
            self.assertEqual(len(checkout_msg.replies), 1)
            card_text, card_kw = checkout_msg.replies[0]
            self.assertIn("Berpassword", card_text)
            self.assertIn("join channel", card_text)
            self.assertIn("────────────────────", card_text)
            self.assertNotIn("💡", card_text)
            card_cbs = [
                b.callback_data
                for row in card_kw["reply_markup"].inline_keyboard
                for b in row if b.callback_data
            ]
            self.assertIn(f"buy_link:{lid}", card_cbs)
            # Lapis 2: klik tombol Bayar Sekarang -> invoice 1 baris bersih.
            await app._handlers["buy_link_button"](
                app, FakeQuery(buyer, f"buy_link:{lid}"))
            self.assertEqual(len(app.invoices), 1)
            description = app.invoices[0][1]["description"]
            self.assertNotIn("\n", description)
            self.assertLessEqual(len(description), 255)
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
            # ulang (kartu Checkout VIP -> klik Bayar -> invoice baru),
            # bukan terkunci selamanya.
            buyer = FakeUser(3)
            msg = FakeMessage(buyer)
            await app._open_link(msg, db.get_link_by_id(lid), buyer)
            self.assertEqual(len(app.copies), 2)
            self.assertEqual(app.invoices, [])
            await app._handlers["buy_link_button"](
                app, FakeQuery(buyer, f"buy_link:{lid}"))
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
        async def test_cancel_cmd_banned_user_ignored(self):
            app, db, _ = make_app()
            lid = db.create_link(
                hash_token(new_token()), 1, [(10, "u", "f")],
                password_hash=hash_password("rahasia"))
            user = FakeUser(3)
            db.upsert_user(3, "user3", "User")
            db.set_pending_password(
                3, lid, "token", int(time.time()) + 3600)
            db.set_banned(3, True)
            msg = FakeMessage(user, text="/cancel", command=["cancel"])
            await app._handlers["cancel_cmd"](app, msg)
            self.assertEqual(msg.replies, [])
            self.assertEqual(len(db.pending_passwords(3)), 1)

        async def test_fsub_refresh_gradual_join_and_ads_panel(self):
            clock = [1_700_000_000.0]
            app, db, _ = make_app(
                clock=lambda: clock[0],
                force_sub_fixed=[-10010, -10011],
                ads_enabled=True, ads_count=2,
                ads_links=["https://sponsor.example.com"])
            lid = db.create_link(
                hash_token(new_token()), 1, [(10, "u1", "f1")])
            user = FakeUser(3)
            app.joined[3] = set()
            msg = FakeMessage(user)
            await app._open_link(msg, db.get_link_by_id(lid), user)
            self.assertEqual(len(msg.replies), 1)
            self.assertIn("tg://user?id=3", msg.replies[0][0])
            self.assertNotIn("{first_name}", msg.replies[0][0])
            prompt_kb = msg.replies[0][1]["reply_markup"].inline_keyboard
            # Grid 2 kolom untuk 2 channel dengan label simpel (tanpa emoji dekoratif).
            self.assertEqual(
                [b.text for b in prompt_kb[0]],
                ["Channel 1", "Channel 2"])
            callbacks = [b.callback_data for row in prompt_kb for b in row
                         if b.callback_data]
            self.assertIn(f"fsub_retry:{lid}", callbacks)
            self.assertIn("buy_premium", callbacks)

            # Join 1 dari 2 channel -> masih kurang, tombol ter-update.
            app.joined[3] = {-10010}
            fsub_msg = FakeMessage(user)
            q1 = FakeQuery(user, f"fsub_retry:{lid}", message=fsub_msg)
            await app._handlers["fsub_retry_button"](app, q1)
            self.assertFalse(fsub_msg.deleted)
            self.assertTrue(q1.answers[-1][1].get("show_alert"))
            self.assertEqual(
                q1.answers[-1][0][0],
                "Verifikasi belum selesai. Masih ada 1 channel "
                "yang harus kamu ikuti. Join dulu lalu tap lagi.")
            self.assertEqual(len(fsub_msg.markup_edits), 1)
            rem_join = [b.text for row in fsub_msg.markup_edits[0].inline_keyboard
                        for b in row if b.url]
            self.assertEqual(len(rem_join), 1)

            # Join channel ke-2 -> pesan lama dihapus & panel sponsor muncul.
            app.joined[3] = {-10010, -10011}
            q2 = FakeQuery(user, f"fsub_retry:{lid}", message=fsub_msg)
            await app._handlers["fsub_retry_button"](app, q2)
            self.assertTrue(fsub_msg.deleted)
            self.assertEqual(len(fsub_msg.replies), 1)
            panel_kb = fsub_msg.replies[0][1]["reply_markup"].inline_keyboard
            panel_cbs = [b.callback_data for row in panel_kb for b in row
                         if b.callback_data]
            self.assertIn(f"deliver:{lid}", panel_cbs)

        async def test_fsub_refresh_anti_idor_expiry_and_ratelimit(self):
            clock = [1_700_000_000.0]
            app, db, _ = make_app(
                clock=lambda: clock[0], force_sub_fixed=[-10010])
            secret = db.create_link(
                hash_token(new_token()), 1, [(10, "u1", "f1")])
            user = FakeUser(3)
            # Tanpa sesi pending_fsub -> ditolak (anti-IDOR).
            q_idor = FakeQuery(user, f"fsub_retry:{secret}")
            await app._handlers["fsub_retry_button"](app, q_idor)
            self.assertEqual(app.copies, [])
            self.assertTrue(q_idor.answers[-1][1].get("show_alert"))

            # Sesi ada lalu kedaluwarsa -> ditolak.
            app.joined[3] = set()
            await app._open_link(
                FakeMessage(user), db.get_link_by_id(secret), user)
            clock[0] += 1805
            q_exp = FakeQuery(user, f"fsub_retry:{secret}")
            await app._handlers["fsub_retry_button"](app, q_exp)
            self.assertEqual(app.copies, [])
            self.assertTrue(q_exp.answers[-1][1].get("show_alert"))

            # Rate-limit anti-spam klik refresh.
            await app._open_link(
                FakeMessage(user), db.get_link_by_id(secret), user)
            for _ in range(3):
                await app._handlers["fsub_retry_button"](
                    app, FakeQuery(user, f"fsub_retry:{secret}"))
            q_lim = FakeQuery(user, f"fsub_retry:{secret}")
            await app._handlers["fsub_retry_button"](app, q_lim)
            self.assertIn("Tunggu sebentar", q_lim.answers[-1][0][0])

        async def test_help_role_separation(self):
            app, _db, _ = make_app()
            # User umum (id=3)
            m_user = FakeMessage(FakeUser(3), command=["help"])
            await app._handlers["help_cmd"](app, m_user)
            txt_user = m_user.replies[0][0]
            self.assertNotIn("/genlink", txt_user)
            self.assertNotIn("/batch", txt_user)
            self.assertNotIn("/backup", txt_user)
            self.assertIn("/premium", txt_user)

            # Admin non-owner (id=2)
            m_admin = FakeMessage(FakeUser(2), command=["help"])
            await app._handlers["help_cmd"](app, m_admin)
            txt_admin = m_admin.replies[0][0]
            self.assertIn("/genlink", txt_admin)
            self.assertNotIn("/batch", txt_admin)
            self.assertNotIn("/backup", txt_admin)

            # Owner (id=1)
            m_owner = FakeMessage(FakeUser(1), command=["help"])
            await app._handlers["help_cmd"](app, m_owner)
            txt_owner = m_owner.replies[0][0]
            self.assertIn("/batch", txt_owner)
            self.assertIn("/backup", txt_owner)

        async def test_ping_details_by_role(self):
            app, _db, _ = make_app()
            m_user = FakeMessage(FakeUser(3), command=["ping"])
            await app._handlers["ping"](app, m_user)
            # Edit tersimpan pada FakeMessage balasan pertama.
            # Cek via mock reply yang menangkap objek balasan.
            sent = []
            orig_reply = m_user.reply

            async def track_reply(text, **kw):
                res = await orig_reply(text, **kw)
                sent.append(res)
                return res

            m_user.reply = track_reply
            await app._handlers["ping"](app, m_user)
            user_ping = sent[-1].edits[-1]
            self.assertIn("Telegram", user_ping)
            self.assertIn("Uptime", user_ping)
            self.assertIn("Akunmu", user_ping)
            self.assertNotIn("Heartbeat", user_ping)

            m_owner = FakeMessage(FakeUser(1), command=["ping"])
            sent_o = []
            orig_o = m_owner.reply

            async def track_o(text, **kw):
                res = await orig_o(text, **kw)
                sent_o.append(res)
                return res

            m_owner.reply = track_o
            await app._handlers["ping"](app, m_owner)
            self.assertIn("Heartbeat", sent_o[-1].edits[-1])

        async def test_premium_multi_tier_plans_and_checkout(self):
            app, db, _ = make_app(
                premium_plans=[(7, 35), (15, 65), (30, 100)])
            user = FakeUser(3)
            msg = FakeMessage(user, command=["premium"])
            await app._handlers["premium_cmd"](app, msg)
            self.assertEqual(app.invoices, [])
            kb = msg.replies[0][1]["reply_markup"].inline_keyboard
            cbs = [b.callback_data for row in kb for b in row]
            self.assertEqual(
                cbs, ["buy_premium:7", "buy_premium:15", "buy_premium:30",
                      "stars_guide", "menu_home"])

            # Klik paket 7 hari -> invoice premium:35:7.
            await app._handlers["buy_premium_button"](
                app, FakeQuery(user, "buy_premium:7"))
            payload = app.invoices[-1][1]["payload"]
            self.assertEqual(payload, "premium:35:7")

            # pre_checkout menerima (7, 35) dan menolak harga manipulasi (7, 1).
            q_ok = types.SimpleNamespace(
                id="p-ok", payload="premium:35:7",
                from_user=user, total_amount=35, currency="XTR")
            await app._handlers["pre_checkout"](app, q_ok)
            self.assertTrue(app.pre_checkout_answers[-1][1])

            q_bad = types.SimpleNamespace(
                id="p-bad", payload="premium:1:7",
                from_user=user, total_amount=1, currency="XTR")
            await app._handlers["pre_checkout"](app, q_bad)
            self.assertFalse(app.pre_checkout_answers[-1][1])

            # Pembayaran valid -> aktif 7 hari.
            await app._handlers["paid"](
                app, payment_msg(user, "premium:35:7", 35, "tier-7"))
            until = db.premium_until(3)
            self.assertGreater(until, int(time.time()) + 6 * 86400)
            self.assertLess(until, int(time.time()) + 8 * 86400)

        async def test_empty_catalog_hides_admin_hint_for_users(self):
            app, _db, _ = make_app()
            m_user = FakeMessage(FakeUser(3), command=["catalog"])
            await app._handlers["catalog_cmd"](app, m_user)
            self.assertNotIn("/genlink", m_user.replies[0][0])

            m_admin = FakeMessage(FakeUser(1), command=["catalog"])
            await app._handlers["catalog_cmd"](app, m_admin)
            self.assertIn("/genlink", m_admin.replies[0][0])

        async def test_invoice_description_not_truncated_and_has_premium(self):
            app, db, _ = make_app(
                force_sub_fixed=[-10010, -10011],
                premium_plans=[(7, 35), (15, 65), (30, 100)])
            lid = db.create_link(
                hash_token(new_token()), 1, [(10, "u1", "f1")],
                label="Paket VIP Super Panjang Sekali 2026",
                price_stars=25, max_downloads=5,
                password_hash=hash_password("rahasia"),
                expires_at=int(time.time()) + 7 * 86400)
            user = FakeUser(3)
            msg = FakeMessage(user)
            await app._open_link(msg, db.get_link_by_id(lid), user)
            card = msg.replies[0][0]
            self.assertIn("────────────────────", card)
            self.assertIn("/premium", card)
            self.assertIn("5x", card)
            self.assertIn("join channel", card)
            self.assertIn("Berpassword", card)
            for forbidden in ("💡", "🔴", "🟢", "⌛"):
                self.assertNotIn(forbidden, card)
            await app._handlers["buy_link_button"](
                app, FakeQuery(user, f"buy_link:{lid}"))
            desc = app.invoices[-1][1]["description"]
            self.assertNotIn("\n", desc)
            self.assertLessEqual(len(desc), 255)
            self.assertIn("join channel", desc)
            self.assertIn("berpassword", desc)
            self.assertIn("5x", desc)

        async def test_vip_checkout_anti_idor_and_expiry(self):
            clock = [1_700_000_000.0]
            app, db, _ = make_app(clock=lambda: clock[0])
            lid = db.create_link(
                hash_token(new_token()), 1, [(10, "u1", "f1")],
                label="Rahasia VIP", price_stars=25)
            user = FakeUser(3)
            # Tanpa sesi pending_checkout -> ditolak (anti-IDOR).
            q_idor = FakeQuery(user, f"buy_link:{lid}")
            await app._handlers["buy_link_button"](app, q_idor)
            self.assertEqual(app.invoices, [])
            self.assertTrue(q_idor.answers[-1][1].get("show_alert"))

            # Sesi ada lalu kedaluwarsa -> ditolak.
            await app._open_link(
                FakeMessage(user), db.get_link_by_id(lid), user)
            clock[0] += 1805
            q_exp = FakeQuery(user, f"buy_link:{lid}")
            await app._handlers["buy_link_button"](app, q_exp)
            self.assertEqual(app.invoices, [])
            self.assertTrue(q_exp.answers[-1][1].get("show_alert"))

            # Link dicabut di antara kartu checkout & tap Bayar -> ditolak.
            await app._open_link(
                FakeMessage(user), db.get_link_by_id(lid), user)
            db.revoke_by_id(lid)
            q_rev = FakeQuery(user, f"buy_link:{lid}")
            await app._handlers["buy_link_button"](app, q_rev)
            self.assertEqual(app.invoices, [])
            self.assertTrue(q_rev.answers[-1][1].get("show_alert"))

        async def test_admin_links_and_stats_cards_consistent(self):
            app, db, _ = make_app()
            db.create_link(
                hash_token(new_token()), 1, [(10, "u1", "f1")],
                label="Paket VIP 01", alias="vip-01",
                price_stars=25, public=True)
            exp_id = db.create_link(
                hash_token(new_token()), 1, [(11, "u2", "f2")],
                label="Link Lama",
                expires_at=int(time.time()) - 60)
            rev_id = db.create_link(
                hash_token(new_token()), 1, [(12, "u3", "f3")],
                label="Link Cabut")
            db.revoke_by_id(rev_id)
            # /links dan menu:links memakai format kartu identik (edit in-place).
            m_links = FakeMessage(FakeUser(1), command=["links"])
            await app._handlers["links"](app, m_links)
            q_links = FakeQuery(FakeUser(1), "menu:links")
            await app._handlers["menu_button"](app, q_links)
            txt_links = m_links.replies[0][0]
            self.assertEqual(txt_links, q_links.message.edits[-1])
            for forbidden in ("🔴", "🟢", "⌛", "💡"):
                self.assertNotIn(forbidden, txt_links)
            self.assertIn("────────────────────", txt_links)
            self.assertIn("vip-01", txt_links)
            self.assertIn("25 Stars", txt_links)
            self.assertIn("Kedaluwarsa", txt_links)
            self.assertIn("Dicabut", txt_links)
            self.assertIn(f"#{exp_id}", txt_links)
            # /stats owner vs non-owner.
            m_owner = FakeMessage(FakeUser(1), command=["stats"])
            await app._handlers["stats"](app, m_owner)
            self.assertIn("Penjualan Stars", m_owner.replies[0][0])
            self.assertIn("────────────────────", m_owner.replies[0][0])
            m_adm = FakeMessage(FakeUser(2), command=["stats"])
            await app._handlers["stats"](app, m_adm)
            self.assertNotIn("Stars", m_adm.replies[0][0])

        async def test_search_card_clean_no_dots_and_catalog_tag(self):
            app, db, _ = make_app()
            db.create_link(
                hash_token(new_token()), 1, [(10, "u1", "f1")],
                label="Koleksi Viral 01", alias="viral-01", public=True)
            rev = db.create_link(
                hash_token(new_token()), 1, [(11, "u2", "f2")],
                label="Koleksi Viral Cabut")
            db.revoke_by_id(rev)
            msg = FakeMessage(FakeUser(1), command=["search", "viral"])
            await app._handlers["search"](app, msg)
            text = msg.replies[0][0]
            self.assertIn("Hasil Pencarian", text)
            self.assertIn("────────────────────", text)
            self.assertIn("Katalog", text)
            self.assertIn("Dicabut", text)
            for forbidden in ("🔴", "🟢", "⌛", "💡", "🔎", "🌐"):
                self.assertNotIn(forbidden, text)



if __name__ == "__main__":
    unittest.main()
