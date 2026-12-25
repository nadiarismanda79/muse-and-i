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

from ..parsing import CARD_SEP, md_escape
from ..tokens import format_duration, hash_token, new_token
from .delivery import authorize, open_link
from .forcesub import required_now

log = logging.getLogger("muse-and-i")


# -- Toko (Telegram Stars) -------------------------------------------------
async def send_link_checkout(ctx, msg, link) -> None:
    """Lapis 1 checkout VIP: kartu detail rapi (Header · Main · Footer)
    sebelum native send_invoice Telegram (yang menghapus baris baru)."""
    name = md_escape(link["label"] or link["alias"] or f"File #{link['id']}")
    price = int(link["price_stars"])
    details = [
        f"▸ Harga       : `{price} Stars`",
        "▸ Akses       : Link pribadi (khusus akunmu)",
    ]
    if link["max_downloads"]:
        details.append(f"▸ Kuota unduh : `{link['max_downloads']}x`")
    if link["expires_at"]:
        details.append(
            "▸ Masa aktif  : s/d `"
            + time.strftime("%d %b %Y", time.localtime(link["expires_at"]))
            + "`")
    reqs = []
    if required_now(ctx):
        reqs.append("Wajib join channel")
    if link["password_hash"]:
        reqs.append("Berpassword")
    if reqs:
        details.append("▸ Syarat      : " + " & ".join(reqs))
    plans = ctx.cfg.effective_premium_plans
    if len(plans) > 1:
        min_price = min(p for _days, p in plans)
        upsell_1 = f"Lebih hemat dengan /premium mulai `{min_price} Stars`"
    else:
        p_days, p_price = plans[0]
        upsell_1 = f"Lebih hemat dengan /premium ({p_days} hari · `{p_price} Stars`)"
    upsell_2 = (
        "Bebas join channel, bebas sponsor, dan semua konten VIP terbuka."
        if ctx.cfg.premium_includes_paid_links
        else "Bebas join channel dan bebas sponsor."
    )
    text = (
        f"⭐ **{name}**\n"
        f"{CARD_SEP}\n"
        f"**Detail Akses**\n"
        + "\n".join(details)
        + f"\n{CARD_SEP}\n"
        f"{upsell_1}\n"
        f"{upsell_2}"
    )
    buttons = InlineKeyboardMarkup([
        [InlineKeyboardButton(
            f"⭐ Bayar Sekarang — {price} Stars",
            callback_data=f"buy_link:{link['id']}")],
        [InlineKeyboardButton(
            "👑 Lihat Paket Premium (Hemat)",
            callback_data="buy_premium")],
    ])
    await msg.reply(text, reply_markup=buttons)


async def send_link_invoice(ctx, msg, link) -> None:
    """Lapis 2 checkout VIP: native invoice Telegram dengan 1 kalimat bersih
    (tanpa baris baru karena Telegram otomatis menghapus \\n di description)."""
    name = link["label"] or link["alias"] or f"File #{link['id']}"
    parts = ["Akses pribadi khusus akunmu"]
    if link["max_downloads"]:
        parts.append(f"Kuota {link['max_downloads']}x")
    if link["expires_at"]:
        parts.append(
            "Aktif s/d " + time.strftime(
                "%d %b %Y", time.localtime(link["expires_at"])))
    reqs = []
    if required_now(ctx):
        reqs.append("wajib join channel")
    if link["password_hash"]:
        reqs.append("berpassword")
    if reqs:
        parts.append("Syarat: " + " & ".join(reqs))
    description = (" · ".join(parts) + ".")[:255]
    await ctx.app.send_invoice(
        msg.chat.id, title=f"⭐ {name}"[:32],
        description=description, currency="XTR",
        prices=[LabeledPrice(name[:32], int(link["price_stars"]))],
        payload=f"link:{link['id']}:{link['price_stars']}")


