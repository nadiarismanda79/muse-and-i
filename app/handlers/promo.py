"""Handler manajemen cover promo (/coveradd, /coverlist, /coverdel)
dan tombol 1-klik bagikan ke channel promo (share_link:<id>).
"""
from __future__ import annotations

import logging
import pathlib
import urllib.parse

from pyrogram import filters
from pyrogram.types import Message

from ..config import is_gdrive_viewer_url
from ..parsing import split_command_args
from ..rich_ui import RichButton, build_rich_doc, build_rich_table
from ..services.promo import (build_promo_caption, can_auto_share,
                              decode_cover, format_share_result,
                              scan_local_images, share_link_to_channels)
from ..storage.promo import normalize_promo_category

log = logging.getLogger("muse-and-i")


def _validate_cover_url(url: str) -> str | None:
    if any(c.isspace() for c in url):
        return "URL tidak boleh mengandung spasi."
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return "URL harus berawalan https:// atau http://."
    if is_gdrive_viewer_url(url):
        return (
            "URL Google Drive tidak didukung karena berupa halaman HTML, "
            "bukan file gambar langsung. Gunakan /coveradd sambil reply foto, "
            "folder ./images/, Cloudflare Pages (pages.dev), atau GitHub Raw."
        )
    return None


def _base_link_buttons() -> list[list[RichButton]]:
    return [[
        RichButton("Statistik", callback_data="menu:stats"),
        RichButton("Link Terakhir", callback_data="menu:links"),
    ]]


