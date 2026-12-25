"""Handler katalog publik dan inline search.

Hanya link public=1 eksplisit yang tampil; membuka item katalog
tetap lewat gerbang authorize/open_link yang sama.
"""
from __future__ import annotations

import hashlib
import logging

from pyrogram import filters
from pyrogram.handlers import InlineQueryHandler
from pyrogram.types import (InlineKeyboardButton, InlineKeyboardMarkup,
                            InlineQueryResultArticle, InputTextMessageContent,
                            Message)

from ..parsing import CARD_SEP, CATALOG_PAGE_SIZE, PAGE_SIZE, md_escape
from ..rich_ui import RichButton, esc
from ..services.delivery import open_link

log = logging.getLogger("muse-and-i")


def register(ctx):
    # -- Katalog ---------------------------------------------------------------
    def catalog_title(row) -> str:
        name = row["label"] or row["alias"] or f"File #{row['id']}"
        price = f"⭐{row['price_stars']}" if row["price_stars"] else "🆓"
        return f"{price} {name}"[:60]

    def category_key(name: str) -> str:
        return hashlib.sha1(name.lower().encode()).hexdigest()[:16]

    async def show_catalog(msg, page: int = 0,
                           user_id: int | None = None,
                           edit: bool = False) -> None:
        cats = ctx.db.catalog_categories(now=int(ctx.now()))
        if not cats:
            uid = (user_id if user_id is not None
                   else getattr(getattr(msg, "from_user", None), "id", None))
            back = [[RichButton("Menu Utama", callback_data="menu_home")]]
            if uid is not None and ctx.is_admin(uid):
                fallback = (
                    f"**Katalog Konten**\n{CARD_SEP}\n"
                    "Katalog masih kosong.\n"
                    f"{CARD_SEP}\n"
                    "Admin: buat link publik dengan "
                    "`/genlink --public --category Video --tags anime,hd` "
                    "(--public wajib; kategori/tag hanya metadata).")
                html_txt = (
                    "<b>Katalog Konten</b>\n"
                    f"{CARD_SEP}\n"
                    "Katalog masih kosong.\n"
                    f"{CARD_SEP}\n"
                    "Admin: buat link publik dengan "
                    "<code>/genlink --public --category Video --tags anime,hd</code>.")
            else:
                fallback = (
                    f"**Katalog Konten**\n{CARD_SEP}\n"
                    "Belum ada koleksi tersedia saat ini.\n"
                    f"{CARD_SEP}\n"
                    "Silakan periksa kembali nanti.")
                html_txt = (
                    "<b>Katalog Konten</b>\n"
                    f"{CARD_SEP}\n"
                    "Belum ada koleksi tersedia saat ini.\n"
                    f"{CARD_SEP}\n"
                    "Silakan periksa kembali nanti.")
            await ctx.ui.send_styled(
                msg, html_txt, fallback, buttons=back, edit=edit)
            return
        total_pages = max(1, (len(cats) + PAGE_SIZE - 1) // PAGE_SIZE)
        page = min(max(page, 0), total_pages - 1)
        chunk = cats[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]
        buttons: list[list[RichButton]] = []
        row: list[RichButton] = []
        for c in chunk:
            label = f"{c['name']} ({c['n']})"
            btn = RichButton(
                label,
                callback_data=(
                    f"cat:{category_key(c['name'] + chr(1) + str(c['general']))}:0"
                ))
            if len(label) <= 18:
                row.append(btn)
                if len(row) == 2:
                    buttons.append(row)
                    row = []
            else:
                if row:
                    buttons.append(row)
                    row = []
                buttons.append([btn])
        if row:
            buttons.append(row)
        buttons.append([RichButton("Terlaris", callback_data="cat:*:0",
                                   style="primary")])
        nav: list[RichButton] = []
        if page > 0:
            nav.append(RichButton("Sebelumnya",
                                  callback_data=f"cats:{page - 1}"))
        if page + 1 < total_pages:
            nav.append(RichButton("Berikutnya",
                                  callback_data=f"cats:{page + 1}"))
        if nav:
            buttons.append(nav)
        buttons.append([RichButton("Menu Utama", callback_data="menu_home")])
        username = await ctx.bot_username()
        fallback = (
            f"**Katalog Konten**\n{CARD_SEP}\n"
            "Pilih kategori di bawah untuk menjelajahi koleksi.\n"
            f"{CARD_SEP}\n"
            f"Atau cari cepat dari chat mana pun: `@{username} kata_kunci`")
        html_txt = (
            "<b>Katalog Konten</b>\n"
            f"{CARD_SEP}\n"
            "Pilih kategori di bawah untuk menjelajahi koleksi.\n"
            f"{CARD_SEP}\n"
            f"Atau cari cepat dari chat mana pun: <code>@{esc(username)} kata_kunci</code>")
        await ctx.ui.send_styled(
            msg, html_txt, fallback, buttons=buttons, edit=edit)

    @ctx.on_message(filters.command(["catalog", "katalog"]) & filters.private)
    async def catalog_cmd(_, msg: Message):
        ctx.touch(msg.from_user)
        if ctx.db.is_banned(msg.from_user.id):
            return
        if not await ctx.rate_ok(msg, "catalog"):
            return
        await show_catalog(msg, user_id=msg.from_user.id)

    @ctx.on_callback(filters.regex(r"^cats:\d+$"))
    async def catalog_categories_page(_, query):
        await query.answer()
        ctx.touch(query.from_user, started=False)
        if ctx.db.is_banned(query.from_user.id):
            return
        if not ctx.limiters["callback"].allow(query.from_user.id,
                                          action="callback"):
            return
        await show_catalog(query.message, page=int(query.data.split(":")[1]),
                           user_id=query.from_user.id, edit=True)

    @ctx.on_callback(filters.regex(r"^cat:"))
    async def catalog_category(_, query):
        await query.answer()
        ctx.touch(query.from_user, started=False)
        if ctx.db.is_banned(query.from_user.id):
            return
        if not ctx.limiters["callback"].allow(query.from_user.id,
                                          action="callback"):
            await query.message.reply(
                "Terlalu cepat. Tunggu sebentar lalu coba lagi.")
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
                (c for c in ctx.db.catalog_categories(now=int(ctx.now()))
                 if category_key(c["name"] + chr(1) + str(c["general"]))
                 == key), None)
            if match is None:
                await query.message.reply("Kategori tidak ditemukan.")
                return
            name, general = match["name"], bool(match["general"])
            title = name
        total = ctx.db.catalog_count(category=name, now=int(ctx.now()),
                                 general=general)
        total_pages = max(1, (total + CATALOG_PAGE_SIZE - 1)
                          // CATALOG_PAGE_SIZE)
        page = min(max(page, 0), total_pages - 1)
        rows = ctx.db.catalog_links(category=name, limit=CATALOG_PAGE_SIZE,
                                offset=page * CATALOG_PAGE_SIZE,
                                now=int(ctx.now()), general=general)
        if not rows:
            await query.message.reply("Kategori ini belum memiliki konten.")
            return
        buttons = [[RichButton(
            catalog_title(r), callback_data=f"open:{r['id']}")] for r in rows]
        nav: list[RichButton] = []
        if page > 0:
            nav.append(RichButton(
                "Sebelumnya", callback_data=f"cat:{key}:{page - 1}"))
        if page + 1 < total_pages:
            nav.append(RichButton(
                "Berikutnya", callback_data=f"cat:{key}:{page + 1}"))
        if nav:
            buttons.append(nav)
        buttons.append([RichButton("Kembali ke Katalog",
                                   callback_data="open_catalog")])
        fallback = (
            f"**{md_escape(title)}** · Hal {page + 1}/{total_pages}\n"
            f"{CARD_SEP}\n"
            "Pilih konten yang ingin kamu buka di bawah ini.")
        html_txt = (
            f"<b>{esc(title)}</b> · Hal {page + 1}/{total_pages}\n"
            f"{CARD_SEP}\n"
            "Pilih konten yang ingin kamu buka di bawah ini.")
        await ctx.ui.send_styled(
            query.message, html_txt, fallback, buttons=buttons, edit=True)

    @ctx.on_callback(filters.regex(r"^open:\d+$"))
    async def catalog_open(_, query):
        await query.answer()
        ctx.touch(query.from_user, started=False)
        if ctx.db.is_banned(query.from_user.id):
            return
        if not ctx.limiters["callback"].allow(query.from_user.id,
                                          action="callback"):
            await query.message.reply(
                "Terlalu cepat. Tunggu sebentar lalu coba lagi.")
            return
        link = ctx.db.get_link_by_id(int(query.data[5:]))
        # Basis katalog: authorize menolak link yang tidak public/eligible,
        # jadi callback palsu open:<id link rahasia> tidak membuka apa pun.
        await open_link(ctx, query.message, link, query.from_user, basis="catalog")

    async def inline_search(_, query):
        ctx.touch(query.from_user, started=False)
        if ctx.db.is_banned(query.from_user.id):
            await query.answer([], cache_time=5, is_personal=True)
            return
        if not ctx.limiters["inline"].allow(query.from_user.id, action="inline"):
            await query.answer([], cache_time=5, is_personal=True)
            return
        keyword = (query.query or "").strip()
        rows = ctx.db.catalog_links(keyword=keyword or None, limit=20,
                                now=int(ctx.now()))
        username = await ctx.bot_username()
        results = []
        for r in rows:
            name = r["label"] or r["alias"] or f"File #{r['id']}"
            start_param = r["alias"] or f"catalog_{r['id']}"
            url = f"https://t.me/{username}?start={start_param}"
            desc = " · ".join(x for x in [
                r["category"],
                (f"#{r['tags'].replace(',', ' #')}" if r["tags"] else None),
                (f"{r['price_stars']} Stars" if r["price_stars"] else "Gratis"),
                f"⬇️ {r['downloads']}x"] if x)
            results.append(InlineQueryResultArticle(
                title=catalog_title(r), description=desc,
                input_message_content=InputTextMessageContent(
                    f"📦 **{md_escape(name)}**\n{md_escape(desc)}\n{url}"),
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("📥 Buka Konten", url=url)]])))
        await query.answer(results, cache_time=10, is_personal=True,
                           switch_pm_text="📚 Katalog Lengkap",
                           switch_pm_parameter="catalog")

    ctx.handlers["inline_search"] = inline_search

    async def _inline_wrapped(client, query):
        try:
            await inline_search(client, query)
        except Exception:
            log.exception("inline_search gagal")
            try:
                await query.answer([], cache_time=5, is_personal=True)
            except Exception:
                log.exception("gagal menjawab inline error")

    ctx.app.add_handler(InlineQueryHandler(_inline_wrapped))
    ctx.show_catalog = show_catalog

