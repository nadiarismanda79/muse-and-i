"""Handler admin/owner: menu, statistik, ban, backup, ekspor, refund.

Guard require_admin/require_owner di ctx tetap gerbangnya;
filter admin saja tidak cukup (ban bisa mencabut akses).
"""
from __future__ import annotations

import asyncio
import csv
import hashlib
import io
import logging
import pathlib
import secrets
import time

from pyrogram import filters
from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message

from ..parsing import STARTED, md_escape, split_command_args
from ..services.forcesub import required_now

log = logging.getLogger("muse-and-i")


def register(ctx):
    # -- backup / export (owner-only) -------------------------------------------
    @ctx.on_message(filters.command("backup") & filters.private & ctx.admin_filter)
    async def backup_cmd(_, msg: Message):
        if not await ctx.require_owner(msg):
            return
        data_dir = pathlib.Path(ctx.cfg.database_path).parent
        dest = data_dir / (
            f"backup-{time.strftime('%Y%m%d-%H%M%S')}-"
            f"{secrets.token_hex(4)}.db")
        try:
            await asyncio.to_thread(ctx.db.backup_to, str(dest))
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

    @ctx.on_message(filters.command("export") & filters.private & ctx.admin_filter)
    async def export_cmd(_, msg: Message):
        if not await ctx.require_owner(msg):
            return
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(["id", "label", "alias", "category", "tags",
                         "price_stars", "downloads", "expires_at"])
        after_id, total = 0, 0
        while True:
            rows = ctx.db.catalog_export_page(after_id=after_id, limit=1000,
                                          now=int(ctx.now()))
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

    # -- menu admin ---------------------------------------------------------------
    def menu_markup():
        return InlineKeyboardMarkup([
            [InlineKeyboardButton("🔗 Link terakhir",
                                  callback_data="menu:links"),
             InlineKeyboardButton("📊 Statistik",
                                  callback_data="menu:stats")],
            [InlineKeyboardButton("📖 Bantuan", callback_data="help")]])

    async def menu_text() -> str:
        req = required_now(ctx)
        return ("🛠️ **Menu Admin**\n"
                "Kirim/forward file ke bot untuk membuat link, atau reply "
                "file dengan `/genlink --alias nama --password x --max 100`.\n"
                f"👥 Force-sub aktif ({ctx.cfg.force_sub_mode}): "
                f"{len(req)} channel"
                + (f" — {', '.join(str(c) for c in req)}" if req
                   else " (nonaktif)"))

    @ctx.on_message(filters.command("menu") & filters.private & ctx.admin_filter)
    async def menu_cmd(_, msg: Message):
        if not await ctx.require_admin(msg):
            return
        await msg.reply(await menu_text(), reply_markup=menu_markup())

    @ctx.on_callback(filters.regex(r"^menu:(links|stats)$"))
    async def menu_button(_, query):
        await query.answer()
        if not ctx.is_admin(query.from_user.id):
            return
        if query.data.endswith("stats"):
            if query.from_user.id == ctx.cfg.owner_id:
                s = ctx.db.stats(now=int(ctx.now()))
                sales = ctx.db.sales_stats(now=int(ctx.now()))
                await query.message.reply(
                    f"📊 User: {s['users']} • Link aktif: {s['links']} • "
                    f"File: {s['files']} • Link pembeli: "
                    f"{s['bound_links']} • Total unduh: {s['downloads']} • "
                    f"Penjualan: {sales['purchases']}x "
                    f"({sales['stars']} Stars)")
            else:
                s = ctx.db.stats(now=int(ctx.now()),
                             created_by=query.from_user.id)
                await query.message.reply(
                    f"📊 Link milikmu — aktif: {s['links']} dari "
                    f"{s['links_total']} • File: {s['files']} • "
                    f"Total unduh: {s['downloads']}")
        else:
            rows = ctx.db.recent_links(
                10, created_by=None
                if query.from_user.id == ctx.cfg.owner_id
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

    @ctx.on_message(filters.command(["stats", "users"])
                & filters.private & ctx.admin_filter)
    async def stats(_, msg: Message):
        if not await ctx.require_admin(msg):
            return
        # /users dan statistik global+penjualan khusus owner; admin
        # non-owner hanya ringkasan link buatannya sendiri.
        if msg.command[0] == "users" \
                and msg.from_user.id != ctx.cfg.owner_id:
            await msg.reply("🔒 /users khusus owner bot.")
            return
        up = int(ctx.now() - STARTED)
        if msg.from_user.id != ctx.cfg.owner_id:
            s = ctx.db.stats(now=int(ctx.now()), created_by=msg.from_user.id)
            await msg.reply(
                f"📊 **Statistik link milikmu**\n"
                f"🔗 Link aktif: {s['links']} dari {s['links_total']}\n"
                f"📦 File tersimpan: {s['files']}\n"
                f"⬇️ Total unduh: {s['downloads']}\n"
                f"⏱️ Uptime: {up // 3600}j {(up % 3600) // 60}m")
            return
        s = ctx.db.stats(now=int(ctx.now()))
        sales = ctx.db.sales_stats(now=int(ctx.now()))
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

    @ctx.on_message(filters.command(["ban", "unban"]) & filters.private & ctx.admin_filter,
                mutating=True)
    async def ban(_, msg: Message):
        if not await ctx.require_admin(msg):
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
        if banned and target == ctx.cfg.owner_id:
            await msg.reply("🚫 Owner tidak bisa diban.")
            return
        if banned and target == actor:
            await msg.reply("🚫 Kamu tidak bisa memban diri sendiri.")
            return
        if target in ctx.cfg.admin_ids and actor != ctx.cfg.owner_id:
            await msg.reply(
                "🔒 Memban/meng-unban admin lain khusus owner bot.")
            return
        if actor != ctx.cfg.owner_id:
            if banned and (ctx.db.is_premium(target, now=int(ctx.now()))
                           or ctx.db.has_fulfilled_purchase(target)):
                await msg.reply(
                    "🔒 User premium/pembeli hanya bisa diban owner "
                    "bot; laporkan ke owner bila memang bermasalah.")
                return
            if not banned and ctx.db.is_banned(target) \
                    and ctx.db.banned_by(target) != actor:
                # Ban owner/admin lain/legacy (banned_by NULL) hanya
                # bisa dibuka owner atau admin yang memasangnya.
                await msg.reply(
                    "🔒 Ban ini dipasang owner/admin lain; hanya "
                    "mereka yang bisa mencabutnya.")
                return
        ctx.db.set_banned(target, banned, banned_by=actor)
        if banned:
            ctx.db.clear_force_sub_pass(target)
        await msg.reply("🚫 User diban." if banned else "✅ Ban dicabut.")

    @ctx.on_message(filters.command("resetfsub") & filters.private & ctx.admin_filter,
                mutating=True)
    async def resetfsub(_, msg: Message):
        if not await ctx.require_owner(msg):
            return
        if len(msg.command) < 2 or not msg.command[1].isdigit():
            await msg.reply("Pakai: `/resetfsub <user_id>` — menghapus "
                            "assignment force-subscribe user itu.")
            return
        ctx.db.clear_force_sub_pass(int(msg.command[1]))
        await msg.reply("✅ Assignment force-subscribe user dihapus; "
                        "akses berikutnya memakai channel periode berjalan.")

    @ctx.on_message(filters.command("refund") & filters.private & ctx.admin_filter,
                mutating=True)
    async def refund_cmd(_, msg: Message):
        if not await ctx.require_owner(msg):
            return
        if len(msg.command) < 2:
            await msg.reply(
                "Pakai: `/refund <telegram_payment_charge_id>` — "
                "mengembalikan Stars dan mencabut entitlement pembelian itu.")
            return
        charge_id = msg.command[1]
        purchase = ctx.db.get_purchase(charge_id)
        if purchase is None:
            await msg.reply("Charge ID tidak ditemukan di ledger.")
            return
        if purchase["status"] == "refunded":
            await msg.reply("Pembelian itu sudah di-refund sebelumnya.")
            return
        try:
            await ctx.app.refund_star_payment(purchase["user_id"], charge_id)
        except Exception as e:
            text = f"{type(e).__name__} {e}".lower()
            if "already" in text and "refund" in text or \
                    "charge_already_refunded" in text:
                # Telegram sudah me-refund; selaraskan ledger supaya
                # entitlement benar-benar tercabut.
                ctx.db.mark_refunded(charge_id, now=int(ctx.now()))
                await msg.reply(
                    "↩️ Charge itu ternyata sudah di-refund di Telegram; "
                    "ledger diselaraskan dan entitlement dicabut.")
                return
            log.exception("refund_star_payment gagal untuk %s", charge_id)
            await msg.reply(
                "❌ Refund lewat Telegram gagal (charge tidak valid?). "
                "Entitlement belum dicabut; cek log bot.")
            return
        ctx.db.mark_refunded(charge_id, now=int(ctx.now()))
        await msg.reply(
            f"↩️ Refund {purchase['stars']} Stars ke user "
            f"{purchase['user_id']} selesai; entitlement dicabut.")

