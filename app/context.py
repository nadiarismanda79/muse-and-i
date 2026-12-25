"""BotContext: state bersama dan guard terpusat bot.

Menggantikan closure raksasa build_client(): semua state per-client
terlihat eksplisit di sini, handler/service menerima ctx ini.
"""
from __future__ import annotations

import asyncio
import logging

from pyrogram import ContinuePropagation, StopPropagation

from .ratelimit import RateLimiter

log = logging.getLogger("muse-and-i")


class BotContext:
    def __init__(self, app, cfg, db, now, workdir, admin_filter, ui=None):
        self.app = app
        self.cfg = cfg
        self.db = db
        self.now = now
        self.workdir = workdir
        self.admin_filter = admin_filter
        self.ui = ui
        self.limiters = {
            "start": RateLimiter(capacity=8, refill_per_second=0.4),
            "catalog": RateLimiter(capacity=10, refill_per_second=0.5),
            "callback": RateLimiter(capacity=20, refill_per_second=1.0),
            "inline": RateLimiter(capacity=20, refill_per_second=2.0),
            "invoice": RateLimiter(capacity=5, refill_per_second=0.1),
            "help": RateLimiter(capacity=5, refill_per_second=0.2),
            "fsub_refresh": RateLimiter(capacity=3, refill_per_second=1 / 3),
            # Token dikonsumsi sinkron SEBELUM PBKDF2: burst paralel tidak
            # bisa melewati cek jumlah tebakan lalu membakar CPU.
            "password": RateLimiter(capacity=5, refill_per_second=1 / 120),
            # Burst limiter bantuan AI CS: maks. 3 pertanyaan per menit.
            "cs": RateLimiter(capacity=3, refill_per_second=1 / 20),
        }
        # Pending per (user, link): panel link pertama tidak bisa mengirim
        # link kedua, dan sebaliknya.
        self.pending_delivery: set[tuple[int, int]] = set()
        self.pending_delivery_at: dict[tuple[int, int], float] = {}
        self.pending_delivery_basis: dict[tuple[int, int], str] = {}
        # Sesi force-sub (Opsi A in-memory, TTL 30 menit): (basis, skip_ads, expires_at).
        self.pending_fsub: dict[tuple[int, int], tuple[str, bool, float]] = {}
        # Sesi checkout VIP 2 lapis (in-memory, TTL 30 menit): (basis, expires_at).
        self.pending_checkout: dict[tuple[int, int], tuple[str, float]] = {}
        # Throttle notifikasi DM untuk join request VIP yang ditolak (10 menit).
        self.vip_decline_notified: dict[tuple[int, int], float] = {}
        # Sesi chat bantuan AI CS (/tanya): user_id -> {expires_at, history}.
        self.cs_sessions: dict[int, dict] = {}
        self.cs_http_post = None
        # Pending tombol 1-klik "Bagikan ke Channel" (TTL 24 jam).
        self.pending_shares: dict[int, dict] = {}
        # Cache pilihan cover terakhir per kategori (anti-repeat random).
        self.last_cover_used: dict[str, tuple[str, str]] = {}
        # Lock per (link, user): klik konkuren tidak boleh mengirim dobel
        # dengan satu potongan kuota (reservasi kedua berstatus resume).
        self.delivery_locks: dict[tuple[int, int], asyncio.Lock] = {}
        self.delivery_lock_refs: dict[tuple[int, int], int] = {}
        self.broadcast_lock = asyncio.Lock()
        self.upload_lock = asyncio.Lock()
        self.fsub_check_failures: dict[tuple[int, int], int] = {}
        self.notify_counts: dict[int, int] = {}
        self.notify_last: dict[int, float] = {}
        self.broadcast_pause_until = [0.0]
        self.cleanup_failures = [0]
        self.broadcast_failures = [0]
        self.album_buffer: dict[tuple[int, str], list] = {}
        self.album_last_seen: dict = {}
        self.album_tasks: dict[tuple[int, str], asyncio.Task] = {}
        # Task album yang benar-benar masih jalan (termasuk store_album):
        # shutdown menunggu set ini, bukan album_tasks yang sudah di-pop.
        self.active_album_tasks: set[asyncio.Task] = set()
        self.warned_at: dict[str, float] = {}
        self.username_cache: dict[str, object] = {}
        self.handlers: dict[str, object] = {}
        self.mutating_handlers: set[str] = set()
        self.last_prune = [0.0]
        # Diisi build_client/register: hindari circular import
        # delivery <-> payments dan user -> catalog.
        self.send_link_checkout = None
        self.send_link_invoice = None
        self.fulfill_purchase_row = None
        self.show_catalog = None
        self.enforce_user_vip_access = None
        self.show_vip_menu = None
        self.show_viplist = None
        self.show_premium_plans = None
        self.show_start_menu = None
        self.show_history_menu = None

    @property
    def log_target_id(self) -> int:
        return int(self.cfg.log_channel or self.cfg.owner_id)

    # -- pembungkus handler: tidak ada kegagalan senyap -------------------
    async def alarm_owner(self, text: str, key: str | None = None,
                          throttle_seconds: float = 3600):
        if key:
            last = self.warned_at.get(key, 0)
            if self.now() - last < throttle_seconds:
                return
            self.warned_at[key] = self.now()
        target = self.log_target_id
        try:
            await self.app.send_message(target, text)
        except Exception:
            if self.cfg.log_channel and target != self.cfg.owner_id:
                log.warning(
                    "gagal mengirim log ke LOG_CHANNEL %s, fallback ke owner",
                    self.cfg.log_channel)
                try:
                    await self.app.send_message(self.cfg.owner_id, text)
                    return
                except Exception:
                    pass
            log.exception("gagal mengirim alarm ke owner")

    def on_message(self, filter_, group=0, mutating=False):
        def decorator(func):
            self.handlers[func.__name__] = func
            if mutating:
                self.mutating_handlers.add(func.__name__)

            async def wrapped(client, msg):
                if mutating:
                    chat_id = getattr(getattr(msg, "chat", None), "id", None)
                    if chat_id is not None and getattr(msg, "id", None) \
                            is not None and not self.db.claim_update(
                                f"m:{chat_id}:{msg.id}:{func.__name__}",
                                now=int(self.now())):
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
                            "Terjadi gangguan sementara. Silakan coba lagi, "
                            "tim admin telah diberi tahu.")
                    except Exception:
                        log.exception("gagal membalas pesan error")
                    await self.alarm_owner(
                        f"🚨 Handler `{func.__name__}` error; cek log bot.",
                        key=f"handler:{func.__name__}")
            self.app.on_message(filter_, group=group)(wrapped)
            return func
        return decorator

    def on_callback(self, filter_, mutating=False):
        def decorator(func):
            self.handlers[func.__name__] = func
            if mutating:
                self.mutating_handlers.add(func.__name__)

            async def wrapped(client, query):
                if mutating and getattr(query, "id", None):
                    if not self.db.claim_update(
                            f"c:{query.id}:{func.__name__}",
                            now=int(self.now())):
                        raise StopPropagation
                try:
                    await func(client, query)
                except (ContinuePropagation, StopPropagation):
                    raise
                except Exception:
                    log.exception("callback %s gagal", func.__name__)
                    try:
                        await query.answer(
                            "Terjadi gangguan sementara. Silakan coba lagi.",
                            show_alert=True)
                    except Exception:
                        log.exception("gagal menjawab callback error")
                    await self.alarm_owner(
                        f"🚨 Callback `{func.__name__}` error; cek log bot.",
                        key=f"handler:{func.__name__}")
            self.app.on_callback_query(filter_)(wrapped)
            return func
        return decorator

    # -- guard terpusat -----------------------------------------------------
    def touch(self, user, started=True):
        if user is not None:
            self.db.upsert_user(user.id, getattr(user, "username", None),
                           getattr(user, "first_name", None),
                           started=started)
            from .services.clean_chat import bump_idle_timer
            bump_idle_timer(self, user.id)

    def can_manage_link(self, user_id: int, link) -> bool:
        """Owner bebas; admin non-owner hanya link buatannya sendiri."""
        return user_id == self.cfg.owner_id or (
            link is not None and link["created_by"] == user_id)

    async def bot_username(self) -> str:
        cached_at = self.username_cache.get("at", 0)
        if "username" not in self.username_cache \
                or self.now() - cached_at > 3600:
            me = await self.app.get_me()
            self.username_cache["username"] = me.username
            self.username_cache["at"] = self.now()
        return self.username_cache["username"]

    def is_admin(self, user_id: int) -> bool:
        return user_id in self.cfg.admin_ids and not self.db.is_banned(user_id)

    async def require_admin(self, msg) -> bool:
        if msg.from_user.id not in self.cfg.admin_ids:
            return False
        if self.db.is_banned(msg.from_user.id):
            await msg.reply("🚫 Akses adminmu dicabut (akun diban).")
            return False
        return True

    async def require_owner(self, msg) -> bool:
        if not await self.require_admin(msg):
            return False
        if msg.from_user.id != self.cfg.owner_id:
            await msg.reply("🔒 Perintah ini khusus owner bot.")
            return False
        return True

    async def rate_ok(self, msg, action: str) -> bool:
        if self.limiters[action].allow(msg.from_user.id, action=action):
            return True
        await msg.reply("Terlalu cepat. Tunggu sebentar lalu coba lagi.")
        return False

    async def deep_link(self, token: str) -> str:
        return f"https://t.me/{await self.bot_username()}?start={token}"

    def is_premium(self, user_id: int) -> bool:
        return user_id in self.cfg.admin_ids or self.db.is_premium(user_id, now=int(self.now()))
