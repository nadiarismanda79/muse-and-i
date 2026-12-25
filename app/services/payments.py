"""Pembayaran Telegram Stars: invoice, pre-checkout, fulfillment, refund.

Ledger charge_id adalah sumber kebenaran idempotensi; paid dan
payment_refunded sengaja tanpa mutating=True (lihat komentar di register).
"""
from __future__ import annotations

import logging
import time

from pyrogram import filters
from pyrogram.handlers import PreCheckoutQueryHandler
from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup, LabeledPrice, Message

from ..parsing import md_escape
from ..tokens import format_duration, hash_token, new_token
from .delivery import open_link
from .forcesub import required_now

log = logging.getLogger("muse-and-i")


# -- Toko (Telegram Stars) -------------------------------------------------
async def send_link_invoice(ctx, msg, link) -> None:
    name = link["label"] or link["alias"] or f"File #{link['id']}"
    notes = []
    if link["password_hash"]:
        notes.append("🔐 File ini berpassword: setelah membayar kamu "
                     "akan diminta password-nya sebelum file terkirim.")
    if required_now(ctx):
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
            + f" ({format_duration(link['expires_at'] - int(ctx.now()))} "
              "lagi).")
    plans = ctx.cfg.effective_premium_plans
    if len(plans) > 1:
        min_price = min(price for _days, price in plans)
        premium_note = f" Atau ketik /premium mulai {min_price} Stars."
    else:
        p_days, p_price = plans[0]
        premium_note = (
            f" Atau ketik /premium: {p_days} hari {p_price} Stars.")
    description = (
        f"Akses file ini seharga {link['price_stars']} Telegram Stars. "
        "Setelah membayar kamu menerima link pribadi yang hanya bekerja "
        "untuk akunmu. " + " ".join(notes) + premium_note)
    await ctx.app.send_invoice(
        msg.chat.id, title=f"⭐ {name}"[:32],
        description=description[:255], currency="XTR",
        prices=[LabeledPrice(name[:32], int(link["price_stars"]))],
        payload=f"link:{link['id']}:{link['price_stars']}")


async def send_premium_invoice(ctx, chat_id: int, days: int | None = None,
                               price: int | None = None) -> None:
    days = ctx.cfg.premium_days if days is None else int(days)
    price = ctx.cfg.premium_price_stars if price is None else int(price)
    await ctx.app.send_invoice(
        chat_id, title=f"⭐ Premium {days} Hari",
        description=(f"Premium {days} hari: bebas join "
                     "channel, bebas tombol sponsor"
                     + (", dan semua link berbayar termasuk."
                        if ctx.cfg.premium_includes_paid_links else ".")),
        currency="XTR",
        prices=[LabeledPrice(f"Premium {days} Hari", price)],
        # Durasi ikut payload: yang dijanjikan invoice itulah yang
        # diterima pembeli, walau PREMIUM_DAYS/PREMIUM_PLANS diubah.
        payload=f"premium:{price}:{days}")


async def show_premium_plans(ctx, msg, user_id: int) -> None:
    plans = ctx.cfg.effective_premium_plans
    if len(plans) == 1:
        days, price = plans[0]
        if ctx.db.is_premium(user_id, now=int(ctx.now())):
            until = ctx.db.premium_until(user_id)
            await msg.reply(
                f"⭐ Kamu Premium sampai "
                f"{time.strftime('%d %b %Y', time.localtime(until))}. "
                "Beli lagi untuk memperpanjang:")
        await send_premium_invoice(
            ctx, msg.chat.id, days=days, price=price)
        return
    header = ""
    if ctx.db.is_premium(user_id, now=int(ctx.now())):
        until = ctx.db.premium_until(user_id)
        header = (
            f"⭐ *Statusmu saat ini: Premium aktif sampai "
            f"{time.strftime('%d %b %Y', time.localtime(until))}* "
            "(pembelian baru otomatis memperpanjang durasi).\n\n")
    perks = [
        "✅ Langsung buka konten — bebas syarat join channel",
        "✅ Tanpa tombol sponsor yang mengganggu",
    ]
    if ctx.cfg.premium_includes_paid_links:
        perks.append("✅ Otomatis akses semua konten berbayar")
    text = (
        f"{header}👑 **Upgrade ke Premium — Lebih Cepat, Tanpa Ribet!**\n\n"
        + "\n".join(perks)
        + "\n\nPilih durasi yang paling pas buat kamu (bayar resmi via Telegram Stars):")
    buttons = []
    for idx, (days, price) in enumerate(plans):
        if idx == 0:
            label = f"⚡ {days} Hari — {price} Stars"
        elif idx == len(plans) - 1:
            label = f"👑 {days} Hari — {price} Stars (Paling Hemat)"
        else:
            label = f"🔥 {days} Hari — {price} Stars"
        buttons.append([InlineKeyboardButton(
            label, callback_data=f"buy_premium:{days}")])
    await msg.reply(text, reply_markup=InlineKeyboardMarkup(buttons))


