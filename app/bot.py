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
import shlex
import time

from pyrogram import Client, ContinuePropagation, StopPropagation, filters
from pyrogram.enums import ChatMemberStatus, ChatType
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
    "publish", "unpublish", "resetfsub", "refund", "cancelbroadcast",
]
ALL_COMMANDS = ["start", "help", "ping", "premium", "catalog", "katalog",
                "cancel", *ADMIN_COMMANDS]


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
        if alias.isdigit():
            raise ValueError(
                "Alias tidak boleh angka murni (ambigu dengan ID link).")
    for key, limit in (("label", 100), ("category", 50), ("tags", 200),
                       ("password", 200)):
        if opts[key] and len(opts[key]) > limit:
            raise ValueError(f"--{key} maksimal {limit} karakter.")
    if opts["password"] and len(opts["password"]) < 6:
        raise ValueError("--password minimal 6 karakter.")
    if opts["password"]:
        # Password berbentuk perintah dikenal (/premium, /catalog, ...)
        # tidak akan pernah bisa dimasukkan: pesan itu ditangkap handler
        # command, bukan password_reply. Tolak sejak pembuatan link.
        m = re.match(r"/([A-Za-z0-9_]+)(?:@\w+)?(?:\s|$)",
                     opts["password"])
        if m and m.group(1).lower() in ALL_COMMANDS:
            raise ValueError(
                "--password tidak boleh berbentuk perintah bot "
                f"(/{m.group(1).lower()}); password seperti itu tidak "
                "bisa dimasukkan penerima. Pilih password lain.")
    if opts["category"] and opts["category"].strip().lower() == "umum":
        # Boleh, tapi katalog membedakannya dari tanpa-kategori.
        pass
    return opts


def split_command_args(msg) -> list[str]:
    """Argumen command dengan dukungan tanda kutip:
    /genlink --label "Ebook Bisnis" --category "Film Action".
    msg.command Pyrogram memecah spasi mentah tanpa kutip, jadi teks
    asli dipecah ulang dengan shlex. Tanpa teks (unit test lama yang
    hanya mengisi command=[...]) fallback ke msg.command[1:]."""
    text = getattr(msg, "text", None) or getattr(msg, "caption", None)
    if text and text.startswith("/"):
        parts = text.split(maxsplit=1)
        if len(parts) == 1:
            return []
        try:
            return shlex.split(parts[1])
        except ValueError:
            raise ValueError(
                "Tanda kutip pada opsi tidak ditutup; periksa lagi "
                "penulisan opsi multi-kata, mis. --label \"Ebook Bisnis\".")
    command = getattr(msg, "command", None) or []
    return list(command[1:])


