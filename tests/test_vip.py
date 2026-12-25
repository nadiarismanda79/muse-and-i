"""Test suite untuk Channel Private VIP Hybrid + Alltime (Schema v6)."""
import importlib.util
import os
import sqlite3
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.config import Config
from app.db import DB, LIFETIME_UNTIL, SCHEMA_VERSION, is_lifetime
from app.parsing import (parse_plans_spec, parse_vip_channel_options,
                         serialize_plans)

HAS_PYROGRAM = importlib.util.find_spec("pyrogram") is not None

try:
    from helpers import (FakeJoinRequest, FakeMessage, FakeQuery, FakeUser,
                         make_app, payment_msg)
except ImportError:  # dijalankan sebagai paket tests.*
    from tests.helpers import (FakeJoinRequest, FakeMessage, FakeQuery,
                               FakeUser, make_app, payment_msg)


class VipUnitTest(unittest.TestCase):
    def test_schema_v5_migrates_to_v6(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "bot.db")
            db = DB(path)
            db._run("UPDATE meta SET value='5' WHERE key='schema_version'")
            db.close()
            db2 = DB(path)
            ver = db2._one(
                "SELECT value FROM meta WHERE key='schema_version'")[0]
            self.assertEqual(int(ver), SCHEMA_VERSION)
            self.assertEqual(SCHEMA_VERSION, 7)
            tables = {
                r[0] for r in db2._query(
                    "SELECT name FROM sqlite_master WHERE type='table'")
            }
            for tbl in ("vip_channels", "vip_access", "vip_members", "cs_usage"):
                self.assertIn(tbl, tables)
            user_cols = {
                r[1] for r in db2._query("PRAGMA table_info(users)")
            }
            self.assertIn("premium_reminded_until", user_cols)
            pur_cols = {
                r[1] for r in db2._query("PRAGMA table_info(purchases)")
            }
            self.assertIn("vip_channel_id", pur_cols)
            db2.close()

    def test_plans_spec_and_vip_channel_options(self):
        plans = parse_plans_spec("alltime:350,30:140,7:50")
        self.assertEqual(plans, [(7, 50), (30, 140), (0, 350)])
        self.assertEqual(serialize_plans(plans), "7:50,30:140,alltime:350")
        for bad in ("0:35", "7:0", "7:35,7:50", "alltime:10,lifetime:20", ""):
            with self.assertRaises(ValueError, msg=bad):
                parse_plans_spec(bad)
        # Single shorthand + alltime
        opts = parse_vip_channel_options(
            ["--price", "150", "--days", "alltime", "--name", "VIP A"])
        self.assertEqual(opts["plans"], [(0, 150)])
        self.assertEqual(opts["name"], "VIP A")
        # Conflicts & missing pairs fail-closed
        for bad_args in (
                ["--plans", "7:20", "--price", "50", "--days", "30"],
                ["--price", "50"],
                ["--days", "30"],
                ["--typo", "x"],
                []):
            with self.assertRaises(ValueError, msg=str(bad_args)):
                parse_vip_channel_options(bad_args)

    def test_config_vip_env_vars(self):
        base = {
            "API_ID": "123", "API_HASH": "a" * 32,
            "BOT_TOKEN": "123456789:" + "A" * 35,
            "OWNER_ID": "111", "DB_CHANNEL": "-100999",
        }
        with mock.patch.dict(os.environ, base, clear=True):
            cfg = Config.from_env()
        self.assertFalse(cfg.premium_includes_vip_channels)
        self.assertEqual(cfg.vip_all_access_plans, [(30, 200), (0, 350)])
        self.assertEqual(cfg.vip_expiry_reminder_hours, 24)
        with mock.patch.dict(
                os.environ,
                {**base, "VIP_ALL_ACCESS_PLANS": "",
                 "PREMIUM_PLANS": "30:100,alltime:500",
                 "PREMIUM_INCLUDES_VIP_CHANNELS": "true",
                 "VIP_EXPIRY_REMINDER_HOURS": "12"},
                clear=True):
            cfg2 = Config.from_env()
        self.assertEqual(cfg2.vip_all_access_plans, [])
        self.assertEqual(cfg2.premium_plans, [(30, 100), (0, 500)])
        self.assertTrue(cfg2.premium_includes_vip_channels)
        self.assertEqual(cfg2.vip_expiry_reminder_hours, 12)