def parse_payload(ctx, payload: str):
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


async def pre_checkout(ctx, _, query):
    ok, why = False, "Produk tidak tersedia lagi."
    try:
        parsed = parse_payload(ctx, 
            getattr(query, "payload", None)
            or getattr(query, "invoice_payload", "") or "")
        total = getattr(query, "total_amount", None)
        currency = getattr(query, "currency", None)
        if ctx.db.is_banned(query.from_user.id):
            why = "Akun diblokir."
        elif parsed is None:
            why = "Tagihan tidak dikenal, buat tagihan baru."
        elif currency not in (None, "XTR"):
            why = "Mata uang tidak didukung."
        elif parsed[0] == "premium":
            plans = ctx.cfg.effective_premium_plans
            if parsed[2] is None:
                valid_price = (parsed[1] == ctx.cfg.premium_price_stars
                               or (ctx.cfg.premium_days, parsed[1]) in plans)
            else:
                valid_price = (parsed[2], parsed[1]) in plans
            if not valid_price or (
                    total is not None and int(total) != parsed[1]):
                why = "Harga/paket berubah, buat tagihan baru dengan /premium."
            elif ctx.db.pending_premium_purchase(query.from_user.id):
                why = ("Pembayaran premium sebelumnya sedang diproses; "
                       "ketik /premium untuk melanjutkannya.")
            else:
                ok = True
        else:
            _, link_id, price = parsed
            link = ctx.db.get_link_by_id(link_id)
            if not link or link["revoked"]:
                why = "File tidak tersedia lagi."
            elif link["expires_at"] and link["expires_at"] <= ctx.now():
                why = "Link sudah kedaluwarsa."
            elif price != (link["price_stars"] or 0) or (
                    total is not None and int(total) != price):
                why = "Harga berubah, buka lagi link-nya."
            elif ctx.db.has_active_purchase(query.from_user.id, link_id,
                                        now=int(ctx.now())):
                why = "Kamu sudah membeli file ini dan aksesmu " \
                      "masih aktif."
            elif ctx.db.pending_purchase(query.from_user.id, link_id):
                why = ("Pembayaran sebelumnya sedang diproses; buka "
                       "lagi link-nya untuk melanjutkannya.")
            else:
                ok = True
    except Exception:
        log.exception("pre_checkout gagal")
        ok, why = False, "Bot sedang bermasalah, coba lagi sebentar lagi."
    await ctx.app.answer_pre_checkout_query(
        query.id, success=ok, error=None if ok else why)


def verify_purchase(ctx, purchase, user_id: int):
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
    parsed = parse_payload(ctx, purchase["payload"] or "")
    if parsed is None:
        return "payload tidak dikenal"
    if ctx.db.is_banned(user_id):
        return "pembeli diban"
    if parsed[0] == "premium":
        if int(purchase["stars"]) != parsed[1]:
            return "jumlah premium tidak cocok dengan tagihan"
    else:
        link = ctx.db.get_link_by_id(parsed[1])
        if not link:
            return "link tidak ditemukan"
        if int(purchase["stars"]) != parsed[2] or \
                parsed[2] != (link["price_stars"] or 0):
            return "jumlah tidak cocok dengan harga link"
    return None


