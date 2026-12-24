"""Telegram file-sharing bot (Pyrofork / MTProto).

Admin sends/forwards a file -> bot copies it to the database channel and
returns a deep link. Anyone opening the link (after optional force-subscribe
and password checks) receives a copy; delivered copies can auto-delete.
"""
from __future__ import annotations

import asyncio
import io
import logging
import pathlib
import random
import re
import time

from pyrogram import Client, filters
from pyrogram.enums import ChatMemberStatus
from pyrogram.errors import FloodWait, UserIsBlocked, InputUserDeactivated
from pyrogram.handlers import InlineQueryHandler, PreCheckoutQueryHandler
from pyrogram.types import (InlineKeyboardButton, InlineKeyboardMarkup,
                            InlineQueryResultArticle, InputTextMessageContent,
                            LabeledPrice, Message)

from .config import Config
from .db import DB
from .ratelimit import RateLimiter
from .rotation import required_channels
from .tokens import (format_duration, hash_password, hash_token, new_token,
                     parse_duration, valid_token_format, verify_password)

log = logging.getLogger("muse-and-i")
STARTED = time.time()
TOKEN_IN_TEXT = re.compile(r"(?:start=)?([A-Za-z0-9_-]{3,64})")
ALIAS_RE = re.compile(r"^[A-Za-z0-9_-]{3,32}$")


def parse_options(args: list[str]) -> dict:
    """--expires 7d --max 100 --password rahasia --once --force --label teks --alias nama"""
    opts = {"expires": None, "max": None, "password": None,
            "once": False, "force": False, "label": None, "alias": None, "price": None, "category": None, "tags": None}
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--once":
            opts["once"], opts["max"] = True, 1
        elif a == "--force":
            opts["force"] = True
        elif a in ("--expires", "--max", "--password", "--label", "--alias", "--price", "--category", "--tags") and i + 1 < len(args):
            i += 1
            key = a[2:]
            opts[key] = int(args[i]) if key in ("max", "price") else args[i]
        i += 1
    return opts


def is_video(msg) -> bool:
    doc = getattr(msg, "document", None)
    mime = getattr(doc, "mime_type", "") or ""
    return bool(getattr(msg, "video", None) or getattr(msg, "video_note", None)
                or mime.startswith("video/"))


def access_buttons(cfg: Config, rng=random) -> list[list[InlineKeyboardButton]]:
    """Content button interleaved with clearly-labelled sponsor buttons.

    Sponsor buttons always carry the configured sponsor label so users can
    tell them apart from the content button; only their position varies.
    """
    rows = [[InlineKeyboardButton("🎬 Buka Konten", callback_data="deliver")]]
    if cfg.ads_enabled and cfg.ads_links and cfg.ads_count > 0:
        links = [cfg.ads_links[i % len(cfg.ads_links)]
                 for i in range(cfg.ads_count)]
        for url in links:
            rows.insert(rng.randint(0, len(rows)),
                        [InlineKeyboardButton(cfg.ads_button_text, url=url)])
    return rows


def media_info(msg: Message) -> tuple[str | None, str | None]:
    media = (msg.document or msg.video or msg.audio or msg.photo
             or msg.animation or msg.voice or msg.video_note or msg.sticker)
    unique = getattr(media, "file_unique_id", None)
    caption = msg.caption or getattr(media, "file_name", None) or msg.text
    return unique, caption


