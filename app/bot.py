"""Telegram file-sharing bot (Pyrofork / MTProto).

Facade dan perakitan: build_client() membuat BotContext lalu
mendaftarkan handler per domain. Logika ada di app.services,
app.handlers, dan app.workers; gerbang otorisasi tunggal tetap
authorize/open_link di app.services.delivery.
"""
from __future__ import annotations

import pathlib
import time
from functools import partial

from pyrogram import Client, filters

from .config import Config
from .context import BotContext
from .db import DB
from .handlers import admin as admin_handlers
from .handlers import catalog as catalog_handlers
from .handlers import history as history_handlers
from .handlers import links as links_handlers
from .handlers import promo as promo_handlers
from .handlers import support as support_handlers
from .handlers import user as user_handlers
from .handlers import vip as vip_handlers
from .parsing import (ADMIN_COMMANDS, ADMIN_HELP_TEXT, ALL_COMMANDS,
                      CARD_SEP, HELP_TEXT, USER_HELP_TEXT, access_buttons,
                      format_recent_links, format_search_results, format_stats,
                      help_text_for, is_video, md_escape, media_info,
                      parse_options, split_command_args)
from .rich_ui import RichUI
from .services import clean_chat, delivery, payments
from .services import vip as vip_service
from .services.forcesub import force_sub_ok
from .workers import broadcast as broadcast_worker_module
from .workers import maintenance

__all__ = ["build_client", "parse_options", "split_command_args", "md_escape",
           "is_video", "access_buttons", "media_info", "ALL_COMMANDS",
           "ADMIN_COMMANDS", "HELP_TEXT", "USER_HELP_TEXT",
           "ADMIN_HELP_TEXT", "help_text_for"]


def build_client(cfg: Config, client_factory=None, db: DB | None = None,
                 clock=None) -> Client:
    db = db or DB(cfg.database_path,
                  force_sub_lock_days=cfg.force_sub_lock_days)
    now = clock or time.time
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
    ui = RichUI(cfg.bot_token, enabled=(client_factory is None))
    ctx = BotContext(app, cfg, db, now, workdir,
                     filters.user(list(cfg.admin_ids)), ui=ui)
    ui.on_sent = partial(clean_chat.on_ui_message_sent, ctx)
    app._ui = ui
    app._ctx = ctx
    # Referensi silang lewat ctx: delivery tidak mengimpor payments
    # (payments mengimpor open_link dari delivery).
    ctx.send_link_checkout = partial(payments.send_link_checkout, ctx)
    ctx.send_link_invoice = partial(payments.send_link_invoice, ctx)
    ctx.fulfill_purchase_row = partial(payments.fulfill_purchase_row, ctx)
    ctx.enforce_user_vip_access = partial(
        vip_service.enforce_user_vip_access, ctx)
    ctx.show_premium_plans = partial(payments.show_premium_plans, ctx)
    app._db = db
    app._handlers = ctx.handlers
    app._mutating_handlers = ctx.mutating_handlers
    # Urutan registrasi: semua handler command spesifik sebelum
    # admin_upload (catch-all, terakhir di links.register);
    # password_reply tetap group=-1 di user.register.
    payments.register(ctx)
    catalog_handlers.register(ctx)
    vip_handlers.register(ctx)
    admin_handlers.register(ctx)
    user_handlers.register(ctx)
    support_handlers.register(ctx)
    promo_handlers.register(ctx)
    history_handlers.register(ctx)
    broadcast_worker_module.register(ctx)
    links_handlers.register(ctx)
    app._cleanup_loop = partial(maintenance.cleanup_loop, ctx)
    app._broadcast_worker = partial(
        broadcast_worker_module.broadcast_worker, ctx)
    app._process_broadcast_batch = partial(
        broadcast_worker_module.process_broadcast_batch, ctx)
    app._process_cleanup_once = partial(
        maintenance.process_cleanup_once, ctx)
    app._preflight = partial(maintenance.preflight, ctx)
    app._touch_heartbeat = partial(maintenance.touch_heartbeat, ctx)
    app._album_tasks = ctx.album_tasks
    app._active_album_tasks = ctx.active_album_tasks
    app._open_link = partial(delivery.open_link, ctx)
    app._authorize = partial(delivery.authorize, ctx)
    app._force_sub_ok = partial(force_sub_ok, ctx)
    app._process_vip_maintenance = partial(
        vip_service.process_vip_maintenance, ctx)
    return app
