"""Telegram file-sharing bot (Pyrofork / MTProto).

Admin sends/forwards a file -> bot copies it to the database channel and
returns a deep link. Anyone opening the link (after optional force-subscribe
and password checks) receives a copy; delivered copies can auto-delete.

Arsitektur keamanan: SATU gerbang otorisasi (authorize/open_link) untuk
semua jalur — token, katalog, panel sponsor, password, dan pembayaran.
Handler tidak mengimplementasikan ulang aturan akses; basis akses
("token"/"catalog"/"purchase"/"panel") menentukan bukti hak yang dituntut.
"""
from __future__ import annotations

import asyncio
import csv
import hashlib
import io
import logging
import pathlib
import random
import re
import secrets
import time

from pyrogram import Client, ContinuePropagation, filters
from pyrogram.enums import ChatMemberStatus
from pyrogram.errors import (FloodWait, InputUserDeactivated, UserIsBlocked,
                             UserNotParticipant)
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
ALIAS_RE = re.compile(r"^[A-Za-z0-9_-]{3,32}$")
RESERVED_ALIASES = {"catalog", "katalog"}
PAGE_SIZE = 20
CATALOG_PAGE_SIZE = 20
PERMANENT_DELETE_ERRORS = {
    "MessageIdInvalid", "ChatIdInvalid", "PeerIdInvalid",
    "UserIsBlocked", "InputUserDeactivated", "ChatWriteForbidden",
    "MessageDeleteForbidden",
}
ADMIN_COMMANDS = [
    "menu", "backup", "export", "genlink", "batch", "links", "revoke",
    "extend", "stats", "users", "ban", "unban", "broadcast", "search",
    "publish", "unpublish", "resetfsub", "refund",
]
ALL_COMMANDS = ["start", "help", "ping", "premium", "catalog", "katalog",
                *ADMIN_COMMANDS]


def parse_options(args: list[str]) -> dict:
    """--expires 7d --max 100 --password x --once --force --label teks
    --alias nama --price 50 --category Video --tags a,b --public

    Ketat (fail-closed): opsi tak dikenal, duplikat, nilai mirip opsi,
    --once bersama --max, dan nilai di luar rentang semuanya ValueError —
    typo tidak boleh mengubah file berbayar menjadi gratis atau sebaliknya.
    """
    opts = {"expires": None, "max": None, "password": None, "once": False,
            "force": False, "label": None, "alias": None, "price": None,
            "category": None, "tags": None, "public": False}
    value_opts = ("--expires", "--max", "--password", "--label", "--alias",
                  "--price", "--category", "--tags")
    flag_opts = ("--once", "--force", "--public")
    seen: set[str] = set()
    i = 0
    while i < len(args):
        a = args[i]
        if a in seen:
            raise ValueError(f"Opsi {a} ditulis dua kali; tulis sekali saja.")
        if a in flag_opts:
            seen.add(a)
            opts[a[2:]] = True
            if a == "--once":
                opts["max"] = 1
        elif a in value_opts:
            seen.add(a)
            if i + 1 >= len(args):
                raise ValueError(f"Opsi {a} butuh nilai.")
            value = args[i + 1]
            if value.startswith("--"):
                raise ValueError(
                    f"Nilai {a} terlihat seperti opsi lain ({value!r}); "
                    "kalau memang itu nilainya, ganti dengan nilai yang "
                    "tidak diawali --.")
            i += 1
            key = a[2:]
            if key in ("max", "price"):
                try:
                    opts[key] = int(value)
                except ValueError:
                    raise ValueError(f"{a} harus angka, bukan {value!r}")
                limit = 1_000_000 if key == "max" else 100_000
                if not 1 <= opts[key] <= limit:
                    raise ValueError(f"{a} harus antara 1 dan {limit}.")
            else:
                opts[key] = value
        else:
            raise ValueError(f"Opsi tidak dikenal: {a}")
        i += 1
    if opts["once"] and "--max" in seen:
        raise ValueError("--once dan --max tidak bisa dipakai bersamaan; "
                         "pilih salah satu.")
    if opts["expires"]:
        parse_duration(opts["expires"])  # validasi; ValueError diteruskan
    if opts["alias"]:
        alias = opts["alias"]
        if not ALIAS_RE.match(alias):
            raise ValueError(
                "Alias hanya boleh huruf/angka/-/_ (3-32 karakter).")
        if alias.lower() in RESERVED_ALIASES or \
                alias.lower().startswith("catalog_"):
            raise ValueError("Alias itu dicadangkan, pilih yang lain.")
    for key, limit in (("label", 100), ("category", 50), ("tags", 200),
                       ("password", 200)):
        if opts[key] and len(opts[key]) > limit:
            raise ValueError(f"--{key} maksimal {limit} karakter.")
    return opts


def md_escape(text) -> str:
    """Escape semua karakter markdown Pyrogram dari data tak tepercaya."""
    return re.sub(r"([\\_*`\[\]()])", r"\\\1", str(text or ""))


def is_video(msg) -> bool:
    doc = getattr(msg, "document", None)
    mime = getattr(doc, "mime_type", "") or ""
    return bool(getattr(msg, "video", None) or getattr(msg, "video_note", None)
                or mime.startswith("video/"))


def access_buttons(cfg: Config, link_id: int, rng=random):
    """Tombol konten terselip di antara tombol sponsor berlabel jelas."""
    rows = [[InlineKeyboardButton("🎬 Buka Konten",
                                  callback_data=f"deliver:{link_id}")]]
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


