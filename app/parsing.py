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
from .rich_ui import RawHTML, RichButton, build_rich_doc, build_rich_table, esc
from .storage.schema import is_lifetime
from .tokens import format_duration, parse_duration

log = logging.getLogger("muse-and-i")
STARTED = time.time()
ALIAS_RE = re.compile(r"^[A-Za-z0-9_-]{3,32}$")
CARD_SEP = "────────────────────"
ALLTIME_ALIASES = {"alltime", "lifetime", "forever", "selamanya"}


RESERVED_ALIASES = {"catalog", "katalog", "premium", "vip",
                    "koleksi", "riwayat"}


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
    "vipadd", "vipedit", "vipdel", "viplist",
    "coveradd", "coverlist", "coverdel",
]


ALL_COMMANDS = ["start", "help", "ping", "premium", "vip", "stars", "donate",
                "tanya", "catalog", "katalog", "koleksi", "riwayat",
                "clean", "cancel", *ADMIN_COMMANDS]


def parse_plans_spec(raw: str, allow_alltime: bool = True
                     ) -> list[tuple[int, int]]:
    """Parse '7:35,15:65,30:100,alltime:350' -> [(7,35),(15,65),(30,100),(0,350)].
    Angka '0' mentah tetap ditolak; gunakan kata 'alltime' untuk selamanya."""
    seen_days: set[int] = set()
    plans: list[tuple[int, int]] = []
    for part in (raw or "").replace(";", ",").split(","):
        part = part.strip()
        if not part:
            continue
        if ":" not in part:
            raise ValueError(
                f"Format paket salah {part!r} "
                "(contoh: 7:35,15:65,30:100,alltime:350)")
        days_raw, stars_raw = part.split(":", 1)
        days_str = days_raw.strip().lower()
        if allow_alltime and days_str in ALLTIME_ALIASES:
            days = 0
        else:
            try:
                days = int(days_str)
            except ValueError:
                raise ValueError(
                    f"Durasi/harga harus angka atau 'alltime' pada {part!r} "
                    "(contoh: 7:35,15:65,30:100,alltime:350)")
            if not 1 <= days <= 3650:
                raise ValueError(
                    f"Durasi hari harus antara 1 dan 3650 "
                    f"(atau 'alltime'), bukan {days}")
        try:
            stars = int(stars_raw.strip())
        except ValueError:
            raise ValueError(f"Harga Stars harus angka pada {part!r}")
        if not 1 <= stars <= 1_000_000:
            raise ValueError(
                f"Harga Stars harus antara 1 dan 1000000, bukan {stars}")
        if days in seen_days:
            label = "alltime" if days == 0 else f"{days} hari"
            raise ValueError(f"Durasi {label} ditulis dua kali")
        seen_days.add(days)
        plans.append((days, stars))
    if not plans:
        raise ValueError(
            "Minimal harus ada 1 paket "
            "(contoh: 7:35,15:65,30:100,alltime:350)")
    plans.sort(key=lambda p: (1 if p[0] == 0 else 0, p[0]))
    return plans


def serialize_plans(plans: list[tuple[int, int]]) -> str:
    return ",".join(
        f"{'alltime' if days == 0 else days}:{price}"
        for days, price in plans)


def format_plan_duration(days: int) -> str:
    return "Selamanya (Alltime)" if int(days) == 0 else f"{int(days)} Hari"


def format_plan_short(days: int) -> str:
    return "Alltime" if int(days) == 0 else f"{int(days)} Hari"


def format_expiry_date(ts: int) -> str:
    if is_lifetime(ts):
        return "Selamanya (Alltime)"
    return time.strftime("%d %b %Y", time.localtime(int(ts)))


