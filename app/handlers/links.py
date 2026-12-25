"""Handler pembuatan dan pengelolaan link oleh admin.

Upload admin (catch-all) didaftarkan TERAKHIR di register ini,
setelah semua handler command spesifik.
"""
from __future__ import annotations

import asyncio
import io
import logging

from pyrogram import filters
from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message

from ..parsing import ALL_COMMANDS, is_video, md_escape, media_info, parse_options, split_command_args
from ..tokens import format_duration, hash_password, hash_token, new_token, parse_duration

log = logging.getLogger("muse-and-i")


def register(ctx):
    # -- membuat link ---------------------------------------------------------
    def validate_opts(opts):
        if opts.get("alias"):
            if ctx.db.alias_taken(opts["alias"]):
                raise ValueError(
                    f"Alias `{opts['alias']}` sudah dipakai, pilih "
                    "yang lain.")
            if ctx.db.alias_shadows_token(opts["alias"]):
                raise ValueError(
                    "Alias itu sama dengan token link yang sudah ada; "
                    "pilih alias lain.")
        if opts.get("expires"):
            parse_duration(opts["expires"])

    async def make_link(msg, items, opts, video: bool = False):
        validate_opts(opts)
        username = await ctx.bot_username()  # sebelum copy/create apa pun
        alias = opts.get("alias")
        token = new_token()
        if opts["expires"]:
            ttl = parse_duration(opts["expires"])
        elif video:
            ttl = ctx.cfg.video_link_ttl
        else:
            ttl = ctx.cfg.default_link_ttl
        expires_at = int(ctx.now()) + ttl if ttl else None
        password_hash = None
        if opts["password"]:
            password_hash = await asyncio.to_thread(
                hash_password, opts["password"])
        link_id = ctx.db.create_link(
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
                await ctx.alarm_owner(
                    f"🚨 Link #{link_id} berhasil dibuat tetapi balasan "
                    f"ke admin gagal terkirim. URL: {url}")
        if ctx.cfg.qr_enabled:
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
        if not ctx.can_manage_link(msg.from_user.id, existing):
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
        await ctx.bot_username()
        async with ctx.upload_lock:
            unique, caption = media_info(source)
            if unique and not opts["force"]:
                existing = ctx.db.find_by_file_unique_id(
                    unique, now=int(ctx.now()))
                if existing:
                    await duplicate_reply(msg, existing)
                    return
            copied = await source.copy(ctx.cfg.db_channel)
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
                    await ctx.app.delete_messages(ctx.cfg.db_channel, copied.id)
                except Exception:
                    log.exception("gagal menghapus salinan yatim %s",
                                  copied.id)
                raise

    async def store_album(msg, sources) -> None:
        opts = parse_options([])
        await ctx.bot_username()
        async with ctx.upload_lock:
            items, video = [], False
            for source in sources:
                unique, _ = media_info(source)
                if unique:
                    existing = ctx.db.find_by_file_unique_id(
                        unique, now=int(ctx.now()))
                    if existing:
                        await duplicate_reply(msg, existing)
                        return
            copied_ids = []
            try:
                for source in sources:
                    copied = await source.copy(ctx.cfg.db_channel)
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
                        await ctx.app.delete_messages(ctx.cfg.db_channel, mid)
                    except Exception:
                        log.exception("gagal menghapus salinan album %s",
                                      mid)
                raise

    # -- admin: membuat link --------------------------------------------------------
    @ctx.on_message(filters.command("genlink") & filters.private & ctx.admin_filter,
                mutating=True)
    async def genlink(_, msg: Message):
        if not await ctx.require_admin(msg):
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

    @ctx.on_message(filters.command("batch") & filters.private & ctx.admin_filter,
                mutating=True)
    async def batch(_, msg: Message):
        # Owner saja: /batch membaca rentang ID apa pun di DB channel,
        # dan tidak ada metadata pemilik per item — admin non-owner
        # bisa membungkus file admin lain jadi link gratis publik.
        if not await ctx.require_owner(msg):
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
            async for m in ctx.app.get_chat_history(
                    ctx.cfg.db_channel, limit=last - first + 1,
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

    def resolve_link(text: str):
        """Terima token, alias, ID (#123 / 123), atau URL t.me/bot?start=..."""
        text = (text or "").strip()
        if "start=" in text:
            text = text.split("start=", 1)[1].split("&")[0]
        if text.startswith("#"):
            text = text[1:]
        # Token persis sebelum alias NOCASE (anti-bajak beda kapital).
        link = ctx.db.get_link(hash_token(text)) or ctx.db.get_link_by_alias(text)
        if not link and text.isdigit() and int(text) <= 2**63 - 1:
            link = ctx.db.get_link_by_id(int(text))
        return link

    # -- admin: mengelola -------------------------------------------------------------
    @ctx.on_message(filters.command("links") & filters.private & ctx.admin_filter)
    async def links(_, msg: Message):
        if not await ctx.require_admin(msg):
            return
        rows = ctx.db.recent_links(
            10, created_by=None if msg.from_user.id == ctx.cfg.owner_id
            else msg.from_user.id)
        if not rows:
            await msg.reply("Belum ada link.")
            return
        lines = ["🔗 **10 link terakhir**"
                 + ("" if msg.from_user.id == ctx.cfg.owner_id
                    else " (milikmu)")]
        for r in rows:
            state = "dicabut" if r["revoked"] else (
                "kedaluwarsa" if r["expires_at"] and r["expires_at"] < ctx.now()
                else "aktif")
            lines.append(
                f"#{r['id']} • {r['items']} file • ⬇️ {r['downloads']}x "
                f"({r['unique_users']} user) • {state}"
                + (f" • alias `{md_escape(r['alias'])}`" if r["alias"] else "")
                + (f" • {md_escape(r['label'])}" if r["label"] else "")
                + (" • 🌐 katalog" if r["public"] else ""))
        await msg.reply("\n".join(lines))

    @ctx.on_message(filters.command("revoke") & filters.private & ctx.admin_filter,
                mutating=True)
    async def revoke(_, msg: Message):
        if not await ctx.require_admin(msg):
            return
        link = resolve_link(msg.command[1]) if len(msg.command) > 1 else None
        if link and not ctx.can_manage_link(msg.from_user.id, link):
            await msg.reply(
                "⛔ Admin non-owner hanya mengelola link buatannya "
                "sendiri.")
            return
        changed, buyers = (ctx.db.revoke_cascade(link["id"])
                           if link else (False, []))
        if changed and buyers:
            await msg.reply(
                f"✅ Link dicabut. Link pribadi {len(buyers)} pembeli "
                "ikut tercabut.")
            await ctx.alarm_owner(
                f"🗑️ Link berbayar #{link['id']} dicabut; akses "
                f"{len(buyers)} pembeli ikut tercabut: "
                + ", ".join(str(b) for b in buyers)
                + ". Pertimbangkan refund via /refund.")
        else:
            await msg.reply("✅ Link dicabut." if changed
                            else "Link tidak ditemukan/sudah dicabut.")

    @ctx.on_message(filters.command(["publish", "unpublish"])
                & filters.private & ctx.admin_filter, mutating=True)
    async def publish_cmd(_, msg: Message):
        if not await ctx.require_admin(msg):
            return
        link = resolve_link(msg.command[1]) if len(msg.command) > 1 else None
        if not link:
            await msg.reply(
                f"Pakai: `/{msg.command[0]} <token|alias|#id>`")
            return
        if not ctx.can_manage_link(msg.from_user.id, link):
            await msg.reply(
                "⛔ Admin non-owner hanya mengelola link buatannya "
                "sendiri.")
            return
        public = msg.command[0] == "publish"
        if ctx.db.set_public(link["id"], public):
            await msg.reply(
                "🌐 Link sekarang TAMPIL di katalog." if public
                else "🙈 Link ditarik dari katalog (link tetap bekerja "
                     "untuk yang punya token/alias-nya).")
        else:
            await msg.reply("Link pribadi pembeli tidak bisa dipublikasikan.")

    @ctx.on_message(filters.command("extend") & filters.private & ctx.admin_filter,
                mutating=True)
    async def extend(_, msg: Message):
        if not await ctx.require_admin(msg):
            return
        if len(msg.command) < 3:
            await msg.reply("Pakai: `/extend <token|alias|#id> <durasi>` "
                            "contoh `/extend abc 7d`")
            return
        link = resolve_link(msg.command[1])
        if not link:
            await msg.reply("Link tidak ditemukan.")
            return
        if not ctx.can_manage_link(msg.from_user.id, link):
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
        result = ctx.db.extend_by_id(link["id"], seconds, now=int(ctx.now()))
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

    @ctx.on_message(filters.command("search") & filters.private & ctx.admin_filter)
    async def search(_, msg: Message):
        if not await ctx.require_admin(msg):
            return
        if len(msg.command) < 2:
            await msg.reply("Pakai: `/search kata_kunci`")
            return
        rows = ctx.db.search(
            " ".join(msg.command[1:]),
            created_by=None if msg.from_user.id == ctx.cfg.owner_id
            else msg.from_user.id)
        if not rows:
            await msg.reply("Tidak ditemukan.")
            return
        lines = []
        for r in rows:
            state = "dicabut" if r["revoked"] else (
                "kedaluwarsa" if r["expires_at"] and r["expires_at"] < ctx.now()
                else "aktif")
            name = r["alias"] or r["label"] or r["caption"] or "-"
            lines.append(
                f"#{r['id']} • ⬇️ {r['downloads']}x • {state} • "
                f"{md_escape(str(name)[:80])}")
        await msg.reply("\n".join(lines))

    @ctx.on_message(filters.private & ctx.admin_filter
                & ~filters.command(ALL_COMMANDS), mutating=True)
    async def admin_upload(_, msg: Message):
        if not await ctx.require_admin(msg):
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
            ctx.album_buffer.setdefault(key, []).append(msg)
            ctx.album_last_seen[key] = ctx.now()
            if key not in ctx.album_tasks:
                async def flush_album(key=key, first_msg=msg):
                    started = ctx.now()
                    while True:
                        quiet_for = ctx.now() - ctx.album_last_seen.get(key, started)
                        if quiet_for >= 2 or ctx.now() - started >= 10:
                            break
                        await asyncio.sleep(min(0.25, 2 - quiet_for))
                    ctx.album_last_seen.pop(key, None)
                    sources = ctx.album_buffer.pop(key, [])
                    ctx.album_tasks.pop(key, None)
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
                ctx.album_tasks[key] = task
                ctx.active_album_tasks.add(task)
                task.add_done_callback(ctx.active_album_tasks.discard)
            return
        try:
            await store_and_link(msg, msg, parse_options([]))
        except Exception:
            log.exception("admin_upload gagal")
            await msg.reply("❌ Gagal membuat link. Pastikan bot admin di "
                            "database channel, lalu coba lagi.")