def build_client(cfg: Config, client_factory=None, db: DB | None = None,
                 clock=None) -> Client:
    db = db or DB(cfg.database_path,
                  force_sub_lock_days=cfg.force_sub_lock_days)
    now = clock or time.time
    limiters = {
        "start": RateLimiter(capacity=8, refill_per_second=0.4),
        "catalog": RateLimiter(capacity=10, refill_per_second=0.5),
        "callback": RateLimiter(capacity=20, refill_per_second=1.0),
        "inline": RateLimiter(capacity=20, refill_per_second=2.0),
        "invoice": RateLimiter(capacity=5, refill_per_second=0.1),
        "help": RateLimiter(capacity=5, refill_per_second=0.2),
    }
    # Pending per (user, link): panel link pertama tidak bisa mengirim
    # link kedua, dan sebaliknya.
    pending_password: dict[tuple[int, int], float] = {}
    pending_delivery: set[tuple[int, int]] = set()
    pending_delivery_at: dict[tuple[int, int], float] = {}
    password_attempts: dict[int, list[float]] = {}
    link_password_attempts: dict[int, list[float]] = {}
    broadcast_lock = asyncio.Lock()
    album_buffer: dict[tuple[int, str], list] = {}
    album_tasks: dict[tuple[int, str], asyncio.Task] = {}
    warned_at: dict[str, float] = {}
    username_cache: dict[str, str] = {}
    workdir = str(pathlib.Path(cfg.database_path).parent or ".")
    pathlib.Path(workdir).mkdir(parents=True, exist_ok=True)
    factory = client_factory or Client
    app = factory("muse-and-i", api_id=cfg.api_id, api_hash=cfg.api_hash,
                  bot_token=cfg.bot_token, workdir=workdir)
    admin = filters.user(list(cfg.admin_ids))
    handlers: dict[str, object] = {}
    app._db = db
    app._handlers = handlers

    # -- pembungkus handler: tidak ada kegagalan senyap -------------------
    async def alarm_owner(text: str, key: str | None = None,
                          throttle_seconds: float = 3600):
        if key:
            last = warned_at.get(key, 0)
            if now() - last < throttle_seconds:
                return
            warned_at[key] = now()
        try:
            await app.send_message(cfg.owner_id, text)
        except Exception:
            log.exception("gagal mengirim alarm ke owner")

    def on_message(filter_, group=0):
        def decorator(func):
            handlers[func.__name__] = func

            async def wrapped(client, msg):
                try:
                    await func(client, msg)
                except ContinuePropagation:
                    raise
                except Exception:
                    log.exception("handler %s gagal", func.__name__)
                    try:
                        await msg.reply(
                            "❌ Terjadi kesalahan di bot. Coba lagi sebentar "
                            "lagi; owner sudah diberi tahu.")
                    except Exception:
                        log.exception("gagal membalas pesan error")
                    await alarm_owner(
                        f"🚨 Handler `{func.__name__}` error; cek log bot.",
                        key=f"handler:{func.__name__}")
            app.on_message(filter_, group=group)(wrapped)
            return func
        return decorator

    def on_callback(filter_):
        def decorator(func):
            handlers[func.__name__] = func

            async def wrapped(client, query):
                try:
                    await func(client, query)
                except Exception:
                    log.exception("callback %s gagal", func.__name__)
                    try:
                        await query.answer(
                            "Terjadi kesalahan, coba lagi.", show_alert=True)
                    except Exception:
                        log.exception("gagal menjawab callback error")
                    await alarm_owner(
                        f"🚨 Callback `{func.__name__}` error; cek log bot.",
                        key=f"handler:{func.__name__}")
            app.on_callback_query(filter_)(wrapped)
            return func
        return decorator

    # -- guard terpusat -----------------------------------------------------
    def touch(user):
        if user is not None:
            db.upsert_user(user.id, getattr(user, "username", None),
                           getattr(user, "first_name", None))

    def is_admin(user_id: int) -> bool:
        return user_id in cfg.admin_ids and not db.is_banned(user_id)

    async def require_admin(msg) -> bool:
        if msg.from_user.id not in cfg.admin_ids:
            return False
        if db.is_banned(msg.from_user.id):
            await msg.reply("🚫 Akses adminmu dicabut (akun diban).")
            return False
        return True

    async def require_owner(msg) -> bool:
        if not await require_admin(msg):
            return False
        if msg.from_user.id != cfg.owner_id:
            await msg.reply("🔒 Perintah ini khusus owner bot.")
            return False
        return True

    async def rate_ok(msg, action: str) -> bool:
        if limiters[action].allow(msg.from_user.id, action=action):
            return True
        await msg.reply("🐢 Terlalu cepat, coba lagi sebentar lagi.")
        return False

    async def deep_link(token: str) -> str:
        if "username" not in username_cache:
            me = await app.get_me()
            username_cache["username"] = me.username
        return f"https://t.me/{username_cache['username']}?start={token}"

    def is_premium(user_id: int) -> bool:
        return user_id in cfg.admin_ids or db.is_premium(user_id, now=int(now()))

    def required_now() -> list[int]:
        return required_channels(cfg.force_sub_fixed, cfg.force_sub_pool,
                                 cfg.force_sub_active,
                                 cfg.force_sub_rotate_days,
                                 cfg.force_sub_channels, now=int(now()))

    def fixed_channels() -> list[int]:
        fixed = list(cfg.force_sub_fixed)
        if not cfg.force_sub_pool:
            fixed += cfg.force_sub_channels
        return list(dict.fromkeys(fixed))

    # -- force-subscribe ------------------------------------------------------
    async def check_channels(user_id: int, channels: list[int]) -> list[int]:
        """Channel dari daftar yang belum di-join / tidak bisa dicek."""
        missing = []
        for ch in channels:
            try:
                member = await app.get_chat_member(ch, user_id)
                if (member.status in (ChatMemberStatus.LEFT,
                                      ChatMemberStatus.BANNED)
                        or (member.status == ChatMemberStatus.RESTRICTED
                            and not getattr(member, "is_member", False))):
                    missing.append(ch)
            except UserNotParticipant:
                missing.append(ch)
            except Exception:
                # Bot tidak bisa mengecek: fail-closed + alarm owner.
                missing.append(ch)
                log.warning("force-sub channel %s tidak bisa dicek "
                            "(bot admin di sana?)", ch)
                await alarm_owner(
                    f"⚠️ Channel force-sub `{ch}` tidak bisa dicek, "
                    "pengguna sementara tertolak (fail-closed). Pastikan "
                    "bot jadi admin di channel itu.",
                    key=f"fsub-check:{ch}")
        return missing

    async def force_sub_ok(user_id: int) -> list[int]:
        """Channel wajib yang belum di-join user.

        Dua masa yang terpisah:
        - assignment rotasi berlaku FORCE_SUB_LOCK_DAYS hari: pengguna lama
          tetap ditagih channel assignment-nya, bukan channel periode baru.
        - cek-ulang keanggotaan: strict=realtime, balanced=tiap
          FORCE_SUB_RECHECK_HOURS jam, loose=tidak dicek sampai assignment
          berakhir.
        Channel fixed SELALU wajib dan langsung ditagih bila baru ditambah.
        Kegagalan cek oleh bot tidak menghapus assignment user.
        """
        if is_premium(user_id):
            return []
        fixed = fixed_channels()
        pool_now = [c for c in required_now() if c not in fixed]
        if not fixed and not pool_now:
            return []
        ts = int(now())
        if cfg.force_sub_mode == "strict":
            return await check_channels(user_id, fixed + pool_now)
        row = db.get_force_sub_pass(user_id)
        assigned: list[int] = []
        assignment_until = 0
        recheck_until = 0
        pass_fixed: list[int] = []
        if row:
            assigned = [int(c) for c in row["channels"].split(",") if c]
            pass_fixed = [int(c) for c in
                          (row["fixed_channels"] or "").split(",") if c]
            assignment_until = row["assignment_until"] or 0
            recheck_until = row["recheck_until"] or row["valid_until"] or 0
        assignment_valid = bool(assigned) and assignment_until > ts
        pool_to_check = assigned if assignment_valid else pool_now
        if (row and recheck_until > ts and set(pass_fixed) == set(fixed)
                and pool_to_check == assigned):
            return []  # masih dalam masa cek-ulang
        missing = await check_channels(user_id, fixed + pool_to_check)
        if missing:
            # Assignment dipertahankan; cek berikutnya realtime lagi.
            if row:
                db.set_force_sub_pass(user_id, assigned, ts,
                                      assignment_until, pass_fixed)
            return missing
        if not assignment_valid:
            assigned = pool_now
            assignment_until = ts + cfg.force_sub_lock_days * 86400
        recheck = (ts + int(cfg.force_sub_recheck_hours * 3600)
                   if cfg.force_sub_mode == "balanced"
                   else assignment_until)
        db.set_force_sub_pass(user_id, assigned, recheck, assignment_until,
                              fixed)
        return []

    async def force_sub_prompt(msg, missing: list[int]):
        buttons = []
        for ch in missing:
            url = cfg.force_sub_invite_links.get(ch)
            title = "channel wajib"
            try:
                chat = await app.get_chat(ch)
                title = chat.title or title
                if not url and chat.username:
                    url = f"https://t.me/{chat.username}"
            except Exception:
                log.warning("get_chat channel force-sub %s gagal", ch)
            if url:
                buttons.append([InlineKeyboardButton(
                    f"Join {title}", url=url)])
            else:
                await alarm_owner(
                    f"⚠️ Channel force-sub `{ch}` tidak punya @username dan "
                    "tidak ada di FORCE_SUB_INVITE_LINKS; pengguna tidak "
                    "bisa join. Isi invite link-nya di .env.",
                    key=f"fsub-invite:{ch}")
        await msg.reply(
            cfg.force_sub_message,
            reply_markup=InlineKeyboardMarkup(buttons) if buttons else None)

    # -- membuat link ---------------------------------------------------------
    def validate_opts(opts):
        if opts.get("alias") and db.alias_taken(opts["alias"]):
            raise ValueError(
                f"Alias `{opts['alias']}` sudah dipakai, pilih yang lain.")
        if opts.get("expires"):
            parse_duration(opts["expires"])

    async def make_link(msg, items, opts, video: bool = False):
        validate_opts(opts)
        alias = opts.get("alias")
        token = new_token()
        if opts["expires"]:
            ttl = parse_duration(opts["expires"])
        elif video:
            ttl = cfg.video_link_ttl
        else:
            ttl = cfg.default_link_ttl
        expires_at = int(now()) + ttl if ttl else None
        password_hash = None
        if opts["password"]:
            password_hash = await asyncio.to_thread(
                hash_password, opts["password"])
        db.create_link(
            hash_token(token), msg.from_user.id, items,
            expires_at=expires_at, max_downloads=opts["max"],
            password_hash=password_hash, label=opts["label"], alias=alias,
            price_stars=opts.get("price"), category=opts.get("category"),
            tags=opts.get("tags"), public=bool(opts.get("public")))
        url = await deep_link(alias or token)
        lines = [f"🔗 {url}",
                 f"📦 {len(items)} file • ⏳ {format_duration(ttl)}"]
        if opts["max"]:
            lines.append(
                f"⬇️ Maksimal {opts['max']}x unduh"
                + (" per pembeli" if opts.get("price") else ""))
        if opts["password"]:
            lines.append("🔐 Dilindungi password")
        if alias:
            lines.append(f"🏷️ Alias: `{alias}`")
        if opts.get("price"):
            lines.append(f"⭐ Harga: {opts['price']} Stars (dibayar pembeli "
                         "di bot; kuota unduh berlaku per pembeli)")
        if opts.get("public"):
            lines.append(
                "🗂️ Katalog: TAMPIL"
                + (f" di kategori {md_escape(opts['category'])}"
                   if opts.get("category") else " di kategori Umum")
                + (f" • #{opts['tags'].replace(',', ' #')}"
                   if opts.get("tags") else ""))
        elif opts.get("category") or opts.get("tags"):
            lines.append(
                "🗂️ Metadata: "
                + (md_escape(opts["category"]) if opts.get("category")
                   else "tanpa kategori")
                + (f" • #{opts['tags'].replace(',', ' #')}"
                   if opts.get("tags") else "")
                + " — TIDAK tampil di katalog (tambah --public untuk "
                  "menampilkan)")
        return "\n".join(lines), url

    async def reply_link(msg, items, opts, video: bool = False) -> None:
        text, url = await make_link(msg, items, opts, video=video)
        await msg.reply(text, reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("📊 Statistik", callback_data="menu:stats"),
            InlineKeyboardButton("🔗 Link terakhir",
                                 callback_data="menu:links")]]))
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

    async def duplicate_reply(msg, existing):
        name = existing["alias"] or existing["label"] or f"#{existing['id']}"
        await msg.reply(
            f"♻️ File ini sudah punya link aktif: **{md_escape(name)}** "
            f"(link #{existing['id']}, sudah diunduh "
            f"{existing['downloads']}x"
            + (", tampil di katalog" if existing["public"] else "")
            + "). Token link lama tidak bisa ditampilkan ulang (hanya "
              "hash-nya yang disimpan); pakai `/links` untuk melihatnya, "
              "atau `--force` untuk membuat link baru.")

    async def store_and_link(msg, source, opts) -> None:
        validate_opts(opts)  # sebelum menyalin apa pun ke DB channel
        unique, caption = media_info(source)
        if unique and not opts["force"]:
            existing = db.find_by_file_unique_id(unique, now=int(now()))
            if existing:
                await duplicate_reply(msg, existing)
                return
        copied = await source.copy(cfg.db_channel)
        unique2, caption2 = media_info(copied)
        try:
            await reply_link(
                msg, [(copied.id, unique2 or unique, caption2 or caption)],
                opts, video=is_video(source) or is_video(copied))
        except Exception:
            try:
                await app.delete_messages(cfg.db_channel, copied.id)
            except Exception:
                log.exception("gagal menghapus salinan yatim %s", copied.id)
            raise

    async def store_album(msg, sources) -> None:
        opts = parse_options([])
        items, video = [], False
        for source in sources:
            unique, _ = media_info(source)
            if unique:
                existing = db.find_by_file_unique_id(unique, now=int(now()))
                if existing:
                    await duplicate_reply(msg, existing)
                    return
        copied_ids = []
        try:
            for source in sources:
                copied = await source.copy(cfg.db_channel)
                copied_ids.append(copied.id)
                unique, caption = media_info(copied)
                unique0, caption0 = media_info(source)
                items.append((copied.id, unique or unique0,
                              caption or caption0))
                video = video or is_video(source) or is_video(copied)
            await reply_link(msg, items, opts, video=video)
        except Exception:
            for mid in copied_ids:
                try:
                    await app.delete_messages(cfg.db_channel, mid)
                except Exception:
                    log.exception("gagal menghapus salinan album %s", mid)
            raise

    # -- pengiriman file -------------------------------------------------------
    async def deliver(msg, link, user=None, count_quota: bool = True) -> bool:
        """Kirim file. Kuota direservasi atomik; pengiriman parsial/gagal
        mengembalikan kuota supaya user bisa mencoba lagi sampai lengkap."""
        user = user or msg.from_user
        if count_quota and not db.reserve_download(link["id"], now=int(now())):
            await msg.reply("🚫 Kuota unduh link ini sudah habis.")
            return False
        items = db.link_items(link["id"])
        sent, failed = [], 0
        for item in items:
            fresh = db.get_link_by_id(link["id"])
            if not fresh or fresh["revoked"] or (
                    fresh["expires_at"] and fresh["expires_at"] < now()):
                failed += len(items) - len(sent) - failed
                await msg.reply(
                    "❌ Link dicabut/kedaluwarsa di tengah pengiriman; "
                    "sisa file tidak dikirim.")
                break
            message = None
            for attempt in range(2):
                try:
                    message = await app.copy_message(
                        msg.chat.id, cfg.db_channel, item["message_id"],
                        protect_content=cfg.protect_content)
                    break
                except FloodWait as e:
                    if attempt == 0 and e.value <= 300:
                        await asyncio.sleep(e.value)
                        continue
                    log.warning("FloodWait %ss saat mengirim item %s",
                                e.value, item["message_id"])
                except Exception:
                    log.exception("gagal mengirim item %s link %s",
                                  item["message_id"], link["id"])
                    break
            if message is None:
                failed += 1
                continue
            sent.append(message)
            # Jadwal auto-delete SEGERA per item, bukan setelah semua terkirim.
            delete_after = (cfg.video_auto_delete_seconds if is_video(message)
                            else cfg.auto_delete_seconds)
            if delete_after > 0:
                db.schedule_delete(message.chat.id, message.id,
                                   int(now()) + delete_after)
        if not sent:
            if count_quota:
                db.release_download(link["id"])
            await msg.reply("❌ File gagal terkirim. Coba lagi nanti; "
                            "kuotamu tidak terpotong.")
            return False
        db.record_download(link["id"], user.id, partial=bool(failed))
        if failed:
            if count_quota:
                db.release_download(link["id"])
            await msg.reply(
                f"⚠️ {failed} dari {len(items)} file gagal terkirim. "
                "Kuotamu tidak terpotong — buka lagi link-nya untuk "
                "mencoba ulang sampai lengkap.")
        delete_after = (cfg.video_auto_delete_seconds
                        if any(is_video(m) for m in sent)
                        else cfg.auto_delete_seconds)
        if delete_after > 0:
            await msg.reply(
                f"⏱️ File akan terhapus otomatis dalam "
                f"{format_duration(delete_after)}. Simpan sekarang.")
        if cfg.notify_downloads and user.id not in cfg.admin_ids:
            who = (f"@{md_escape(user.username)}" if user.username
                   else md_escape(user.first_name or str(user.id)))
            name = md_escape(link["label"] or link["alias"]
                             or f"link #{link['id']}")
            await alarm_owner(f"🔔 **{name}** baru diunduh {who}.")
        return True

    # -- gerbang otorisasi terpusat --------------------------------------------
    async def authorize(user, link, basis: str, password_ok: bool = False):
        """Return (keputusan, missing_channels, count_quota).

        keputusan: ok | banned | not_found | expired | bound | invoice |
                   pending_purchase | force_sub | password
        """
        if db.is_banned(user.id):
            return "banned", [], True
        if not link or link["revoked"]:
            return "not_found", [], True
        if basis == "catalog" and not db.catalog_eligible(
                link, now=int(now())):
            return "not_found", [], True
        if link["bound_user_id"] and link["bound_user_id"] != user.id:
            return "bound", [], True
        if link["expires_at"] and link["expires_at"] < now():
            return "expired", [], True
        count_quota = True
        if link["price_stars"] and basis != "purchase":
            if user.id in cfg.admin_ids or (
                    cfg.premium_includes_paid_links
                    and db.is_premium(user.id, now=int(now()))):
                count_quota = False  # premium/admin tak menguras kuota bersama
            elif db.has_purchased(user.id, link["id"]):
                count_quota = False
            elif db.pending_purchase(user.id, link["id"]):
                return "pending_purchase", [], True
            else:
                return "invoice", [], True
        missing = await force_sub_ok(user.id)
        if missing:
            return "force_sub", missing, count_quota
        if link["password_hash"] and not password_ok:
            return "password", [], count_quota
        return "ok", [], count_quota

    async def open_link(msg, link, user, basis: str = "token",
                        password_ok: bool = False,
                        skip_ads: bool = False) -> None:
        touch(user)
        # Pembeli yang membuka link asli diarahkan ke link pribadinya:
        # kuota berlaku di sana, bukan di link bersama.
        if (link and link["price_stars"] and basis != "purchase"
                and user.id not in cfg.admin_ids
                and db.has_purchased(user.id, link["id"])):
            bound = db.bound_link_for_purchase(user.id, link["id"])
            if bound is not None:
                await open_link(msg, bound, user, basis="purchase",
                                password_ok=password_ok, skip_ads=True)
                return
        decision, missing, count_quota = await authorize(
            user, link, basis, password_ok=password_ok)
        if decision == "banned":
            return
        if decision == "not_found":
            await msg.reply("❌ Link tidak ditemukan atau sudah dicabut.")
            return
        if decision == "expired":
            await msg.reply("⌛ Link sudah kedaluwarsa.")
            return
        if decision == "bound":
            await msg.reply("🔒 Link pribadi ini hanya untuk pembelinya.")
            return
        if decision == "invoice":
            if limiters["invoice"].allow(user.id, action="invoice"):
                await send_link_invoice(msg, link)
            else:
                await msg.reply("🐢 Terlalu cepat, coba lagi sebentar lagi.")
            return
        if decision == "pending_purchase":
            purchase = db.pending_purchase(user.id, link["id"])
            await msg.reply("⏳ Pembayaranmu sebelumnya sedang diproses; "
                            "melanjutkan pemenuhannya sekarang…")
            if purchase is not None:
                await fulfill_purchase_row(msg, purchase)
            return
        if decision == "force_sub":
            await force_sub_prompt(msg, missing)
            return
        if decision == "password":
            pending_password[(user.id, link["id"])] = now() + 600
            await msg.reply("🔐 Link ini dilindungi password. "
                            "Kirim password-nya:")
            return
        await gate_or_deliver(msg, link, user=user, skip_ads=skip_ads,
                              count_quota=count_quota)

    async def gate_or_deliver(msg, link, user=None, skip_ads=False,
                              count_quota=True) -> None:
        user = user or msg.from_user
        if (not skip_ads and cfg.ads_enabled and cfg.ads_links
                and cfg.ads_count > 0 and not is_premium(user.id)):
            pending_delivery.add((user.id, link["id"]))
            pending_delivery_at[(user.id, link["id"])] = now() + 600
            await msg.reply(
                "✅ File siap dibuka. Tekan tombol **🎬 Buka Konten** di "
                "bawah untuk mengambilnya.",
                reply_markup=InlineKeyboardMarkup(
                    access_buttons(cfg, link["id"])))
            return
        await deliver(msg, link, user=user, count_quota=count_quota)

    async def handle_token(msg, token: str) -> None:
        link = db.get_link_by_alias(token)
        if not link:
            if not valid_token_format(token):
                await msg.reply("Link tidak valid.")
                return
            link = db.get_link(hash_token(token))
        await open_link(msg, link, msg.from_user, basis="token")

    # -- Toko (Telegram Stars) -------------------------------------------------
    async def send_link_invoice(msg, link) -> None:
        name = link["label"] or link["alias"] or f"File #{link['id']}"
        notes = []
        if link["password_hash"]:
            notes.append("🔐 File ini berpassword: setelah membayar kamu "
                         "akan diminta password-nya sebelum file terkirim.")
        if required_now():
            notes.append("👥 Kamu juga wajib join channel yang ditentukan "
                         "sebelum file terkirim.")
        if link["max_downloads"]:
            notes.append(f"⬇️ Kuota unduhmu sebagai pembeli: "
                         f"{link['max_downloads']}x.")
        description = (
            f"Akses file ini seharga {link['price_stars']} Telegram Stars. "
            "Setelah membayar kamu menerima link pribadi yang hanya bekerja "
            "untuk akunmu. " + " ".join(notes)
            + f" Atau ketik /premium: {cfg.premium_days} hari "
              f"{cfg.premium_price_stars} Stars.")
        await app.send_invoice(
            msg.chat.id, title=f"⭐ {name}"[:32],
            description=description[:255], currency="XTR",
            prices=[LabeledPrice(name[:32], int(link["price_stars"]))],
            payload=f"link:{link['id']}:{link['price_stars']}")

    async def send_premium_invoice(chat_id: int) -> None:
        await app.send_invoice(
            chat_id, title="⭐ Premium muse-and-i",
            description=(f"Premium {cfg.premium_days} hari: bebas join "
                         "channel, bebas tombol sponsor"
                         + (", dan semua link berbayar termasuk."
                            if cfg.premium_includes_paid_links else ".")),
            currency="XTR",
            prices=[LabeledPrice("Premium", cfg.premium_price_stars)],
            payload=f"premium:{cfg.premium_price_stars}")

    def parse_payload(payload: str):
        """-> ('premium', price) | ('link', link_id, price) | None"""
        parts = (payload or "").split(":")
        if len(parts) == 2 and parts[0] == "premium" and parts[1].isdigit():
            return ("premium", int(parts[1]))
        if len(parts) == 3 and parts[0] == "link" and parts[1].isdigit() \
                and parts[2].isdigit():
            return ("link", int(parts[1]), int(parts[2]))
        return None

    async def pre_checkout(_, query):
        ok, why = False, "Produk tidak tersedia lagi."
        try:
            parsed = parse_payload(query.invoice_payload or "")
            total = getattr(query, "total_amount", None)
            currency = getattr(query, "currency", None)
            if db.is_banned(query.from_user.id):
                why = "Akun diblokir."
            elif parsed is None:
                why = "Tagihan tidak dikenal, buat tagihan baru."
            elif currency not in (None, "XTR"):
                why = "Mata uang tidak didukung."
            elif parsed[0] == "premium":
                if parsed[1] != cfg.premium_price_stars or (
                        total is not None and int(total) != parsed[1]):
                    why = "Harga berubah, buat tagihan baru dengan /premium."
                elif db.pending_premium_purchase(query.from_user.id):
                    why = ("Pembayaran premium sebelumnya sedang diproses; "
                           "ketik /premium untuk melanjutkannya.")
                else:
                    ok = True
            else:
                _, link_id, price = parsed
                link = db.get_link_by_id(link_id)
                if not link or link["revoked"]:
                    why = "File tidak tersedia lagi."
                elif link["expires_at"] and link["expires_at"] < now():
                    why = "Link sudah kedaluwarsa."
                elif price != (link["price_stars"] or 0) or (
                        total is not None and int(total) != price):
                    why = "Harga berubah, buka lagi link-nya."
                elif db.has_purchased(query.from_user.id, link_id):
                    why = "Kamu sudah membeli file ini."
                elif db.pending_purchase(query.from_user.id, link_id):
                    why = ("Pembayaran sebelumnya sedang diproses; buka "
                           "lagi link-nya untuk melanjutkannya.")
                else:
                    ok = True
        except Exception:
            log.exception("pre_checkout gagal")
            ok, why = False, "Bot sedang bermasalah, coba lagi sebentar lagi."
        await app.answer_pre_checkout_query(
            query.id, success=ok, error=None if ok else why)

    handlers["pre_checkout"] = pre_checkout
    app.add_handler(PreCheckoutQueryHandler(pre_checkout))

    async def fulfill_purchase_row(msg, purchase) -> None:
        """Penuhi pembelian yang sudah tercatat & terverifikasi.

        Idempoten: grant premium / pembuatan link pribadi terjadi dalam
        transaksi yang sama dengan penandaan fulfilled di lapisan DB,
        jadi resume/redelivery tidak pernah menggandakan entitlement.
        Pengiriman file tetap melewati gerbang otorisasi (ban, force-sub,
        password) lewat open_link basis 'purchase'.
        """
        user = msg.from_user
        parsed = parse_payload(purchase["payload"] or "")
        if parsed is None:
            db.set_purchase_status(purchase["charge_id"], "rejected",
                                   note="payload tidak dikenal")
            await msg.reply("Pembayaranmu tercatat tetapi produknya tidak "
                            "dikenal. Hubungi admin untuk refund.")
            await alarm_owner(
                f"🚨 Pembayaran payload asing dari user {user.id} "
                f"({purchase['stars']} Stars) ditolak & tercatat di ledger.")
            return
        if parsed[0] == "premium":
            until, created = db.fulfill_premium(
                purchase["charge_id"], user.id, cfg.premium_days,
                now=int(now()))
            await msg.reply(
                f"🎉 **Premium aktif** sampai "
                f"{time.strftime('%d %b %Y', time.localtime(until))}. "
                "Bebas join channel, bebas sponsor. Selamat menikmati!")
            if created:
                await alarm_owner(
                    f"💰 Premium dibeli @{md_escape(user.username or user.id)} "
                    f"({purchase['stars']} Stars).")
            return
        _, link_id, _price = parsed
        link = db.get_link_by_id(link_id)
        if not link or link["revoked"] or (
                link["expires_at"] and link["expires_at"] < now()):
            db.set_purchase_status(purchase["charge_id"], "rejected",
                                   note="link dicabut/kedaluwarsa")
            await msg.reply(
                "Pembayaran diterima tetapi file sudah tidak tersedia. "
                "Hubungi admin untuk refund — pembayaranmu tercatat.")
            await alarm_owner(
                f"🚨 Pembayaran link #{link_id} dari user {user.id} tidak "
                "bisa dipenuhi (link dicabut/kedaluwarsa); perlu refund "
                f"charge `{purchase['charge_id']}`.")
            return
        items = [(r["message_id"], r["file_unique_id"], r["caption"])
                 for r in db.link_items(link_id)]
        token = new_token()
        bound_id, created = db.fulfill_link_purchase(
            purchase["charge_id"], link_id, user.id, hash_token(token), items,
            expires_at=link["expires_at"],
            max_downloads=link["max_downloads"],
            password_hash=link["password_hash"], label=link["label"],
            created_by=link["created_by"])
        if created:
            await msg.reply(
                "✅ Pembayaran diterima! Ini link pribadimu (hanya bekerja "
                f"untuk akunmu):\n🔗 {await deep_link(token)}")
            await alarm_owner(
                f"💰 Link #{link_id} dibeli "
                f"@{md_escape(user.username or user.id)} "
                f"({purchase['stars']} Stars).")
        bound = db.get_link_by_id(bound_id)
        await open_link(msg, bound, user, basis="purchase", skip_ads=True)

    @on_message(filters.successful_payment & filters.private)
    async def paid(_, msg: Message):
        pay = msg.successful_payment
        user = msg.from_user
        touch(user)
        payload = pay.invoice_payload if hasattr(pay, "invoice_payload") \
            else getattr(pay, "payload", "")
        parsed = parse_payload(payload or "")
        link_id = parsed[1] if parsed and parsed[0] == "link" else None
        # Ledger dulu: SEMUA pembayaran masuk tercatat sebelum verifikasi.
        purchase = db.record_payment_received(
            pay.telegram_payment_charge_id, user.id, link_id,
            int(pay.total_amount), pay.currency, payload,
            getattr(pay, "provider_payment_charge_id", None))
        if purchase["status"] == "fulfilled":
            await msg.reply(
                "✅ Pembayaran ini sudah diproses sebelumnya. Buka lagi "
                "link-nya untuk mengambil file / cek /premium.")
            return
        if purchase["status"] == "refunded":
            await alarm_owner(
                f"🚨 Update pembayaran untuk charge yang sudah di-refund: "
                f"`{pay.telegram_payment_charge_id}` (user {user.id}).")
            return
        problem = None
        if pay.currency != "XTR":
            problem = f"mata uang {pay.currency!r} tidak dikenal"
        elif parsed is None:
            problem = "payload tidak dikenal"
        elif db.is_banned(user.id):
            problem = "pembeli diban"
        elif parsed[0] == "premium" and int(pay.total_amount) != parsed[1]:
            problem = "jumlah premium tidak cocok dengan tagihan"
        elif parsed[0] == "link":
            link = db.get_link_by_id(parsed[1])
            if not link:
                problem = "link tidak ditemukan"
            elif int(pay.total_amount) != parsed[2] or \
                    parsed[2] != (link["price_stars"] or 0):
                problem = "jumlah tidak cocok dengan harga link"
        if problem:
            db.set_purchase_status(pay.telegram_payment_charge_id,
                                   "rejected", note=problem)
            log.warning("pembayaran ditolak: %s (user %s)", problem, user.id)
            await msg.reply(
                "Pembayaran diterima tetapi tidak cocok dengan produk. "
                "Hubungi admin untuk refund — pembayaranmu tercatat.")
            await alarm_owner(
                f"🚨 Pembayaran bermasalah dari user {user.id}: {problem} "
                f"({pay.total_amount} {pay.currency}, charge "
                f"`{pay.telegram_payment_charge_id}`). Perlu refund manual "
                "via /refund bila memang uang masuk.")
            return
        db.set_purchase_status(pay.telegram_payment_charge_id, "pending")
        purchase = db.get_purchase(pay.telegram_payment_charge_id)
        await fulfill_purchase_row(msg, purchase)

    refund_filter = filters.create(
        lambda _f, _c, m: bool(getattr(m, "payment_refunded", None)))

    @on_message(refund_filter & filters.private)
    async def payment_refunded(_, msg: Message):
        refund = msg.payment_refunded
        row = db.mark_refunded(refund.telegram_payment_charge_id,
                               now=int(now()))
        if row is None:
            await alarm_owner(
                "🚨 Refund untuk charge tak dikenal: "
                f"`{refund.telegram_payment_charge_id}`.")
            return
        await msg.reply(
            "↩️ Pembayaranmu telah di-refund. Akses Premium/link pribadi "
            "dari pembelian itu dicabut.")
        await alarm_owner(
            f"↩️ Refund diproses untuk user {row['user_id']} "
            f"({row['stars']} Stars); entitlement dicabut.")

    @on_callback(filters.regex("^buy_premium$"))
    async def buy_premium_button(_, query):
        await query.answer()
        touch(query.from_user)
        if db.is_banned(query.from_user.id):
            return
        if not limiters["invoice"].allow(query.from_user.id,
                                         action="invoice"):
            await query.message.reply("🐢 Terlalu cepat, coba lagi nanti.")
            return
        await send_premium_invoice(query.message.chat.id)

    @on_message(filters.command("premium") & filters.private)
    async def premium_cmd(_, msg: Message):
        touch(msg.from_user)
        if db.is_banned(msg.from_user.id):
            return
        pending = db.pending_premium_purchase(msg.from_user.id)
        if pending is not None:
            await msg.reply("⏳ Pembayaran premium sebelumnya sedang "
                            "diproses; melanjutkannya sekarang…")
            await fulfill_purchase_row(msg, pending)
            return
        if not await rate_ok(msg, "invoice"):
            return
        if db.is_premium(msg.from_user.id, now=int(now())):
            until = db.premium_until(msg.from_user.id)
            await msg.reply(
                f"⭐ Kamu Premium sampai "
                f"{time.strftime('%d %b %Y', time.localtime(until))}. "
                "Beli lagi untuk memperpanjang:")
        await send_premium_invoice(msg.chat.id)

    # -- Katalog ---------------------------------------------------------------
    def catalog_title(row) -> str:
        name = row["label"] or row["alias"] or f"File #{row['id']}"
        price = f"⭐{row['price_stars']}" if row["price_stars"] else "🆓"
        return f"{price} {name}"[:60]

    def category_key(name: str) -> str:
        return hashlib.sha1(name.lower().encode()).hexdigest()[:16]

    async def show_catalog(msg, page: int = 0) -> None:
        cats = db.catalog_categories(now=int(now()))
        if not cats:
            await msg.reply(
                "📚 Katalog masih kosong. Admin: buat link publik dengan "
                "`/genlink --public --category Video --tags anime,hd` "
                "(--public wajib; kategori/tag hanya metadata).")
            return
        total_pages = max(1, (len(cats) + PAGE_SIZE - 1) // PAGE_SIZE)
        page = min(max(page, 0), total_pages - 1)
        chunk = cats[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]
        buttons = [[InlineKeyboardButton(
            f"🗂️ {c['name']} ({c['n']})",
            callback_data=f"cat:{category_key(c['name'])}:0")]
            for c in chunk]
        buttons.append([InlineKeyboardButton("🔥 Terlaris",
                                             callback_data="cat:*:0")])
        nav = []
        if page > 0:
            nav.append(InlineKeyboardButton(
                "⬅️ Sebelumnya", callback_data=f"cats:{page - 1}"))
        if page + 1 < total_pages:
            nav.append(InlineKeyboardButton(
                "Berikutnya ➡️", callback_data=f"cats:{page + 1}"))
        if nav:
            buttons.append(nav)
        await msg.reply(
            "📚 **Katalog** — pilih kategori, atau ketik `@bot kata_kunci` "
            "di chat mana pun untuk mencari.",
            reply_markup=InlineKeyboardMarkup(buttons))

    @on_message(filters.command(["catalog", "katalog"]) & filters.private)
    async def catalog_cmd(_, msg: Message):
        touch(msg.from_user)
        if db.is_banned(msg.from_user.id):
            return
        if not await rate_ok(msg, "catalog"):
            return
        await show_catalog(msg)

    @on_callback(filters.regex(r"^cats:\d+$"))
    async def catalog_categories_page(_, query):
        await query.answer()
        touch(query.from_user)
        if db.is_banned(query.from_user.id):
            return
        if not limiters["callback"].allow(query.from_user.id,
                                          action="callback"):
            return
        await show_catalog(query.message, page=int(query.data.split(":")[1]))

    @on_callback(filters.regex(r"^cat:"))
    async def catalog_category(_, query):
        await query.answer()
        touch(query.from_user)
        if db.is_banned(query.from_user.id):
            return
        if not limiters["callback"].allow(query.from_user.id,
                                          action="callback"):
            await query.message.reply("🐢 Terlalu cepat, coba lagi nanti.")
            return
        parts = query.data.split(":")
        key = parts[1] if len(parts) > 1 else ""
        page = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
        if key == "*":
            name = None
            title = "Terlaris"
        else:
            name = next(
                (c["name"] for c in db.catalog_categories(now=int(now()))
                 if category_key(c["name"]) == key), None)
            if name is None:
                await query.message.reply("Kategori tidak ditemukan.")
                return
            title = name
        total = db.catalog_count(category=name, now=int(now()))
        total_pages = max(1, (total + CATALOG_PAGE_SIZE - 1)
                          // CATALOG_PAGE_SIZE)
        page = min(max(page, 0), total_pages - 1)
        rows = db.catalog_links(category=name, limit=CATALOG_PAGE_SIZE,
                                offset=page * CATALOG_PAGE_SIZE,
                                now=int(now()))
        if not rows:
            await query.message.reply("Kategori ini kosong.")
            return
        buttons = [[InlineKeyboardButton(
            catalog_title(r), callback_data=f"open:{r['id']}")] for r in rows]
        nav = []
        if page > 0:
            nav.append(InlineKeyboardButton(
                "⬅️ Sebelumnya", callback_data=f"cat:{key}:{page - 1}"))
        if page + 1 < total_pages:
            nav.append(InlineKeyboardButton(
                "Berikutnya ➡️", callback_data=f"cat:{key}:{page + 1}"))
        if nav:
            buttons.append(nav)
        await query.message.reply(
            f"🗂️ **{md_escape(title)}** (halaman {page + 1}/"
            f"{total_pages}) — tekan untuk membuka:",
            reply_markup=InlineKeyboardMarkup(buttons))

    @on_callback(filters.regex(r"^open:\d+$"))
    async def catalog_open(_, query):
        await query.answer()
        touch(query.from_user)
        if db.is_banned(query.from_user.id):
            return
        if not limiters["callback"].allow(query.from_user.id,
                                          action="callback"):
            await query.message.reply("🐢 Terlalu cepat, coba lagi nanti.")
            return
        link = db.get_link_by_id(int(query.data[5:]))
        # Basis katalog: authorize menolak link yang tidak public/eligible,
        # jadi callback palsu open:<id link rahasia> tidak membuka apa pun.
        await open_link(query.message, link, query.from_user, basis="catalog")

    async def inline_search(_, query):
        touch(query.from_user)
        if db.is_banned(query.from_user.id):
            await query.answer([], cache_time=5, is_personal=True)
            return
        if not limiters["inline"].allow(query.from_user.id, action="inline"):
            await query.answer([], cache_time=5, is_personal=True)
            return
        keyword = (query.query or "").strip()
        rows = db.catalog_links(keyword=keyword or None, limit=20,
                                now=int(now()))
        if "username" not in username_cache:
            me = await app.get_me()
            username_cache["username"] = me.username
        username = username_cache["username"]
        results = []
        for r in rows:
            name = r["label"] or r["alias"] or f"File #{r['id']}"
            start_param = r["alias"] or f"catalog_{r['id']}"
            url = f"https://t.me/{username}?start={start_param}"
            desc = " • ".join(x for x in [
                r["category"],
                (f"#{r['tags'].replace(',', ' #')}" if r["tags"] else None),
                (f"{r['price_stars']} Stars" if r["price_stars"] else "Gratis"),
                f"⬇️ {r['downloads']}x"] if x)
            results.append(InlineQueryResultArticle(
                title=catalog_title(r), description=desc,
                input_message_content=InputTextMessageContent(
                    f"📦 **{md_escape(name)}**\n{md_escape(desc)}\n{url}"),
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("📥 Ambil file", url=url)]])))
        await query.answer(results, cache_time=10, is_personal=True,
                           switch_pm_text="📚 Buka katalog lengkap",
                           switch_pm_parameter="catalog")

    handlers["inline_search"] = inline_search

    async def _inline_wrapped(client, query):
        try:
            await inline_search(client, query)
        except Exception:
            log.exception("inline_search gagal")
            try:
                await query.answer([], cache_time=5, is_personal=True)
            except Exception:
                log.exception("gagal menjawab inline error")
    app.add_handler(InlineQueryHandler(_inline_wrapped))

    # -- backup / export (owner-only) -------------------------------------------
    @on_message(filters.command("backup") & filters.private & admin)
    async def backup_cmd(_, msg: Message):
        if not await require_owner(msg):
            return
        data_dir = pathlib.Path(cfg.database_path).parent
        dest = data_dir / (
            f"backup-{time.strftime('%Y%m%d-%H%M%S')}-"
            f"{secrets.token_hex(4)}.db")
        try:
            await asyncio.to_thread(db.backup_to, str(dest))
            digest = hashlib.sha256(dest.read_bytes()).hexdigest()
            await msg.reply_document(
                str(dest),
                caption=("💾 Backup database bot. Simpan di tempat aman — "
                         "berisi data pengguna & hash password.\n"
                         f"SHA-256: `{digest}`\n"
                         "Restore: lihat README bagian Backup & Restore."))
        finally:
            dest.unlink(missing_ok=True)

    @on_message(filters.command("export") & filters.private & admin)
    async def export_cmd(_, msg: Message):
        if not await require_owner(msg):
            return
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(["id", "label", "alias", "category", "tags",
                         "price_stars", "downloads", "expires_at"])
        offset, total = 0, 0
        while True:
            rows = db.catalog_links(limit=1000, offset=offset, now=int(now()))
            if not rows:
                break
            for r in rows:
                def cell(v):
                    text = "" if v is None else str(v)
                    return "'" + text if text[:1] in ("=", "+", "-", "@") \
                        else text
                writer.writerow([
                    r["id"], cell(r["label"]), cell(r["alias"]),
                    cell(r["category"]), cell(r["tags"]), r["price_stars"],
                    r["downloads"],
                    time.strftime("%Y-%m-%dT%H:%M:%S%z",
                                  time.localtime(r["expires_at"]))
                    if r["expires_at"] else ""])
                total += 1
            offset += len(rows)
        data = io.BytesIO(buf.getvalue().encode())
        data.name = "katalog.csv"
        await msg.reply_document(
            data, caption=f"📊 Ekspor katalog (CSV): {total} link publik.")

    # -- perintah user ------------------------------------------------------------
    @on_message(filters.command("start") & filters.private)
    async def start(_, msg: Message):
        touch(msg.from_user)
        if db.is_banned(msg.from_user.id):
            return
        if not await rate_ok(msg, "start"):
            return
        parts = msg.text.split(maxsplit=1)
        if len(parts) > 1:
            param = parts[1].strip()
            if param == "catalog":
                await show_catalog(msg)
            elif param.startswith("catalog_") and param[8:].isdigit():
                link = db.get_link_by_id(int(param[8:]))
                await open_link(msg, link, msg.from_user, basis="catalog")
            else:
                await handle_token(msg, param)
            return
        await msg.reply(
            cfg.start_message.replace(
                "{first_name}",
                md_escape(msg.from_user.first_name or "teman")),
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("📖 Bantuan", callback_data="help")]]))

    @on_callback(filters.regex("^help$"))
    async def help_button(_, query):
        touch(query.from_user)
        if db.is_banned(query.from_user.id):
            await query.answer()
            return
        await query.message.reply(HELP_TEXT)
        await query.answer()

    @on_callback(filters.regex(r"^deliver:\d+$"))
    async def deliver_button(_, query):
        await query.answer()
        touch(query.from_user)
        if db.is_banned(query.from_user.id):
            return
        if not limiters["callback"].allow(query.from_user.id,
                                          action="callback"):
            await query.message.reply("🐢 Terlalu cepat, coba lagi nanti.")
            return
        link_id = int(query.data.split(":")[1])
        key = (query.from_user.id, link_id)
        expiry = pending_delivery_at.pop(key, None)
        if key not in pending_delivery or (expiry and expiry < now()):
            pending_delivery.discard(key)
            await query.message.reply(
                "⌛ Panel kedaluwarsa. Buka lagi link-nya.")
            return
        pending_delivery.discard(key)
        link = db.get_link_by_id(link_id)
        # Panel hanya terbit setelah password benar; semua cek lain
        # (ban/revoke/expire/harga/force-sub) divalidasi ulang di sini.
        await open_link(query.message, link, query.from_user, basis="panel",
                        password_ok=True, skip_ads=True)

    @on_message(filters.command("help") & filters.private)
    async def help_cmd(_, msg: Message):
        touch(msg.from_user)
        if db.is_banned(msg.from_user.id):
            return
        if not await rate_ok(msg, "help"):
            return
        await msg.reply(HELP_TEXT)

    @on_message(filters.command("ping") & filters.private)
    async def ping(_, msg: Message):
        touch(msg.from_user)
        if db.is_banned(msg.from_user.id):
            return
        if not await rate_ok(msg, "help"):
            return
        t0 = time.time()
        m = await msg.reply("🏓 Pong!")
        await m.edit(f"🏓 Pong! `{int((time.time() - t0) * 1000)} ms`")

    # -- menu admin ---------------------------------------------------------------
    def menu_markup():
        return InlineKeyboardMarkup([
            [InlineKeyboardButton("🔗 Link terakhir",
                                  callback_data="menu:links"),
             InlineKeyboardButton("📊 Statistik",
                                  callback_data="menu:stats")],
            [InlineKeyboardButton("📖 Bantuan", callback_data="help")]])

    async def menu_text() -> str:
        req = required_now()
        return ("🛠️ **Menu Admin**\n"
                "Kirim/forward file ke bot untuk membuat link, atau reply "
                "file dengan `/genlink --alias nama --password x --max 100`.\n"
                f"👥 Force-sub aktif ({cfg.force_sub_mode}): "
                f"{len(req)} channel"
                + (f" — {', '.join(str(c) for c in req)}" if req
                   else " (nonaktif)"))

    @on_message(filters.command("menu") & filters.private & admin)
    async def menu_cmd(_, msg: Message):
        if not await require_admin(msg):
            return
        await msg.reply(await menu_text(), reply_markup=menu_markup())

    @on_callback(filters.regex(r"^menu:(links|stats)$"))
    async def menu_button(_, query):
        await query.answer()
        if not is_admin(query.from_user.id):
            return
        if query.data.endswith("stats"):
            s = db.stats(now=int(now()))
            sales = db.sales_stats(now=int(now()))
            await query.message.reply(
                f"📊 User: {s['users']} • Link aktif: {s['links']} • "
                f"File: {s['files']} • Total unduh: {s['downloads']} • "
                f"Penjualan: {sales['purchases']}x ({sales['stars']} Stars)")
        else:
            rows = db.recent_links(10)
            if not rows:
                await query.message.reply("Belum ada link.")
                return
            await query.message.reply("\n".join(
                f"#{r['id']} • {r['items']} file • ⬇️ {r['downloads']}x "
                f"({r['unique_users']} user)"
                + (f" • {md_escape(r['alias'] or r['label'])}"
                   if (r["alias"] or r["label"]) else "")
                + (" • 🌐 katalog" if r["public"] else "")
                for r in rows))

    # -- admin: membuat link --------------------------------------------------------
    @on_message(filters.command("genlink") & filters.private & admin)
    async def genlink(_, msg: Message):
        if not await require_admin(msg):
            return
        if not msg.reply_to_message:
            await msg.reply(
                "Reply file/post yang mau dibuatkan link dengan "
                "`/genlink [--expires 7d] [--max 100] [--password rahasia] "
                "[--once] [--alias nama] [--price 50] [--category Video] "
                "[--tags a,b] [--public] [--label teks] [--force]`")
            return
        try:
            opts = parse_options(msg.command[1:])
            await store_and_link(msg, msg.reply_to_message, opts)
        except ValueError as e:
            await msg.reply(f"⚠️ {e}")
        except Exception:
            log.exception("genlink gagal")
            await msg.reply("❌ Gagal membuat link. Pastikan bot admin di "
                            "database channel, lalu coba lagi.")

    @on_message(filters.command("batch") & filters.private & admin)
    async def batch(_, msg: Message):
        if not await require_admin(msg):
            return
        args = msg.command[1:]
        nums = args[:2] if len(args) >= 2 and \
            all(a.isdigit() for a in args[:2]) else []
        if len(nums) < 2:
            await msg.reply(
                "Pakai: `/batch <id_awal> <id_akhir> [--expires 7d] "
                "[--public] ...`\nID adalah nomor pesan di database channel.")
            return
        try:
            opts = parse_options(args[2:])  # parse SEBELUM ambil history
            validate_opts(opts)
        except ValueError as e:
            await msg.reply(f"⚠️ {e}")
            return
        first, last = sorted((int(nums[0]), int(nums[1])))
        if last - first > 500:
            await msg.reply("Maksimal 501 post per batch.")
            return
        items, batch_video = [], False
        try:
            async for m in app.get_chat_history(
                    cfg.db_channel, limit=last - first + 1,
                    offset_id=last + 1):
                if first <= m.id <= last and not m.empty \
                        and not getattr(m, "service", None):
                    unique, caption = media_info(m)
                    items.append((m.id, unique, caption))
                    batch_video = batch_video or is_video(m)
        except Exception:
            log.exception("batch gagal mengambil history")
            await msg.reply("❌ Gagal membaca database channel. Pastikan "
                            "bot admin di sana, lalu coba lagi.")
            return
        items.sort(key=lambda item: item[0])
        if not items:
            await msg.reply("Tidak ada post ditemukan pada rentang itu.")
            return
        try:
            await reply_link(msg, items, opts, video=batch_video)
        except ValueError as e:
            await msg.reply(f"⚠️ {e}")
        except Exception:
            log.exception("batch gagal membuat link")
            await msg.reply("❌ Gagal membuat link batch. Coba lagi.")

    @on_message(filters.private & admin
                & ~filters.command(ALL_COMMANDS))
    async def admin_upload(_, msg: Message):
        if not await require_admin(msg):
            return
        if msg.text and msg.text.startswith("/"):
            await msg.reply("Command tidak dikenal. Lihat /help")
            return
        if not (msg.media or msg.text):
            return
        media_group_id = getattr(msg, "media_group_id", None)
        if media_group_id:
            # Album: kumpulkan semua item, satu link untuk seluruh album.
            key = (msg.from_user.id, str(media_group_id))
            album_buffer.setdefault(key, []).append(msg)
            if key not in album_tasks:
                async def flush_album(key=key, first_msg=msg):
                    await asyncio.sleep(2)
                    sources = album_buffer.pop(key, [])
                    album_tasks.pop(key, None)
                    if not sources:
                        return
                    try:
                        await store_album(first_msg, sources)
                    except Exception:
                        log.exception("album gagal dibuatkan link")
                        try:
                            await first_msg.reply(
                                "❌ Gagal membuat link album. Pastikan bot "
                                "admin di database channel, lalu coba lagi.")
                        except Exception:
                            log.exception("gagal membalas error album")
                album_tasks[key] = asyncio.create_task(flush_album())
            return
        try:
            await store_and_link(msg, msg, parse_options([]))
        except Exception:
            log.exception("admin_upload gagal")
            await msg.reply("❌ Gagal membuat link. Pastikan bot admin di "
                            "database channel, lalu coba lagi.")

    def resolve_link(text: str):
        """Terima token, alias, ID (#123 / 123), atau URL t.me/bot?start=..."""
        text = (text or "").strip()
        if "start=" in text:
            text = text.split("start=", 1)[1].split("&")[0]
        if text.startswith("#"):
            text = text[1:]
        link = db.get_link_by_alias(text) or db.get_link(hash_token(text))
        if not link and text.isdigit():
            link = db.get_link_by_id(int(text))
        return link

    # -- admin: mengelola -------------------------------------------------------------
    @on_message(filters.command("links") & filters.private & admin)
    async def links(_, msg: Message):
        if not await require_admin(msg):
            return
        rows = db.recent_links(10)
        if not rows:
            await msg.reply("Belum ada link.")
            return
        lines = ["🔗 **10 link terakhir**"]
        for r in rows:
            state = "dicabut" if r["revoked"] else (
                "kedaluwarsa" if r["expires_at"] and r["expires_at"] < now()
                else "aktif")
            lines.append(
                f"#{r['id']} • {r['items']} file • ⬇️ {r['downloads']}x "
                f"({r['unique_users']} user) • {state}"
                + (f" • alias `{md_escape(r['alias'])}`" if r["alias"] else "")
                + (f" • {md_escape(r['label'])}" if r["label"] else "")
                + (" • 🌐 katalog" if r["public"] else ""))
        await msg.reply("\n".join(lines))

    @on_message(filters.command("revoke") & filters.private & admin)
    async def revoke(_, msg: Message):
        if not await require_admin(msg):
            return
        link = resolve_link(msg.command[1]) if len(msg.command) > 1 else None
        ok = bool(link) and db.revoke_by_id(link["id"])
        await msg.reply("✅ Link dicabut." if ok
                        else "Link tidak ditemukan/sudah dicabut.")

    @on_message(filters.command(["publish", "unpublish"])
                & filters.private & admin)
    async def publish_cmd(_, msg: Message):
        if not await require_admin(msg):
            return
        link = resolve_link(msg.command[1]) if len(msg.command) > 1 else None
        if not link:
            await msg.reply(
                f"Pakai: `/{msg.command[0]} <token|alias|#id>`")
            return
        public = msg.command[0] == "publish"
        if db.set_public(link["id"], public):
            await msg.reply(
                "🌐 Link sekarang TAMPIL di katalog." if public
                else "🙈 Link ditarik dari katalog (link tetap bekerja "
                     "untuk yang punya token/alias-nya).")
        else:
            await msg.reply("Link pribadi pembeli tidak bisa dipublikasikan.")

    @on_message(filters.command("extend") & filters.private & admin)
    async def extend(_, msg: Message):
        if not await require_admin(msg):
            return
        if len(msg.command) < 3:
            await msg.reply("Pakai: `/extend <token|alias|#id> <durasi>` "
                            "contoh `/extend abc 7d`")
            return
        link = resolve_link(msg.command[1])
        if not link:
            await msg.reply("Link tidak ditemukan.")
            return
        try:
            seconds = parse_duration(msg.command[2])
        except ValueError as e:
            await msg.reply(f"⚠️ {e}")
            return
        if seconds is None:
            await msg.reply("⚠️ /extend butuh durasi (mis. 7d), bukan never.")
            return
        result = db.extend_by_id(link["id"], seconds, now=int(now()))
        if result == "extended":
            await msg.reply("✅ Masa aktif link diperpanjang.")
        elif result == "permanent":
            await msg.reply(
                "♾️ Link ini permanen (tidak pernah kedaluwarsa), jadi "
                "tidak perlu — dan tidak bisa — diperpanjang. Masa "
                "aktifnya tidak diubah.")
        else:
            await msg.reply("Link tidak ditemukan/sudah dicabut.")

    @on_message(filters.command("search") & filters.private & admin)
    async def search(_, msg: Message):
        if not await require_admin(msg):
            return
        if len(msg.command) < 2:
            await msg.reply("Pakai: `/search kata_kunci`")
            return
        rows = db.search(" ".join(msg.command[1:]))
        if not rows:
            await msg.reply("Tidak ditemukan.")
            return
        lines = []
        for r in rows:
            state = "dicabut" if r["revoked"] else (
                "kedaluwarsa" if r["expires_at"] and r["expires_at"] < now()
                else "aktif")
            name = r["alias"] or r["label"] or r["caption"] or "-"
            lines.append(
                f"#{r['id']} • ⬇️ {r['downloads']}x • {state} • "
                f"{md_escape(str(name)[:80])}")
        await msg.reply("\n".join(lines))

    @on_message(filters.command(["stats", "users"])
                & filters.private & admin)
    async def stats(_, msg: Message):
        if not await require_admin(msg):
            return
        s = db.stats(now=int(now()))
        sales = db.sales_stats(now=int(now()))
        up = int(now() - STARTED)
        await msg.reply(
            f"📊 **Statistik**\n👥 User: {s['users']} "
            f"(banned {s['banned']}, blocked {s['blocked']})\n"
            f"🔗 Link aktif: {s['links']} dari {s['links_total']}\n"
            f"📦 File tersimpan: {s['files']}\n"
            f"⬇️ Total unduh: {s['downloads']}\n"
            f"⏱️ Uptime: {up // 3600}j {(up % 3600) // 60}m\n"
            f"💰 Penjualan terpenuhi: {sales['purchases']}x "
            f"({sales['stars']} Stars) • "
            f"⭐ Premium aktif: {sales['premium_users']}")

    @on_message(filters.command(["ban", "unban"]) & filters.private & admin)
    async def ban(_, msg: Message):
        if not await require_admin(msg):
            return
        if len(msg.command) < 2 or not msg.command[1].isdigit():
            await msg.reply(f"Pakai: `/{msg.command[0]} <user_id>`")
            return
        target = int(msg.command[1])
        banned = msg.command[0] == "ban"
        if banned and target == cfg.owner_id:
            await msg.reply("🚫 Owner tidak bisa diban.")
            return
        if target in cfg.admin_ids and msg.from_user.id != cfg.owner_id:
            await msg.reply(
                "🔒 Memban/meng-unban admin lain khusus owner bot.")
            return
        db.set_banned(target, banned)
        if banned:
            db.clear_force_sub_pass(target)
        await msg.reply("🚫 User diban." if banned else "✅ Ban dicabut.")

    @on_message(filters.command("resetfsub") & filters.private & admin)
    async def resetfsub(_, msg: Message):
        if not await require_admin(msg):
            return
        if len(msg.command) < 2 or not msg.command[1].isdigit():
            await msg.reply("Pakai: `/resetfsub <user_id>` — menghapus "
                            "assignment force-subscribe user itu.")
            return
        db.clear_force_sub_pass(int(msg.command[1]))
        await msg.reply("✅ Assignment force-subscribe user dihapus; "
                        "akses berikutnya memakai channel periode berjalan.")

    @on_message(filters.command("refund") & filters.private & admin)
    async def refund_cmd(_, msg: Message):
        if not await require_owner(msg):
            return
        if len(msg.command) < 2:
            await msg.reply(
                "Pakai: `/refund <telegram_payment_charge_id>` — "
                "mengembalikan Stars dan mencabut entitlement pembelian itu.")
            return
        charge_id = msg.command[1]
        purchase = db.get_purchase(charge_id)
        if purchase is None:
            await msg.reply("Charge ID tidak ditemukan di ledger.")
            return
        if purchase["status"] == "refunded":
            await msg.reply("Pembelian itu sudah di-refund sebelumnya.")
            return
        try:
            await app.refund_star_payment(purchase["user_id"], charge_id)
        except Exception:
            log.exception("refund_star_payment gagal untuk %s", charge_id)
            await msg.reply(
                "❌ Refund lewat Telegram gagal (mungkin sudah di-refund "
                "atau charge tidak valid). Entitlement belum dicabut; "
                "cek log bot.")
            return
        db.mark_refunded(charge_id, now=int(now()))
        await msg.reply(
            f"↩️ Refund {purchase['stars']} Stars ke user "
            f"{purchase['user_id']} selesai; entitlement dicabut.")

    # -- broadcast persisten ---------------------------------------------------------
    @on_message(filters.command("broadcast") & filters.private & admin)
    async def broadcast(_, msg: Message):
        if not await require_admin(msg):
            return
        source = msg.reply_to_message
        text = msg.text.split(maxsplit=1)[1] \
            if len(msg.command) > 1 else None
        if not source and not text:
            await msg.reply("Reply pesan dengan `/broadcast`, atau "
                            "`/broadcast teks`.")
            return
        users = db.all_user_ids()
        progress = await msg.reply(
            f"📣 Broadcast masuk antrean untuk {len(users)} user…")
        broadcast_id = db.create_broadcast(
            msg.from_user.id,
            kind="copy" if source else "text",
            text=None if source else text,
            source_chat_id=source.chat.id if source else None,
            source_message_id=source.id if source else None,
            recipient_ids=users,
            progress_chat_id=progress.chat.id,
            progress_message_id=progress.id)
        await progress.edit(
            f"📣 Broadcast #{broadcast_id} berjalan ke {len(users)} user. "
            "Antrean tersimpan: restart bot tidak menggandakan kiriman. "
            "Laporan akhir menyusul.")

    async def process_broadcast_batch(limit: int = 50) -> int:
        rows = db.next_broadcast_recipients(limit=limit, now=int(now()))
        touched_broadcasts = set()
        for row in rows:
            touched_broadcasts.add(row["broadcast_id"])
            uid = row["user_id"]
            try:
                if row["kind"] == "copy":
                    await app.copy_message(
                        uid, row["source_chat_id"],
                        row["source_message_id"])
                else:
                    await app.send_message(uid, row["text"])
                db.mark_recipient(row["broadcast_id"], uid, "sent",
                                  now=int(now()))
            except FloodWait as e:
                if row["attempts"] + 1 >= 5:
                    db.mark_recipient(row["broadcast_id"], uid, "failed",
                                      error=f"FloodWait {e.value}s",
                                      now=int(now()))
                else:
                    db.mark_recipient(
                        row["broadcast_id"], uid, "pending",
                        delay_seconds=min(int(e.value), 900) + 5,
                        error=f"FloodWait {e.value}s", now=int(now()))
            except (UserIsBlocked, InputUserDeactivated):
                db.remove_user(uid)
                db.mark_recipient(row["broadcast_id"], uid, "failed",
                                  error="blocked/deactivated",
                                  now=int(now()))
            except Exception as e:
                log.warning("broadcast ke %s gagal: %s", uid, e)
                if row["attempts"] + 1 >= 3:
                    db.mark_recipient(row["broadcast_id"], uid, "failed",
                                      error=str(e)[:200], now=int(now()))
                else:
                    db.mark_recipient(
                        row["broadcast_id"], uid, "pending",
                        delay_seconds=60 * (2 ** row["attempts"]),
                        error=str(e)[:200], now=int(now()))
            await asyncio.sleep(0.05)
        for broadcast_id in touched_broadcasts:
            if db.finish_broadcast_if_done(broadcast_id, now=int(now())):
                progress = db.broadcast_progress(broadcast_id)
                info = db.get_broadcast(broadcast_id)
                text = (f"✅ Broadcast #{broadcast_id} selesai: "
                        f"{progress['sent']} terkirim, "
                        f"{progress['failed']} gagal.")
                try:
                    if info and info["progress_chat_id"]:
                        await app.edit_message_text(
                            info["progress_chat_id"],
                            info["progress_message_id"], text)
                    elif info:
                        await app.send_message(info["created_by"], text)
                except Exception:
                    log.exception("gagal melaporkan hasil broadcast")
                    if info:
                        await alarm_owner(text)
        return len(rows)

    async def broadcast_worker():
        while True:
            try:
                async with broadcast_lock:
                    processed = await process_broadcast_batch()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("broadcast worker error")
                processed = 0
            await asyncio.sleep(1 if processed else 5)

    # -- balasan password (termasuk admin) ----------------------------------------------
    @on_message(filters.private & filters.text
                & ~filters.command(ALL_COMMANDS), group=-1)
    async def password_reply(_, msg: Message):
        user_id = msg.from_user.id
        keys = [k for k in pending_password if k[0] == user_id]
        if not keys:
            if user_id in cfg.admin_ids:
                raise ContinuePropagation  # biar admin_upload yang menangani
            return
        touch(msg.from_user)
        if db.is_banned(user_id):
            return
        # Ambil sesi password yang paling baru dibuat.
        key = max(keys, key=lambda k: pending_password[k])
        if pending_password[key] < now():
            pending_password.pop(key, None)
            await msg.reply("⌛ Sesi password kedaluwarsa. Buka lagi link-nya.")
            return
        ts = now()
        attempts = [t for t in password_attempts.get(user_id, [])
                    if ts - t < 600]
        link_attempts = [t for t in link_password_attempts.get(key[1], [])
                         if ts - t < 600]
        if len(attempts) >= 5:
            await msg.reply("🚫 Terlalu banyak tebakan. Coba lagi 10 menit "
                            "lagi.")
            return
        attempts.append(ts)
        link_attempts.append(ts)
        password_attempts[user_id] = attempts
        link_password_attempts[key[1]] = link_attempts
        if len(link_attempts) == 20:
            await alarm_owner(
                f"🚨 20 tebakan password untuk link #{key[1]} dalam "
                "10 menit — kemungkinan brute-force.")
        link = db.get_link_by_id(key[1])
        ok = bool(link and link["password_hash"]) and await asyncio.to_thread(
            verify_password, msg.text.strip(), link["password_hash"])
        if ok:
            pending_password.pop(key, None)
            password_attempts.pop(user_id, None)
            basis = "purchase" if link["bound_user_id"] == user_id \
                else "token"
            await open_link(msg, link, msg.from_user, basis=basis,
                            password_ok=True, skip_ads=(basis == "purchase"))
        else:
            await msg.reply("❌ Password salah.")

    # -- cleanup, heartbeat, preflight -----------------------------------------------------
    def touch_heartbeat():
        try:
            heartbeat = pathlib.Path(workdir) / "heartbeat"
            heartbeat.write_text(str(int(now())))
        except OSError:
            log.exception("gagal menulis heartbeat")

    last_prune = [0.0]

    async def process_cleanup_once() -> None:
        touch_heartbeat()
        if cfg.expiry_reminder_hours > 0:
            for row in db.expiring_links(
                    cfg.expiry_reminder_hours * 3600, now=int(now())):
                name = md_escape(row["label"] or row["alias"]
                                 or f"link #{row['id']}")
                try:
                    await app.send_message(
                        row["created_by"],
                        f"⏳ **{name}** akan kedaluwarsa dalam "
                        f"{format_duration(row['expires_at'] - int(now()))} "
                        f"(sudah diunduh {row['downloads']}x). Perpanjang "
                        "dengan `/extend <link> 7d` bila masih perlu.")
                except Exception:
                    log.exception("pengingat kedaluwarsa gagal untuk "
                                  "link %s", row["id"])
                finally:
                    # Ditandai apa pun hasilnya: tidak ada retry spam 30 detik.
                    db.mark_expiry_reminded(row["id"])
        for row in db.due_deliveries(now=int(now()), limit=100):
            try:
                await app.delete_messages(row["chat_id"], row["message_id"])
                db.clear_delivery(row["chat_id"], row["message_id"])
            except FloodWait as e:
                delay = min(int(e.value), 900) + 5
                if db.fail_delivery(row["chat_id"], row["message_id"],
                                    delay, now=int(now())):
                    log.warning("auto-delete %s/%s dead-letter setelah "
                                "FloodWait berulang",
                                row["chat_id"], row["message_id"])
                await asyncio.sleep(min(int(e.value), 60))
            except Exception as e:
                permanent = type(e).__name__ in PERMANENT_DELETE_ERRORS
                delay = 30 * (2 ** min(row["attempts"], 6))
                dead = db.fail_delivery(
                    row["chat_id"], row["message_id"], delay,
                    max_attempts=1 if permanent else 8, now=int(now()))
                if dead:
                    log.warning(
                        "auto-delete %s/%s menyerah (%s): %s",
                        row["chat_id"], row["message_id"],
                        "permanen" if permanent else "batas percobaan", e)
                else:
                    log.warning("auto-delete %s/%s gagal, retry %ss: %s",
                                row["chat_id"], row["message_id"], delay, e)
        if now() - last_prune[0] > 86400:
            last_prune[0] = now()
            pruned = db.prune_events(cfg.events_retention_days,
                                     now=int(now()))
            if pruned:
                log.info("retensi events: %s baris lama dihapus", pruned)
            for limiter in limiters.values():
                limiter.prune()
            stale = [k for k, exp in pending_password.items() if exp < now()]
            for k in stale:
                pending_password.pop(k, None)
            stale = [k for k, exp in pending_delivery_at.items()
                     if exp < now()]
            for k in stale:
                pending_delivery_at.pop(k, None)
                pending_delivery.discard(k)

    async def cleanup_loop():
        while True:
            try:
                await process_cleanup_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("cleanup loop error, lanjut putaran berikut")
            await asyncio.sleep(30)

    async def preflight() -> None:
        """Validasi operasional saat start; gagal jelas, bukan saat user gagal."""
        me = await app.get_me()
        username_cache["username"] = me.username
        try:
            await app.get_chat(cfg.db_channel)
            member = await app.get_chat_member(cfg.db_channel, me.id)
            if member.status not in (ChatMemberStatus.ADMINISTRATOR,
                                     ChatMemberStatus.OWNER):
                raise RuntimeError(
                    f"Bot bukan admin di DB_CHANNEL {cfg.db_channel}. "
                    "Jadikan bot admin di channel database itu.")
        except RuntimeError:
            raise
        except Exception as e:
            raise RuntimeError(
                f"DB_CHANNEL {cfg.db_channel} tidak bisa diakses bot: {e}. "
                "Periksa ID channel dan jadikan bot admin di sana.") from e
        problems = []
        for ch in cfg.force_sub_all_channels:
            try:
                chat = await app.get_chat(ch)
            except Exception as e:
                problems.append(f"channel {ch} tidak bisa diakses ({e})")
                continue
            if not chat.username and ch not in cfg.force_sub_invite_links:
                problems.append(
                    f"channel {ch} privat tanpa @username dan tanpa "
                    "FORCE_SUB_INVITE_LINKS — pengguna tidak akan bisa join")
        if problems:
            raise RuntimeError(
                "Konfigurasi force-subscribe bermasalah: "
                + "; ".join(problems))
        touch_heartbeat()
        log.info(
            "Preflight OK: @%s, DB %s, force-sub %s (%s channel), "
            "premium %s Stars/%s hari",
            me.username, cfg.database_path, cfg.force_sub_mode,
            len(required_now()), cfg.premium_price_stars, cfg.premium_days)
        try:
            await app.send_message(
                cfg.owner_id,
                f"✅ Bot @{me.username} online. Force-sub: "
                f"{cfg.force_sub_mode}, {len(required_now())} channel wajib.")
        except Exception:
            log.warning("tidak bisa mengirim pesan online ke owner "
                        "(owner belum pernah /start ke bot?)")

    app._cleanup_loop = cleanup_loop
    app._broadcast_worker = broadcast_worker
    app._process_broadcast_batch = process_broadcast_batch
    app._process_cleanup_once = process_cleanup_once
    app._preflight = preflight
    app._touch_heartbeat = touch_heartbeat
    app._open_link = open_link
    app._authorize = authorize
    app._force_sub_ok = force_sub_ok
    return app