def parse_vip_channel_options(args: list[str],
                              require_plan: bool = True) -> dict:
    """Parse opsi /vipadd & /vipedit (ketat/fail-closed):
    --plans 7:20,30:50,alltime:150  atau  --price 50 --days 30|alltime
    --name "Nama Channel" --desc "Deskripsi singkat"."""
    opts: dict = {"plans": None, "price": None, "days": None,
                  "name": None, "desc": None}
    value_opts = ("--plans", "--price", "--days", "--name", "--desc")
    seen: set[str] = set()
    i = 0
    while i < len(args):
        a = args[i]
        if a not in value_opts:
            raise ValueError(f"Opsi tidak dikenal: {a}")
        if a in seen:
            raise ValueError(f"Opsi {a} ditulis dua kali; tulis sekali saja.")
        if i + 1 >= len(args):
            raise ValueError(f"Opsi {a} butuh nilai.")
        value = args[i + 1]
        if value.startswith("--"):
            raise ValueError(
                f"Nilai {a} terlihat seperti opsi lain ({value!r}).")
        seen.add(a)
        i += 1
        key = a[2:]
        if key == "plans":
            opts["plans"] = parse_plans_spec(value, allow_alltime=True)
        elif key == "price":
            try:
                price = int(value)
            except ValueError:
                raise ValueError(f"--price harus angka, bukan {value!r}")
            if not 1 <= price <= 1_000_000:
                raise ValueError("--price harus antara 1 dan 1000000.")
            opts["price"] = price
        elif key == "days":
            v = value.strip().lower()
            if v in ALLTIME_ALIASES:
                opts["days"] = 0
            else:
                try:
                    days = int(v)
                except ValueError:
                    raise ValueError(
                        f"--days harus angka atau 'alltime', bukan {value!r}")
                if not 1 <= days <= 3650:
                    raise ValueError(
                        "--days harus antara 1 dan 3650 (atau 'alltime').")
                opts["days"] = days
        elif key == "name":
            name = " ".join(value.split()).strip()
            if not name or len(name) > 64:
                raise ValueError("--name wajib 1-64 karakter.")
            opts["name"] = name
        elif key == "desc":
            desc = " ".join(value.split()).strip()
            if len(desc) > 200:
                raise ValueError("--desc maksimal 200 karakter.")
            opts["desc"] = desc
        i += 1
    if opts["plans"] is not None and (
            opts["price"] is not None or opts["days"] is not None):
        raise ValueError(
            "Pilih salah satu: --plans ATAU pasangan --price + --days.")
    if opts["price"] is not None or opts["days"] is not None:
        if opts["price"] is None or opts["days"] is None:
            raise ValueError(
                "--price dan --days harus diisi bersamaan.")
        opts["plans"] = [(opts["days"], opts["price"])]
    if require_plan and opts["plans"] is None:
        raise ValueError(
            "Isi harga dengan --plans 7:20,30:50,alltime:150 "
            "atau --price 50 --days 30 (boleh --days alltime).")
    return opts


def parse_options(args: list[str]) -> dict:
    """--expires 7d --max 100 --password x --once --force --label teks
    --alias nama --price 50 --category Video --tags a,b --public

    Ketat (fail-closed): opsi tak dikenal, duplikat, nilai mirip opsi,
    --once bersama --max, dan nilai di luar rentang semuanya ValueError —
    typo tidak boleh mengubah file berbayar menjadi gratis atau sebaliknya.
    """
    opts = {"expires": None, "max": None, "password": None, "once": False,
            "force": False, "label": None, "alias": None, "price": None,
            "category": None, "tags": None, "public": False,
            "share": False, "noshare": False}
    value_opts = ("--expires", "--max", "--password", "--label", "--alias",
                  "--price", "--category", "--tags")
    flag_opts = ("--once", "--force", "--public", "--share", "--noshare")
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
    if opts["share"] and opts["noshare"]:
        raise ValueError("--share dan --noshare tidak bisa dipakai bersamaan; "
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
        "**10 Link Terakhir**"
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
                f"{r['downloads']}x ({r['unique_users']} user)"]
        if r["price_stars"]:
            meta.append(f"{r['price_stars']} Stars")
        if r["public"]:
            meta.append("Katalog")
        if r["revoked"]:
            meta.append("Dicabut")
        elif r["expires_at"] and r["expires_at"] < now_ts:
            meta.append("Kedaluwarsa")
        items.append(f"**#{r['id']}** · {title}\n" + " · ".join(meta))
    footer = f"{CARD_SEP}\nKetik `/search kata_kunci` untuk mencari link."
    return header + "\n" + "\n\n".join(items) + "\n" + footer


