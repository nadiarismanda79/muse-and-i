"""Test suite untuk Anti-Slop Rich UI v3.0 (Bot API 9.4+ / 10.1+)."""
import importlib.util
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.rich_ui import (RawHTML, RichButton, RichUI, build_rich_doc,
                         build_rich_table, esc)
from app.tokens import hash_token, new_token

HAS_PYROGRAM = importlib.util.find_spec("pyrogram") is not None

try:
    from helpers import FakeMessage, FakeQuery, FakeUser, make_app
except ImportError:  # dijalankan sebagai paket tests.*
    from tests.helpers import FakeMessage, FakeQuery, FakeUser, make_app

DECORATIVE_EMOJIS = (
    "🚀", "🔥", "💎", "⚡", "👑", "📚", "🛠", "📣",
    "🎬", "🔒", "🌐", "⭐", "🔴", "🟢", "⌛", "💡",
    "📖", "🔗", "📊", "🔎", "🎁", "🎉", "💰",
)


class RichUIUnitTest(unittest.IsolatedAsyncioTestCase):
    def test_build_rich_table_escapes_untrusted_html(self):
        tbl = build_rich_table(
            ["Nama", "Status"],
            [["<script>alert(1)</script> & <b>X</b>", "Aktif"],
             [RawHTML("<code>ok</code>"), "Siap"]],
            bordered=True,
        )
        self.assertIn("<table bordered>", tbl)
        self.assertIn("<th>Nama</th><th>Status</th>", tbl)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", tbl)
        self.assertIn("&amp;", tbl)
        self.assertIn("&lt;b&gt;X&lt;/b&gt;", tbl)
        self.assertNotIn("<script>", tbl)
        self.assertIn("<td><code>ok</code></td>", tbl)
        self.assertEqual(esc("a<b>&"), "a&lt;b&gt;&amp;")

    async def test_http_payloads_and_fallback(self):
        calls = []

        def fake_post(url, payload):
            calls.append((url, payload))
            if payload.get("message_id") == 77:
                return {"ok": False,
                        "description": "Bad Request: message is not modified"}
            return {"ok": True, "result": {"message_id": 555}}

        ui = RichUI("123:TOKEN", enabled=True, http_post=fake_post)
        msg = FakeMessage(FakeUser(10))
        msg.id = 42
        btns = [
            [RichButton("Lihat Katalog", callback_data="open_catalog",
                        style="primary"),
             RichButton("Cara Pakai", callback_data="help")],
        ]
        doc = build_rich_doc(
            title="Halo",
            table_html=build_rich_table(["A", "B"], [["1", "2"]]))

        # sendRichMessage
        await ui.send_rich(msg, doc, "fallback", buttons=btns, edit=False)
        url, payload = calls[-1]
        self.assertTrue(url.endswith("/sendRichMessage"))
        self.assertEqual(payload["chat_id"], 10)
        self.assertEqual(payload["rich_message"]["html"], doc)
        kb = payload["reply_markup"]["inline_keyboard"]
        self.assertEqual(kb[0][0]["style"], "primary")
        self.assertNotIn("style", kb[0][1])

        # editMessageText with rich_message
        await ui.send_rich(msg, doc, "fallback", buttons=btns, edit=True)
        url2, payload2 = calls[-1]
        self.assertTrue(url2.endswith("/editMessageText"))
        self.assertEqual(payload2["message_id"], 42)
        self.assertEqual(payload2["rich_message"]["html"], doc)

        # message is not modified -> tidak fallback kirim pesan baru
        msg.id = 77
        count_before = len(calls)
        await ui.send_rich(msg, doc, "fallback", buttons=btns, edit=True)
        self.assertEqual(len(calls), count_before + 1)
        self.assertEqual(msg.replies, [])

        # HTTP gagal -> fallback bersih ke Pyrofork msg.reply
        def broken_post(_url, _payload):
            raise RuntimeError("network down")

        ui_broken = RichUI("123:TOKEN", enabled=True, http_post=broken_post)
        msg_fb = FakeMessage(FakeUser(10))
        await ui_broken.send_rich(msg_fb, doc, "teks fallback", buttons=btns)
        self.assertEqual(len(msg_fb.replies), 1)
        self.assertEqual(msg_fb.replies[0][0], "teks fallback")


