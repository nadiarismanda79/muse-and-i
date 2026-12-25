"""Pembayaran Telegram Stars: invoice, pre-checkout, fulfillment, refund.

Mendukung 4 jenis produk:
  - link:<link_id>:<price>                  (link file berbayar)
  - premium:<price>[:<days>]                (All-in-One /premium; days=0 alltime)
  - vip_all:<price>:<days>                  (All-Access semua channel VIP)
  - vip_ch:<channel_id>:<price>:<days>      (Per-Channel VIP)

Ledger charge_id adalah sumber kebenaran idempotensi; paid dan
payment_refunded sengaja tanpa mutating=True (lihat komentar di register).
"""
from __future__ import annotations

import logging
import re
import time

from pyrogram import filters
from pyrogram.handlers import PreCheckoutQueryHandler
from pyrogram.types import (InlineKeyboardButton, InlineKeyboardMarkup,
                            LabeledPrice, Message)

from ..parsing import (CARD_SEP, format_expiry_date, format_plan_duration,
                       format_plan_short, md_escape, parse_plans_spec)
from ..rich_ui import RawHTML, RichButton, build_rich_doc, build_rich_table, esc
from ..storage.schema import is_lifetime
from ..tokens import hash_token, new_token
from .delivery import authorize, open_link
from .forcesub import required_now

log = logging.getLogger("muse-and-i")
_CHANNEL_ID_RE = re.compile(r"^-100\d+$")


def _premium_invoice_desc(ctx, days: int) -> str:
    has_vip = bool(ctx.cfg.premium_includes_vip_channels
                   and ctx.db.list_vip_channels(active_only=True))
    perks = ["join channel", "sponsor"]
    if ctx.cfg.premium_includes_paid_links:
        perks.append("file VIP")
    if has_vip:
        perks.append("semua channel VIP")
    if len(perks) == 2:
        perk_txt = "join channel & sponsor"
    else:
        perk_txt = ", ".join(perks[:-1]) + " & " + perks[-1]
    dur = "selamanya (Alltime)" if days == 0 else f"selama {days} hari"
    return f"Bebas {perk_txt} {dur}."[:255]


# -- Toko (Telegram Stars) -------------------------------------------------
async def send_link_checkout(ctx, msg, link) -> None:
    """Lapis 1 checkout VIP: Rich Table rapi + maks. 1 tombol aksen
    sebelum native send_invoice Telegram (yang menghapus baris baru)."""
    raw_name = link["label"] or link["alias"] or f"File #{link['id']}"
    name = md_escape(raw_name)
    price = int(link["price_stars"])
    details = [
        f"Harga       : `{price} Stars`",
        "Akses       : Link pribadi (khusus akunmu)",
    ]
    trows = [
        ["Harga", f"{price} Stars"],
        ["Akses", "Link pribadi (khusus akunmu)"],
    ]
    if link["max_downloads"]:
        details.append(f"Kuota unduh : `{link['max_downloads']}x`")
        trows.append(["Kuota unduh", f"{link['max_downloads']}x"])
    if link["expires_at"]:
        exp_str = time.strftime("%d %b %Y", time.localtime(link["expires_at"]))
        details.append(f"Masa aktif  : s/d `{exp_str}`")
        trows.append(["Masa aktif", f"s/d {exp_str}"])
    reqs = []
    if required_now(ctx):
        reqs.append("Wajib join channel")
    if link["password_hash"]:
        reqs.append("Berpassword")
    if reqs:
        req_str = " & ".join(reqs)
        details.append(f"Syarat      : {req_str}")
        trows.append(["Syarat", req_str])
    plans = ctx.cfg.effective_premium_plans
    if len(plans) > 1:
        min_price = min(p for _days, p in plans)
        upsell_1 = f"Lebih hemat dengan /premium mulai `{min_price} Stars`"
        upsell_html = RawHTML(
            f"Lebih hemat dengan <code>/premium</code> mulai {min_price} Stars. ")
    else:
        p_days, p_price = plans[0]
        upsell_1 = (
            f"Lebih hemat dengan /premium "
            f"({format_plan_short(p_days)} · `{p_price} Stars`)")
        upsell_html = RawHTML(
            f"Lebih hemat dengan <code>/premium</code> "
            f"({esc(format_plan_short(p_days))} · {p_price} Stars). ")
    upsell_2 = (
        "Bebas join channel, bebas sponsor, dan semua konten VIP terbuka."
        if ctx.cfg.premium_includes_paid_links
        else "Bebas join channel dan bebas sponsor."
    )
    fallback = (
        f"**{name}**\n"
        f"{CARD_SEP}\n"
        f"**Detail Akses**\n"
        + "\n".join(details)
        + f"\n{CARD_SEP}\n"
        f"{upsell_1}\n"
        f"{upsell_2}"
    )
    html_doc = build_rich_doc(
        title=raw_name,
        table_html=build_rich_table(["Detail", "Keterangan"], trows),
        footer=RawHTML(f"{upsell_html}{esc(upsell_2)}"))
    buttons = [
        [RichButton(
            f"Bayar Sekarang — {price} Stars",
            callback_data=f"buy_link:{link['id']}",
            style="success")],
        [RichButton("Lihat Paket Premium", callback_data="buy_premium"),
         RichButton("Cara Beli Stars", callback_data="stars_guide")],
    ]
    await ctx.ui.send_rich(msg, html_doc, fallback, buttons=buttons)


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
    short = format_plan_short(days)
    await ctx.app.send_invoice(
        chat_id, title=f"⭐ Premium {short}"[:32],
        description=_premium_invoice_desc(ctx, days),
        currency="XTR",
        prices=[LabeledPrice(f"Premium {short}"[:32], price)],
        # Durasi ikut payload (0 = alltime): yang dijanjikan invoice
        # itulah yang diterima pembeli, walau config berubah.
        payload=f"premium:{price}:{days}")


