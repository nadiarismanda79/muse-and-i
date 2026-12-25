"""Test suite untuk Auto-Share Channel Hybrid & Cover Promo Kustom (v8)."""
import importlib.util
import os
import pathlib
import random
import sys
import tempfile
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.config import Config, is_gdrive_viewer_url
from app.db import DB, SCHEMA_VERSION
from app.parsing import parse_options
from app.rich_ui import RichUI
from app.services.promo import (build_promo_caption, extract_real_caption,
                                extract_uploaded_photo_id, promo_card_buttons,
                                resolve_promo_cover, scan_local_images)
from app.tokens import hash_token, new_token

HAS_PYROGRAM = importlib.util.find_spec("pyrogram") is not None

try:
    from helpers import FakeMessage, FakeQuery, FakeUser, make_app
except ImportError:
    from tests.helpers import FakeMessage, FakeQuery, FakeUser, make_app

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


class PromoSchemaAndConfigTest(unittest.TestCase):
    def test_schema_v7_migrates_to_v8_and_rr_persists(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "bot.db")
            db = DB(path)
            db._run("UPDATE meta SET value='7' WHERE key='schema_version'")
            db.close()

            db2 = DB(path)
            ver = db2._one(
                "SELECT value FROM meta WHERE key='schema_version'")[0]
            self.assertEqual(int(ver), SCHEMA_VERSION)
            self.assertEqual(SCHEMA_VERSION, 9)
            cols = {r[1] for r in db2.conn.execute("PRAGMA table_info(links)")}
            self.assertIn("cover_source", cols)

            # Promo CRUD + deduplikasi
            cid, is_new = db2.add_promo_image(
                "Video", "file_id", "fid_1", 1, file_unique_id="u_1")
            self.assertTrue(is_new)
            cid2, is_new2 = db2.add_promo_image(
                "video ", "file_id", "fid_1_copy", 1, file_unique_id="u_1")
            self.assertFalse(is_new2)
            self.assertEqual(cid, cid2)
            self.assertEqual(len(db2.list_promo_images("video")), 1)
            self.assertTrue(db2.delete_promo_image(cid))
            self.assertEqual(len(db2.list_promo_images("video")), 0)

            # Round-robin cursor persisten antar restart
            self.assertEqual(db2.next_share_rr_index(3), 0)
            self.assertEqual(db2.next_share_rr_index(3), 1)
            db2.close()

            db3 = DB(path)
            self.assertEqual(db3.next_share_rr_index(3), 2)
            self.assertEqual(db3.next_share_rr_index(3), 0)
            db3.close()

    def test_config_defaults_and_fail_fast(self):
        with mock.patch.dict(os.environ, _base_env(), clear=True):
            cfg = Config.from_env()
        self.assertEqual(cfg.auto_share_strategy, "round_robin")
        self.assertEqual(cfg.auto_share_trigger, "confirm")
        self.assertEqual(cfg.link_preview_mode, "promo")
        self.assertFalse(cfg.auto_share_allow_admins)
        self.assertTrue(cfg.auto_share_skip_password)

        # Collision with DB_CHANNEL rejected
        with mock.patch.dict(
            os.environ,
            _base_env({"AUTO_SHARE_CHANNELS": "-1001,-1002"}),
            clear=True,
        ):
            with self.assertRaises(SystemExit) as cm:
                Config.from_env()
            self.assertIn("AUTO_SHARE_CHANNELS", str(cm.exception))

        # Invalid strategy/trigger/preview rejected
        for key, bad in (
            ("AUTO_SHARE_STRATEGY", "fifo"),
            ("AUTO_SHARE_TRIGGER", "manual"),
            ("LINK_PREVIEW_MODE", "banner"),
        ):
            with mock.patch.dict(
                os.environ, _base_env({key: bad}), clear=True
            ):
                with self.assertRaises(SystemExit):
                    Config.from_env()

        # Google Drive viewer URL rejected
        self.assertTrue(is_gdrive_viewer_url(
            "https://drive.google.com/file/d/abc123/view"))
        with mock.patch.dict(
            os.environ,
            _base_env({
                "PROMO_IMAGE_URLS": "https://drive.google.com/file/d/abc/view"
            }),
            clear=True,
        ):
            with self.assertRaises(SystemExit) as cm:
                Config.from_env()
            self.assertIn("Google Drive", str(cm.exception))

        # Cloudflare Pages & GitHub Raw accepted
        with mock.patch.dict(
            os.environ,
            _base_env({
                "PROMO_IMAGE_URLS": (
                    "https://assets.pages.dev/cover1.jpg,"
                    "https://raw.githubusercontent.com/user/repo/main/c2.png"
                )
            }),
            clear=True,
        ):
            cfg2 = Config.from_env()
        self.assertEqual(len(cfg2.promo_image_urls), 2)

    def test_parse_options_share_noshare_and_reserved_aliases(self):
        opts = parse_options(["--share"])
        self.assertTrue(opts["share"])
        self.assertFalse(opts["noshare"])
        opts2 = parse_options(["--noshare"])
        self.assertTrue(opts2["noshare"])
        with self.assertRaises(ValueError):
            parse_options(["--share", "--noshare"])
        for reserved in ("premium", "vip"):
            with self.assertRaises(ValueError):
                parse_options(["--alias", reserved])