@unittest.skipUnless(HAS_PYROGRAM, "pyrogram tidak terpasang")
class VipHandlerTest(unittest.IsolatedAsyncioTestCase):
    async def _add_channel(self, app, cid, plans="7:20,30:50,alltime:150",
                           name="VIP Channel"):
        owner = FakeUser(1)
        msg = FakeMessage(
            owner,
            text=f'/vipadd {cid} --plans {plans} --name "{name}" '
                 '--desc "Koleksi eksklusif"',
            command=["vipadd"])
        await app._handlers["vipadd"](app, msg)
        return msg

    async def test_vip_crud_validations_and_owner_only(self):
        app, db, _ = make_app(force_sub_channels=[-100555])
        # Non-owner ditolak
        admin = FakeUser(2)
        m_deny = FakeMessage(
            admin, text="/vipadd -1009100 --price 50 --days 30",
            command=["vipadd"])
        await app._handlers["vipadd"](app, m_deny)
        self.assertIsNone(db.get_vip_channel(-1009100))
        self.assertTrue(any("owner" in t for t, _ in m_deny.replies))

        # Tabrakan DB_CHANNEL / FORCE_SUB ditolak
        owner = FakeUser(1)
        for bad_cid in (-1001, -100555):
            m_col = FakeMessage(
                owner, text=f"/vipadd {bad_cid} --price 50 --days 30",
                command=["vipadd"])
            await app._handlers["vipadd"](app, m_col)
            self.assertIsNone(db.get_vip_channel(bad_cid))

        # Channel publik ditolak
        m_pub = FakeMessage(
            owner, text="/vipadd -100777 --price 50 --days 30",
            command=["vipadd"])
        await app._handlers["vipadd"](app, m_pub)
        self.assertIsNone(db.get_vip_channel(-100777))
        self.assertTrue(any("publik" in t for t, _ in m_pub.replies))

        # Bot tanpa izin Invite/Ban ditolak
        app.bot_privileges = types.SimpleNamespace(
            can_invite_users=True, can_restrict_members=False)
        m_priv = FakeMessage(
            owner, text="/vipadd -1009100 --price 50 --days 30",
            command=["vipadd"])
        await app._handlers["vipadd"](app, m_priv)
        self.assertIsNone(db.get_vip_channel(-1009100))

        # Berhasil tambah, edit, list, del
        app.bot_privileges = types.SimpleNamespace(
            can_invite_users=True, can_restrict_members=True)
        m_ok = await self._add_channel(app, -1009100, name="VIP Alpha")
        self.assertTrue(any("Ditambahkan" in t for t, _ in m_ok.replies))
        self.assertTrue(app.invite_links[0][3])  # creates_join_request=True

        m_edit = FakeMessage(
            owner,
            text='/vipedit -1009100 --price 60 --days 30 --name "VIP Alpha 2"',
            command=["vipedit"])
        await app._handlers["vipedit"](app, m_edit)
        ch = db.get_vip_channel(-1009100)
        self.assertEqual(ch["name"], "VIP Alpha 2")
        self.assertEqual(ch["plans"], "30:60")

        m_list = FakeMessage(owner, command=["viplist"])
        await app._handlers["viplist"](app, m_list)
        self.assertIn("VIP Alpha 2", m_list.replies[0][0])

        m_del = FakeMessage(owner, command=["vipdel", "-1009100"])
        await app._handlers["vipdel"](app, m_del)
        self.assertEqual(db.get_vip_channel(-1009100)["active"], 0)
        self.assertEqual(len(app.revoked_invites), 1)

    async def test_join_request_gate_hybrid_and_throttle(self):
        clock = [1_700_000_000.0]
        app, db, _ = make_app(
            clock=lambda: clock[0],
            premium_includes_vip_channels=True,
            vip_all_access_plans=[(7, 50), (30, 140), (0, 350)])
        await self._add_channel(app, -1009101, name="VIP Satu")
        await self._add_channel(app, -1009102, name="VIP Dua")

        # User gratis -> ditolak + DM konversi + throttle 10 menit
        free_user = FakeUser(3)
        await app._handlers["vip_join_request"](
            app, FakeJoinRequest(-1009101, free_user))
        self.assertEqual(app.declined_joins, [(-1009101, 3)])
        dm_to_3 = [t for cid, t in app.sent if cid == 3]
        self.assertEqual(len(dm_to_3), 1)
        self.assertIn("Akses ditolak", dm_to_3[0])
        self.assertIn("/premium", dm_to_3[0])
        # Spam klik 1 menit kemudian -> tetap declined, tanpa DM kedua
        clock[0] += 60
        await app._handlers["vip_join_request"](
            app, FakeJoinRequest(-1009101, free_user))
        self.assertEqual(len(app.declined_joins), 2)
        self.assertEqual(len([t for cid, t in app.sent if cid == 3]), 1)

        # User beli Per-Channel VIP Satu (30 hari)
        buyer_ch = FakeUser(4)
        await app._handlers["paid"](
            app, payment_msg(buyer_ch, "vip_ch:-1009101:50:30", 50, "vc-1"))
        await app._handlers["vip_join_request"](
            app, FakeJoinRequest(-1009101, buyer_ch))
        await app._handlers["vip_join_request"](
            app, FakeJoinRequest(-1009102, buyer_ch))
        self.assertIn((-1009101, 4), app.approved_joins)
        self.assertIn((-1009102, 4), app.declined_joins)

        # User beli All-Access -> lolos ke channel lama maupun channel baru
        buyer_all = FakeUser(5)
        await app._handlers["paid"](
            app, payment_msg(buyer_all, "vip_all:140:30", 140, "va-1"))
        await self._add_channel(app, -1009103, name="VIP Tiga")
        await app._handlers["vip_join_request"](
            app, FakeJoinRequest(-1009103, buyer_all))
        self.assertIn((-1009103, 5), app.approved_joins)

        # User beli All-in-One /premium -> lolos ke semua channel VIP
        buyer_prem = FakeUser(6)
        await app._handlers["paid"](
            app, payment_msg(buyer_prem, "premium:100:30", 100, "pr-1"))
        await app._handlers["vip_join_request"](
            app, FakeJoinRequest(-1009102, buyer_prem))
        self.assertIn((-1009102, 6), app.approved_joins)

        # User diban -> declined diam-diam tanpa DM penawaran
        db.set_banned(7, True, banned_by=1)
        await app._handlers["vip_join_request"](
            app, FakeJoinRequest(-1009101, FakeUser(7)))
        self.assertIn((-1009101, 7), app.declined_joins)
        self.assertEqual([t for cid, t in app.sent if cid == 7], [])

    async def test_hybrid_overlap_refund_and_alltime(self):
        clock = [1_700_000_000.0]
        app, db, _ = make_app(
            clock=lambda: clock[0],
            premium_includes_vip_channels=True,
            premium_plans=[(30, 100), (0, 500)],
            vip_all_access_plans=[(30, 140), (0, 350)])
        await self._add_channel(app, -1009201, name="VIP A")
        await self._add_channel(app, -1009202, name="VIP B")

        user = FakeUser(10)
        # Beli Per-Channel A (30 hari) + All-Access Alltime
        await app._handlers["paid"](
            app, payment_msg(user, "vip_ch:-1009201:50:30", 50, "ov-a"))
        await app._handlers["paid"](
            app, payment_msg(user, "vip_all:350:0", 350, "ov-all"))
        self.assertTrue(is_lifetime(db.vip_access_until(10, 0)))

        # Anti-duplicate checkout saat sudah Alltime
        q_dup = types.SimpleNamespace(
            id="q-dup", payload="vip_all:140:30",
            from_user=user, total_amount=140, currency="XTR")
        await app._handlers["pre_checkout"](app, q_dup)
        self.assertFalse(app.pre_checkout_answers[-1][1])

        # Masuk ke kedua channel
        await app._handlers["vip_join_request"](
            app, FakeJoinRequest(-1009201, user))
        await app._handlers["vip_join_request"](
            app, FakeJoinRequest(-1009202, user))

        # Refund All-Access Alltime -> tetap aman di A, soft-kick dari B
        ref_msg = FakeMessage(user)
        ref_msg.payment_refunded = types.SimpleNamespace(
            telegram_payment_charge_id="ov-all")
        await app._handlers["payment_refunded"](app, ref_msg)
        self.assertEqual(db.vip_access_until(10, 0), 0)
        self.assertIn((-1009202, 10), app.banned_members)
        self.assertIn((-1009202, 10), app.unbanned_members)
        self.assertNotIn((-1009201, 10), app.banned_members)

        # Premium Alltime: status "Selamanya (Alltime)", duplikat ditolak,
        # refund mencabut & soft-kick.
        u_life = FakeUser(11)
        m_pay = payment_msg(u_life, "premium:500:0", 500, "p-life")
        await app._handlers["paid"](app, m_pay)
        self.assertTrue(is_lifetime(db.premium_until(11)))
        self.assertTrue(
            any("Selamanya (Alltime)" in t for t, _ in m_pay.replies))
        q_pdup = types.SimpleNamespace(
            id="q-pdup", payload="premium:100:30",
            from_user=u_life, total_amount=100, currency="XTR")
        await app._handlers["pre_checkout"](app, q_pdup)
        self.assertFalse(app.pre_checkout_answers[-1][1])

        await app._handlers["vip_join_request"](
            app, FakeJoinRequest(-1009202, u_life))
        await app._process_vip_maintenance()
        # Alltime tidak diingatkan & tidak ditendang
        self.assertEqual([t for cid, t in app.sent if cid == 11], [])
        self.assertNotIn((-1009202, 11), app.banned_members)

        # Refund Premium Alltime -> soft-kick seketika
        m_ref = FakeMessage(u_life)
        m_ref.payment_refunded = types.SimpleNamespace(
            telegram_payment_charge_id="p-life")
        await app._handlers["payment_refunded"](app, m_ref)
        self.assertIsNone(db.premium_until(11))
        self.assertIn((-1009202, 11), app.banned_members)
        self.assertIn((-1009202, 11), app.unbanned_members)

    async def test_reminder_24h_autokick_ban_and_sweeper(self):
        t0 = 1_700_000_000.0
        clock = [t0]
        app, db, _ = make_app(
            clock=lambda: clock[0],
            vip_expiry_reminder_hours=24,
            vip_all_access_plans=[(7, 50), (30, 140)])
        await self._add_channel(app, -1009301, plans="7:20,30:50",
                                name="VIP X")

        # User 20 beli 7 hari & masuk channel
        u = FakeUser(20)
        await app._handlers["paid"](
            app, payment_msg(u, "vip_ch:-1009301:20:7", 20, "rk-1"))
        await app._handlers["vip_join_request"](
            app, FakeJoinRequest(-1009301, u))

        # Owner ikut dicatat seolah ada di vip_members -> kebal auto-kick
        db.record_vip_member(-1009301, 1, status="member", now=int(t0))

        # Maju ke H-1 (6 hari + 12 jam) -> 1x pengingat
        clock[0] = t0 + 6 * 86400 + 12 * 3600
        res1 = await app._process_vip_maintenance()
        self.assertEqual(res1["reminded"], 1)
        self.assertEqual(res1["kicked"], 0)
        # Putaran kedua -> anti-spam (tidak kirim ulang)
        res2 = await app._process_vip_maintenance()
        self.assertEqual(res2["reminded"], 0)

        # Maju melewati kedaluwarsa -> soft-kick user 20, owner tetap aman
        clock[0] = t0 + 7 * 86400 + 60
        res3 = await app._process_vip_maintenance()
        self.assertEqual(res3["kicked"], 1)
        self.assertIn((-1009301, 20), app.banned_members)
        self.assertIn((-1009301, 20), app.unbanned_members)
        self.assertNotIn((-1009301, 1), app.banned_members)

        # Re-subscribe -> boleh masuk kembali otomatis
        await app._handlers["paid"](
            app, payment_msg(u, "vip_ch:-1009301:20:7", 20, "rk-2"))
        await app._handlers["vip_join_request"](
            app, FakeJoinRequest(-1009301, u))
        self.assertEqual(
            len([x for x in app.approved_joins if x == (-1009301, 20)]), 2)

        # /ban -> kick permanen (ban TANPA unban tambahan)
        unbans_before = len([x for x in app.unbanned_members
                             if x == (-1009301, 20)])
        m_ban = FakeMessage(FakeUser(1), command=["ban", "20"])
        await app._handlers["ban"](app, m_ban)
        self.assertEqual(
            len([x for x in app.banned_members if x == (-1009301, 20)]), 2)
        self.assertEqual(
            len([x for x in app.unbanned_members if x == (-1009301, 20)]),
            unbans_before)

        # Sweeper memulihkan pending vip_ch & vip_all
        db.record_payment_received(
            "sw-vip-1", 30, None, 50, "XTR", "vip_ch:-1009301:50:30",
            premium_days=30, vip_channel_id=-1009301)
        db.record_payment_received(
            "sw-vip-2", 31, None, 140, "XTR", "vip_all:140:30",
            premium_days=30, vip_channel_id=0)
        db._run(
            "UPDATE purchases SET at=? WHERE charge_id IN ('sw-vip-1','sw-vip-2')",
            (int(clock[0]) - 700,))
        await app._process_cleanup_once()
        self.assertTrue(db.has_vip_channel_access(30, -1009301,
                                                  now=int(clock[0])))
        self.assertTrue(db.has_vip_channel_access(31, -1009301,
                                                  now=int(clock[0])))


if __name__ == "__main__":
    unittest.main()