async def send_vip_all_invoice(ctx, chat_id: int, days: int,
                               price: int) -> None:
    days, price = int(days), int(price)
    short = format_plan_short(days)
    dur = "selamanya (Alltime)" if days == 0 else f"selama {days} hari"
    await ctx.app.send_invoice(
        chat_id, title=f"🌐 All-Access VIP {short}"[:32],
        description=(
            f"Akses semua Channel Private VIP {dur} "
            "dengan persetujuan otomatis."
        )[:255],
        currency="XTR",
        prices=[LabeledPrice(f"All-Access {short}"[:32], price)],
        payload=f"vip_all:{price}:{days}")


async def send_vip_channel_invoice(ctx, chat_id: int, ch, days: int,
                                   price: int) -> None:
    days, price = int(days), int(price)
    short = format_plan_short(days)
    dur = "selamanya (Alltime)" if days == 0 else f"selama {days} hari"
    name = ch["name"]
    await ctx.app.send_invoice(
        chat_id, title=f"🔒 {name}"[:32],
        description=(
            f"Akses Channel Private {name} {dur} "
            "dengan persetujuan otomatis."
        )[:255],
        currency="XTR",
        prices=[LabeledPrice(f"{name[:18]} {short}"[:32], price)],
        payload=f"vip_ch:{ch['channel_id']}:{price}:{days}")


async def send_donate_invoice(ctx, chat_id: int, stars: int) -> None:
    stars = int(stars)
    await ctx.app.send_invoice(
        chat_id,
        title=f"Dukungan {stars} Stars"[:32],
        description=(
            "Dukungan sukarela untuk operasional server bot "
            "(bukan pembelian paket atau konten)."
        )[:255],
        currency="XTR",
        prices=[LabeledPrice(f"Donasi {stars} Stars", stars)],
        payload=f"donate:{stars}")


def plan_button_label(days: int, price: int, idx: int, total: int) -> str:
    if days == 0:
        return f"Alltime · {price} Stars"
    if idx == total - 1 and total > 2:
        return f"{days} Hari · {price} Stars (Hemat)"
    return f"{days} Hari · {price} Stars"