class CoverResolverAndCaptionTest(unittest.TestCase):
    def test_uploaded_photo_priority_and_hybrid_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            (root / "default").mkdir()
            (root / "video").mkdir()
            (root / "default" / "d1.jpg").write_bytes(b"jpg1")
            (root / "video" / "v1.png").write_bytes(b"png1")
            (root / "escape.txt").write_bytes(b"txt")

            db = DB(":memory:")
            db.add_promo_image("default", "file_id", "db_def_1", 1)
            db.add_promo_image("video", "file_id", "db_vid_1", 1)
            cfg = Config(
                api_id=1, api_hash="x", bot_token="1:x", owner_id=1,
                db_channel=-1001, promo_images_dir=str(root),
                promo_image_urls=["https://assets.pages.dev/fallback.jpg"])
            ctx = types.SimpleNamespace(db=db, cfg=cfg, last_cover_used={})

            # Prioritas #1: foto kiriman user selalu menang!
            chosen = resolve_promo_cover(
                ctx, uploaded_photo_id="user_uploaded_fid", category="video")
            self.assertEqual(chosen, ("file_id", "user_uploaded_fid"))

            # Prioritas #2: kategori video (DB + subfolder lokal)
            vid_choices = {
                resolve_promo_cover(ctx, category="video")
                for _ in range(6)
            }
            self.assertIn(("file_id", "db_vid_1"), vid_choices)
            self.assertTrue(any(k == "local" for k, _ in vid_choices))
            # Tidak mengulang 2x berturut-turut saat pool > 1
            first = resolve_promo_cover(ctx, category="video")
            second = resolve_promo_cover(ctx, category="video")
            self.assertNotEqual(first, second)

            # Prioritas #3: kategori kosong -> fallback ke pool default (+ URL)
            def_choices = {
                resolve_promo_cover(ctx, category="musik")
                for _ in range(25)
            }
            self.assertIn(("file_id", "db_def_1"), def_choices)
            self.assertIn(("url", "https://assets.pages.dev/fallback.jpg"),
                          def_choices)
            self.assertTrue(any(k == "local" for k, _ in def_choices))

            # Path traversal ditolak
            self.assertEqual(scan_local_images(str(root), "../secret"), [])
            db.close()

    def test_caption_copywriting_truncation_and_antislop(self):
        cfg = Config(api_id=1, api_hash="x", bot_token="1:x", owner_id=1,
                     db_channel=-1001)
        ctx = types.SimpleNamespace(cfg=cfg)

        # Tanpa caption -> pakai template default + Konten + footer Draft B
        html_c, plain_c = build_promo_caption(
            ctx, body=None, items_count=1, ttl=None, price_stars=None,
            category=None, tags=None)
        self.assertIn(cfg.auto_share_default_caption, plain_c)
        self.assertIn("▸ Konten : 1 file · Aktif selamanya", plain_c)
        self.assertIn("────────────────────\n\nMau langsung buka tanpa ribet?",
                      plain_c)
        self.assertIn("Premium", plain_c)
        self.assertIn("Channel VIP", plain_c)
        for emoji in DECORATIVE_EMOJIS:
            self.assertNotIn(emoji, plain_c)

        # Dengan caption -> caption asli + Konten + Kategori + footer Draft B
        html_c2, plain_c2 = build_promo_caption(
            ctx, body="Episode <1> & Spesial", items_count=3,
            ttl=7 * 86400, price_stars=50, category="Anime", tags="hd,indo")
        self.assertIn("Episode <1> & Spesial", plain_c2)
        self.assertIn("Episode &lt;1&gt; &amp; Spesial", html_c2)
        self.assertIn("▸ Konten : 3 file · Aktif 7 hari · 50 Stars", plain_c2)
        self.assertIn("▸ Kategori : Anime · #hd #indo", plain_c2)

        # Caption super panjang -> dipotong aman <= 1024 karakter
        _, plain_long = build_promo_caption(
            ctx, body="A" * 2000, items_count=2, price_stars=25)
        self.assertLessEqual(len(plain_long), 1024)
        self.assertIn("...", plain_long)
        self.assertIn("Premium", plain_long)

        # Raw filename bukan caption asli
        m_doc = types.SimpleNamespace(
            document=types.SimpleNamespace(file_name="IMG_9999.mp4"),
            video=None, audio=None, photo=None, animation=None,
            voice=None, video_note=None, sticker=None,
            caption=None, text=None)
        self.assertIsNone(extract_real_caption([m_doc]))

        # Tombol kartu promo: 1 tombol berwarna (success), 0 emoji dekoratif
        btns = promo_card_buttons("https://t.me/bot?start=abc", "bot")
        flat = [b for row in btns for b in row]
        styled = [b for b in flat if b.style is not None]
        self.assertEqual(len(styled), 1)
        self.assertEqual(styled[0].style, "success")
        for b in flat:
            for emoji in DECORATIVE_EMOJIS:
                self.assertNotIn(emoji, b.text)