async def fulfill_purchase_row(ctx, msg, purchase) -> None:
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
        parsed0 = parse_payload(ctx, purchase["payload"] or "")
        if parsed0 and parsed0[0] == "link" \
                and purchase["bound_link_id"]:
            bound = ctx.db.get_link_by_id(purchase["bound_link_id"])
            if bound is not None:
                await open_link(ctx, msg, bound, user, basis="purchase",
                                skip_ads=True)
                return
        await msg.reply(
            "✅ Pembayaran ini sudah diproses sebelumnya. Buka lagi "
            "link-nya untuk mengambil file / cek /premium.")
        return
    problem = verify_purchase(ctx, purchase, user.id)
    if problem:
        if purchase["status"] not in ("refunded", "rejected"):
            ctx.db.set_purchase_status(purchase["charge_id"], "rejected",
                                   note=problem)
        log.warning("pembayaran ditolak: %s (user %s)", problem,
                    user.id)
        await msg.reply(
            "Pembayaran diterima tetapi tidak cocok dengan produk. "
            "Hubungi admin untuk refund — pembayaranmu tercatat.")
        await ctx.alarm_owner(
            f"🚨 Pembayaran bermasalah dari user {user.id}: {problem} "
            f"({purchase['stars']} {purchase['currency']}, charge "
            f"`{purchase['charge_id']}`). Perlu refund manual via "
            "/refund bila memang uang masuk.")
        return
    if purchase["status"] == "received":
        ctx.db.set_purchase_status(purchase["charge_id"], "pending")
        purchase = ctx.db.get_purchase(purchase["charge_id"])
    parsed = parse_payload(ctx, purchase["payload"] or "")
    if parsed[0] == "premium":
        until, created = ctx.db.fulfill_premium(
            purchase["charge_id"], user.id,
            purchase["premium_days"] or ctx.cfg.premium_days,
            now=int(ctx.now()))
        await msg.reply(
            f"🎉 **Premium aktif** sampai "
            f"{time.strftime('%d %b %Y', time.localtime(until))}. "
            "Bebas join channel, bebas sponsor. Selamat menikmati!")
        if created:
            await ctx.alarm_owner(
                f"💰 Premium dibeli @{md_escape(user.username or user.id)} "
                f"({purchase['stars']} Stars).")
        return
    _, link_id, _price = parsed
    link = ctx.db.get_link_by_id(link_id)
    if not link or link["revoked"] or (
            link["expires_at"] and link["expires_at"] <= ctx.now()):
        ctx.db.set_purchase_status(purchase["charge_id"], "rejected",
                               note="link dicabut/kedaluwarsa")
        await msg.reply(
            "Pembayaran diterima tetapi file sudah tidak tersedia. "
            "Hubungi admin untuk refund — pembayaranmu tercatat.")
        await ctx.alarm_owner(
            f"🚨 Pembayaran link #{link_id} dari user {user.id} tidak "
            "bisa dipenuhi (link dicabut/kedaluwarsa); perlu refund "
            f"charge `{purchase['charge_id']}`.")
        return
    items = [(r["message_id"], r["file_unique_id"], r["caption"])
             for r in ctx.db.link_items(link_id)]
    token = new_token()
    bound_id, created = ctx.db.fulfill_link_purchase(
        purchase["charge_id"], link_id, user.id, hash_token(token), items,
        expires_at=link["expires_at"],
        max_downloads=link["max_downloads"],
        password_hash=link["password_hash"], label=link["label"],
        created_by=link["created_by"])
    if created:
        await msg.reply(
            "✅ Pembayaran diterima! Ini link pribadimu (hanya bekerja "
            f"untuk akunmu):\n🔗 {await ctx.deep_link(token)}")
        await ctx.alarm_owner(
            f"💰 Link #{link_id} dibeli "
            f"@{md_escape(user.username or user.id)} "
            f"({purchase['stars']} Stars).")
    bound = ctx.db.get_link_by_id(bound_id)
    await open_link(ctx, msg, bound, user, basis="purchase", skip_ads=True)