def build_recent_links_rich(rows, now_ts: int, own_only: bool = False) -> str:
    title = "10 Link Terakhir" + (" (Milikmu)" if own_only else "")
    trows = []
    for r in rows:
        label = r["label"]
        alias = r["alias"]
        if label and alias:
            col1 = RawHTML(f"<b>#{r['id']}</b> · {esc(label)} (<code>{esc(alias)}</code>)")
        elif alias:
            col1 = RawHTML(f"<b>#{r['id']}</b> · <code>{esc(alias)}</code>")
        elif label:
            col1 = RawHTML(f"<b>#{r['id']}</b> · {esc(label)}")
        else:
            col1 = RawHTML(f"<b>#{r['id']}</b> · Link #{r['id']}")
        meta = [f"{r['items']} file",
                f"{r['downloads']}x ({r['unique_users']} user)"]
        if r["price_stars"]:
            meta.append(f"{r['price_stars']} Stars")
        if r["public"]:
            meta.append("Katalog")
        if r["revoked"]:
            meta.append("Dicabut")
        elif r["expires_at"] and r["expires_at"] < now_ts:
            meta.append("Kedaluwarsa")
        trows.append([col1, " · ".join(meta)])
    return build_rich_doc(
        title=title,
        table_html=build_rich_table(["Link", "Ringkasan"], trows),
        footer=RawHTML("Ketik <code>/search kata_kunci</code> untuk mencari link."))


def format_search_results(rows, keyword: str, now_ts: int) -> str:
    header = f"**Hasil Pencarian ·** `{md_escape(keyword)}`\n{CARD_SEP}"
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
        meta = [f"{r['downloads']}x unduh"]
        if r["price_stars"]:
            meta.append(f"{r['price_stars']} Stars")
        if r["public"]:
            meta.append("Katalog")
        if r["revoked"]:
            meta.append("Dicabut")
        elif r["expires_at"] and r["expires_at"] < now_ts:
            meta.append("Kedaluwarsa")
        items.append(f"**#{r['id']}** · {title}\n" + " · ".join(meta))
    footer = f"{CARD_SEP}\nMenampilkan maks. 10 hasil terbaru."
    return header + "\n" + "\n\n".join(items) + "\n" + footer


def build_search_results_rich(rows, keyword: str, now_ts: int) -> str:
    trows = []
    for r in rows:
        label = r["label"]
        alias = r["alias"]
        caption = r["caption"]
        if label and alias:
            col1 = RawHTML(f"<b>#{r['id']}</b> · {esc(label)} (<code>{esc(alias)}</code>)")
        elif alias:
            col1 = RawHTML(f"<b>#{r['id']}</b> · <code>{esc(alias)}</code>")
        elif label:
            col1 = RawHTML(f"<b>#{r['id']}</b> · {esc(label)}")
        elif caption:
            col1 = RawHTML(f"<b>#{r['id']}</b> · {esc(str(caption)[:80])}")
        else:
            col1 = RawHTML(f"<b>#{r['id']}</b> · Link #{r['id']}")
        meta = [f"{r['downloads']}x unduh"]
        if r["price_stars"]:
            meta.append(f"{r['price_stars']} Stars")
        if r["public"]:
            meta.append("Katalog")
        if r["revoked"]:
            meta.append("Dicabut")
        elif r["expires_at"] and r["expires_at"] < now_ts:
            meta.append("Kedaluwarsa")
        trows.append([col1, " · ".join(meta)])
    return build_rich_doc(
        title=RawHTML(f"Hasil Pencarian · <code>{esc(keyword)}</code>"),
        table_html=build_rich_table(["Link", "Info"], trows),
        footer="Menampilkan maks. 10 hasil terbaru.")


def format_stats(stats: dict, sales: dict | None, uptime_seconds: int,
                 is_owner: bool) -> str:
    uptime = format_duration(max(0, int(uptime_seconds)))
    if not is_owner:
        return (
            f"**Statistik Link Milikmu**\n{CARD_SEP}\n"
            f"Link aktif     : `{stats['links']}` / `{stats['links_total']}`\n"
            f"File tersimpan : `{stats['files']}` file\n"
            f"Total unduh    : `{stats['downloads']}x`\n"
            f"{CARD_SEP}\n"
            f"Uptime: {uptime}")
    sales = sales or {"purchases": 0, "stars": 0, "premium_users": 0,
                      "donations_count": 0, "donations_stars": 0}
    donate_line = (
        f"Donasi         : `{sales.get('donations_count', 0)}x` · "
        f"`{sales.get('donations_stars', 0)} Stars`\n"
        if sales.get("donations_count", 0) > 0 else ""
    )
    return (
        f"**Statistik Bot**\n{CARD_SEP}\n"
        f"**Pengguna**\n"
        f"Total          : `{stats['users']}` user "
        f"(diban `{stats['banned']}` · blokir `{stats['blocked']}`)\n"
        f"Premium aktif  : `{sales['premium_users']}` user\n\n"
        f"**Gudang & Trafik**\n"
        f"Link aktif     : `{stats['links']}` / `{stats['links_total']}` "
        f"(+`{stats['bound_links']}` link pembeli)\n"
        f"File & unduh   : `{stats['files']}` file · "
        f"`{stats['downloads']}x` unduh\n\n"
        f"**Penjualan Stars**\n"
        f"Terpenuhi      : `{sales['purchases']}x` transaksi · "
        f"`{sales['stars']} Stars`\n"
        f"{donate_line}"
        f"{CARD_SEP}\n"
        f"Uptime: {uptime}")