@unittest.skipUnless(HAS_PYROGRAM, "pyrogram tidak terpasang")
class AntiSlopScreenAuditTest(unittest.IsolatedAsyncioTestCase):
    async def test_all_major_screens_antislop_and_single_message_nav(self):
        app, db, _ = make_app(
            force_sub_fixed=[-10010, -10011],
            ads_enabled=True, ads_count=2,
            ads_links=["https://sponsor.example.com"],
            premium_plans=[(7, 35), (15, 65), (30, 100), (0, 500)],
            vip_all_access_plans=[(7, 50), (30, 140), (0, 350)],
        )
        # Seed data: VIP channel, paid link, public link
        db.upsert_vip_channel(
            -1009501, "VIP Koleksi", "Update harian",
            "7:20,30:50,alltime:150", "https://t.me/+vip9501", 1)
        paid_id = db.create_link(
            hash_token(new_token()), 1, [(10, "u1", "f1")],
            label="Paket VIP 01", alias="vip-01", price_stars=25,
            max_downloads=5, public=True)
        free_id = db.create_link(
            hash_token(new_token()), 1, [(11, "u2", "f2")],
            label="Konten Gratis", category="Video", public=True)

        user = FakeUser(3, first_name="Tia")
        owner = FakeUser(1, first_name="Owner")
        app.joined[3] = set()

        # Jalankan semua layar utama
        await app._handlers["start"](
            app, FakeMessage(user, text="/start", command=["start"]))
        await app._handlers["help_cmd"](
            app, FakeMessage(user, text="/help", command=["help"]))
        await app._handlers["ping"](
            app, FakeMessage(user, text="/ping", command=["ping"]))
        await app._handlers["vip_cmd"](
            app, FakeMessage(user, text="/vip", command=["vip"]))
        await app._handlers["vip_view_button"](
            app, FakeQuery(user, "vip_view:-1009501"))
        await app._handlers["vip_all_button"](
            app, FakeQuery(user, "vip_all"))
        await app._handlers["premium_cmd"](
            app, FakeMessage(user, text="/premium", command=["premium"]))
        await app._open_link(
            FakeMessage(user), db.get_link_by_id(paid_id), user)
        # Force-sub prompt
        await app._open_link(
            FakeMessage(user), db.get_link_by_id(free_id), user)
        # Ads gate panel (setelah user join)
        app.joined[3] = {-10010, -10011}
        await app._open_link(
            FakeMessage(user), db.get_link_by_id(free_id), user)
        # Admin screens
        await app._handlers["menu_cmd"](
            app, FakeMessage(owner, text="/menu", command=["menu"]))
        await app._handlers["stats"](
            app, FakeMessage(owner, text="/stats", command=["stats"]))
        await app._handlers["links"](
            app, FakeMessage(owner, text="/links", command=["links"]))
        await app._handlers["search"](
            app, FakeMessage(owner, text="/search vip",
                             command=["search", "vip"]))
        await app._handlers["viplist"](
            app, FakeMessage(owner, text="/viplist", command=["viplist"]))

        # Audit Anti-Slop untuk setiap render yang terekam
        self.assertGreaterEqual(len(app._ui.recorded), 15)
        for idx, rec in enumerate(app._ui.recorded):
            # 1) Maksimal 1 tombol berwarna (accent) per layar
            colored = [
                b for row in rec["buttons"] for b in row
                if b.style is not None
            ]
            self.assertLessEqual(
                len(colored), 1,
                f"Screen #{idx} ({rec['kind']}) punya >1 tombol berwarna: "
                f"{[(b.text, b.style) for b in colored]}")
            # 2) Nol emoji dekoratif di dalam HTML Rich Table & teks tombol
            for em in DECORATIVE_EMOJIS:
                if rec["kind"] == "rich":
                    self.assertNotIn(
                        em, rec["html"],
                        f"Emoji dekoratif {em} ditemukan di rich screen #{idx}")
                for row in rec["buttons"]:
                    for b in row:
                        self.assertNotIn(
                            em, b.text,
                            f"Emoji dekoratif {em} di tombol {b.text!r}")

        # Audit Single-Message Edit pada callback navigasi menu
        nav_callbacks = [
            ("open_catalog_button", "open_catalog", user),
            ("vip_menu_button", "vip_menu", user),
            ("buy_premium_button", "buy_premium", user),
            ("help_button", "help", user),
            ("menu_home_button", "menu_home", user),
            ("menu_button", "menu:stats", owner),
            ("menu_button", "menu:links", owner),
            ("menu_button", "menu:viplist", owner),
            ("menu_button", "menu:home", owner),
        ]
        for handler_name, cb_data, actor in nav_callbacks:
            before = len(app._ui.recorded)
            await app._handlers[handler_name](app, FakeQuery(actor, cb_data))
            self.assertGreater(
                len(app._ui.recorded), before,
                f"{cb_data} tidak memanggil RichUI")
            self.assertTrue(
                app._ui.recorded[-1]["edit"],
                f"Callback navigasi {cb_data} harus edit=True (single-message)")


if __name__ == "__main__":
    unittest.main()