def register(ctx):
    @ctx.on_message(
        filters.command("coveradd") & filters.private & ctx.admin_filter,
        mutating=True)
    async def coveradd(_, msg: Message):
        if not await ctx.require_owner(msg):
            return
        try:
            args = split_command_args(msg)
        except ValueError as e:
            await msg.reply(f"{e}")
            return

        # Cek foto langsung pada pesan ini atau pesan yang di-reply.
        photo_msg = None
        if getattr(msg, "photo", None) is not None:
            photo_msg = msg
        elif getattr(msg, "reply_to_message", None) is not None \
                and getattr(msg.reply_to_message, "photo", None) is not None:
            photo_msg = msg.reply_to_message

        if photo_msg is not None:
            category = normalize_promo_category(args[0] if args else "default")
            fid = str(photo_msg.photo.file_id)
            fuid = getattr(photo_msg.photo, "file_unique_id", None)
            cid, is_new = ctx.db.add_promo_image(
                category, "file_id", fid, msg.from_user.id,
                file_unique_id=fuid, now=int(ctx.now()))
            status = "ditambahkan" if is_new else "sudah terdaftar"
            await msg.reply(
                f"Cover #{cid} ({category}) {status} ke database.")
            return

        # Cek input URL: /coveradd <url> atau /coveradd <kategori> <url>
        if len(args) == 1 and args[0].startswith(("http://", "https://")):
            category, url = "default", args[0].strip()
        elif len(args) >= 2 and args[1].startswith(("http://", "https://")):
            category, url = normalize_promo_category(args[0]), args[1].strip()
        else:
            await msg.reply(
                "Cara pakai:\n"
                "- Reply foto dengan `/coveradd [kategori]`\n"
                "- Kirim foto dengan caption `/coveradd [kategori]`\n"
                "- Atau `/coveradd [kategori] https://contoh.pages.dev/cover.jpg`"
            )
            return

        err = _validate_cover_url(url)
        if err:
            await msg.reply(err)
            return
        cid, is_new = ctx.db.add_promo_image(
            category, "url", url, msg.from_user.id, now=int(ctx.now()))
        status = "ditambahkan" if is_new else "sudah terdaftar"
        await msg.reply(f"Cover URL #{cid} ({category}) {status} ke database.")

    @ctx.on_message(
        filters.command("coverlist") & filters.private & ctx.admin_filter)
    async def coverlist(_, msg: Message):
        if not await ctx.require_owner(msg):
            return
        db_rows = ctx.db.list_promo_images(active_only=True)
        local_default = len(scan_local_images(ctx.cfg.promo_images_dir, "default"))
        local_sub_counts: dict[str, int] = {}
        root = pathlib.Path(ctx.cfg.promo_images_dir)
        if root.is_dir():
            for child in sorted(root.iterdir()):
                if child.is_dir() and child.name.lower() != "default":
                    cnt = len(scan_local_images(
                        ctx.cfg.promo_images_dir, child.name))
                    if cnt:
                        local_sub_counts[child.name.lower()] = cnt
        env_url_count = len(ctx.cfg.promo_image_urls)

        rows: list[list[str]] = []
        for r in db_rows[:25]:
            src_label = "Foto DB" if r["source_type"] == "file_id" else "URL DB"
            rows.append([f"#{r['id']}", r["category"], src_label])

        summary_lines = [
            f"Database (/coveradd): {len(db_rows)} cover",
            f"Folder lokal default: {local_default} file",
        ]
        if local_sub_counts:
            cats = ", ".join(f"{k} ({v})" for k, v in local_sub_counts.items())
            summary_lines.append(f"Subfolder kategori: {cats}")
        summary_lines.append(f"URL .env: {env_url_count} URL")
        summary_text = "\n".join(summary_lines)

        if not rows:
            html_doc = build_rich_doc(
                title="Daftar Cover Promo",
                intro="Belum ada cover di database (/coveradd).",
                footer=summary_text)
            await ctx.ui.send_rich(
                msg, html_doc,
                f"Daftar Cover Promo\n\n{summary_text}")
            return

        html_doc = build_rich_doc(
            title="Daftar Cover Promo",
            intro=summary_text,
            table_html=build_rich_table(["ID", "Kategori", "Sumber"], rows),
            footer="Hapus cover DB dengan /coverdel <id>.")
        fallback = (
            "Daftar Cover Promo\n\n"
            + "\n".join(f"#{r['id']} · {r['category']} · {r['source_type']}"
                        for r in db_rows[:25])
            + f"\n\n{summary_text}"
        )
        await ctx.ui.send_rich(msg, html_doc, fallback)

    @ctx.on_message(
        filters.command("coverdel") & filters.private & ctx.admin_filter,
        mutating=True)
    async def coverdel(_, msg: Message):
        if not await ctx.require_owner(msg):
            return
        if len(msg.command) < 2 or not msg.command[1].isdigit():
            await msg.reply("Pakai: `/coverdel <id>` (lihat ID di /coverlist)")
            return
        deleted = ctx.db.delete_promo_image(int(msg.command[1]))
        await msg.reply(
            f"Cover #{msg.command[1]} dihapus."
            if deleted else "ID cover tidak ditemukan.")

    @ctx.on_callback(filters.regex(r"^share_link:\d+$"), mutating=True)
    async def share_link_button(_, query):
        user = query.from_user
        if not can_auto_share(ctx, user.id):
            await query.answer(
                "Hanya owner (atau admin yang diizinkan) yang bisa membagikan "
                "ke channel promo.",
                show_alert=True)
            return
        link_id = int(query.data.split(":", 1)[1])
        link = ctx.db.get_link_by_id(link_id)
        if not link or link["revoked"]:
            await query.answer("Link tidak ditemukan atau sudah dicabut.",
                               show_alert=True)
            return
        if not ctx.can_manage_link(user.id, link):
            await query.answer("Kamu tidak punya izin untuk link ini.",
                               show_alert=True)
            return
        if link["expires_at"] and link["expires_at"] <= ctx.now():
            await query.answer("Link sudah kedaluwarsa.", show_alert=True)
            return

        pending = ctx.pending_shares.get(link_id)
        if (pending and pending.get("shared")) \
                or ctx.db.get_link_shares(link_id):
            await query.answer("Link ini sudah pernah dibagikan.",
                               show_alert=True)
            return

        if pending:
            url = pending["url"]
            html_cap = pending["html_caption"]
            plain_cap = pending["plain_caption"]
            cover = pending["cover"]
            bot_username = pending["bot_username"]
        elif link["alias"]:
            bot_username = await ctx.bot_username()
            url = f"https://t.me/{bot_username}?start={link['alias']}"
            items = ctx.db.link_items(link_id)
            rem_ttl = (max(1, int(link["expires_at"]) - int(ctx.now()))
                       if link["expires_at"] else None)
            html_cap, plain_cap = build_promo_caption(
                ctx, body=link["label"], items_count=len(items), ttl=rem_ttl,
                price_stars=link["price_stars"], category=link["category"],
                tags=link["tags"])
            cover = decode_cover(link["cover_source"])
        else:
            await query.answer(
                "Sesi share sudah kedaluwarsa (bot restart). "
                "Silakan forward kartu promo di bawah secara manual.",
                show_alert=True)
            return

        res = await share_link_to_channels(
            ctx, link_id, url, html_cap, plain_cap, cover,
            shared_by=user.id, bot_username=bot_username)
        if res["sent"]:
            if pending:
                pending["shared"] = True
            from ..rich_ui import to_pyro_markup
            try:
                await query.message.edit_reply_markup(
                    reply_markup=to_pyro_markup(_base_link_buttons()))
            except Exception:
                pass
        summary = format_share_result(res)
        await query.answer(summary[:200], show_alert=not bool(res["sent"]))
        await query.message.reply(summary)