def build_stats_rich(stats: dict, sales: dict | None, uptime_seconds: int,
                     is_owner: bool) -> str:
    uptime = format_duration(max(0, int(uptime_seconds)))
    if not is_owner:
        trows = [
            ["Link aktif", f"{stats['links']} / {stats['links_total']}"],
            ["File tersimpan", f"{stats['files']} file"],
            ["Total unduh", f"{stats['downloads']}x"],
            ["Uptime", uptime],
        ]
        return build_rich_doc(
            title="Statistik Link Milikmu",
            table_html=build_rich_table(["Metrik", "Jumlah"], trows))
    sales = sales or {"purchases": 0, "stars": 0, "premium_users": 0,
                      "donations_count": 0, "donations_stars": 0}
    trows = [
        ["Pengguna",
         f"{stats['users']} (diban {stats['banned']} · blokir {stats['blocked']})"],
        ["Premium aktif", f"{sales['premium_users']} user"],
        ["Link aktif",
         f"{stats['links']} / {stats['links_total']} (+{stats['bound_links']} pembeli)"],
        ["File tersimpan", f"{stats['files']} file"],
        ["Total unduh", f"{stats['downloads']}x"],
        ["Transaksi Stars", f"{sales['purchases']}x · {sales['stars']} Stars"],
    ]
    if sales.get("donations_count", 0) > 0:
        trows.append([
            "Donasi",
            f"{sales['donations_count']}x · {sales['donations_stars']} Stars"])
    trows.append(["Uptime", uptime])
    return build_rich_doc(
        title="Statistik Bot",
        table_html=build_rich_table(["Metrik", "Jumlah"], trows))


def build_user_help_rich(bot_username: str, paid_perk: str) -> str:
    rows = [
        [RawHTML("<code>/catalog</code>"), "Jelajahi koleksi per kategori & terlaris"],
        [RawHTML("<code>/koleksi</code>"), "Riwayat konten & pembelian saya (bisa cari)"],
        [RawHTML("<code>/vip</code>"), "Daftar & akses channel private VIP"],
        [RawHTML("<code>/premium</code>"), f"Akses tanpa batas{paid_perk}"],
        [RawHTML("<code>/stars</code>"), "Panduan isi Telegram Stars & berlangganan"],
        [RawHTML("<code>/donate</code>"), "Dukung operasional server bot"],
        [RawHTML("<code>/tanya</code>"), "Tanya bantuan AI seputar bot & langganan"],
        [RawHTML(f"<code>@{esc(bot_username)} kata</code>"), "Cari cepat dari chat mana pun"],
        [RawHTML("<code>/clean</code>"), "Bersihkan layar chat bot"],
        [RawHTML("<code>/ping</code>"), "Cek status dan latensi bot"],
        [RawHTML("<code>/cancel</code>"), "Batalkan input password atau sesi bantuan"],
    ]
    return build_rich_doc(
        title="Panduan Singkat",
        intro="Buka link konten yang dibagikan, selesaikan verifikasi bila diminta, dan file langsung dikirim.",
        table_html=build_rich_table(["Perintah", "Kegunaan"], rows),
        footer="Gunakan tombol di bawah untuk kembali ke menu utama.")


def is_video(msg) -> bool:
    doc = getattr(msg, "document", None)
    mime = getattr(doc, "mime_type", "") or ""
    return bool(getattr(msg, "video", None) or getattr(msg, "video_note", None)
                or mime.startswith("video/"))