async def send_premium_invoice(ctx, chat_id: int, days: int | None = None,
                               price: int | None = None) -> None:
    days = ctx.cfg.premium_days if days is None else int(days)
    price = ctx.cfg.premium_price_stars if price is None else int(price)
    description = (
        f"Bebas join channel, bebas sponsor, dan akses penuh konten VIP selama {days} hari."
        if ctx.cfg.premium_includes_paid_links
        else f"Bebas join channel dan bebas sponsor selama {days} hari."
    )
    await ctx.app.send_invoice(
        chat_id, title=f"⭐ Premium {days} Hari",
        description=description,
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
            until_str = time.strftime("%d %b %Y", time.localtime(until))
            await msg.reply(
                f"Status saat ini: Aktif s/d `{until_str}`. "
                "Pembelian baru otomatis memperpanjang masa aktif.")
        await send_premium_invoice(
            ctx, msg.chat.id, days=days, price=price)
        return
    perks = [
        "▸ Bebas syarat join channel",
        "▸ Bebas tombol sponsor",
    ]
    if ctx.cfg.premium_includes_paid_links:
        perks.append("▸ Akses seluruh konten VIP berbayar")
    status_block = ""
    if ctx.db.is_premium(user_id, now=int(ctx.now())):
        until = ctx.db.premium_until(user_id)
        until_str = time.strftime("%d %b %Y", time.localtime(until))
        status_block = (
            f"\n\nStatus saat ini: Aktif s/d `{until_str}`\n"
            "Pembelian baru otomatis memperpanjang masa aktif.")
    text = (
        f"👑 **Akses Premium**\n"
        f"{CARD_SEP}\n"
        "Nikmati akses serba cepat tanpa hambatan:\n"
        + "\n".join(perks)
        + status_block
        + f"\n{CARD_SEP}\n"
        "Pilih durasi di bawah · Pembayaran resmi via Telegram Stars"
    )
    buttons = []
    for idx, (days, price) in enumerate(plans):
        if idx == 0:
            label = f"⚡ {days} Hari · {price} Stars"
        elif idx == len(plans) - 1:
            label = f"👑 {days} Hari · {price} Stars (Hemat)"
        else:
            label = f"🔥 {days} Hari · {price} Stars"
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
            why = "Akunmu sedang diblokir."
        elif parsed is None:
            why = "Tagihan tidak dikenali. Silakan buat tagihan baru."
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
                why = ("Harga atau paket berubah. Ketik /premium untuk "
                       "membuat tagihan baru.")
            elif ctx.db.pending_premium_purchase(query.from_user.id):
                why = ("Pembayaran Premium sebelumnya masih diproses. "
                       "Ketik /premium untuk melanjutkan.")
            else:
                ok = True
        else:
            _, link_id, price = parsed
            link = ctx.db.get_link_by_id(link_id)
            if not link or link["revoked"]:
                why = "Konten tidak lagi tersedia."
            elif link["expires_at"] and link["expires_at"] <= ctx.now():
                why = "Link ini sudah kedaluwarsa."
            elif price != (link["price_stars"] or 0) or (
                    total is not None and int(total) != price):
                why = "Harga berubah. Silakan buka ulang link-nya."
            elif ctx.db.has_active_purchase(query.from_user.id, link_id,
                                        now=int(ctx.now())):
                why = "Kamu sudah membeli konten ini dan aksesmu masih aktif."
            elif ctx.db.pending_purchase(query.from_user.id, link_id):
                why = ("Pembayaran sebelumnya masih diproses. Buka ulang "
                       "link-nya untuk melanjutkan.")
            else:
                ok = True
    except Exception:
        log.exception("pre_checkout gagal")
        ok, why = False, "Terjadi gangguan sementara. Silakan coba lagi."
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
            "Pembayaran ini sudah diproses. Buka ulang link-nya untuk "
            "mengambil file, atau cek /premium.")
        return
    problem = verify_purchase(ctx, purchase, user.id)
    if problem:
        if purchase["status"] not in ("refunded", "rejected"):
            ctx.db.set_purchase_status(purchase["charge_id"], "rejected",
                                   note=problem)
        log.warning("pembayaran ditolak: %s (user %s)", problem,
                    user.id)
        await msg.reply(
            f"⚠️ **Pembayaran Perlu Peninjauan**\n"
            f"{CARD_SEP}\n"
            "Pembayaranmu sudah tercatat di sistem, namun tidak cocok dengan produk.\n"
            f"{CARD_SEP}\n"
            "Silakan hubungi admin untuk proses refund penuh.")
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
        until_str = time.strftime("%d %b %Y", time.localtime(until))
        fasilitas = (
            "Bebas join channel, bebas sponsor & konten VIP"
            if ctx.cfg.premium_includes_paid_links
            else "Bebas join channel & bebas sponsor"
        )
        await msg.reply(
            f"✅ **Premium Aktif**\n"
            f"{CARD_SEP}\n"
            f"▸ Status     : Aktif\n"
            f"▸ Berlaku s/d: `{until_str}`\n"
            f"▸ Fasilitas  : {fasilitas}\n"
            f"{CARD_SEP}\n"
            "Terima kasih! Semua fitur Premium sudah langsung aktif di akunmu.")
        if created:
            buyer = f"@{md_escape(user.username)}" if user.username else f"`{user.id}`"
            await ctx.alarm_owner(
                f"💰 **Penjualan Baru**\n"
                f"{CARD_SEP}\n"
                f"▸ Produk  : Premium ({purchase['premium_days'] or ctx.cfg.premium_days} hari)\n"
                f"▸ Pembeli : {buyer}\n"
                f"▸ Nominal : `{purchase['stars']} Stars`")
        return
    _, link_id, _price = parsed
    link = ctx.db.get_link_by_id(link_id)
    if not link or link["revoked"] or (
            link["expires_at"] and link["expires_at"] <= ctx.now()):
        ctx.db.set_purchase_status(purchase["charge_id"], "rejected",
                               note="link dicabut/kedaluwarsa")
        await msg.reply(
            f"⚠️ **Pembayaran Perlu Peninjauan**\n"
            f"{CARD_SEP}\n"
            "Pembayaranmu sudah tercatat di sistem, namun produk tidak lagi tersedia.\n"
            f"{CARD_SEP}\n"
            "Silakan hubungi admin untuk proses refund penuh.")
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
        url = await ctx.deep_link(token)
        await msg.reply(
            f"✅ **Pembayaran Diterima**\n"
            f"{CARD_SEP}\n"
            "Ini link pribadimu (terkunci khusus untuk akunmu):\n"
            f"🔗 {url}\n"
            f"{CARD_SEP}\n"
            "Simpan link ini bila ingin mengunduh ulang sesuai kuota.")
        name = md_escape(link["label"] or link["alias"] or f"Link #{link_id}")
        buyer = f"@{md_escape(user.username)}" if user.username else f"`{user.id}`"
        await ctx.alarm_owner(
            f"💰 **Penjualan Baru**\n"
            f"{CARD_SEP}\n"
            f"▸ Produk  : {name} (`#{link_id}`)\n"
            f"▸ Pembeli : {buyer}\n"
            f"▸ Nominal : `{purchase['stars']} Stars`")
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
                "Pembayaran ini sudah diproses. Buka ulang link-nya untuk "
                "mengambil file, atau cek /premium.")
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
            f"↩️ **Pembayaran Di-refund**\n"
            f"{CARD_SEP}\n"
            "Pembayaranmu telah dikembalikan dan akses terkait dicabut.")
        await ctx.alarm_owner(
            f"↩️ Refund diproses untuk user {row['user_id']} "
            f"({row['stars']} Stars); entitlement dicabut.")

    @ctx.on_callback(filters.regex(r"^buy_link:\d+$"))
    async def buy_link_button(_, query):
        ctx.touch(query.from_user, started=False)
        user = query.from_user
        if ctx.db.is_banned(user.id):
            await query.answer()
            return
        link_id = int(query.data.split(":")[1])
        if link_id > 2**63 - 1:
            await query.answer("Sesi tidak valid.", show_alert=True)
            return
        key = (user.id, link_id)
        state = ctx.pending_checkout.get(key)
        if state is None or state[1] < ctx.now():
            ctx.pending_checkout.pop(key, None)
            await query.answer(
                "Sesi checkout berakhir. Silakan buka ulang link-nya.",
                show_alert=True)
            return
        if not ctx.limiters["invoice"].allow(user.id, action="invoice"):
            await query.answer(
                "Terlalu cepat. Tunggu sebentar lalu coba lagi.",
                show_alert=True)
            return
        basis = state[0]
        link = ctx.db.get_link_by_id(link_id)
        decision, _missing, _cq = await authorize(ctx, user, link, basis)
        if decision == "invoice":
            await query.answer()
            await send_link_invoice(ctx, query.message, link)
            return
        ctx.pending_checkout.pop(key, None)
        if decision == "not_found":
            await query.answer(
                "Link ini tidak ditemukan atau sudah dicabut.",
                show_alert=True)
            return
        if decision == "expired":
            await query.answer(
                "Link ini sudah kedaluwarsa.", show_alert=True)
            return
        await query.answer()
        await open_link(ctx, query.message, link, user, basis=basis)

    @ctx.on_callback(filters.regex(r"^buy_premium(?::(\d+))?$"))
    async def buy_premium_button(_, query):
        await query.answer()
        ctx.touch(query.from_user, started=False)
        if ctx.db.is_banned(query.from_user.id):
            return
        if not ctx.limiters["invoice"].allow(query.from_user.id,
                                         action="invoice"):
            await query.message.reply(
                "Terlalu cepat. Tunggu sebentar lalu coba lagi.")
            return
        if ":" in query.data:
            days = int(query.data.split(":", 1)[1])
            plan_map = dict(ctx.cfg.effective_premium_plans)
            if days not in plan_map:
                await query.message.reply(
                    "Paket ini tidak lagi tersedia. Ketik /premium untuk "
                    "melihat pilihan terbaru.")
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
            await msg.reply("Pembayaran sebelumnya sedang dilanjutkan…")
            await fulfill_purchase_row(ctx, msg, pending)
            return
        if not await ctx.rate_ok(msg, "invoice"):
            return
        await show_premium_plans(ctx, msg, msg.from_user.id)

