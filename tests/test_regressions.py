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
            self.assertTrue(any("habis" in t for t, _ in pw.replies))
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
            self.assertTrue(any("dibatasi Telegram" in t for t, _ in msg.replies))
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
            self.assertTrue(any("kuotamu tetap aman" in t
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
            self.assertTrue(any("batal" in t for t, _ in msg.replies))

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
            self.assertIn("milikmu", text.lower())
            self.assertNotIn("Stars", text)
            msg = FakeMessage(admin, command=["users"])
            await app._handlers["stats"](app, msg)
            self.assertTrue(any("khusus owner" in t
                                for t, _ in msg.replies))
            query = FakeQuery(admin, "menu:stats")
            await app._handlers["menu_button"](app, query)
            text = query.message.replies[0][0]
            self.assertIn("milikmu", text.lower())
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

        @unittest.skipIf(os.name == "nt", "POSIX mode bits")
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
        @unittest.skipIf(os.name == "nt", "POSIX mode bits")
        def test_chmod_new_parent_and_db_file_private(self):
            with tempfile.TemporaryDirectory() as tmp:
                fresh = os.path.join(tmp, "fresh")
                path = os.path.join(fresh, "bot.db")
                db = DB(path)
                db.close()
                self.assertEqual(os.stat(fresh).st_mode & 0o777, 0o700)
                self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)



if __name__ == "__main__":
    unittest.main()