def register(ctx):
    async def _pre_checkout_handler(client, query):
        await pre_checkout(ctx, client, query)

    ctx.handlers["pre_checkout"] = _pre_checkout_handler
    ctx.app.add_handler(PreCheckoutQueryHandler(_pre_checkout_handler))

    # paid & payment_refunded SENGAJA tanpa mutating=True: claim_update
    # dicatat sebelum handler jalan, jadi crash di celah itu membuat
    # replay pembayaran di-skip permanen tanpa jejak ledger. Keduanya
    # sudah idempoten lewat charge_id UNIQUE di ledger.
    @ctx.on_message(filters.successful_payment & filters.private)
    async def paid(_, msg: Message):
        pay = msg.successful_payment
        user = msg.from_user
        ctx.touch(user)
        payload = getattr(pay, "payload", None) \
            or getattr(pay, "invoice_payload", "") or ""
        parsed = parse_payload(ctx, payload)
        link_id = parsed[1] if parsed and parsed[0] == "link" else None
        # Ledger dulu: SEMUA pembayaran masuk tercatat sebelum verifikasi.
        # premium_days dari payload invoice (yang dijanjikan ke pembeli);
        # payload lama tanpa days memakai konfigurasi saat pembayaran.
        purchase = ctx.db.record_payment_received(
            pay.telegram_payment_charge_id, user.id, link_id,
            int(pay.total_amount), pay.currency, payload,
            getattr(pay, "provider_payment_charge_id", None),
            premium_days=((parsed[2] or ctx.cfg.premium_days)
                          if parsed and parsed[0] == "premium" else None))
        if purchase["status"] == "fulfilled":
            await msg.reply(
                "✅ Pembayaran ini sudah diproses sebelumnya. Buka lagi "
                "link-nya untuk mengambil file / cek /premium.")
            return
        if purchase["status"] == "refunded":
            await ctx.alarm_owner(
                f"🚨 Update pembayaran untuk charge yang sudah di-refund: "
                f"`{pay.telegram_payment_charge_id}` (user {user.id}).")
            return
        await fulfill_purchase_row(ctx, msg, purchase)

    refund_filter = filters.create(
        lambda _f, _c, m: bool(getattr(m, "payment_refunded", None)))

    @ctx.on_message(refund_filter & filters.private)
    async def payment_refunded(_, msg: Message):
        refund = msg.payment_refunded
        row = ctx.db.mark_refunded(refund.telegram_payment_charge_id,
                               now=int(ctx.now()))
        if row is None:
            await ctx.alarm_owner(
                "🚨 Refund untuk charge tak dikenal: "
                f"`{refund.telegram_payment_charge_id}`.")
            return
        await msg.reply(
            "↩️ Pembayaranmu telah di-refund. Akses Premium/link pribadi "
            "dari pembelian itu dicabut.")
        await ctx.alarm_owner(
            f"↩️ Refund diproses untuk user {row['user_id']} "
            f"({row['stars']} Stars); entitlement dicabut.")

    @ctx.on_callback(filters.regex(r"^buy_premium(?::(\d+))?$"))
    async def buy_premium_button(_, query):
        await query.answer()
        ctx.touch(query.from_user, started=False)
        if ctx.db.is_banned(query.from_user.id):
            return
        if not ctx.limiters["invoice"].allow(query.from_user.id,
                                         action="invoice"):
            await query.message.reply("🐢 Terlalu cepat, coba lagi nanti.")
            return
        if ":" in query.data:
            days = int(query.data.split(":", 1)[1])
            plan_map = dict(ctx.cfg.effective_premium_plans)
            if days not in plan_map:
                await query.message.reply(
                    "Paket ini sudah tidak tersedia. Ketik /premium "
                    "untuk melihat pilihan terbaru.")
                return
            await send_premium_invoice(
                ctx, query.message.chat.id, days=days, price=plan_map[days])
            return
        await show_premium_plans(ctx, query.message, query.from_user.id)

    @ctx.on_message(filters.command("premium") & filters.private,
                mutating=True)
    async def premium_cmd(_, msg: Message):
        ctx.touch(msg.from_user)
        if ctx.db.is_banned(msg.from_user.id):
            return
        pending = ctx.db.pending_premium_purchase(msg.from_user.id)
        if pending is not None:
            await msg.reply("⏳ Pembayaran premium sebelumnya sedang "
                            "diproses; melanjutkannya sekarang…")
            await fulfill_purchase_row(ctx, msg, pending)
            return
        if not await ctx.rate_ok(msg, "invoice"):
            return
        await show_premium_plans(ctx, msg, msg.from_user.id)