def md_escape(text) -> str:
    """Escape semua karakter markdown Pyrogram dari data tak tepercaya,
    termasuk ~~coret~~, ||spoiler||, --coret--, dan >quote."""
    escaped = re.sub(r"([\\_*`\[\]()~|>])", r"\\\1", str(text or ""))
    return escaped.replace("--", r"\-\-")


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
        # Token dikonsumsi sinkron SEBELUM PBKDF2: burst paralel tidak
        # bisa melewati cek jumlah tebakan lalu membakar CPU.
        "password": RateLimiter(capacity=5, refill_per_second=1 / 120),
    }
    # Pending per (user, link): panel link pertama tidak bisa mengirim
    # link kedua, dan sebaliknya.
    pending_delivery: set[tuple[int, int]] = set()
    pending_delivery_at: dict[tuple[int, int], float] = {}
    pending_delivery_basis: dict[tuple[int, int], str] = {}
    # Lock per (link, user): klik konkuren tidak boleh mengirim dobel
    # dengan satu potongan kuota (reservasi kedua berstatus resume).
    delivery_locks: dict[tuple[int, int], asyncio.Lock] = {}
    delivery_lock_refs: dict[tuple[int, int], int] = {}
    broadcast_lock = asyncio.Lock()
    upload_lock = asyncio.Lock()
    fsub_check_failures: dict[tuple[int, int], int] = {}
    notify_counts: dict[int, int] = {}
    notify_last: dict[int, float] = {}
    broadcast_pause_until = [0.0]
    cleanup_failures = [0]
    broadcast_failures = [0]
    album_buffer: dict[tuple[int, str], list] = {}
    album_last_seen: dict = {}
    album_tasks: dict[tuple[int, str], asyncio.Task] = {}
    # Task album yang benar-benar masih jalan (termasuk store_album):
    # shutdown menunggu set ini, bukan album_tasks yang sudah di-pop.
    active_album_tasks: set[asyncio.Task] = set()
    warned_at: dict[str, float] = {}
    username_cache: dict[str, object] = {}
    workdir = str(pathlib.Path(cfg.database_path).parent or ".")
    try:
        existed = pathlib.Path(workdir).is_dir()
        pathlib.Path(workdir).mkdir(parents=True, exist_ok=True)
        if not existed:
            try:
                pathlib.Path(workdir).chmod(0o700)
            except OSError:
                pass  # folder bersama: jangan blokir startup
    except OSError as e:
        raise RuntimeError(
            f"Folder data {workdir!r} tidak bisa dibuat/diakses ({e}). "
            "Periksa DATABASE_PATH dan izin folder/volume-nya.") from e
    factory = client_factory or Client
    # skip_updates=False: update yang tiba saat bot offline (pembayaran,
    # refund, perintah admin) diputar ulang saat start; handler mutating
    # di-dedup persisten supaya replay tidak menggandakan efek — kecuali
    # pembayaran/refund, yang idempoten lewat ledger charge_id.
    app = factory("muse-and-i", api_id=cfg.api_id, api_hash=cfg.api_hash,
                  bot_token=cfg.bot_token, workdir=workdir,
                  skip_updates=False)
    admin = filters.user(list(cfg.admin_ids))
    handlers: dict[str, object] = {}
    mutating_handlers: set[str] = set()
    app._db = db
    app._handlers = handlers
    app._mutating_handlers = mutating_handlers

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

    def on_message(filter_, group=0, mutating=False):
        def decorator(func):
            handlers[func.__name__] = func
            if mutating:
                mutating_handlers.add(func.__name__)

            async def wrapped(client, msg):
                if mutating:
                    chat_id = getattr(getattr(msg, "chat", None), "id", None)
                    if chat_id is not None and getattr(msg, "id", None) \
                            is not None and not db.claim_update(
                                f"m:{chat_id}:{msg.id}:{func.__name__}",
                                now=int(now())):
                        log.info("update duplikat dilewati: %s chat %s "
                                 "pesan %s", func.__name__, chat_id, msg.id)
                        raise StopPropagation
                try:
                    await func(client, msg)
                except (ContinuePropagation, StopPropagation):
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

    def on_callback(filter_, mutating=False):
        def decorator(func):
            handlers[func.__name__] = func
            if mutating:
                mutating_handlers.add(func.__name__)

            async def wrapped(client, query):
                if mutating and getattr(query, "id", None):
                    if not db.claim_update(
                            f"c:{query.id}:{func.__name__}",
                            now=int(now())):
                        raise StopPropagation
                try:
                    await func(client, query)
                except (ContinuePropagation, StopPropagation):
                    raise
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
    def touch(user, started=True):
        if user is not None:
            db.upsert_user(user.id, getattr(user, "username", None),
                           getattr(user, "first_name", None),
                           started=started)

    def can_manage_link(user_id: int, link) -> bool:
        """Owner bebas; admin non-owner hanya link buatannya sendiri."""
        return user_id == cfg.owner_id or (
            link is not None and link["created_by"] == user_id)

    async def bot_username() -> str:
        cached_at = username_cache.get("at", 0)
        if "username" not in username_cache \
                or now() - cached_at > 3600:
            me = await app.get_me()
            username_cache["username"] = me.username
            username_cache["at"] = now()
        return username_cache["username"]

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
        return f"https://t.me/{await bot_username()}?start={token}"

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
    async def check_channels(user_id: int, channels: list[int]):
        """Return (missing, error_channels): channel yang belum di-join
        dan channel yang tidak bisa dicek bot (fail-closed)."""
        missing, errors = [], []
        for ch in channels:
            try:
                member = await app.get_chat_member(ch, user_id)
                if (member.status in (ChatMemberStatus.LEFT,
                                      ChatMemberStatus.BANNED)
                        or (member.status == ChatMemberStatus.RESTRICTED
                            and not getattr(member, "is_member", False))):
                    missing.append(ch)
                else:
                    fsub_check_failures.pop((user_id, ch), None)
            except UserNotParticipant:
                missing.append(ch)
                fsub_check_failures.pop((user_id, ch), None)
            except Exception:
                # Bot tidak bisa mengecek: fail-closed + alarm owner.
                missing.append(ch)
                errors.append(ch)
                log.warning("force-sub channel %s tidak bisa dicek "
                            "(bot admin di sana?)", ch)
                await alarm_owner(
                    f"⚠️ Channel force-sub `{ch}` tidak bisa dicek, "
                    "pengguna sementara tertolak (fail-closed). Pastikan "
                    "bot jadi admin di channel itu.",
                    key=f"fsub-check:{ch}")
        return missing, errors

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
        # Channel assignment yang sudah dikeluarkan owner dari pool
        # tidak ditagih lagi (invite link-nya mungkin ikut dihapus,
        # user bisa terkunci tanpa tombol join). Bila semua assignment
        # gugur, assignment dianggap berakhir dan channel periode
        # berjalan yang ditagih.
        assigned = [c for c in assigned if c in cfg.force_sub_pool]
        assignment_valid = bool(assigned) and assignment_until > ts
        # Bila pool rotasi sudah dikosongkan owner, jangan terus menagih
        # channel assignment lama sampai masa lock berakhir.
        pool_to_check = assigned if (assignment_valid and pool_now) else pool_now
        # strict: assignment lock tetap dihormati, hanya cache cek-ulang
        # yang tidak pernah dipakai (selalu cek realtime).
        if (cfg.force_sub_mode != "strict" and row
                and recheck_until > ts and set(pass_fixed) == set(fixed)
                and pool_to_check == assigned):
            return []  # masih dalam masa cek-ulang
        missing, errors = await check_channels(
            user_id, fixed + pool_to_check)
        if missing:
            # Kegagalan cek permanen pada channel assignment: setelah 3x
            # assignment direset supaya user tidak terkunci 30 hari ke
            # channel yang bot kehilangan aksesnya.
            reset = False
            for ch in errors:
                if ch in assigned:
                    key = (user_id, ch)
                    fsub_check_failures[key] = \
                        fsub_check_failures.get(key, 0) + 1
                    if fsub_check_failures[key] >= 3:
                        reset = True
            if reset:
                db.clear_force_sub_pass(user_id)
                for ch in errors:
                    fsub_check_failures.pop((user_id, ch), None)
                await alarm_owner(
                    f"⚠️ Assignment force-sub user {user_id} direset: "
                    "channel assignment-nya tidak bisa dicek berulang "
                    "kali. Akses berikutnya memakai channel periode "
                    "berjalan.",
                    key=f"fsub-reset:{user_id}")
                return missing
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
        if opts.get("alias"):
            if db.alias_taken(opts["alias"]):
                raise ValueError(
                    f"Alias `{opts['alias']}` sudah dipakai, pilih "
                    "yang lain.")
            if db.alias_shadows_token(opts["alias"]):
                raise ValueError(
                    "Alias itu sama dengan token link yang sudah ada; "
                    "pilih alias lain.")
        if opts.get("expires"):
            parse_duration(opts["expires"])

    async def make_link(msg, items, opts, video: bool = False):
        validate_opts(opts)
        username = await bot_username()  # sebelum copy/create apa pun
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
        link_id = db.create_link(
            hash_token(token), msg.from_user.id, items,
            expires_at=expires_at, max_downloads=opts["max"],
            password_hash=password_hash, label=opts["label"], alias=alias,
            price_stars=opts.get("price"), category=opts.get("category"),
            tags=opts.get("tags"), public=bool(opts.get("public")))
        url = f"https://t.me/{username}?start={alias or token}"
        lines = [f"🔗 {url} (link #{link_id})",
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
                + (f" • #{md_escape(opts['tags']).replace(',', ' #')}"
                   if opts.get("tags") else ""))
        elif opts.get("category") or opts.get("tags"):
            lines.append(
                "🗂️ Metadata: "
                + (md_escape(opts["category"]) if opts.get("category")
                   else "tanpa kategori")
                + (f" • #{md_escape(opts['tags']).replace(',', ' #')}"
                   if opts.get("tags") else "")
                + " — TIDAK tampil di katalog (tambah --public untuk "
                  "menampilkan)")
        return "\n".join(lines), url, link_id

    async def reply_link(msg, items, opts, video: bool = False) -> int:
        text, url, link_id = await make_link(msg, items, opts, video=video)
        try:
            await msg.reply(text, reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("📊 Statistik",
                                     callback_data="menu:stats"),
                InlineKeyboardButton("🔗 Link terakhir",
                                     callback_data="menu:links")]]))
        except Exception:
            # Link SUDAH ter-commit: jangan hapus salinan file. Coba
            # kirim ulang polos; bila tetap gagal, alarm owner berisi
            # URL + id supaya link tidak hilang.
            log.exception("balasan link #%s gagal, coba ulang polos",
                          link_id)
            try:
                await msg.reply(text)
            except Exception:
                log.exception("balasan ulang link #%s gagal", link_id)
                await alarm_owner(
                    f"🚨 Link #{link_id} berhasil dibuat tetapi balasan "
                    f"ke admin gagal terkirim. URL: {url}")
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
        return link_id

    async def duplicate_reply(msg, existing):
        if not can_manage_link(msg.from_user.id, existing):
            await msg.reply(
                "♻️ File ini sudah punya link aktif milik admin lain. "
                "Pakai `--force` bila memang perlu link baru.")
            return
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
        await bot_username()
        async with upload_lock:
            unique, caption = media_info(source)
            if unique and not opts["force"]:
                existing = db.find_by_file_unique_id(
                    unique, now=int(now()))
                if existing:
                    await duplicate_reply(msg, existing)
                    return
            copied = await source.copy(cfg.db_channel)
            unique2, caption2 = media_info(copied)
            try:
                await reply_link(
                    msg,
                    [(copied.id, unique2 or unique, caption2 or caption)],
                    opts, video=is_video(source) or is_video(copied))
            except Exception:
                # reply_link hanya melempar sebelum link ter-commit
                # (sesudah commit ia menangani sendiri), jadi salinan
                # ini memang yatim dan aman dihapus.
                try:
                    await app.delete_messages(cfg.db_channel, copied.id)
                except Exception:
                    log.exception("gagal menghapus salinan yatim %s",
                                  copied.id)
                raise

    async def store_album(msg, sources) -> None:
        opts = parse_options([])
        await bot_username()
        async with upload_lock:
            items, video = [], False
            for source in sources:
                unique, _ = media_info(source)
                if unique:
                    existing = db.find_by_file_unique_id(
                        unique, now=int(now()))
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
                        log.exception("gagal menghapus salinan album %s",
                                      mid)
                raise

    # -- pengiriman file -------------------------------------------------------
    async def _deliver_once(msg, link, user=None,
                            count_quota: bool = True) -> bool:
        """Kirim file dengan jurnal per item.

        Kuota/counter direservasi atomik bersama baris reservasi.
        Pengiriman parsial mempertahankan reservasi: retry hanya
        mengirim item yang belum terkirim dan tidak memotong kuota lagi.
        Kuota hanya kembali bila nol file terkirim."""
        user = user or msg.from_user
        status = db.reserve_delivery(link["id"], user.id,
                                     count_quota=count_quota,
                                     now=int(now()))
        if status == "quota":
            await msg.reply("🚫 Kuota unduh link ini sudah habis.")
            return False
        if status == "expired":
            await msg.reply("⌛ Link sudah kedaluwarsa.")
            return False
        if status == "missing":
            await msg.reply("❌ Link tidak ditemukan atau sudah dicabut.")
            return False
        items = db.link_items(link["id"])
        already_sent = db.delivery_sent_items(link["id"], user.id)
        sent, failed = [], 0
        stopped = False
        flood_wait = 0
        for item in items:
            if item["message_id"] in already_sent:
                continue
            if db.is_banned(user.id):
                # Diban di tengah batch: sisa file tidak dikirim,
                # tanpa balasan ke user yang diban.
                failed += 1
                stopped = True
                break
            fresh = db.get_link_by_id(link["id"])
            parent = db.parent_link(fresh) if fresh else None
            if not fresh or fresh["revoked"] or (
                    parent and parent["revoked"]) or (
                    fresh["expires_at"] and fresh["expires_at"] <= now()):
                failed += 1
                stopped = True
                await msg.reply(
                    "❌ Link dicabut/kedaluwarsa di tengah pengiriman; "
                    "sisa file tidak dikirim.")
                break
            try:
                message = await app.copy_message(
                    msg.chat.id, cfg.db_channel, item["message_id"],
                    protect_content=cfg.protect_content)
            except FloodWait as e:
                # Berhenti total: terus menghantam API selama masa flood
                # hanya memperpanjang limit. Item ditandai gagal, sisa
                # item tidak dicoba; retry mengirim yang belum terkirim.
                log.warning("FloodWait %ss saat mengirim item %s",
                            e.value, item["message_id"])
                db.mark_delivery_item(link["id"], user.id,
                                      item["message_id"], "failed",
                                      now=int(now()))
                flood_wait = int(e.value or 0)
                break
            except Exception:
                log.exception("gagal mengirim item %s link %s",
                              item["message_id"], link["id"])
                db.mark_delivery_item(link["id"], user.id,
                                      item["message_id"], "failed",
                                      now=int(now()))
                failed += 1
                continue
            sent.append(message)
            db.mark_delivery_item(link["id"], user.id,
                                  item["message_id"], "sent",
                                  now=int(now()))
            delete_after = (cfg.video_auto_delete_seconds
                            if is_video(message)
                            else cfg.auto_delete_seconds)
            if delete_after > 0:
                try:
                    db.schedule_delete(message.chat.id, message.id,
                                       int(now()) + delete_after)
                except Exception:
                    log.exception("jadwal auto-delete gagal untuk "
                                  "pesan %s", message.id)
        total_sent = len(already_sent) + len(sent)
        if flood_wait:
            failed = len(items) - total_sent
        if total_sent == 0:
            db.abort_delivery(link["id"], user.id)
            if not stopped:
                if flood_wait:
                    await msg.reply(
                        "⏳ Telegram sedang membatasi pengiriman "
                        f"({format_duration(flood_wait)}). Coba lagi "
                        "nanti; kuotamu tidak terpotong.")
                else:
                    await msg.reply(
                        "❌ File gagal terkirim. Coba lagi nanti; "
                        "kuotamu tidak terpotong.")
            return False
        complete = failed == 0 and total_sent >= len(items)
        try:
            db.record_download(link["id"], user.id,
                               partial=not complete)
        except Exception:
            log.exception("record_download gagal link %s", link["id"])
        # stopped (dicabut/kedaluwarsa/diban di tengah kirim): bersihkan
        # reservasi+jurnal sekarang, tidak ada retry untuk link mati.
        db.finish_delivery(link["id"], user.id,
                           complete=complete or stopped,
                           now=int(now()))
        if not complete and not stopped:
            if flood_wait:
                await msg.reply(
                    f"⏳ Telegram membatasi pengiriman "
                    f"({format_duration(flood_wait)}); {failed} dari "
                    f"{len(items)} file belum terkirim. Buka lagi "
                    "link-nya nanti untuk mengambil sisanya — kuota "
                    "tidak dipotong lagi.")
            else:
                await msg.reply(
                    f"⚠️ {failed} dari {len(items)} file gagal terkirim. "
                    "Buka lagi link-nya untuk mengambil sisa file yang "
                    "belum terkirim — kuota tidak dipotong lagi.")
            if not flood_wait:
                await alarm_owner(
                    f"⚠️ Pengiriman parsial link #{link['id']}: {failed} "
                    f"dari {len(items)} item gagal (item DB channel "
                    "mungkin terhapus).",
                    key=f"partial:{link['id']}")
        durations = sorted({
            (cfg.video_auto_delete_seconds if is_video(m)
             else cfg.auto_delete_seconds)
            for m in sent} - {0})
        for delete_after in durations:
            await msg.reply(
                f"⏱️ Sebagian file akan terhapus otomatis dalam "
                f"{format_duration(delete_after)}. Simpan sekarang.")
        if cfg.notify_downloads and user.id not in cfg.admin_ids:
            notify_counts[link["id"]] = \
                notify_counts.get(link["id"], 0) + 1
            if now() - notify_last.get(link["id"], 0) >= 600:
                count = notify_counts.pop(link["id"])
                notify_last[link["id"]] = now()
                who = (f"@{md_escape(user.username)}" if user.username
                       else md_escape(user.first_name or str(user.id)))
                name = md_escape(link["label"] or link["alias"]
                                 or f"link #{link['id']}")
                extra = f" ({count}x dalam 10 menit terakhir)" \
                    if count > 1 else ""
                await alarm_owner(
                    f"🔔 **{name}** baru diunduh {who}{extra}.")
        return True

    async def deliver(msg, link, user=None, count_quota: bool = True) -> bool:
        user = user or msg.from_user
        key = (link["id"], user.id)
        lock = delivery_locks.setdefault(key, asyncio.Lock())
        delivery_lock_refs[key] = delivery_lock_refs.get(key, 0) + 1
        try:
            async with lock:
                return await _deliver_once(msg, link, user=user,
                                           count_quota=count_quota)
        finally:
            delivery_lock_refs[key] -= 1
            if delivery_lock_refs[key] <= 0:
                delivery_lock_refs.pop(key, None)
                delivery_locks.pop(key, None)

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
        parent = db.parent_link(link)
        if parent and parent["revoked"]:
            return "not_found", [], True
        if basis == "catalog" and not db.catalog_eligible(
                link, now=int(now())):
            # Pengecualian sempit: user yang sama dengan pengiriman
            # parsial masih dalam TTL boleh retry dari katalog walau
            # kuota link sudah habis (link tetap public & hidup).
            if not (link["public"] and link["bound_user_id"] is None
                    and not (link["expires_at"]
                             and link["expires_at"] <= now())
                    and db.has_partial_delivery(
                        link["id"], user.id, now=int(now()))):
                return "not_found", [], True
        if link["bound_user_id"] and link["bound_user_id"] != user.id:
            return "bound", [], True
        if link["expires_at"] and link["expires_at"] <= now():
            return "expired", [], True
        # Admin tidak menguras kuota link mana pun (termasuk gratis);
        # counter statistik tetap naik di deliver().
        count_quota = user.id not in cfg.admin_ids
        if link["price_stars"] and basis != "purchase":
            if user.id in cfg.admin_ids or (
                    cfg.premium_includes_paid_links
                    and db.is_premium(user.id, now=int(now()))):
                count_quota = False
            elif db.has_active_purchase(user.id, link["id"],
                                        now=int(now())):
                count_quota = False
            elif db.pending_purchase(user.id, link["id"]):
                return "pending_purchase", [], True
            else:
                return "invoice", [], True
        # Kuota habis ditolak di sini, sebelum force-sub/password/panel
        # sponsor — kecuali user ini punya retry parsial dalam TTL.
        if (count_quota and link["max_downloads"] is not None
                and link["quota_used"] >= link["max_downloads"]
                and (basis == "purchase" or not link["price_stars"])
                and not db.has_partial_delivery(
                    link["id"], user.id, now=int(now()))):
            return "quota", [], count_quota
        missing = await force_sub_ok(user.id)
        if missing:
            return "force_sub", missing, count_quota
        if link["password_hash"] and not password_ok:
            if db.password_locked_until(link["id"]) > now():
                return "password_locked", [], count_quota
            return "password", [], count_quota
        return "ok", [], count_quota

    async def open_link(msg, link, user, basis: str = "token",
                        password_ok: bool = False,
                        skip_ads: bool = False) -> None:
        touch(user)
        # Pembeli yang membuka link asli diarahkan ke link pribadinya:
        # kuota berlaku di sana, bukan di link bersama. Hanya bila
        # entitlement masih hidup dan induk belum dicabut.
        if (link and link["price_stars"] and basis != "purchase"
                and not link["revoked"]
                and user.id not in cfg.admin_ids
                and not db.is_banned(user.id)):
            purchase = db.active_purchase(user.id, link["id"],
                                          now=int(now()))
            if purchase is not None:
                if purchase["bound_link_id"]:
                    bound = db.get_link_by_id(purchase["bound_link_id"])
                    if bound is not None:
                        await open_link(msg, bound, user,
                                        basis="purchase",
                                        password_ok=password_ok,
                                        skip_ads=True)
                        return
                else:
                    # Legacy fulfilled tanpa bound: buat bound sekarang.
                    await fulfill_purchase_row(msg, purchase)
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
        if decision == "quota":
            await msg.reply("🚫 Kuota unduh link ini sudah habis.")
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
        if decision == "password_locked":
            until = db.password_locked_until(link["id"])
            await msg.reply(
                "🔒 Link ini dikunci sementara karena terlalu banyak "
                f"tebakan password. Coba lagi dalam "
                f"{format_duration(max(0, until - int(now())))}.")
            return
        if decision == "password":
            db.set_pending_password(user.id, link["id"], basis,
                                    int(now()) + 600, now=int(now()))
            await msg.reply("🔐 Link ini dilindungi password. "
                            "Kirim password-nya (atau /cancel untuk "
                            "membatalkan):")
            return
        await gate_or_deliver(msg, link, user=user, skip_ads=skip_ads,
                              count_quota=count_quota, basis=basis)

    async def gate_or_deliver(msg, link, user=None, skip_ads=False,
                              count_quota=True, basis="token") -> None:
        user = user or msg.from_user
        if (not skip_ads and cfg.ads_enabled and cfg.ads_links
                and cfg.ads_count > 0 and not is_premium(user.id)):
            pending_delivery.add((user.id, link["id"]))
            pending_delivery_at[(user.id, link["id"])] = now() + 600
            pending_delivery_basis[(user.id, link["id"])] = basis
            await msg.reply(
                "✅ File siap dibuka. Tekan tombol **🎬 Buka Konten** di "
                "bawah untuk mengambilnya.",
                reply_markup=InlineKeyboardMarkup(
                    access_buttons(cfg, link["id"])))
            return
        await deliver(msg, link, user=user, count_quota=count_quota)

    async def handle_token(msg, token: str) -> None:
        # Token persis dicek SEBELUM alias: alias dicocokkan NOCASE,
        # jadi alias beda kapital dari token orang lain tidak boleh
        # membajak link aslinya.
        link = db.get_link(hash_token(token)) \
            if valid_token_format(token) else None
        if not link:
            link = db.get_link_by_alias(token)
        if not link and not valid_token_format(token):
            await msg.reply("Link tidak valid.")
            return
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
        if link["expires_at"]:
            notes.append(
                "⌛ Link pribadi kedaluwarsa "
                + time.strftime("%d %b %Y %H:%M",
                                time.localtime(link["expires_at"]))
                + f" ({format_duration(link['expires_at'] - int(now()))} "
                  "lagi).")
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
            # Durasi ikut payload: yang dijanjikan invoice itulah yang
            # diterima pembeli, walau PREMIUM_DAYS diubah sebelum bayar.
            payload=(f"premium:{cfg.premium_price_stars}"
                     f":{cfg.premium_days}"))

    def parse_payload(payload: str):
        """-> ('premium', price, days|None) | ('link', link_id, price)
        | None. Payload premium lama tanpa days tetap diterima
        (invoice yang sudah terlanjur terbit)."""
        parts = (payload or "").split(":")
        if parts[0] == "premium" and len(parts) in (2, 3) \
                and parts[1].isdigit() \
                and (len(parts) == 2 or (parts[2].isdigit()
                                         and 1 <= int(parts[2]) <= 3650)):
            return ("premium", int(parts[1]),
                    int(parts[2]) if len(parts) == 3 else None)
        if len(parts) == 3 and parts[0] == "link" and parts[1].isdigit() \
                and parts[2].isdigit():
            return ("link", int(parts[1]), int(parts[2]))
        return None

    async def pre_checkout(_, query):
        ok, why = False, "Produk tidak tersedia lagi."
        try:
            parsed = parse_payload(
                getattr(query, "payload", None)
                or getattr(query, "invoice_payload", "") or "")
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
                elif link["expires_at"] and link["expires_at"] <= now():
                    why = "Link sudah kedaluwarsa."
                elif price != (link["price_stars"] or 0) or (
                        total is not None and int(total) != price):
                    why = "Harga berubah, buka lagi link-nya."
                elif db.has_active_purchase(query.from_user.id, link_id,
                                            now=int(now())):
                    why = "Kamu sudah membeli file ini dan aksesmu " \
                          "masih aktif."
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

    def verify_purchase(purchase, user_id: int):
        """Satu-satunya gerbang verifikasi pembayaran, dipakai jalur
        utama dan resume. Return None bila lolos, atau alasan penolakan.
        Baris 'received' (belum terverifikasi) tidak pernah langsung
        dipenuhi: ia harus lolos fungsi ini dulu lalu jadi 'pending'."""
        if purchase is None:
            return "pembayaran tidak tercatat"
        if purchase["status"] in ("refunded", "rejected"):
            return f"pembayaran berstatus {purchase['status']}"
        if purchase["user_id"] != user_id:
            return "pembayaran milik user lain"
        if purchase["currency"] != "XTR":
            return f"mata uang {purchase['currency']!r} tidak dikenal"
        parsed = parse_payload(purchase["payload"] or "")
        if parsed is None:
            return "payload tidak dikenal"
        if db.is_banned(user_id):
            return "pembeli diban"
        if parsed[0] == "premium":
            if int(purchase["stars"]) != parsed[1]:
                return "jumlah premium tidak cocok dengan tagihan"
        else:
            link = db.get_link_by_id(parsed[1])
            if not link:
                return "link tidak ditemukan"
            if int(purchase["stars"]) != parsed[2] or \
                    parsed[2] != (link["price_stars"] or 0):
                return "jumlah tidak cocok dengan harga link"
        return None

    async def fulfill_purchase_row(msg, purchase) -> None:
        """Penuhi pembelian yang sudah tercatat & terverifikasi.

        Idempoten: grant premium / pembuatan link pribadi terjadi dalam
        transaksi yang sama dengan penandaan fulfilled di lapisan DB,
        jadi resume/redelivery tidak pernah menggandakan entitlement.
        Pengiriman file tetap melewati gerbang otorisasi (ban, force-sub,
        password) lewat open_link basis 'purchase'.
        """
        user = msg.from_user
        if purchase["status"] == "fulfilled" and \
                (purchase["bound_link_id"]
                 or purchase["premium_until_after"]):
            # Sudah terpenuhi; arahkan ke entitlement yang ada.
            parsed0 = parse_payload(purchase["payload"] or "")
            if parsed0 and parsed0[0] == "link" \
                    and purchase["bound_link_id"]:
                bound = db.get_link_by_id(purchase["bound_link_id"])
                if bound is not None:
                    await open_link(msg, bound, user, basis="purchase",
                                    skip_ads=True)
                    return
            await msg.reply(
                "✅ Pembayaran ini sudah diproses sebelumnya. Buka lagi "
                "link-nya untuk mengambil file / cek /premium.")
            return
        problem = verify_purchase(purchase, user.id)
        if problem:
            if purchase["status"] not in ("refunded", "rejected"):
                db.set_purchase_status(purchase["charge_id"], "rejected",
                                       note=problem)
            log.warning("pembayaran ditolak: %s (user %s)", problem,
                        user.id)
            await msg.reply(
                "Pembayaran diterima tetapi tidak cocok dengan produk. "
                "Hubungi admin untuk refund — pembayaranmu tercatat.")
            await alarm_owner(
                f"🚨 Pembayaran bermasalah dari user {user.id}: {problem} "
                f"({purchase['stars']} {purchase['currency']}, charge "
                f"`{purchase['charge_id']}`). Perlu refund manual via "
                "/refund bila memang uang masuk.")
            return
        if purchase["status"] == "received":
            db.set_purchase_status(purchase["charge_id"], "pending")
            purchase = db.get_purchase(purchase["charge_id"])
        parsed = parse_payload(purchase["payload"] or "")
        if parsed[0] == "premium":
            until, created = db.fulfill_premium(
                purchase["charge_id"], user.id,
                purchase["premium_days"] or cfg.premium_days,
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
                link["expires_at"] and link["expires_at"] <= now()):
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

    # paid & payment_refunded SENGAJA tanpa mutating=True: claim_update
    # dicatat sebelum handler jalan, jadi crash di celah itu membuat
    # replay pembayaran di-skip permanen tanpa jejak ledger. Keduanya
    # sudah idempoten lewat charge_id UNIQUE di ledger.
    @on_message(filters.successful_payment & filters.private)
    async def paid(_, msg: Message):
        pay = msg.successful_payment
        user = msg.from_user
        touch(user)
        payload = getattr(pay, "payload", None) \
            or getattr(pay, "invoice_payload", "") or ""
        parsed = parse_payload(payload)
        link_id = parsed[1] if parsed and parsed[0] == "link" else None
        # Ledger dulu: SEMUA pembayaran masuk tercatat sebelum verifikasi.
        # premium_days dari payload invoice (yang dijanjikan ke pembeli);
        # payload lama tanpa days memakai konfigurasi saat pembayaran.
        purchase = db.record_payment_received(
            pay.telegram_payment_charge_id, user.id, link_id,
            int(pay.total_amount), pay.currency, payload,
            getattr(pay, "provider_payment_charge_id", None),
            premium_days=((parsed[2] or cfg.premium_days)
                          if parsed and parsed[0] == "premium" else None))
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
        touch(query.from_user, started=False)
        if db.is_banned(query.from_user.id):
            return
        if not limiters["invoice"].allow(query.from_user.id,
                                         action="invoice"):
            await query.message.reply("🐢 Terlalu cepat, coba lagi nanti.")
            return
        await send_premium_invoice(query.message.chat.id)

    @on_message(filters.command("premium") & filters.private,
                mutating=True)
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
            callback_data=f"cat:{category_key(c['name'] + chr(1) + str(c['general']))}:0")]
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
            "📚 **Katalog** — pilih kategori, atau cari lewat mode "
            "inline bot ini di chat mana pun.",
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
        touch(query.from_user, started=False)
        if db.is_banned(query.from_user.id):
            return
        if not limiters["callback"].allow(query.from_user.id,
                                          action="callback"):
            return
        await show_catalog(query.message, page=int(query.data.split(":")[1]))

    @on_callback(filters.regex(r"^cat:"))
    async def catalog_category(_, query):
        await query.answer()
        touch(query.from_user, started=False)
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
            general = False
        else:
            match = next(
                (c for c in db.catalog_categories(now=int(now()))
                 if category_key(c["name"] + chr(1) + str(c["general"]))
                 == key), None)
            if match is None:
                await query.message.reply("Kategori tidak ditemukan.")
                return
            name, general = match["name"], bool(match["general"])
            title = name
        total = db.catalog_count(category=name, now=int(now()),
                                 general=general)
        total_pages = max(1, (total + CATALOG_PAGE_SIZE - 1)
                          // CATALOG_PAGE_SIZE)
        page = min(max(page, 0), total_pages - 1)
        rows = db.catalog_links(category=name, limit=CATALOG_PAGE_SIZE,
                                offset=page * CATALOG_PAGE_SIZE,
                                now=int(now()), general=general)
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
        touch(query.from_user, started=False)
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
        touch(query.from_user, started=False)
        if db.is_banned(query.from_user.id):
            await query.answer([], cache_time=5, is_personal=True)
            return
        if not limiters["inline"].allow(query.from_user.id, action="inline"):
            await query.answer([], cache_time=5, is_personal=True)
            return
        keyword = (query.query or "").strip()
        rows = db.catalog_links(keyword=keyword or None, limit=20,
                                now=int(now()))
        username = await bot_username()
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
            dest.chmod(0o600)

            def _hash_file():
                h = hashlib.sha256()
                with open(dest, "rb") as fh:
                    for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                        h.update(chunk)
                return h.hexdigest()

            digest = await asyncio.to_thread(_hash_file)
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
        after_id, total = 0, 0
        while True:
            rows = db.catalog_export_page(after_id=after_id, limit=1000,
                                          now=int(now()))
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
            after_id = rows[-1]["id"]
        data = io.BytesIO(buf.getvalue().encode())
        data.name = "katalog.csv"
        await msg.reply_document(
            data, caption=f"📊 Ekspor katalog (CSV): {total} link publik.")

    # -- perintah user ------------------------------------------------------------
    @on_message(filters.command("start") & filters.private,
                mutating=True)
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
            elif param.startswith("catalog_") and param[8:].isdigit() \
                    and int(param[8:]) <= 2**63 - 1:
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
        touch(query.from_user, started=False)
        if db.is_banned(query.from_user.id):
            await query.answer()
            return
        await query.message.reply(
            HELP_TEXT.replace("@bot", "@" + await bot_username()))
        await query.answer()

    @on_callback(filters.regex(r"^deliver:\d+$"))
    async def deliver_button(_, query):
        await query.answer()
        touch(query.from_user, started=False)
        if db.is_banned(query.from_user.id):
            return
        if not limiters["callback"].allow(query.from_user.id,
                                          action="callback"):
            await query.message.reply("🐢 Terlalu cepat, coba lagi nanti.")
            return
        link_id = int(query.data.split(":")[1])
        if link_id > 2**63 - 1:
            await query.message.reply("Panel tidak valid.")
            return
        key = (query.from_user.id, link_id)
        expiry = pending_delivery_at.pop(key, None)
        basis = pending_delivery_basis.pop(key, "panel")
        if key not in pending_delivery or (expiry and expiry < now()):
            pending_delivery.discard(key)
            await query.message.reply(
                "⌛ Panel kedaluwarsa. Buka lagi link-nya.")
            return
        pending_delivery.discard(key)
        link = db.get_link_by_id(link_id)
        # Panel hanya terbit setelah gerbang awal lolos; basis akses
        # dipertahankan (panel katalog gagal bila link di-unpublish)
        # dan semua cek divalidasi ulang di sini.
        await open_link(query.message, link, query.from_user,
                        basis=basis, password_ok=True, skip_ads=True)

    @on_message(filters.command("help") & filters.private)
    async def help_cmd(_, msg: Message):
        touch(msg.from_user)
        if db.is_banned(msg.from_user.id):
            return
        if not await rate_ok(msg, "help"):
            return
        await msg.reply(
            HELP_TEXT.replace("@bot", "@" + await bot_username()))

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

    @on_message(filters.command("cancel") & filters.private)
    async def cancel_cmd(_, msg: Message):
        touch(msg.from_user)
        if db.clear_pending_passwords(msg.from_user.id):
            await msg.reply("✅ Sesi password dibatalkan.")
        else:
            await msg.reply("Tidak ada sesi password yang aktif.")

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
            if query.from_user.id == cfg.owner_id:
                s = db.stats(now=int(now()))
                sales = db.sales_stats(now=int(now()))
                await query.message.reply(
                    f"📊 User: {s['users']} • Link aktif: {s['links']} • "
                    f"File: {s['files']} • Link pembeli: "
                    f"{s['bound_links']} • Total unduh: {s['downloads']} • "
                    f"Penjualan: {sales['purchases']}x "
                    f"({sales['stars']} Stars)")
            else:
                s = db.stats(now=int(now()),
                             created_by=query.from_user.id)
                await query.message.reply(
                    f"📊 Link milikmu — aktif: {s['links']} dari "
                    f"{s['links_total']} • File: {s['files']} • "
                    f"Total unduh: {s['downloads']}")
        else:
            rows = db.recent_links(
                10, created_by=None
                if query.from_user.id == cfg.owner_id
                else query.from_user.id)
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
    @on_message(filters.command("genlink") & filters.private & admin,
                mutating=True)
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
            opts = parse_options(split_command_args(msg))
            await store_and_link(msg, msg.reply_to_message, opts)
        except ValueError as e:
            await msg.reply(f"⚠️ {e}")
        except Exception:
            log.exception("genlink gagal")
            await msg.reply("❌ Gagal membuat link. Pastikan bot admin di "
                            "database channel, lalu coba lagi.")

    @on_message(filters.command("batch") & filters.private & admin,
                mutating=True)
    async def batch(_, msg: Message):
        # Owner saja: /batch membaca rentang ID apa pun di DB channel,
        # dan tidak ada metadata pemilik per item — admin non-owner
        # bisa membungkus file admin lain jadi link gratis publik.
        if not await require_owner(msg):
            return
        try:
            args = split_command_args(msg)
        except ValueError as e:
            await msg.reply(f"⚠️ {e}")
            return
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
                & ~filters.command(ALL_COMMANDS), mutating=True)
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
            album_last_seen[key] = now()
            if key not in album_tasks:
                async def flush_album(key=key, first_msg=msg):
                    started = now()
                    while True:
                        quiet_for = now() - album_last_seen.get(key, started)
                        if quiet_for >= 2 or now() - started >= 10:
                            break
                        await asyncio.sleep(min(0.25, 2 - quiet_for))
                    album_last_seen.pop(key, None)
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
                task = asyncio.create_task(flush_album())
                album_tasks[key] = task
                active_album_tasks.add(task)
                task.add_done_callback(active_album_tasks.discard)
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
        # Token persis sebelum alias NOCASE (anti-bajak beda kapital).
        link = db.get_link(hash_token(text)) or db.get_link_by_alias(text)
        if not link and text.isdigit() and int(text) <= 2**63 - 1:
            link = db.get_link_by_id(int(text))
        return link

    # -- admin: mengelola -------------------------------------------------------------
    @on_message(filters.command("links") & filters.private & admin)
    async def links(_, msg: Message):
        if not await require_admin(msg):
            return
        rows = db.recent_links(
            10, created_by=None if msg.from_user.id == cfg.owner_id
            else msg.from_user.id)
        if not rows:
            await msg.reply("Belum ada link.")
            return
        lines = ["🔗 **10 link terakhir**"
                 + ("" if msg.from_user.id == cfg.owner_id
                    else " (milikmu)")]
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

    @on_message(filters.command("revoke") & filters.private & admin,
                mutating=True)
    async def revoke(_, msg: Message):
        if not await require_admin(msg):
            return
        link = resolve_link(msg.command[1]) if len(msg.command) > 1 else None
        if link and not can_manage_link(msg.from_user.id, link):
            await msg.reply(
                "⛔ Admin non-owner hanya mengelola link buatannya "
                "sendiri.")
            return
        changed, buyers = (db.revoke_cascade(link["id"])
                           if link else (False, []))
        if changed and buyers:
            await msg.reply(
                f"✅ Link dicabut. Link pribadi {len(buyers)} pembeli "
                "ikut tercabut.")
            await alarm_owner(
                f"🗑️ Link berbayar #{link['id']} dicabut; akses "
                f"{len(buyers)} pembeli ikut tercabut: "
                + ", ".join(str(b) for b in buyers)
                + ". Pertimbangkan refund via /refund.")
        else:
            await msg.reply("✅ Link dicabut." if changed
                            else "Link tidak ditemukan/sudah dicabut.")

    @on_message(filters.command(["publish", "unpublish"])
                & filters.private & admin, mutating=True)
    async def publish_cmd(_, msg: Message):
        if not await require_admin(msg):
            return
        link = resolve_link(msg.command[1]) if len(msg.command) > 1 else None
        if not link:
            await msg.reply(
                f"Pakai: `/{msg.command[0]} <token|alias|#id>`")
            return
        if not can_manage_link(msg.from_user.id, link):
            await msg.reply(
                "⛔ Admin non-owner hanya mengelola link buatannya "
                "sendiri.")
            return
        public = msg.command[0] == "publish"
        if db.set_public(link["id"], public):
            await msg.reply(
                "🌐 Link sekarang TAMPIL di katalog." if public
                else "🙈 Link ditarik dari katalog (link tetap bekerja "
                     "untuk yang punya token/alias-nya).")
        else:
            await msg.reply("Link pribadi pembeli tidak bisa dipublikasikan.")

    @on_message(filters.command("extend") & filters.private & admin,
                mutating=True)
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
        if not can_manage_link(msg.from_user.id, link):
            await msg.reply(
                "⛔ Admin non-owner hanya mengelola link buatannya "
                "sendiri.")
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
            await msg.reply("✅ Masa aktif link diperpanjang "
                            "(link pribadi pembeli ikut).")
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
        rows = db.search(
            " ".join(msg.command[1:]),
            created_by=None if msg.from_user.id == cfg.owner_id
            else msg.from_user.id)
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
        # /users dan statistik global+penjualan khusus owner; admin
        # non-owner hanya ringkasan link buatannya sendiri.
        if msg.command[0] == "users" \
                and msg.from_user.id != cfg.owner_id:
            await msg.reply("🔒 /users khusus owner bot.")
            return
        up = int(now() - STARTED)
        if msg.from_user.id != cfg.owner_id:
            s = db.stats(now=int(now()), created_by=msg.from_user.id)
            await msg.reply(
                f"📊 **Statistik link milikmu**\n"
                f"🔗 Link aktif: {s['links']} dari {s['links_total']}\n"
                f"📦 File tersimpan: {s['files']}\n"
                f"⬇️ Total unduh: {s['downloads']}\n"
                f"⏱️ Uptime: {up // 3600}j {(up % 3600) // 60}m")
            return
        s = db.stats(now=int(now()))
        sales = db.sales_stats(now=int(now()))
        await msg.reply(
            f"📊 **Statistik**\n👥 User: {s['users']} "
            f"(banned {s['banned']}, blocked {s['blocked']})\n"
            f"🔗 Link aktif: {s['links']} dari {s['links_total']} "
            f"(+{s['bound_links']} link pribadi pembeli)\n"
            f"📦 File tersimpan: {s['files']}\n"
            f"⬇️ Total unduh: {s['downloads']}\n"
            f"⏱️ Uptime: {up // 3600}j {(up % 3600) // 60}m\n"
            f"💰 Penjualan terpenuhi: {sales['purchases']}x "
            f"({sales['stars']} Stars) • "
            f"⭐ Premium aktif: {sales['premium_users']}")

    @on_message(filters.command(["ban", "unban"]) & filters.private & admin,
                mutating=True)
    async def ban(_, msg: Message):
        if not await require_admin(msg):
            return
        if len(msg.command) < 2 or not msg.command[1].isdigit():
            await msg.reply(f"Pakai: `/{msg.command[0]} <user_id>`")
            return
        target = int(msg.command[1])
        if target > 2**63 - 1:
            await msg.reply("User ID tidak valid.")
            return
        banned = msg.command[0] == "ban"
        actor = msg.from_user.id
        if banned and target == cfg.owner_id:
            await msg.reply("🚫 Owner tidak bisa diban.")
            return
        if banned and target == actor:
            await msg.reply("🚫 Kamu tidak bisa memban diri sendiri.")
            return
        if target in cfg.admin_ids and actor != cfg.owner_id:
            await msg.reply(
                "🔒 Memban/meng-unban admin lain khusus owner bot.")
            return
        if actor != cfg.owner_id:
            if banned and (db.is_premium(target, now=int(now()))
                           or db.has_fulfilled_purchase(target)):
                await msg.reply(
                    "🔒 User premium/pembeli hanya bisa diban owner "
                    "bot; laporkan ke owner bila memang bermasalah.")
                return
            if not banned and db.is_banned(target) \
                    and db.banned_by(target) != actor:
                # Ban owner/admin lain/legacy (banned_by NULL) hanya
                # bisa dibuka owner atau admin yang memasangnya.
                await msg.reply(
                    "🔒 Ban ini dipasang owner/admin lain; hanya "
                    "mereka yang bisa mencabutnya.")
                return
        db.set_banned(target, banned, banned_by=actor)
        if banned:
            db.clear_force_sub_pass(target)
        await msg.reply("🚫 User diban." if banned else "✅ Ban dicabut.")

    @on_message(filters.command("resetfsub") & filters.private & admin,
                mutating=True)
    async def resetfsub(_, msg: Message):
        if not await require_owner(msg):
            return
        if len(msg.command) < 2 or not msg.command[1].isdigit():
            await msg.reply("Pakai: `/resetfsub <user_id>` — menghapus "
                            "assignment force-subscribe user itu.")
            return
        db.clear_force_sub_pass(int(msg.command[1]))
        await msg.reply("✅ Assignment force-subscribe user dihapus; "
                        "akses berikutnya memakai channel periode berjalan.")

    @on_message(filters.command("refund") & filters.private & admin,
                mutating=True)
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
        except Exception as e:
            text = f"{type(e).__name__} {e}".lower()
            if "already" in text and "refund" in text or \
                    "charge_already_refunded" in text:
                # Telegram sudah me-refund; selaraskan ledger supaya
                # entitlement benar-benar tercabut.
                db.mark_refunded(charge_id, now=int(now()))
                await msg.reply(
                    "↩️ Charge itu ternyata sudah di-refund di Telegram; "
                    "ledger diselaraskan dan entitlement dicabut.")
                return
            log.exception("refund_star_payment gagal untuk %s", charge_id)
            await msg.reply(
                "❌ Refund lewat Telegram gagal (charge tidak valid?). "
                "Entitlement belum dicabut; cek log bot.")
            return
        db.mark_refunded(charge_id, now=int(now()))
        await msg.reply(
            f"↩️ Refund {purchase['stars']} Stars ke user "
            f"{purchase['user_id']} selesai; entitlement dicabut.")

    # -- broadcast persisten ---------------------------------------------------------
    @on_message(filters.command("broadcast") & filters.private & admin,
                mutating=True)
    async def broadcast(_, msg: Message):
        if not await require_owner(msg):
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
            "Antrean persisten dan dilanjutkan setelah restart "
            "(at-least-once: crash di tengah kirim bisa membuat "
            "segelintir user menerima dua kali). Batalkan dengan "
            f"`/cancelbroadcast {broadcast_id}`. Laporan akhir menyusul.")

    @on_message(filters.command("cancelbroadcast") & filters.private
                & admin, mutating=True)
    async def cancelbroadcast(_, msg: Message):
        if not await require_owner(msg):
            return
        if len(msg.command) < 2 or not msg.command[1].isdigit() \
                or int(msg.command[1]) > 2**63 - 1:
            await msg.reply("Format: `/cancelbroadcast <id>`")
            return
        if db.cancel_broadcast(int(msg.command[1]), now=int(now())):
            await msg.reply(
                f"🛑 Broadcast #{msg.command[1]} dibatalkan; penerima "
                "yang belum terkirim dilewati.")
        else:
            await msg.reply("Broadcast tidak ditemukan/sudah selesai.")

    async def _report_broadcast_done(broadcast_id: int) -> None:
        progress = db.broadcast_progress(broadcast_id)
        info = db.get_broadcast(broadcast_id)
        text = (f"✅ Broadcast #{broadcast_id} selesai: "
                f"{progress['sent']} terkirim, "
                f"{progress['failed']} gagal"
                + (f", {progress['cancelled']} dibatalkan."
                   if progress["cancelled"] else "."))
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

    async def process_broadcast_batch(limit: int = 50) -> int:
        if now() < broadcast_pause_until[0]:
            return 0  # jeda FloodWait global masih berjalan
        # Finalisasi broadcast tanpa penerima pending (0 penerima, atau
        # crash sesudah penerima terakhir) supaya tidak menggantung.
        for bid in db.broadcasts_ready_to_finish():
            if db.finish_broadcast_if_done(bid, now=int(now())):
                await _report_broadcast_done(bid)
        rows = db.next_broadcast_recipients(limit=limit, now=int(now()))
        touched_broadcasts = set()
        for row in rows:
            touched_broadcasts.add(row["broadcast_id"])
            uid = row["user_id"]
            # Batch diambil sebelum cancel bisa berisi 50 penerima:
            # cek ulang per penerima, jangan kirim sisanya.
            if db.is_broadcast_cancelled(row["broadcast_id"]):
                continue
            if not db.user_broadcastable(uid):
                db.mark_recipient(row["broadcast_id"], uid, "failed",
                                  error="banned/blocked/belum start",
                                  now=int(now()))
                continue
            send_error = None
            try:
                if row["kind"] == "copy":
                    await app.copy_message(
                        uid, row["source_chat_id"],
                        row["source_message_id"],
                        protect_content=cfg.protect_content)
                else:
                    await app.send_message(uid, row["text"])
            except FloodWait as e:
                # Jeda GLOBAL: penerima ini dijadwal ulang tanpa
                # membakar attempt, batch berhenti.
                broadcast_pause_until[0] = now() + min(int(e.value), 900)
                db.mark_recipient(
                    row["broadcast_id"], uid, "pending",
                    delay_seconds=min(int(e.value), 900) + 5,
                    error=f"FloodWait {e.value}s", now=int(now()),
                    count_attempt=False)
                break
            except (UserIsBlocked, InputUserDeactivated) as e:
                send_error = ("permanent", e)
            except Exception as e:
                if row["kind"] == "copy" and type(e).__name__ in (
                        "MessageIdInvalid", "MessageEmpty"):
                    # Pesan sumber terhapus: retry ke semua penerima
                    # sia-sia, batalkan sisa broadcast ini.
                    send_error = ("source_gone", e)
                elif type(e).__name__ in (
                        "PeerIdInvalid", "UserDeactivated", "UserIsBot",
                        "ChatIdInvalid"):
                    send_error = ("permanent", e)
                else:
                    send_error = ("transient", e)
            # Pencatatan hasil terpisah dari pengiriman: kegagalan catat
            # tidak menandai pending (yang menyebabkan duplikat).
            try:
                if send_error is not None \
                        and send_error[0] == "source_gone":
                    db.mark_recipient(
                        row["broadcast_id"], uid, "failed",
                        error="pesan sumber broadcast tidak ditemukan",
                        now=int(now()))
                    db.cancel_broadcast(row["broadcast_id"],
                                        now=int(now()))
                    await alarm_owner(
                        f"🚨 Broadcast #{row['broadcast_id']} dibatalkan: "
                        "pesan sumbernya sudah terhapus/tidak ditemukan.",
                        key=f"broadcast-source:{row['broadcast_id']}")
                elif send_error is None:
                    db.mark_recipient(row["broadcast_id"], uid, "sent",
                                      now=int(now()))
                elif send_error[0] == "permanent":
                    if isinstance(send_error[1],
                                  (UserIsBlocked, InputUserDeactivated)):
                        db.remove_user(uid)
                    db.mark_recipient(row["broadcast_id"], uid, "failed",
                                      error="blocked/deactivated/invalid",
                                      now=int(now()))
                else:
                    e = send_error[1]
                    log.warning("broadcast ke %s gagal: %s", uid, e)
                    if row["attempts"] + 1 >= 5:
                        db.mark_recipient(row["broadcast_id"], uid,
                                          "failed", error=str(e)[:200],
                                          now=int(now()))
                    else:
                        db.mark_recipient(
                            row["broadcast_id"], uid, "pending",
                            delay_seconds=min(
                                60 * (2 ** row["attempts"]), 900),
                            error=str(e)[:200], now=int(now()))
            except Exception:
                log.exception("gagal mencatat hasil broadcast %s/%s; "
                              "baris dibiarkan apa adanya",
                              row["broadcast_id"], uid)
            if send_error is not None and send_error[0] == "source_gone":
                break
            await asyncio.sleep(0.05)
        for broadcast_id in touched_broadcasts:
            if db.finish_broadcast_if_done(broadcast_id, now=int(now())):
                await _report_broadcast_done(broadcast_id)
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
                broadcast_failures[0] += 1
                if broadcast_failures[0] >= 3:
                    broadcast_failures[0] = 0
                    await alarm_owner(
                        "⚠️ Broadcast worker gagal berulang kali; "
                        "periksa log bot.", key="broadcast-worker")
            else:
                broadcast_failures[0] = 0
            await asyncio.sleep(1 if processed else 5)

    # -- balasan password (termasuk admin) ----------------------------------------------
    @on_message(filters.private & filters.text
                & ~filters.command(ALL_COMMANDS), group=-1)
    async def password_reply(_, msg: Message):
        user_id = msg.from_user.id
        sessions = db.pending_passwords(user_id)
        if not sessions:
            if user_id in cfg.admin_ids:
                raise ContinuePropagation  # biar admin_upload yang menangani
            return
        # Sesi password ada: pesan ini DITANGANI di sini dan tidak boleh
        # diteruskan ke admin_upload (password admin pernah tersimpan
        # ke DB channel). Semua jalur keluar menaikkan StopPropagation.
        try:
            touch(msg.from_user)
            if db.is_banned(user_id):
                return
            session = sessions[0]  # sesi terbaru
            link_id = session["link_id"]
            if session["expires_at"] < now():
                db.delete_pending_password(user_id, link_id)
                await msg.reply(
                    "⌛ Sesi password kedaluwarsa. Buka lagi link-nya.")
                return
            link = db.get_link_by_id(link_id)
            locked_until = db.password_locked_until(link_id)
            if locked_until > now():
                await msg.reply(
                    "🔒 Link dikunci sementara karena terlalu banyak "
                    f"tebakan. Coba lagi dalam "
                    f"{format_duration(locked_until - int(now()))}.")
                return
            if not limiters["password"].allow(user_id):
                await msg.reply(
                    "🚫 Terlalu banyak percobaan password. "
                    "Coba lagi beberapa menit lagi.")
                return
            if db.password_guess_count_user(user_id) >= 5:
                await msg.reply(
                    "🚫 Terlalu banyak tebakan. Coba lagi 10 menit lagi.")
                return
            ok = bool(link and link["password_hash"]) and \
                await asyncio.to_thread(
                    verify_password, msg.text.strip(),
                    link["password_hash"])
            if ok:
                db.delete_pending_password(user_id, link_id)
                saved_basis = session["basis"]
                db.clear_password_guesses(link_id, user_id)
                basis = saved_basis or (
                    "purchase" if link["bound_user_id"] == user_id
                    else "token")
                await open_link(msg, link, msg.from_user, basis=basis,
                                password_ok=True,
                                skip_ads=(basis == "purchase"))
            else:
                _count, new_lock = db.record_password_guess(
                    link_id, user_id, now=int(now()))
                if new_lock:
                    await alarm_owner(
                        f"🚨 Link #{link_id} dikunci 30 menit: 20 tebakan "
                        "password salah dalam 10 menit (kemungkinan "
                        "brute-force terdistribusi).",
                        key=f"pw-lock:{link_id}")
                    await msg.reply(
                        "🔒 Terlalu banyak tebakan salah; link dikunci "
                        "30 menit.")
                else:
                    await msg.reply("❌ Password salah.")
        finally:
            raise StopPropagation

    # -- cleanup, heartbeat, preflight -----------------------------------------------------
    def touch_heartbeat():
        try:
            heartbeat = pathlib.Path(workdir) / "heartbeat"
            heartbeat.write_text(str(int(now())))
        except OSError:
            log.exception("gagal menulis heartbeat")

    last_prune = [0.0]

    async def process_cleanup_once() -> None:
        # Heartbeat ditulis di AKHIR putaran sukses (lihat bawah), bukan
        # di awal: cleanup yang macet harus terlihat unhealthy.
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
                # FloodWait tidak membakar attempt (konsisten broadcast):
                # dead-letter hanya untuk kegagalan sungguhan.
                db.fail_delivery(row["chat_id"], row["message_id"],
                                 delay, now=int(now()),
                                 count_attempt=False)
                log.warning("auto-delete %s/%s FloodWait %ss, "
                            "dijadwal ulang tanpa membakar attempt",
                            row["chat_id"], row["message_id"], e.value)
                # FloodWait global: jangan tidur di loop dan jangan
                # lanjut memukul API; sisa delivery putaran berikutnya.
                break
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
        # Sweeper: reservasi kuota yatim (crash di tengah kirim),
        # pembayaran pending lama, broadcast menggantung, backup yatim.
        orphaned = db.sweep_orphan_reservations(now=int(now()))
        if orphaned:
            log.info("reservasi pengiriman yatim diabort: %s", orphaned)
        for purchase in db.stale_pending_purchases(now=int(now())):
            problem = verify_purchase(purchase, purchase["user_id"])
            if problem:
                db.set_purchase_status(purchase["charge_id"], "rejected",
                                       note=f"sweeper: {problem}")
                await alarm_owner(
                    f"🚨 Pembayaran pending lama ditolak sweeper: "
                    f"{problem} (user {purchase['user_id']}, charge "
                    f"`{purchase['charge_id']}`). Refund manual via "
                    "/refund bila uang benar masuk.")
                continue
            if purchase["status"] == "received":
                db.set_purchase_status(purchase["charge_id"], "pending")
                purchase = db.get_purchase(purchase["charge_id"])
            parsed = parse_payload(purchase["payload"] or "")
            try:
                if parsed[0] == "premium":
                    db.fulfill_premium(
                        purchase["charge_id"], purchase["user_id"],
                        purchase["premium_days"] or cfg.premium_days,
                        now=int(now()))
                else:
                    link = db.get_link_by_id(parsed[1])
                    if not link or link["revoked"] or (
                            link["expires_at"] and link["expires_at"] <= now()):
                        db.set_purchase_status(
                            purchase["charge_id"], "rejected",
                            note="sweeper: link dicabut/kedaluwarsa")
                        await alarm_owner(
                            f"🚨 Sweeper menolak pembayaran pending link "
                            f"#{parsed[1]} dari user {purchase['user_id']}: "
                            "link dicabut/kedaluwarsa. Refund manual via "
                            f"/refund `{purchase['charge_id']}`.")
                        continue
                    items = [(r["message_id"], r["file_unique_id"],
                              r["caption"])
                             for r in db.link_items(parsed[1])]
                    db.fulfill_link_purchase(
                        purchase["charge_id"], parsed[1],
                        purchase["user_id"], hash_token(new_token()), items,
                        expires_at=link["expires_at"],
                        max_downloads=link["max_downloads"],
                        password_hash=link["password_hash"],
                        label=link["label"],
                        created_by=link["created_by"])
            except Exception:
                log.exception("sweeper gagal memenuhi pembayaran %s",
                              purchase["charge_id"])
                await alarm_owner(
                    f"🚨 Sweeper gagal memenuhi pembayaran charge "
                    f"`{purchase['charge_id']}`; perlu penanganan manual.",
                    key=f"sweep-pay:{purchase['charge_id']}")
                continue
            try:
                await app.send_message(
                    purchase["user_id"],
                    "✅ Pembayaranmu yang tertunda sudah diproses. Buka "
                    "lagi link-nya / cek /premium.")
            except Exception:
                log.warning("notifikasi sweeper ke user %s gagal",
                            purchase["user_id"])
            await alarm_owner(
                f"ℹ️ Sweeper memenuhi pembayaran tertunda user "
                f"{purchase['user_id']} (charge "
                f"`{purchase['charge_id']}`).")
        for bid in db.broadcasts_ready_to_finish():
            if db.finish_broadcast_if_done(bid, now=int(now())):
                await _report_broadcast_done(bid)
        if now() - last_prune[0] > 86400:
            last_prune[0] = now()
            pruned = db.prune_events(cfg.events_retention_days,
                                     now=int(now()))
            if pruned:
                log.info("retensi events: %s baris lama dihapus", pruned)
            for limiter in limiters.values():
                limiter.prune()
            stale = [k for k, exp in pending_delivery_at.items()
                     if exp < now()]
            for k in stale:
                pending_delivery_at.pop(k, None)
                pending_delivery.discard(k)
                pending_delivery_basis.pop(k, None)
            db.prune_retention(now=int(now()))
            for orphan in pathlib.Path(workdir).glob("backup-*.db"):
                try:
                    if now() - orphan.stat().st_mtime > 86400:
                        orphan.unlink()
                except OSError:
                    log.warning("gagal menghapus backup yatim %s", orphan)
        touch_heartbeat()

    async def cleanup_loop():
        while True:
            try:
                await process_cleanup_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("cleanup loop error, lanjut putaran berikut")
                cleanup_failures[0] += 1
                if cleanup_failures[0] >= 3:
                    cleanup_failures[0] = 0
                    await alarm_owner(
                        "⚠️ Cleanup loop gagal berulang kali; heartbeat "
                        "berhenti diperbarui. Periksa log bot.",
                        key="cleanup-loop")
            else:
                cleanup_failures[0] = 0
            await asyncio.sleep(30)

    async def preflight() -> None:
        """Validasi operasional saat start; gagal jelas, bukan saat user gagal."""
        me = await app.get_me()
        username_cache["username"] = me.username
        username_cache["at"] = now()
        if me.id == cfg.owner_id or me.id in cfg.admin_ids:
            raise RuntimeError(
                "OWNER_ID/ADMINS tidak boleh berisi ID bot itu sendiri.")
        try:
            db_chat = await app.get_chat(cfg.db_channel)
            if getattr(db_chat, "type", None) != ChatType.CHANNEL:
                raise RuntimeError(
                    f"DB_CHANNEL {cfg.db_channel} bukan channel "
                    f"(tipe: {getattr(db_chat, 'type', '?')}). Gudang "
                    "file harus channel privat.")
            if getattr(db_chat, "username", None):
                raise RuntimeError(
                    f"DB_CHANNEL {cfg.db_channel} punya username publik "
                    f"@{db_chat.username} — siapa pun bisa melihat "
                    "gudang file. Jadikan privat / ganti channel.")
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
            try:
                member = await app.get_chat_member(ch, me.id)
                if member.status not in (ChatMemberStatus.ADMINISTRATOR,
                                         ChatMemberStatus.OWNER):
                    problems.append(
                        f"bot bukan admin di channel force-sub {ch} — "
                        "keanggotaan pengguna tidak bisa dicek")
            except Exception as e:
                problems.append(
                    f"keanggotaan bot di channel force-sub {ch} tidak "
                    f"bisa dicek ({e}) — jadikan bot admin di sana")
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
    app._album_tasks = album_tasks
    app._active_album_tasks = active_album_tasks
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
/cancel — batalkan prompt password yang sedang aktif