def build_client(cfg: Config) -> Client:
    db = DB(cfg.database_path)
    limiter = RateLimiter(capacity=8, refill_per_second=0.4)
    pending_password: dict[int, str] = {}  # user_id -> token_hash
    pending_delivery: dict[int, str] = {}  # user_id -> token_hash (ads gate)
    app = Client("muse-and-i", api_id=cfg.api_id, api_hash=cfg.api_hash,
                 bot_token=cfg.bot_token, in_memory=True)
    admin = filters.user(list(cfg.admin_ids))

    async def deep_link(token: str) -> str:
        me = await app.get_me()
        return f"https://t.me/{me.username}?start={token}"

    warned_channels: set[int] = set()

    def is_premium(user_id: int) -> bool:
        return user_id in cfg.admin_ids or db.is_premium(user_id)

    def required_now() -> list[int]:
        return required_channels(cfg.force_sub_fixed, cfg.force_sub_pool,
                                 cfg.force_sub_active, cfg.force_sub_rotate_days,
                                 cfg.force_sub_channels)

    async def force_sub_ok(user_id: int) -> list[int]:
        """Channel wajib yang belum di-join user.

        Mode strict: cek realtime. balanced: izin berlaku
        FORCE_SUB_RECHECK_HOURS jam. loose: izin berlaku FORCE_SUB_LOCK_DAYS
        hari. Izin hanya berlaku untuk channel yang ditugaskan saat lolos,
        jadi rotasi tidak mengganggu pengguna lama.
        """
        if is_premium(user_id):
            return []  # premium & admin bebas force-subscribe
        required = required_now()
        if not required:
            return []
        now = int(time.time())
        if cfg.force_sub_mode in ("balanced", "loose"):
            row = db.get_force_sub_pass(user_id)
            if row and row["valid_until"] > now:
                assigned = [int(c) for c in row["channels"].split(",") if c]
                if set(required) <= set(assigned) or cfg.force_sub_mode == "loose":
                    return []
                required = assigned or required
        missing = []
        for ch in required:
            try:
                member = await app.get_chat_member(ch, user_id)
                if member.status in (ChatMemberStatus.LEFT, ChatMemberStatus.BANNED):
                    missing.append(ch)
            except Exception:
                # Bot bukan admin / channel bermasalah: lewati, jangan kunci user.
                if ch not in warned_channels:
                    warned_channels.add(ch)
                    log.warning("force-sub channel %s tidak bisa dicek "
                                "(bot admin di sana?)", ch)
                    try:
                        await app.send_message(
                            cfg.owner_id,
                            f"⚠️ Channel force-sub `{ch}` tidak bisa dicek. "
                            "Pastikan bot jadi admin di channel itu.")
                    except Exception:
                        pass
        if not missing and cfg.force_sub_mode in ("balanced", "loose"):
            ttl = (cfg.force_sub_recheck_hours * 3600
                   if cfg.force_sub_mode == "balanced"
                   else cfg.force_sub_lock_days * 86400)
            db.set_force_sub_pass(user_id, required, now + int(ttl))
        elif missing:
            db.clear_force_sub_pass(user_id)
        return missing

    async def make_link(msg: Message, items, opts, video: bool = False) -> tuple[str, str]:
        alias = opts.get("alias")
        if alias:
            if not ALIAS_RE.match(alias):
                raise ValueError("Alias hanya boleh huruf/angka/-/_ (3-32 karakter).")
            if db.alias_taken(alias):
                raise ValueError(f"Alias `{alias}` sudah dipakai, pilih yang lain.")
        token = new_token()
        if opts["expires"]:
            ttl = parse_duration(opts["expires"])
        elif video:
            ttl = cfg.video_link_ttl  # default: never expires
        else:
            ttl = cfg.default_link_ttl
        expires_at = int(time.time()) + ttl if ttl else None
        db.create_link(
            hash_token(token), msg.from_user.id, items,
            expires_at=expires_at, max_downloads=opts["max"],
            password_hash=hash_password(opts["password"]) if opts["password"] else None,
            label=opts["label"], alias=alias, price_stars=opts.get("price"),
            category=opts.get("category"), tags=opts.get("tags"))
        url = await deep_link(alias or token)
        lines = [f"🔗 {url}",
                 f"📦 {len(items)} file • ⏳ {format_duration(ttl)}"]
        if opts["max"]:
            lines.append(f"⬇️ Maksimal {opts['max']}x unduh")
        if opts["password"]:
            lines.append("🔐 Dilindungi password")
        if alias:
            lines.append(f"🏷️ Alias: `{alias}`")
        if opts.get("price"):
            lines.append(f"⭐ Harga: {opts['price']} Stars (dibayar pembeli di bot)")
        if opts.get("category") or opts.get("tags"):
            lines.append(f"🗂️ Katalog: {opts.get('category') or 'Umum'}"
                         + (f" • #{opts['tags'].replace(',', ' #')}" if opts.get("tags") else ""))
        return "\n".join(lines), url

    async def reply_link(msg: Message, items, opts, video: bool = False) -> None:
        text, url = await make_link(msg, items, opts, video=video)
        await msg.reply(text, reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("📊 Statistik", callback_data="menu:stats"),
            InlineKeyboardButton("🔗 Link terakhir", callback_data="menu:links")]]))
        if cfg.qr_enabled:
            try:
                import segno
                buf = io.BytesIO()
                segno.make(url, error="m").save(buf, kind="png", scale=6)
                buf.seek(0)
                buf.name = "qr-link.png"
                await msg.reply_photo(buf, caption=f"📷 QR untuk {url}")
            except Exception:
                log.exception("gagal membuat QR")

    async def store_and_link(msg: Message, source: Message, opts) -> None:
        unique, caption = media_info(source)
        if unique and not opts["force"]:
            existing = db.find_by_file_unique_id(unique)
            if existing:
                await msg.reply(
                    "♻️ File ini sudah pernah dibuatkan link (link lama masih "
                    "aktif, token tidak bisa ditampilkan ulang karena hanya "
                    "hash-nya yang disimpan).\nPakai `--force` untuk membuat "
                    "link baru, atau `/links` untuk melihat statistiknya.")
                return
        copied = await source.copy(cfg.db_channel)
        unique2, caption2 = media_info(copied)
        await reply_link(
            msg, [(copied.id, unique2 or unique, caption2 or caption)], opts,
            video=is_video(source) or is_video(copied))

    async def deliver(msg: Message, link, user=None) -> None:
        user = user or msg.from_user
        items = db.link_items(link["id"])
        sent = []
        for item in items:
            m = await app.copy_message(
                msg.chat.id, cfg.db_channel, item["message_id"],
                protect_content=cfg.protect_content)
            sent.append(m)
        db.record_download(link["id"], user.id)
        if cfg.notify_downloads and user.id not in cfg.admin_ids:
            try:
                who = (f"@{user.username}" if user.username
                       else user.first_name or str(user.id))
                name = link["label"] or link["alias"] or f"link #{link['id']}"
                await app.send_message(
                    cfg.owner_id,
                    f"🔔 **{name}** baru diunduh {who} "
                    f"(total {link['downloads'] + 1}x).")
            except Exception:
                pass
        has_video = any(is_video(m) for m in sent)
        delete_after = (cfg.video_auto_delete_seconds if has_video
                        else cfg.auto_delete_seconds)
        if delete_after > 0:
            delete_at = int(time.time()) + delete_after
            for m in sent:
                db.schedule_delete(m.chat.id, m.id, delete_at)
            await msg.reply(
                f"⏱️ File akan terhapus otomatis dalam "
                f"{format_duration(delete_after)}. Simpan sekarang.")

    async def handle_token(msg: Message, token: str) -> None:
        link = db.get_link_by_alias(token)
        if not link:
            if not valid_token_format(token):
                await msg.reply("Link tidak valid.")
                return
            link = db.get_link(hash_token(token))
        await open_link(msg, link, msg.from_user)

    async def open_link(msg: Message, link, user) -> None:
        if not link or link["revoked"]:
            await msg.reply("❌ Link tidak ditemukan atau sudah dicabut.")
            return
        if link["expires_at"] and link["expires_at"] < time.time():
            await msg.reply("⌛ Link sudah kedaluwarsa.")
            return
        if link["max_downloads"] and link["downloads"] >= link["max_downloads"]:
            await msg.reply("🚫 Kuota unduh link ini sudah habis.")
            return
        if link["bound_user_id"] and link["bound_user_id"] != user.id:
            await msg.reply("🔒 Link pribadi ini hanya untuk pembelinya.")
            return
        paid_ok = (user.id in cfg.admin_ids
                   or db.has_purchased(user.id, link["id"])
                   or (cfg.premium_includes_paid_links
                       and db.is_premium(user.id)))
        if link["price_stars"] and not paid_ok:
            await send_link_invoice(msg, link)
            return
        missing = await force_sub_ok(user.id)
        if missing:
            buttons = []
            for ch in missing:
                try:
                    chat = await app.get_chat(ch)
                    if chat.username:
                        buttons.append([InlineKeyboardButton(
                            f"Join {chat.title}", url=f"https://t.me/{chat.username}")])
                except Exception:
                    pass
            await msg.reply(cfg.force_sub_message,
                            reply_markup=InlineKeyboardMarkup(buttons) if buttons else None)
            return
        if link["password_hash"]:
            pending_password[user.id] = link["token_hash"]
            await msg.reply("🔐 Link ini dilindungi password. Kirim password-nya:")
            return
        await gate_or_deliver(msg, link)

    async def gate_or_deliver(msg: Message, link, user=None) -> None:
        user = user or msg.from_user
        if (cfg.ads_enabled and cfg.ads_links and cfg.ads_count > 0
                and not is_premium(user.id)):
            pending_delivery[user.id] = link["token_hash"]
            await msg.reply(
                "✅ File siap dibuka. Tekan tombol **🎬 Buka Konten** di bawah "
                "untuk mengambilnya.",
                reply_markup=InlineKeyboardMarkup(access_buttons(cfg)))
            return
        await deliver(msg, link)

    # --- Fase 2: Toko (Telegram Stars) -----------------------------------
    async def send_link_invoice(msg: Message, link) -> None:
        name = link["label"] or link["alias"] or f"File #{link['id']}"
        await app.send_invoice(
            msg.chat.id, title=f"⭐ {name}"[:32],
            description=(f"Akses file ini seharga {link['price_stars']} "
                         "Telegram Stars. Setelah membayar, file langsung "
                         "terkirim dan kamu menerima link pribadi."),
            currency="XTR",
            prices=[LabeledPrice(name[:32], int(link["price_stars"]))],
            payload=f"link:{link['id']}",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton(
                    f"⭐⭐ Atau Premium {cfg.premium_days} hari "
                    f"({cfg.premium_price_stars} Stars) — semua file bebas",
                    callback_data="buy_premium")]]))

    async def send_premium_invoice(chat_id: int) -> None:
        await app.send_invoice(
            chat_id, title="⭐ Premium muse-and-i",
            description=(f"Premium {cfg.premium_days} hari: bebas join channel, "
                         "bebas tombol sponsor"
                         + (", dan semua link berbayar termasuk."
                            if cfg.premium_includes_paid_links else ".")),
            currency="XTR",
            prices=[LabeledPrice("Premium", cfg.premium_price_stars)],
            payload="premium")

    async def pre_checkout(_, query):
        payload = query.invoice_payload or ""
        ok = payload == "premium" or (
            payload.startswith("link:")
            and payload[5:].isdigit()
            and db.conn.execute("SELECT 1 FROM links WHERE id=? AND revoked=0",
                                (int(payload[5:]),)).fetchone() is not None)
        await app.answer_pre_checkout_query(
            query.id, success=bool(ok),
            error=None if ok else "Produk tidak tersedia lagi.")

    app.add_handler(PreCheckoutQueryHandler(pre_checkout))

    @app.on_message(filters.successful_payment & filters.private)
    async def paid(_, msg: Message):
        pay = msg.successful_payment
        payload = pay.invoice_payload or ""
        user = msg.from_user
        db.upsert_user(user.id, user.username, user.first_name)
        if payload == "premium":
            if not db.record_purchase(user.id, None, pay.total_amount,
                                      pay.telegram_payment_charge_id):
                return
            until = db.grant_premium(user.id, cfg.premium_days)
            await msg.reply(
                f"🎉 **Premium aktif** sampai "
                f"{time.strftime('%d %b %Y', time.localtime(until))}. "
                "Bebas join channel, bebas sponsor. Selamat menikmati!")
            try:
                await app.send_message(cfg.owner_id,
                    f"💰 Premium dibeli @{user.username or user.id} "
                    f"({pay.total_amount} Stars).")
            except Exception:
                pass
            return
        if payload.startswith("link:") and payload[5:].isdigit():
            link_id = int(payload[5:])
            if not db.record_purchase(user.id, link_id, pay.total_amount,
                                      pay.telegram_payment_charge_id):
                return
            link = db.conn.execute("SELECT * FROM links WHERE id=?",
                                   (link_id,)).fetchone()
            if not link:
                await msg.reply("Pembayaran diterima, tapi file tidak ditemukan. "
                                "Hubungi admin.")
                return
            # Link pribadi per pembeli: terikat akunnya, tidak bisa dibagi.
            items = [(r["message_id"], r["file_unique_id"], r["caption"])
                     for r in db.link_items(link_id)]
            token = new_token()
            db.create_link(hash_token(token), link["created_by"], items,
                           expires_at=link["expires_at"],
                           label=link["label"], bound_user_id=user.id)
            await msg.reply(
                "✅ Pembayaran diterima! Ini link pribadimu (hanya bekerja "
                f"untuk akunmu):\n🔗 {await deep_link(token)}")
            await deliver(msg, link, user=user)
            try:
                await app.send_message(cfg.owner_id,
                    f"💰 Link #{link_id} dibeli @{user.username or user.id} "
                    f"({pay.total_amount} Stars).")
            except Exception:
                pass

    @app.on_callback_query(filters.regex("^buy_premium$"))
    async def buy_premium_button(_, query):
        await query.answer()
        await send_premium_invoice(query.message.chat.id)

    @app.on_message(filters.command("premium") & filters.private)
    async def premium_cmd(_, msg: Message):
        db.upsert_user(msg.from_user.id, msg.from_user.username,
                       msg.from_user.first_name)
        if db.is_premium(msg.from_user.id):
            until = db.premium_until(msg.from_user.id)
            await msg.reply(
                f"⭐ Kamu Premium sampai "
                f"{time.strftime('%d %b %Y', time.localtime(until))}. "
                "Beli lagi untuk memperpanjang:")
        await send_premium_invoice(msg.chat.id)

    # --- Fase 3: Katalog --------------------------------------------------
    def catalog_title(row) -> str:
        name = row["label"] or row["alias"] or f"File #{row['id']}"
        price = f"⭐{row['price_stars']}" if row["price_stars"] else "🆓"
        return f"{price} {name}"[:60]

    async def show_catalog(msg: Message) -> None:
        cats = db.catalog_categories()
        if not cats:
            await msg.reply("📚 Katalog masih kosong. Admin: buat link dengan "
                            "`/genlink --category Video --tags anime,hd`.")
            return
        buttons = [[InlineKeyboardButton(f"🗂️ {c['name']} ({c['n']})",
                                         callback_data=f"cat:{c['name']}"[:64])]
                   for c in cats]
        buttons.append([InlineKeyboardButton("🔥 Terlaris",
                                             callback_data="cat:*")])
        await msg.reply("📚 **Katalog** — pilih kategori, atau ketik "
                        "`@bot kata_kunci` di chat mana pun untuk mencari.",
                        reply_markup=InlineKeyboardMarkup(buttons))

    @app.on_message(filters.command(["catalog", "katalog"]) & filters.private)
    async def catalog_cmd(_, msg: Message):
        db.upsert_user(msg.from_user.id, msg.from_user.username,
                       msg.from_user.first_name)
        await show_catalog(msg)

    @app.on_callback_query(filters.regex("^cat:"))
    async def catalog_category(_, query):
        await query.answer()
        name = query.data[4:]
        rows = db.catalog_links(None if name == "*" else name)
        if not rows:
            await query.message.reply("Kategori ini kosong.")
            return
        buttons = [[InlineKeyboardButton(
            catalog_title(r), callback_data=f"open:{r['id']}")] for r in rows]
        await query.message.reply(
            f"🗂️ **{'Terlaris' if name == '*' else name}** — tekan untuk membuka:",
            reply_markup=InlineKeyboardMarkup(buttons))

    @app.on_callback_query(filters.regex("^open:\\d+$"))
    async def catalog_open(_, query):
        await query.answer()
        link = db.get_link_by_id(int(query.data[5:]))
        await open_link(query.message, link, query.from_user)

    async def inline_search(_, query):
        keyword = (query.query or "").strip()
        rows = db.catalog_links(keyword=keyword or None, limit=20)
        me = await app.get_me()
        results = []
        for r in rows:
            name = r["label"] or r["alias"] or f"File #{r['id']}"
            url = (f"https://t.me/{me.username}?start={r['alias']}"
                   if r["alias"] else f"https://t.me/{me.username}?start=catalog")
            desc = " • ".join(x for x in [
                r["category"], (f"#{r['tags'].replace(',', ' #')}" if r["tags"] else None),
                (f"{r['price_stars']} Stars" if r["price_stars"] else "Gratis"),
                f"⬇️ {r['downloads']}x"] if x)
            results.append(InlineQueryResultArticle(
                title=catalog_title(r), description=desc,
                input_message_content=InputTextMessageContent(
                    f"📦 **{name}**\n{desc}\n{url}"),
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("📥 Ambil file", url=url)]])))
        await query.answer(results, cache_time=30,
                           switch_pm_text="📚 Buka katalog lengkap",
                           switch_pm_parameter="catalog")

    app.add_handler(InlineQueryHandler(inline_search))

    @app.on_message(filters.command("backup") & filters.private & admin)
    async def backup_cmd(_, msg: Message):
        import shutil
        dest = f"backup-{time.strftime('%Y%m%d-%H%M%S')}.db"
        shutil.copy(cfg.database_path, dest)
        await msg.reply_document(dest, caption="💾 Backup database bot. "
                                 "Simpan di tempat aman — berisi data pengguna.")
        pathlib.Path(dest).unlink(missing_ok=True)

    @app.on_message(filters.command("export") & filters.private & admin)
    async def export_cmd(_, msg: Message):
        rows = db.catalog_links(limit=10000)
        lines = ["id,label,alias,category,tags,price_stars,downloads,expires_at"]
        for r in rows:
            esc = lambda v: str(v or "").replace(",", ";")
            lines.append(",".join(map(esc, [r["id"], r["label"], r["alias"],
                r["category"], r["tags"], r["price_stars"], r["downloads"],
                r["expires_at"]])))
        buf = io.BytesIO(("\n".join(lines)).encode())
        buf.name = "katalog.csv"
        await msg.reply_document(buf, caption="📊 Ekspor katalog (CSV).")

    # --- user commands -------------------------------------------------
    @app.on_message(filters.command("start") & filters.private)
    async def start(_, msg: Message):
        db.upsert_user(msg.from_user.id, msg.from_user.username,
                       msg.from_user.first_name)
        if db.is_banned(msg.from_user.id):
            return
        if not limiter.allow(msg.from_user.id):
            await msg.reply("🐢 Terlalu cepat, coba lagi sebentar lagi.")
            return
        parts = msg.text.split(maxsplit=1)
        if len(parts) > 1:
            if parts[1].strip() == "catalog":
                await show_catalog(msg)
            else:
                await handle_token(msg, parts[1].strip())
            return
        await msg.reply(
            cfg.start_message.format(first_name=msg.from_user.first_name or "teman"),
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("📖 Bantuan", callback_data="help")]]))

    @app.on_callback_query(filters.regex("^help$"))
    async def help_button(_, query):
        await query.message.reply(HELP_TEXT)
        await query.answer()

    @app.on_callback_query(filters.regex("^deliver$"))
    async def deliver_button(_, query):
        await query.answer()
        token_hash = pending_delivery.pop(query.from_user.id, None)
        link = db.get_link(token_hash) if token_hash else None
        if not link or link["revoked"]:
            await query.message.reply("❌ Link tidak ditemukan atau sudah dicabut.")
            return
        if link["max_downloads"] and link["downloads"] >= link["max_downloads"]:
            await query.message.reply("🚫 Kuota unduh link ini sudah habis.")
            return
        await deliver(query.message, link, user=query.from_user)

    @app.on_message(filters.command("help") & filters.private)
    async def help_cmd(_, msg: Message):
        await msg.reply(HELP_TEXT)

    @app.on_message(filters.command("ping") & filters.private)
    async def ping(_, msg: Message):
        t0 = time.time()
        m = await msg.reply("🏓 Pong!")
        await m.edit(f"🏓 Pong! `{int((time.time() - t0) * 1000)} ms`")

    # --- admin menu (tombol inline) --------------------------------------
    def menu_markup():
        return InlineKeyboardMarkup([
            [InlineKeyboardButton("🔗 Link terakhir", callback_data="menu:links"),
             InlineKeyboardButton("📊 Statistik", callback_data="menu:stats")],
            [InlineKeyboardButton("📖 Bantuan", callback_data="help")]])

    async def menu_text() -> str:
        req = required_now()
        return ("🛠️ **Menu Admin**\n"
                "Kirim/forward file ke bot untuk membuat link, atau reply file "
                "dengan `/genlink --alias nama --password x --max 100`.\n"
                f"👥 Force-sub aktif ({cfg.force_sub_mode}): "
                f"{len(req)} channel"
                + (f" — {', '.join(str(c) for c in req)}" if req else " (nonaktif)"))

    @app.on_message(filters.command("menu") & filters.private & admin)
    async def menu_cmd(_, msg: Message):
        await msg.reply(await menu_text(), reply_markup=menu_markup())

    @app.on_callback_query(filters.regex("^menu:(links|stats)$"))
    async def menu_button(_, query):
        await query.answer()
        if query.from_user.id not in cfg.admin_ids:
            return
        if query.data.endswith("stats"):
            s = db.stats()
            await query.message.reply(
                f"📊 User: {s['users']} • Link aktif: {s['links']} • "
                f"File: {s['files']} • Total unduh: {s['downloads']}")
        else:
            rows = db.recent_links(10)
            if not rows:
                await query.message.reply("Belum ada link.")
                return
            await query.message.reply("\n".join(
                f"#{r['id']} • {r['items']} file • ⬇️ {r['downloads']}x "
                f"({r['unique_users']} user)"
                + (f" • {r['alias'] or r['label']}" if (r['alias'] or r['label']) else "")
                for r in rows))

    # --- admin: create links -------------------------------------------
    @app.on_message(filters.command("genlink") & filters.private & admin)
    async def genlink(_, msg: Message):
        if not msg.reply_to_message:
            await msg.reply("Reply file/post yang mau dibuatkan link dengan "
                            "`/genlink [--expires 7d] [--max 100] "
                            "[--password rahasia] [--once]`")
            return
        try:
            opts = parse_options(msg.command[1:])
            await store_and_link(msg, msg.reply_to_message, opts)
        except ValueError as e:
            await msg.reply(f"⚠️ {e}")

    @app.on_message(filters.command("batch") & filters.private & admin)
    async def batch(_, msg: Message):
        args = msg.command[1:]
        nums = [a for a in args if a.isdigit()]
        if len(nums) < 2:
            await msg.reply("Pakai: `/batch <id_awal> <id_akhir> [--expires 7d]`\n"
                            "ID adalah nomor pesan di database channel.")
            return
        first, last = sorted((int(nums[0]), int(nums[1])))
        if last - first > 500:
            await msg.reply("Maksimal 501 post per batch.")
            return
        items = []
        batch_video = False
        async for m in app.get_chat_history(cfg.db_channel, limit=last - first + 1,
                                            offset_id=last + 1):
            if first <= m.id <= last and not m.empty:
                unique, caption = media_info(m)
                items.append((m.id, unique, caption))
                batch_video = batch_video or is_video(m)
        items.sort()
        if not items:
            await msg.reply("Tidak ada post ditemukan pada rentang itu.")
            return
        opts = parse_options([a for a in args if not a.isdigit()])
        await reply_link(msg, items, opts, video=batch_video)

    @app.on_message(filters.private & admin & ~filters.command(
        ["start", "help", "ping", "menu", "premium", "catalog", "katalog", "backup", "export", "genlink", "batch", "links", "revoke",
         "extend", "stats", "users", "ban", "unban", "broadcast", "search"]))
    async def admin_upload(_, msg: Message):
        if msg.text and msg.text.startswith("/"):
            await msg.reply("Command tidak dikenal. Lihat /help")
            return
        if not (msg.media or msg.text):
            return
        await store_and_link(msg, msg, parse_options([]))

    # --- admin: manage ---------------------------------------------------
    @app.on_message(filters.command("links") & filters.private & admin)
    async def links(_, msg: Message):
        rows = db.recent_links(10)
        if not rows:
            await msg.reply("Belum ada link.")
            return
        lines = ["🔗 **10 link terakhir**"]
        for r in rows:
            state = "dicabut" if r["revoked"] else (
                "kedaluwarsa" if r["expires_at"] and r["expires_at"] < time.time()
                else "aktif")
            lines.append(
                f"#{r['id']} • {r['items']} file • ⬇️ {r['downloads']}x "
                f"({r['unique_users']} user) • {state}"
                + (f" • {r['label']}" if r["label"] else ""))
        await msg.reply("\n".join(lines))

    @app.on_message(filters.command("revoke") & filters.private & admin)
    async def revoke(_, msg: Message):
        m = TOKEN_IN_TEXT.search(msg.text.split(maxsplit=1)[1]) if len(msg.command) > 1 else None
        ok = bool(m) and db.revoke(hash_token(m.group(1)))
        await msg.reply("✅ Link dicabut." if ok else "Link tidak ditemukan/sudah dicabut.")

    @app.on_message(filters.command("extend") & filters.private & admin)
    async def extend(_, msg: Message):
        if len(msg.command) < 3:
            await msg.reply("Pakai: `/extend <token|link> <durasi>` contoh `/extend abc 7d`")
            return
        m = TOKEN_IN_TEXT.search(msg.command[1])
        try:
            seconds = parse_duration(msg.command[2]) or 0
        except ValueError as e:
            await msg.reply(f"⚠️ {e}")
            return
        ok = bool(m) and seconds > 0 and db.extend(hash_token(m.group(1)), seconds)
        await msg.reply("✅ Masa aktif link diperpanjang." if ok else "Link tidak ditemukan.")

    @app.on_message(filters.command("search") & filters.private & admin)
    async def search(_, msg: Message):
        if len(msg.command) < 2:
            await msg.reply("Pakai: `/search kata_kunci`")
            return
        rows = db.search(" ".join(msg.command[1:]))
        if not rows:
            await msg.reply("Tidak ditemukan.")
            return
        await msg.reply("\n".join(
            f"#{r['id']} • ⬇️ {r['downloads']}x • {(r['caption'] or '-')[:80]}"
            for r in rows))

    @app.on_message(filters.command(["stats", "users"]) & filters.private & admin)
    async def stats(_, msg: Message):
        s = db.stats()
        up = int(time.time() - STARTED)
        await msg.reply(
            f"📊 **Statistik**\n👥 User: {s['users']}\n🔗 Link aktif: {s['links']}\n"
            f"📦 File tersimpan: {s['files']}\n⬇️ Total unduh: {s['downloads']}\n"
            f"⏱️ Uptime: {up // 3600}j {(up % 3600) // 60}m\n"
            f"💰 Penjualan: {db.sales_stats()['purchases']}x "
            f"({db.sales_stats()['stars']} Stars) • "
            f"⭐ Premium aktif: {db.sales_stats()['premium_users']}")

    @app.on_message(filters.command(["ban", "unban"]) & filters.private & admin)
    async def ban(_, msg: Message):
        if len(msg.command) < 2 or not msg.command[1].isdigit():
            await msg.reply(f"Pakai: `/{msg.command[0]} <user_id>`")
            return
        banned = msg.command[0] == "ban"
        db.set_banned(int(msg.command[1]), banned)
        await msg.reply("🚫 User diban." if banned else "✅ Ban dicabut.")

    @app.on_message(filters.command("broadcast") & filters.private & admin)
    async def broadcast(_, msg: Message):
        source = msg.reply_to_message
        text = msg.text.split(maxsplit=1)[1] if len(msg.command) > 1 else None
        if not source and not text:
            await msg.reply("Reply pesan dengan `/broadcast`, atau `/broadcast teks`.")
            return
        users = db.all_user_ids()
        progress = await msg.reply(f"📣 Broadcast ke {len(users)} user…")
        sent = failed = 0
        for uid in users:
            try:
                if source:
                    await source.copy(uid)
                else:
                    await app.send_message(uid, text)
                sent += 1
            except FloodWait as e:
                await asyncio.sleep(e.value)
            except (UserIsBlocked, InputUserDeactivated):
                db.remove_user(uid)
                failed += 1
            except Exception:
                failed += 1
            await asyncio.sleep(0.05)
        await progress.edit(f"✅ Broadcast selesai: {sent} terkirim, {failed} gagal/dibersihkan.")

    # --- password replies from non-admins --------------------------------
    @app.on_message(filters.private & filters.text & ~admin
                    & ~filters.command(["start", "help", "ping", "premium"]))
    async def password_reply(_, msg: Message):
        token_hash = pending_password.pop(msg.from_user.id, None)
        if not token_hash:
            return
        link = db.get_link(token_hash)
        if link and link["password_hash"] and verify_password(msg.text.strip(),
                                                             link["password_hash"]):
            await gate_or_deliver(msg, link)
        else:
            await msg.reply("❌ Password salah. Buka lagi link-nya untuk mencoba lagi.")

    async def cleanup_loop():
        while True:
            if cfg.expiry_reminder_hours > 0:
                for row in db.expiring_links(cfg.expiry_reminder_hours * 3600):
                    db.mark_expiry_reminded(row["id"])
                    try:
                        name = row["label"] or row["alias"] or f"link #{row['id']}"
                        await app.send_message(
                            row["created_by"],
                            f"⏳ **{name}** akan kedaluwarsa dalam "
                            f"{format_duration(row['expires_at'] - int(time.time()))} "
                            f"(sudah diunduh {row['downloads']}x). "
                            "Perpanjang dengan `/extend <link> 7d` bila masih perlu.")
                    except Exception:
                        pass
            for row in db.due_deliveries():
                try:
                    await app.delete_messages(row["chat_id"], row["message_id"])
                except Exception:
                    pass
                db.clear_delivery(row["chat_id"], row["message_id"])
            await asyncio.sleep(30)

    app._cleanup_loop = cleanup_loop  # started by main()
    return app


HELP_TEXT = """📖 **Bantuan**

**Umum**
/start — mulai / ambil file dari link
/help — panduan ini
/ping — cek bot aktif\n/premium — beli/perpanjang Premium (Telegram Stars)\n/catalog — jelajahi katalog per kategori

**Admin**
Kirim/forward file ke bot → otomatis dibuatkan link
/menu — menu admin (tombol)\n/genlink — reply file: `/genlink --alias nama --expires 7d --max 100 --password rahasia --once`
/batch — `/batch <id_awal> <id_akhir>` satu link untuk banyak post
/links — 10 link terakhir + statistik unduh
/revoke — `/revoke <token|link>`
/extend — `/extend <token|link> 7d`
/search — cari file dari caption/nama
/stats — statistik bot
/ban, /unban — `/ban <user_id>`
/broadcast — reply pesan atau `/broadcast teks`"""
