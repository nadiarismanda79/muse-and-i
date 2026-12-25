"""Fungsi murni tanpa state: parsing opsi dan format pesan.

Dipakai handler dan facade app.bot; tidak menyentuh DB, client,
atau state bersama apa pun.
"""
from __future__ import annotations

import logging
import random
import re
import shlex
import time

from pyrogram.types import InlineKeyboardButton, Message

from .config import Config
from .tokens import format_duration, parse_duration

log = logging.getLogger("muse-and-i")
STARTED = time.time()
ALIAS_RE = re.compile(r"^[A-Za-z0-9_-]{3,32}$")
CARD_SEP = "────────────────────"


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


def user_mention(user) -> str:
    name = md_escape(getattr(user, "first_name", None) or "teman")
    uid = getattr(user, "id", None)
    return f"[{name}](tg://user?id={uid})" if uid else name


def format_recent_links(rows, now_ts: int, own_only: bool = False) -> str:
    header = (
        "🔗 **10 Link Terakhir**"
        + (" (Milikmu)" if own_only else "")
        + f"\n{CARD_SEP}"
    )
    items = []
    for r in rows:
        label = r["label"]
        alias = r["alias"]
        if label and alias:
            title = f"{md_escape(label)} (`{md_escape(alias)}`)"
        elif alias:
            title = f"`{md_escape(alias)}`"
        elif label:
            title = md_escape(label)
        else:
            title = f"Link #{r['id']}"
        meta = [f"{r['items']} file",
                f"⬇️ {r['downloads']}x ({r['unique_users']} user)"]
        if r["price_stars"]:
            meta.append(f"⭐ {r['price_stars']}")
        if r["public"]:
            meta.append("🌐 Katalog")
        if r["revoked"]:
            meta.append("Dicabut")
        elif r["expires_at"] and r["expires_at"] < now_ts:
            meta.append("Kedaluwarsa")
        items.append(f"**#{r['id']}** · {title}\n" + " · ".join(meta))
    footer = f"{CARD_SEP}\nKetik `/search kata_kunci` untuk mencari link."
    return header + "\n" + "\n\n".join(items) + "\n" + footer


def format_search_results(rows, keyword: str, now_ts: int) -> str:
    header = f"🔎 **Hasil Pencarian ·** `{md_escape(keyword)}`\n{CARD_SEP}"
    items = []
    for r in rows:
        label = r["label"]
        alias = r["alias"]
        caption = r["caption"]
        if label and alias:
            title = f"{md_escape(label)} (`{md_escape(alias)}`)"
        elif alias:
            title = f"`{md_escape(alias)}`"
        elif label:
            title = md_escape(label)
        elif caption:
            title = md_escape(str(caption)[:80])
        else:
            title = f"Link #{r['id']}"
        meta = [f"⬇️ {r['downloads']}x"]
        if r["price_stars"]:
            meta.append(f"⭐ {r['price_stars']}")
        if r["public"]:
            meta.append("🌐 Katalog")
        if r["revoked"]:
            meta.append("Dicabut")
        elif r["expires_at"] and r["expires_at"] < now_ts:
            meta.append("Kedaluwarsa")
        items.append(f"**#{r['id']}** · {title}\n▸ " + " · ".join(meta))
    footer = f"{CARD_SEP}\nMenampilkan maks. 10 hasil terbaru."
    return header + "\n" + "\n\n".join(items) + "\n" + footer


def format_stats(stats: dict, sales: dict | None, uptime_seconds: int,
                 is_owner: bool) -> str:
    uptime = format_duration(max(0, int(uptime_seconds)))
    if not is_owner:
        return (
            f"📊 **Statistik Link Milikmu**\n{CARD_SEP}\n"
            f"▸ Link aktif    : `{stats['links']}` / `{stats['links_total']}`\n"
            f"▸ File tersimpan: `{stats['files']}` file\n"
            f"▸ Total unduh   : `{stats['downloads']}x`\n"
            f"{CARD_SEP}\n"
            f"⏱️ Uptime: {uptime}")
    sales = sales or {"purchases": 0, "stars": 0, "premium_users": 0}
    return (
        f"📊 **Statistik Bot**\n{CARD_SEP}\n"
        f"**Pengguna**\n"
        f"▸ Total         : `{stats['users']}` user "
        f"(diban `{stats['banned']}` · blokir `{stats['blocked']}`)\n"
        f"▸ Premium aktif : `{sales['premium_users']}` user\n\n"
        f"**Gudang & Trafik**\n"
        f"▸ Link aktif    : `{stats['links']}` / `{stats['links_total']}` "
        f"(+`{stats['bound_links']}` link pembeli)\n"
        f"▸ File & unduh  : `{stats['files']}` file · "
        f"`{stats['downloads']}x` unduh\n\n"
        f"**Penjualan Stars**\n"
        f"▸ Terpenuhi     : `{sales['purchases']}x` transaksi · "
        f"`{sales['stars']} Stars`\n"
        f"{CARD_SEP}\n"
        f"⏱️ Uptime: {uptime}")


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