**Admin**
Kirim/forward file (atau album) ke bot → otomatis dibuatkan link
/menu — menu admin (tombol)
/genlink — reply file: `/genlink --alias nama --expires 7d --max 100 --password rahasia --once --price 50 --category Video --tags anime,hd --public --label teks --force`
  • `--public` wajib agar tampil di katalog; `--category/--tags` hanya metadata
  • `--price` menjual via Stars; `--max` = kuota unduh per pembeli
  • `--password` minimal 6 karakter dan tidak boleh berbentuk perintah bot; 20 tebakan salah/10 menit mengunci link 30 menit
  • admin non-owner hanya mengelola link buatannya sendiri
/links — 10 link terakhir + statistik unduh (admin non-owner: milik sendiri)
/revoke — `/revoke <token|alias|#id>` (link berbayar: akses pembeli ikut tercabut)
/publish · /unpublish — tampilkan / tarik link dari katalog
/extend — `/extend <token|alias|#id> 7d` (link permanen tidak diubah)
/search — cari dari label/alias/kategori/tag/caption (admin non-owner: milik sendiri)
/stats · /users — statistik bot
/ban · /unban — `/ban <user_id>` (admin non-owner: hanya user biasa, dan hanya mencabut ban buatannya sendiri)

**Owner saja**
/batch — `/batch <id_awal> <id_akhir> [opsi sama seperti /genlink]`
/broadcast — reply pesan atau `/broadcast teks` (antrean persisten)
/cancelbroadcast — `/cancelbroadcast <id>`
/resetfsub — `/resetfsub <user_id>` reset assignment force-subscribe
/backup — salinan database + checksum SHA-256
/export — ekspor katalog publik ke CSV
/refund — `/refund <charge_id>` kembalikan Stars + cabut entitlement"""