HELP_TEXT = """📖 **Bantuan**

**Umum**
/start — mulai / ambil file dari link
/help — panduan ini
/ping — cek bot aktif
/premium — beli/perpanjang Premium (Telegram Stars)
/catalog — jelajahi katalog per kategori (juga /katalog)
Inline: ketik `@bot kata_kunci` di chat mana pun untuk mencari katalog

**Admin**
Kirim/forward file (atau album) ke bot → otomatis dibuatkan link
/menu — menu admin (tombol)
/genlink — reply file: `/genlink --alias nama --expires 7d --max 100 --password rahasia --once --price 50 --category Video --tags anime,hd --public --label teks --force`
  • `--public` wajib agar tampil di katalog; `--category/--tags` hanya metadata
  • `--price` menjual via Stars; `--max` = kuota unduh per pembeli
/batch — `/batch <id_awal> <id_akhir> [opsi sama seperti /genlink]`
/links — 10 link terakhir + statistik unduh
/revoke — `/revoke <token|alias|#id>`
/publish · /unpublish — tampilkan / tarik link dari katalog
/extend — `/extend <token|alias|#id> 7d` (link permanen tidak diubah)
/search — cari dari label/alias/kategori/tag/caption
/stats · /users — statistik bot
/ban · /unban — `/ban <user_id>` (ban admin khusus owner)
/resetfsub — `/resetfsub <user_id>` reset assignment force-subscribe
/broadcast — reply pesan atau `/broadcast teks` (antrean persisten)

**Owner saja**
/backup — salinan database + checksum SHA-256
/export — ekspor katalog publik ke CSV
/refund — `/refund <charge_id>` kembalikan Stars + cabut entitlement"""