USER_HELP_TEXT = f"""📖 **Panduan Singkat**
{CARD_SEP}
▸ Buka Konten : Klik link yang dibagikan, ikuti verifikasi, file langsung dikirim.
▸ Katalog     : Ketik /catalog untuk melihat koleksi & daftar terlaris.
▸ Cari Cepat  : Ketik `@bot kata_kunci` di chat mana pun.
▸ Premium     : Ketik /premium (7, 15, atau 30 hari via Stars){{paid_perk}}.
▸ Lainnya     : /ping (cek status) · /cancel (batal input password).
{CARD_SEP}
Gunakan tombol di bawah untuk akses cepat."""


ADMIN_HELP_TEXT = f"""📖 **Panduan Admin**
{CARD_SEP}
**Umum**
▸ /start — mulai / ambil file dari link
▸ /help — panduan ini
▸ /ping — cek status & koneksi bot
▸ /premium — pilih paket Premium (Telegram Stars)
▸ /catalog — jelajahi katalog per kategori (juga /katalog)
▸ Inline: ketik `@bot kata_kunci` di chat mana pun untuk mencari katalog
▸ /cancel — batalkan prompt password yang sedang aktif

**Admin**
▸ Kirim/forward file atau album ke bot → otomatis dibuatkan link
▸ /menu — panel admin (tombol)
▸ /genlink — reply file: `/genlink --alias nama --expires 7d --max 100 --password rahasia --once --price 50 --category Video --tags anime,hd --public --label teks --force`
  · `--public` wajib agar tampil di katalog; `--category/--tags` hanya metadata
  · `--price` menjual via Stars; `--max` = kuota unduh per pembeli
  · `--password` minimal 6 karakter dan tidak boleh berbentuk perintah bot; 20 tebakan salah/10 menit mengunci link 30 menit
  · admin non-owner hanya mengelola link buatannya sendiri
▸ /links — 10 link terakhir + statistik unduh (milik sendiri)
▸ /revoke — `/revoke <token|alias|#id>` (link berbayar: akses pembeli ikut tercabut)
▸ /publish · /unpublish — tampilkan / tarik link dari katalog
▸ /extend — `/extend <token|alias|#id> 7d` (link permanen tidak diubah)
▸ /search — cari dari label/alias/kategori/tag/caption (milik sendiri)
▸ /stats — statistik link milikmu
▸ /ban · /unban — `/ban <user_id>` (hanya user biasa, dan hanya mencabut ban buatanmu sendiri)
{CARD_SEP}
Gunakan /menu untuk akses cepat ke statistik & link terbaru."""


HELP_TEXT = f"""📖 **Panduan Owner & Admin**
{CARD_SEP}
**Umum**
▸ /start — mulai / ambil file dari link
▸ /help — panduan ini
▸ /ping — cek status & koneksi bot
▸ /premium — beli/perpanjang Premium (Telegram Stars)
▸ /catalog — jelajahi katalog per kategori (juga /katalog)
▸ Inline: ketik `@bot kata_kunci` di chat mana pun untuk mencari katalog
▸ /cancel — batalkan prompt password yang sedang aktif

**Admin**
▸ Kirim/forward file atau album ke bot → otomatis dibuatkan link
▸ /menu — panel admin (tombol)
▸ /genlink — reply file: `/genlink --alias nama --expires 7d --max 100 --password rahasia --once --price 50 --category Video --tags anime,hd --public --label teks --force`
  · `--public` wajib agar tampil di katalog; `--category/--tags` hanya metadata
  · `--price` menjual via Stars; `--max` = kuota unduh per pembeli
  · `--password` minimal 6 karakter dan tidak boleh berbentuk perintah bot; 20 tebakan salah/10 menit mengunci link 30 menit
  · admin non-owner hanya mengelola link buatannya sendiri
▸ /links — 10 link terakhir + statistik unduh (admin non-owner: milik sendiri)
▸ /revoke — `/revoke <token|alias|#id>` (link berbayar: akses pembeli ikut tercabut)
▸ /publish · /unpublish — tampilkan / tarik link dari katalog
▸ /extend — `/extend <token|alias|#id> 7d` (link permanen tidak diubah)
▸ /search — cari dari label/alias/kategori/tag/caption (admin non-owner: milik sendiri)
▸ /stats · /users — statistik bot
▸ /ban · /unban — `/ban <user_id>` (admin non-owner: hanya user biasa, dan hanya mencabut ban buatanmu sendiri)

**Owner saja**
▸ /batch — `/batch <id_awal> <id_akhir> [opsi sama seperti /genlink]`
▸ /broadcast — reply pesan atau `/broadcast teks` (antrean persisten)
▸ /cancelbroadcast — `/cancelbroadcast <id>`
▸ /resetfsub — `/resetfsub <user_id>` reset assignment force-subscribe
▸ /backup — salinan database + checksum SHA-256
▸ /export — ekspor katalog publik ke CSV
▸ /refund — `/refund <charge_id>` kembalikan Stars + cabut entitlement
{CARD_SEP}
Gunakan /menu untuk membuka panel kontrol."""


def help_text_for(ctx, user_id: int, bot_username: str) -> str:
    mention = "@" + bot_username
    if user_id == ctx.cfg.owner_id:
        return HELP_TEXT.replace("@bot", mention)
    if ctx.is_admin(user_id):
        return ADMIN_HELP_TEXT.replace("@bot", mention)
    paid_perk = (" — bebas join, sponsor & semua konten VIP"
                 if ctx.cfg.premium_includes_paid_links
                 else " — bebas join & sponsor")
    return USER_HELP_TEXT.replace("@bot", mention).format(
        paid_perk=paid_perk)