@unittest.skipUnless(HAS_PYROGRAM, "pyrogram tidak terpasang")
class PromoAndAutoShareHandlerTest(unittest.IsolatedAsyncioTestCase):
    async def test_album_video_plus_photo_uses_uploaded_photo_as_cover(self):
        app, db, _ = make_app(
            link_preview_mode="promo",
            auto_share_channels=[-100501, -100502],
            auto_share_trigger="confirm",
            auto_share_strategy="round_robin",
        )
        # Ada cover DB, tapi karena album berisi foto, foto album WAJIB menang.
        db.add_promo_image("default", "file_id", "db_cover_should_not_win", 1)
        owner = FakeUser(1)
        m_vid = FakeMessage(owner)
        m_vid.media = True
        m_vid.video = types.SimpleNamespace(file_unique_id="vid_u1")
        m_vid.media_group_id = "grp1"
        m_vid.caption = "Album keren malam ini"
        m_pho = FakeMessage(owner)
        m_pho.media = True
        m_pho.photo = types.SimpleNamespace(
            file_id="album_photo_fid_99", file_unique_id="pho_u1")
        m_pho.media_group_id = "grp1"

        await app._handlers["admin_upload"](app, m_vid)
        await app._handlers["admin_upload"](app, m_pho)
        for t in list(app._active_album_tasks):
            await t

        self.assertEqual(len(m_vid.photos), 1)
        sent_cover, sent_cap = m_vid.photos[0]
        self.assertEqual(sent_cover, "album_photo_fid_99")
        self.assertIn("Album keren malam ini", sent_cap)
        self.assertIn("Premium", sent_cap)
        self.assertIn("Channel VIP", sent_cap)
        # Tombol confirm 1-klik tersedia, belum dikirim ke channel
        self.assertEqual(app.photos_sent, [])
        link = db.recent_links(1)[0]
        self.assertEqual(link["cover_source"], "file_id:album_photo_fid_99")

        # Klik tombol 1-klik sebagai admin non-owner -> ditolak (owner-only default)
        q_admin = FakeQuery(FakeUser(2), f"share_link:{link['id']}")
        await app._handlers["share_link_button"](app, q_admin)
        self.assertEqual(app.photos_sent, [])
        self.assertTrue(q_admin.answers[0][1].get("show_alert"))

        # Klik tombol 1-klik sebagai owner -> kirim ke channel #1 (round-robin)
        q_owner = FakeQuery(owner, f"share_link:{link['id']}")
        await app._handlers["share_link_button"](app, q_owner)
        self.assertEqual(len(app.photos_sent), 1)
        self.assertEqual(app.photos_sent[0][0], -100501)
        self.assertEqual(app.photos_sent[0][1], "album_photo_fid_99")

        # Anti-double-share: klik ulang ditolak
        q_owner2 = FakeQuery(owner, f"share_link:{link['id']}")
        await app._handlers["share_link_button"](app, q_owner2)
        self.assertEqual(len(app.photos_sent), 1)
        self.assertIn("sudah pernah", q_owner2.answers[0][0][0])

    async def test_auto_mode_strategies_noshare_password_skip_and_floodwait(self):
        app, db, _ = make_app(
            link_preview_mode="none",
            auto_share_channels=[-100601, -100602],
            auto_share_trigger="auto",
            auto_share_strategy="all",
            auto_share_skip_password=True,
        )
        owner = FakeUser(1)
        db.add_promo_image("default", "file_id", "cover_db_1", 1)

        # Link biasa -> langsung kirim ke SEMUA channel
        m1 = FakeMessage(owner)
        m1.media = True
        m1.document = types.SimpleNamespace(file_unique_id="d1", file_name="a.zip")
        await app._handlers["admin_upload"](app, m1)
        self.assertEqual([c for c, *_ in app.photos_sent], [-100601, -100602])
        self.assertEqual(app.photos_sent[0][1], "cover_db_1")

        # --noshare -> ditahan meski mode auto
        app.photos_sent.clear()
        src = FakeMessage(owner)
        src.media = True
        src.document = types.SimpleNamespace(file_unique_id="d2", file_name="b.zip")
        m_noshare = FakeMessage(owner, text="/genlink --noshare",
                                command=["genlink", "--noshare"])
        m_noshare.reply_to_message = src
        await app._handlers["genlink"](app, m_noshare)
        self.assertEqual(app.photos_sent, [])

        # Link berpassword di mode auto -> tidak auto-share (tapi bisa confirm)
        src_pw = FakeMessage(owner)
        src_pw.media = True
        src_pw.document = types.SimpleNamespace(file_unique_id="d3", file_name="c.zip")
        m_pw = FakeMessage(owner, text="/genlink --password rahasiaku",
                           command=["genlink", "--password", "rahasiaku"])
        m_pw.reply_to_message = src_pw
        await app._handlers["genlink"](app, m_pw)
        self.assertEqual(app.photos_sent, [])

        # FloodWait pada channel pertama menghentikan loop tanpa gagal buat link
        app.photo_failures[-100601] = FloodWait(value=45)
        m_fw = FakeMessage(owner)
        m_fw.media = True
        m_fw.document = types.SimpleNamespace(file_unique_id="d4", file_name="d.zip")
        await app._handlers["admin_upload"](app, m_fw)
        self.assertEqual(app.photos_sent, [])
        self.assertTrue(any("FloodWait" in t for t, _ in m_fw.replies))

    async def test_batch_containing_photo_uses_batch_photo(self):
        app, db, _ = make_app(
            link_preview_mode="promo",
            auto_share_channels=[-100701],
            auto_share_trigger="auto",
        )
        db.add_promo_image("default", "file_id", "fallback_cover", 1)
        owner = FakeUser(1)
        p1 = FakeMessage(owner, chat_id=-1001)
        p1.id = 10
        p1.video = types.SimpleNamespace(file_unique_id="bv1")
        p2 = FakeMessage(owner, chat_id=-1001)
        p2.id = 11
        p2.photo = types.SimpleNamespace(
            file_id="batch_photo_fid", file_unique_id="bp1")
        app.history = [p1, p2]
        m_batch = FakeMessage(owner, text="/batch 10 11",
                              command=["batch", "10", "11"])
        await app._handlers["batch"](app, m_batch)
        self.assertEqual(len(app.photos_sent), 1)
        self.assertEqual(app.photos_sent[0][1], "batch_photo_fid")

    async def test_cover_commands_and_deeplinks_and_preflight(self):
        app, db, cfg = make_app(auto_share_channels=[-100801])
        owner = FakeUser(1)
        admin = FakeUser(2)

        # Admin non-owner ditolak /coveradd
        m_deny = FakeMessage(admin, text="/coveradd https://a.pages.dev/1.jpg",
                             command=["coveradd"])
        await app._handlers["coveradd"](app, m_deny)
        self.assertEqual(db.list_promo_images(), [])

        # Owner /coveradd Google Drive ditolak dengan pesan ramah
        m_gd = FakeMessage(
            owner,
            text="/coveradd https://drive.google.com/file/d/123/view",
            command=["coveradd"])
        await app._handlers["coveradd"](app, m_gd)
        self.assertIn("Google Drive", m_gd.replies[0][0])
        self.assertEqual(db.list_promo_images(), [])

        # Owner /coveradd reply foto berhasil + /coverlist + /coverdel
        photo_msg = FakeMessage(owner)
        photo_msg.photo = types.SimpleNamespace(
            file_id="cov_fid_1", file_unique_id="cov_u_1")
        m_add = FakeMessage(owner, text="/coveradd Anime",
                            command=["coveradd", "Anime"])
        m_add.reply_to_message = photo_msg
        await app._handlers["coveradd"](app, m_add)
        rows = db.list_promo_images("anime")
        self.assertEqual(len(rows), 1)

        m_list = FakeMessage(owner, command=["coverlist"])
        await app._handlers["coverlist"](app, m_list)
        self.assertTrue(m_list.replies)

        m_del = FakeMessage(owner, command=["coverdel", str(rows[0]["id"])])
        await app._handlers["coverdel"](app, m_del)
        self.assertEqual(db.list_promo_images("anime"), [])

        # Deep-link /start premium & /start vip (dengan channel VIP aktif)
        db.upsert_vip_channel(
            -1009901, "VIP Koleksi", "Akses privat", "30:50",
            "https://t.me/+vip9901", 1)
        u = FakeUser(3)
        m_prem = FakeMessage(u, text="/start premium",
                             command=["start", "premium"])
        await app._handlers["start"](app, m_prem)
        self.assertTrue(m_prem.replies or app.invoices)
        m_vip = FakeMessage(u, text="/start vip", command=["start", "vip"])
        await app._handlers["start"](app, m_vip)
        self.assertTrue(m_vip.replies)
        self.assertIn("VIP Koleksi", m_vip.replies[0][0])
        self.assertNotIn("Terjadi gangguan", m_vip.replies[0][0])

        # Preflight menolak overlap channel VIP aktif
        db.upsert_vip_channel(
            -100801, "VIP Overlap", "", "30:50", "https://t.me/+ov", 1)
        with self.assertRaises(RuntimeError) as cm:
            await app._preflight()
        self.assertIn("VIP", str(cm.exception))

        # Preflight menolak tanpa izin can_post_messages
        db.conn.execute("UPDATE vip_channels SET active=0")
        db.conn.commit()
        app.bot_privileges = types.SimpleNamespace(
            can_invite_users=True, can_restrict_members=True,
            can_post_messages=False)
        with self.assertRaises(RuntimeError) as cm2:
            await app._preflight()
        self.assertIn("Post Messages", str(cm2.exception))

    async def test_rich_ui_send_photo_styled_and_429(self):
        calls = []

        def fake_post(url, payload):
            calls.append((url, payload))
            if payload.get("chat_id") == -100999:
                return {"ok": False, "error_code": 429,
                        "parameters": {"retry_after": 12}}
            return {
                "ok": True,
                "result": {
                    "message_id": 77,
                    "photo": [{"file_id": "small"}, {"file_id": "large_fid"}],
                },
            }

        ui = RichUI("123:TOKEN", enabled=True, http_post=fake_post)
        btns = promo_card_buttons("https://t.me/bot?start=x", "bot")
        _, fid = await ui.push_photo_styled(
            object(), -100123, ("url", "https://a.pages.dev/x.jpg"),
            "<b>Halo</b>", "Halo", buttons=btns)
        self.assertEqual(fid, "large_fid")
        self.assertTrue(calls[0][0].endswith("/sendPhoto"))
        kb = calls[0][1]["reply_markup"]["inline_keyboard"]
        self.assertEqual(kb[0][0]["style"], "success")

        with self.assertRaises(FloodWait) as cm:
            await ui.push_photo_styled(
                object(), -100999, ("file_id", "fid"),
                "Halo", "Halo", buttons=btns)
        self.assertEqual(cm.exception.value, 12)