def _recommended_plan_index(plans: list[tuple[int, int]]) -> int:
    for idx, (days, _p) in enumerate(plans):
        if days == 30:
            return idx
    return len(plans) - 1


async def show_premium_plans(ctx, msg, user_id: int, *,
                             edit: bool = False) -> None:
    plans = ctx.cfg.effective_premium_plans
    has_vip = bool(ctx.cfg.premium_includes_vip_channels
                   and ctx.db.list_vip_channels(active_only=True))
    is_prem = ctx.db.is_premium(user_id, now=int(ctx.now()))
    until = int(ctx.db.premium_until(user_id) or 0) if is_prem else 0
    if len(plans) == 1:
        days, price = plans[0]
        if is_prem and is_lifetime(until):
            await msg.reply(
                f"Status saat ini: Aktif · `Selamanya (Alltime)`.\n"
                "Akunmu sudah memiliki akses Premium permanen.")
            return
        if is_prem:
            await msg.reply(
                f"Status saat ini: Aktif s/d `{format_expiry_date(until)}`. "
                "Pembelian baru otomatis memperpanjang masa aktif.")
        await send_premium_invoice(
            ctx, msg.chat.id, days=days, price=price)
        return
    perks = [
        "Bebas syarat join channel",
        "Bebas tombol sponsor",
    ]
    if ctx.cfg.premium_includes_paid_links:
        perks.append("Akses seluruh konten VIP berbayar")
    if has_vip:
        perks.append("Akses seluruh Channel Private VIP")
    status_line = ""
    if is_prem:
        if is_lifetime(until):
            status_line = "Status saat ini: Aktif · Selamanya (Alltime)."
        else:
            status_line = (
                f"Status saat ini: Aktif s/d {format_expiry_date(until)}. "
                "Pembelian baru otomatis memperpanjang masa aktif.")
    intro = " · ".join(perks) + (f" {status_line}" if status_line else "")
    trows = [
        [format_plan_duration(days), f"{price} Stars"]
        for days, price in plans
    ]
    fallback = (
        f"**Akses Premium**\n"
        f"{CARD_SEP}\n"
        + "\n".join(perks)
        + (f"\n\n{status_line}" if status_line else "")
        + f"\n{CARD_SEP}\n"
        "Pilih durasi di bawah · Pembayaran resmi via Telegram Stars"
    )
    html_doc = build_rich_doc(
        title="Akses Premium",
        intro=intro,
        table_html=build_rich_table(["Durasi", "Harga"], trows),
        footer="Pilih paket di bawah. Pembayaran resmi via Telegram Stars.")
    buttons: list[list[RichButton]] = []
    if not is_lifetime(until):
        rec_idx = _recommended_plan_index(plans)
        for idx, (days, price) in enumerate(plans):
            buttons.append([RichButton(
                plan_button_label(days, price, idx, len(plans)),
                callback_data=f"buy_premium:{days}",
                style="success" if idx == rec_idx else None)])
    if has_vip:
        buttons.append([RichButton(
            "Channel VIP", callback_data="vip_menu")])
    buttons.append([RichButton("Cara Beli Stars", callback_data="stars_guide"),
                    RichButton("Menu Utama", callback_data="menu_home")])
    await ctx.ui.send_rich(
        msg, html_doc, fallback, buttons=buttons, edit=edit)


def parse_payload(ctx, payload: str):
    """-> ('premium', price, days|None)
         | ('vip_all', price, days)
         | ('vip_ch', channel_id, price, days)
         | ('donate', stars)
         | ('link', link_id, price)
         | None.
    Payload premium lama tanpa days tetap diterima."""
    parts = (payload or "").split(":")
    if parts[0] == "donate" and len(parts) == 2 and parts[1].isdigit():
        return ("donate", int(parts[1]))
    if parts[0] == "premium" and len(parts) in (2, 3) \
            and parts[1].isdigit() \
            and (len(parts) == 2 or (parts[2].isdigit()
                                     and 0 <= int(parts[2]) <= 3650)):
        return ("premium", int(parts[1]),
                int(parts[2]) if len(parts) == 3 else None)
    if parts[0] == "vip_all" and len(parts) == 3 \
            and parts[1].isdigit() and parts[2].isdigit() \
            and 0 <= int(parts[2]) <= 3650:
        return ("vip_all", int(parts[1]), int(parts[2]))
    if parts[0] == "vip_ch" and len(parts) == 4 \
            and _CHANNEL_ID_RE.match(parts[1]) \
            and parts[2].isdigit() and parts[3].isdigit() \
            and 0 <= int(parts[3]) <= 3650:
        return ("vip_ch", int(parts[1]), int(parts[2]), int(parts[3]))
    if len(parts) == 3 and parts[0] == "link" and parts[1].isdigit() \
            and parts[2].isdigit():
        return ("link", int(parts[1]), int(parts[2]))
    return None