def access_rich_buttons(cfg: Config, link_id: int,
                        rng=random) -> list[list[RichButton]]:
    """Tombol konten (accent success) terselip di antara sponsor netral."""
    rows: list[list[RichButton]] = [[RichButton(
        "Buka Konten", callback_data=f"deliver:{link_id}", style="success")]]
    if cfg.ads_enabled and cfg.ads_links and cfg.ads_count > 0:
        links = [cfg.ads_links[i % len(cfg.ads_links)]
                 for i in range(cfg.ads_count)]
        for url in links:
            rows.insert(rng.randint(0, len(rows)),
                        [RichButton(cfg.ads_button_text, url=url)])
    return rows


def access_buttons(cfg: Config, link_id: int, rng=random):
    """Versi Pyrofork dari access_rich_buttons (kompatibilitas test/caller)."""
    return [[b.to_pyrogram() for b in row]
            for row in access_rich_buttons(cfg, link_id, rng=rng)]


def media_info(msg: Message) -> tuple[str | None, str | None]:
    media = (msg.document or msg.video or msg.audio or msg.photo
             or msg.animation or msg.voice or msg.video_note or msg.sticker)
    unique = getattr(media, "file_unique_id", None)
    caption = msg.caption or getattr(media, "file_name", None) or msg.text
    return unique, caption


USER_HELP_TEXT = f"""**Panduan Singkat**
{CARD_SEP}
Buka Konten : Klik link yang dibagikan, ikuti verifikasi, file langsung dikirim.
Katalog     : Ketik /catalog untuk melihat koleksi & daftar terlaris.
Koleksi     : Ketik /koleksi untuk riwayat konten & pembelian saya.
Channel VIP : Ketik /vip untuk melihat & mengakses channel private VIP.
Premium     : Ketik /premium (30 hari atau Alltime via Stars){{paid_perk}}.
Isi Stars   : Ketik /stars untuk panduan beli/isi saldo Telegram Stars.
Donasi      : Ketik /donate untuk mendukung operasional server bot.
Bantuan AI  : Ketik /tanya untuk tanya seputar bot & cara berlangganan.
Cari Cepat  : Ketik `@bot kata_kunci` di chat mana pun.
Lainnya     : /clean (bersihkan layar) · /ping (cek status) · /cancel (batal input).
{CARD_SEP}
Gunakan tombol di bawah untuk akses cepat."""


ADMIN_HELP_TEXT = f"""**Panduan Admin**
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
▸ /genlink — reply file: `/genlink --alias nama --expires 7d --max 100 --password rahasia --once --price 50 --category Video --tags anime,hd --public --label teks --force --share|--noshare`
  · `--public` wajib agar tampil di katalog; `--category/--tags` hanya metadata
  · `--price` menjual via Stars; `--max` = kuota unduh per pembeli
  · `--share` / `--noshare` mengatur auto-share link ke channel promo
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


HELP_TEXT = f"""**Panduan Owner & Admin**
{CARD_SEP}
**Umum**
▸ /start — mulai / ambil file dari link
▸ /help — panduan ini
▸ /ping — cek status & koneksi bot
▸ /premium — beli/perpanjang Premium (Telegram Stars)
▸ /vip — daftar & akses channel private VIP
▸ /catalog — jelajahi katalog per kategori (juga /katalog)
▸ Inline: ketik `@bot kata_kunci` di chat mana pun untuk mencari katalog
▸ /cancel — batalkan prompt password yang sedang aktif

**Admin**
▸ Kirim/forward file atau album ke bot → otomatis dibuatkan link
▸ /menu — panel admin (tombol)
▸ /genlink — reply file: `/genlink --alias nama --expires 7d --max 100 --password rahasia --once --price 50 --category Video --tags anime,hd --public --label teks --force --share|--noshare`
  · `--public` wajib agar tampil di katalog; `--category/--tags` hanya metadata
  · `--price` menjual via Stars; `--max` = kuota unduh per pembeli
  · `--share` / `--noshare` mengatur auto-share link ke channel promo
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
▸ /vipadd — `/vipadd <channel_id> --plans 7:20,30:50,alltime:150 --name "Nama" --desc "Info"`
▸ /vipedit — `/vipedit <channel_id> [--plans ...] [--name ...] [--desc ...]`
▸ /vipdel — `/vipdel <channel_id>` nonaktifkan & cabut invite link VIP
▸ /viplist — daftar semua channel VIP & jumlah member aktif
▸ /coveradd · /coverlist · /coverdel — kelola gambar cover promo di database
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