def _vip_ch_plan_map(ch) -> dict[int, int]:
    try:
        return dict(parse_plans_spec(ch["plans"], allow_alltime=True))
    except ValueError:
        return {}


async def pre_checkout(ctx, _, query):
    ok, why = False, "Produk tidak tersedia lagi."
    try:
        parsed = parse_payload(
            ctx,
            getattr(query, "payload", None)
            or getattr(query, "invoice_payload", "") or "")
        total = getattr(query, "total_amount", None)
        currency = getattr(query, "currency", None)
        uid = query.from_user.id
        if ctx.db.is_banned(uid):
            why = "Akunmu sedang diblokir."
        elif parsed is None:
            why = "Tagihan tidak dikenali. Silakan buat tagihan baru."
        elif currency not in (None, "XTR"):
            why = "Mata uang tidak didukung."
        elif parsed[0] == "donate":
            stars = parsed[1]
            if stars not in ctx.cfg.donate_amounts or (
                    total is not None and int(total) != stars):
                why = ("Nominal donasi tidak tersedia. Ketik /donate untuk "
                       "melihat pilihan terbaru.")
            else:
                ok = True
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
            elif is_lifetime(ctx.db.premium_until(uid)):
                why = "Akunmu sudah memiliki akses Premium Alltime."
            elif ctx.db.pending_premium_purchase(uid):
                why = ("Pembayaran Premium sebelumnya masih diproses. "
                       "Ketik /premium untuk melanjutkan.")
            else:
                ok = True
        elif parsed[0] == "vip_all":
            _, price, days = parsed
            if (days, price) not in ctx.cfg.vip_all_access_plans or (
                    total is not None and int(total) != price):
                why = ("Harga atau paket berubah. Ketik /vip untuk "
                       "membuat tagihan baru.")
            elif is_lifetime(ctx.db.vip_access_until(uid, 0)):
                why = "Akunmu sudah memiliki akses All-Access VIP Alltime."
            elif ctx.db.pending_vip_purchase(uid, 0):
                why = ("Pembayaran All-Access sebelumnya masih diproses. "
                       "Ketik /vip untuk melanjutkan.")
            else:
                ok = True
        elif parsed[0] == "vip_ch":
            _, channel_id, price, days = parsed
            ch = ctx.db.get_vip_channel(channel_id)
            if not ch or not ch["active"]:
                why = "Channel VIP ini tidak lagi tersedia."
            elif _vip_ch_plan_map(ch).get(days) != price or (
                    total is not None and int(total) != price):
                why = ("Harga atau paket berubah. Ketik /vip untuk "
                       "membuat tagihan baru.")
            elif is_lifetime(ctx.db.vip_access_until(uid, channel_id)):
                why = "Akunmu sudah memiliki akses Alltime untuk channel ini."
            elif ctx.db.pending_vip_purchase(uid, channel_id):
                why = ("Pembayaran sebelumnya masih diproses. Ketik /vip "
                       "untuk melanjutkan.")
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
            elif ctx.db.has_active_purchase(uid, link_id, now=int(ctx.now())):
                why = "Kamu sudah membeli konten ini dan aksesmu masih aktif."
            elif ctx.db.pending_purchase(uid, link_id):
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
    utama dan resume. Return None bila lolos, atau alasan penolakan."""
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
    if parsed[0] == "donate":
        if int(purchase["stars"]) != parsed[1]:
            return "jumlah donasi tidak cocok dengan tagihan"
    elif parsed[0] == "premium":
        if int(purchase["stars"]) != parsed[1]:
            return "jumlah premium tidak cocok dengan tagihan"
    elif parsed[0] == "vip_all":
        if int(purchase["stars"]) != parsed[1]:
            return "jumlah all-access VIP tidak cocok dengan tagihan"
    elif parsed[0] == "vip_ch":
        ch = ctx.db.get_vip_channel(parsed[1])
        if not ch:
            return "channel VIP tidak ditemukan"
        if int(purchase["stars"]) != parsed[2]:
            return "jumlah VIP channel tidak cocok dengan tagihan"
    else:
        link = ctx.db.get_link_by_id(parsed[1])
        if not link:
            return "link tidak ditemukan"
        if int(purchase["stars"]) != parsed[2] or \
                parsed[2] != (link["price_stars"] or 0):
            return "jumlah tidak cocok dengan harga link"
    return None


async def fulfill_purchase_row(ctx, msg, purchase) -> None:
    """Penuhi pembelian yang sudah tercatat & terverifikasi (idempoten)."""
    user = msg.from_user
    if purchase["status"] == "fulfilled" and (
            purchase["bound_link_id"] or purchase["premium_until_after"]):
        parsed0 = parse_payload(ctx, purchase["payload"] or "")
        if parsed0 and parsed0[0] == "link" and purchase["bound_link_id"]:
            bound = ctx.db.get_link_by_id(purchase["bound_link_id"])
            if bound is not None:
                await open_link(ctx, msg, bound, user, basis="purchase",
                                skip_ads=True)
                return
        await msg.reply(
            "Pembayaran ini sudah diproses. Buka ulang link-nya, cek "
            "/premium, atau buka /vip.")
        return
    problem = verify_purchase(ctx, purchase, user.id)
    if problem:
        if purchase["status"] not in ("refunded", "rejected"):
            ctx.db.set_purchase_status(
                purchase["charge_id"], "rejected", note=problem)
        log.warning("pembayaran ditolak: %s (user %s)", problem, user.id)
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
    buyer = f"@{md_escape(user.username)}" if user.username else f"`{user.id}`"

    if parsed[0] == "donate":
        created = ctx.db.fulfill_donation(purchase["charge_id"], user.id)
        fallback = (
            f"**Terima Kasih atas Dukunganmu**\n"
            f"{CARD_SEP}\n"
            f"Nominal : `{purchase['stars']} Stars`\n"
            "Status  : Tercatat · Supporter\n"
            f"{CARD_SEP}\n"
            "Dukunganmu membantu biaya server agar bot tetap aktif.")
        html_doc = build_rich_doc(
            title="Terima Kasih atas Dukunganmu",
            table_html=build_rich_table(
                ["Detail", "Keterangan"],
                [
                    ["Nominal", f"{purchase['stars']} Stars"],
                    ["Status", "Tercatat · Supporter"],
                ]),
            footer="Dukunganmu membantu biaya server agar bot tetap aktif.")
        await ctx.ui.send_rich(
            msg, html_doc, fallback,
            buttons=[[RichButton("Menu Utama", callback_data="menu_home",
                                 style="primary")]])
        if created:
            await ctx.alarm_owner(
                f"Donasi Baru\n{CARD_SEP}\n"
                f"Pengirim : {buyer}\n"
                f"Nominal  : `{purchase['stars']} Stars`")
        return

    if parsed[0] == "premium":
        fallback_days = (parsed[2] if parsed[2] is not None
                         else ctx.cfg.premium_days)
        days = (purchase["premium_days"]
                if purchase["premium_days"] is not None else fallback_days)
        until, created = ctx.db.fulfill_premium(
            purchase["charge_id"], user.id, days, now=int(ctx.now()))
        has_vip = bool(ctx.cfg.premium_includes_vip_channels
                       and ctx.db.list_vip_channels(active_only=True))
        perks = ["Bebas join channel", "bebas sponsor"]
        if ctx.cfg.premium_includes_paid_links:
            perks.append("konten VIP")
        if has_vip:
            perks.append("Channel Private VIP")
        buttons = (
            [[RichButton("Masuk Channel VIP", callback_data="vip_menu",
                         style="success")]]
            if has_vip else None
        )
        exp_str = format_expiry_date(until)
        fallback = (
            f"**Premium Aktif**\n"
            f"{CARD_SEP}\n"
            f"Status     : Aktif\n"
            f"Berlaku s/d: `{exp_str}`\n"
            f"Fasilitas  : {', '.join(perks)}\n"
            f"{CARD_SEP}\n"
            "Terima kasih! Semua fitur Premium sudah langsung aktif di akunmu.")
        html_doc = build_rich_doc(
            title="Premium Aktif",
            table_html=build_rich_table(
                ["Detail", "Keterangan"],
                [
                    ["Status", "Aktif"],
                    ["Berlaku s/d", exp_str],
                    ["Fasilitas", ", ".join(perks)],
                ]),
            footer="Semua fitur Premium sudah langsung aktif di akunmu.")
        await ctx.ui.send_rich(msg, html_doc, fallback, buttons=buttons)
        if created:
            await ctx.alarm_owner(
                f"💰 **Penjualan Baru**\n"
                f"{CARD_SEP}\n"
                f"▸ Produk  : Premium ({format_plan_duration(days)})\n"
                f"▸ Pembeli : {buyer}\n"
                f"▸ Nominal : `{purchase['stars']} Stars`")
        return

    if parsed[0] == "vip_all":
        days = (purchase["premium_days"]
                if purchase["premium_days"] is not None else parsed[2])
        until, created = ctx.db.fulfill_vip_purchase(
            purchase["charge_id"], user.id, 0, days, now=int(ctx.now()))
        exp_str = format_expiry_date(until)
        fallback = (
            f"**All-Access Channel VIP Aktif**\n"
            f"{CARD_SEP}\n"
            f"Status     : Aktif\n"
            f"Cakupan    : Semua Channel Private VIP\n"
            f"Berlaku s/d: `{exp_str}`\n"
            f"{CARD_SEP}\n"
            "Tap tombol di bawah untuk masuk otomatis ke channel VIP.")
        html_doc = build_rich_doc(
            title="All-Access Channel VIP Aktif",
            table_html=build_rich_table(
                ["Detail", "Keterangan"],
                [
                    ["Status", "Aktif"],
                    ["Cakupan", "Semua Channel Private VIP"],
                    ["Berlaku s/d", exp_str],
                ]),
            footer="Tap tombol di bawah untuk masuk otomatis ke channel VIP.")
        await ctx.ui.send_rich(
            msg, html_doc, fallback,
            buttons=[[RichButton("Masuk Channel VIP", callback_data="vip_menu",
                                 style="success")]])
        if created:
            await ctx.alarm_owner(
                f"💰 **Penjualan Baru**\n"
                f"{CARD_SEP}\n"
                f"▸ Produk  : All-Access VIP ({format_plan_duration(days)})\n"
                f"▸ Pembeli : {buyer}\n"
                f"▸ Nominal : `{purchase['stars']} Stars`")
        return

    if parsed[0] == "vip_ch":
        channel_id = parsed[1]
        ch = ctx.db.get_vip_channel(channel_id)
        if not ch or not ch["active"]:
            ctx.db.set_purchase_status(
                purchase["charge_id"], "rejected",
                note="channel VIP nonaktif")
            await msg.reply(
                f"**Pembayaran Perlu Peninjauan**\n"
                f"{CARD_SEP}\n"
                "Pembayaranmu sudah tercatat di sistem, namun channel VIP "
                "tidak lagi tersedia.\n"
                f"{CARD_SEP}\n"
                "Silakan hubungi admin untuk proses refund penuh.")
            await ctx.alarm_owner(
                f"🚨 Pembayaran VIP channel `{channel_id}` dari user "
                f"{user.id} tidak bisa dipenuhi (nonaktif); perlu refund "
                f"charge `{purchase['charge_id']}`.")
            return
        days = (purchase["premium_days"]
                if purchase["premium_days"] is not None else parsed[3])
        until, created = ctx.db.fulfill_vip_purchase(
            purchase["charge_id"], user.id, channel_id, days,
            now=int(ctx.now()))
        exp_str = format_expiry_date(until)
        btns: list[list[RichButton]] = []
        if ch["invite_link"]:
            btns.append([RichButton(
                f"Masuk: {ch['name'][:22]}", url=ch["invite_link"],
                style="success")])
        btns.append([RichButton(
            "Semua Channel VIP", callback_data="vip_menu")])
        fallback = (
            f"**Akses Channel VIP Aktif**\n"
            f"{CARD_SEP}\n"
            f"Channel    : **{md_escape(ch['name'])}**\n"
            f"Status     : Aktif\n"
            f"Berlaku s/d: `{exp_str}`\n"
            f"{CARD_SEP}\n"
            "Tap tombol Masuk di bawah lalu kirim Request to Join — bot akan "
            "menyetujui secara otomatis.")
        html_doc = build_rich_doc(
            title="Akses Channel VIP Aktif",
            table_html=build_rich_table(
                ["Detail", "Keterangan"],
                [
                    ["Channel", ch["name"]],
                    ["Status", "Aktif"],
                    ["Berlaku s/d", exp_str],
                ]),
            footer="Tap tombol Masuk lalu kirim Request to Join untuk persetujuan otomatis.")
        await ctx.ui.send_rich(msg, html_doc, fallback, buttons=btns)
        if created:
            await ctx.alarm_owner(
                f"💰 **Penjualan Baru**\n"
                f"{CARD_SEP}\n"
                f"▸ Produk  : {md_escape(ch['name'])} "
                f"({format_plan_duration(days)})\n"
                f"▸ Pembeli : {buyer}\n"
                f"▸ Nominal : `{purchase['stars']} Stars`")
        return

    _, link_id, _price = parsed
    link = ctx.db.get_link_by_id(link_id)
    if not link or link["revoked"] or (
            link["expires_at"] and link["expires_at"] <= ctx.now()):
        ctx.db.set_purchase_status(
            purchase["charge_id"], "rejected", note="link dicabut/kedaluwarsa")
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
        vip_channel_id = None
        premium_days = None
        if parsed and parsed[0] == "premium":
            premium_days = (parsed[2] if parsed[2] is not None
                            else ctx.cfg.premium_days)
        elif parsed and parsed[0] == "vip_all":
            vip_channel_id = 0
            premium_days = parsed[2]
        elif parsed and parsed[0] == "vip_ch":
            vip_channel_id = parsed[1]
            premium_days = parsed[3]
        purchase = ctx.db.record_payment_received(
            pay.telegram_payment_charge_id, user.id, link_id,
            int(pay.total_amount), pay.currency, payload,
            getattr(pay, "provider_payment_charge_id", None),
            premium_days=premium_days, vip_channel_id=vip_channel_id)
        if purchase["status"] == "fulfilled":
            await msg.reply(
                "Pembayaran ini sudah diproses. Buka ulang link-nya, cek "
                "/premium, atau buka /vip.")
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
        row = ctx.db.mark_refunded(
            refund.telegram_payment_charge_id, now=int(ctx.now()))
        if row is None:
            await ctx.alarm_owner(
                "🚨 Refund untuk charge tak dikenal: "
                f"`{refund.telegram_payment_charge_id}`.")
            return
        if ctx.enforce_user_vip_access is not None:
            await ctx.enforce_user_vip_access(row["user_id"], permanent=False)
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
            if is_lifetime(ctx.db.premium_until(query.from_user.id)):
                await query.message.reply(
                    "Akunmu sudah memiliki akses Premium Alltime.")
                return
            await send_premium_invoice(
                ctx, query.message.chat.id, days=days, price=plan_map[days])
            return
        await show_premium_plans(
            ctx, query.message, query.from_user.id, edit=True)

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
