"""Environment configuration with total fail-fast validation.

Prinsip: nilai yang salah/tidak masuk akal = bot menolak start dengan pesan
yang menyebut variabelnya. TIDAK ada clamp diam-diam — typo tidak boleh
mengubah mode keamanan, harga, atau masa aktif tanpa sepengetahuan owner.
"""
from __future__ import annotations

import os
import pathlib
import re
import urllib.parse
from dataclasses import dataclass, field

PROJECT_ROOT = pathlib.Path(__file__).resolve().parent.parent

KNOWN_ENV_VARS = {
    "API_ID", "API_HASH", "BOT_TOKEN", "OWNER_ID", "DB_CHANNEL", "ADMINS",
    "FORCE_SUB_CHANNELS", "FORCE_SUB_POOL", "FORCE_SUB_FIXED",
    "FORCE_SUB_ACTIVE", "FORCE_SUB_ROTATE_DAYS", "FORCE_SUB_MODE",
    "FORCE_SUB_RECHECK_HOURS", "FORCE_SUB_LOCK_DAYS",
    "FORCE_SUB_INVITE_LINKS", "DEFAULT_LINK_TTL", "AUTO_DELETE_SECONDS",
    "PROTECT_CONTENT", "VIDEO_LINK_TTL", "VIDEO_AUTO_DELETE_SECONDS",
    "ADS_ENABLED", "ADS_COUNT", "ADS_LINKS", "ADS_BUTTON_TEXT",
    "NOTIFY_DOWNLOADS", "EXPIRY_REMINDER_HOURS", "QR_ENABLED",
    "PREMIUM_PRICE_STARS", "PREMIUM_DAYS", "PREMIUM_PLANS",
    "PREMIUM_INCLUDES_PAID_LINKS", "PREMIUM_INCLUDES_VIP_CHANNELS",
    "VIP_ALL_ACCESS_PLANS", "VIP_EXPIRY_REMINDER_HOURS",
    "DONATE_AMOUNTS", "OPENROUTER_API_KEY", "OPENROUTER_MODEL",
    "CS_MAX_DAILY_PER_USER", "CS_MAX_INPUT_CHARS", "CS_MAX_OUTPUT_TOKENS",
    "AUTO_SHARE_CHANNELS", "AUTO_SHARE_STRATEGY", "AUTO_SHARE_TRIGGER",
    "AUTO_SHARE_ALLOW_ADMINS", "AUTO_SHARE_SKIP_PASSWORD",
    "AUTO_SHARE_DEFAULT_CAPTION", "AUTO_SHARE_PROMO_FOOTER",
    "LINK_PREVIEW_MODE", "PROMO_IMAGES_DIR", "PROMO_IMAGE_URLS",
    "IDLE_CLEAN_MINUTES", "SINGLE_ACTIVE_PANEL", "LOG_CHANNEL",
    "DATABASE_PATH", "EVENTS_RETENTION_DAYS", "START_MESSAGE",
    "FORCE_SUB_MESSAGE",
}
# Prefix khas bot ini: nama tak dikenal dengan prefix ini di environment
# host hampir pasti typo (mis. FORCE_SUB_MOD) dan ditolak. Prefix generik
# lintas aplikasi (API_, DB_, DATABASE_, BOT_, ADMIN, START_, OWNER_)
# SENGAJA tidak dicek di os.environ: di VPS/PaaS variabel seperti
# DATABASE_URL/API_KEY/DB_HOST milik layanan lain tidak boleh membuat
# bot menolak start. Typo di file .env tetap tertangkap penuh lewat
# pemeriksaan semua key .env terhadap KNOWN_ENV_VARS di from_env().
KNOWN_ENV_PREFIXES = (
    "FORCE_SUB_", "ADS_", "PREMIUM_", "VIP_", "VIDEO_", "AUTO_DELETE_",
    "DEFAULT_LINK_", "EXPIRY_", "EVENTS_", "NOTIFY_", "QR_",
    "PROTECT_", "DONATE_", "OPENROUTER_", "CS_",
    "AUTO_SHARE_", "LINK_PREVIEW_", "PROMO_",
    "IDLE_CLEAN_", "SINGLE_ACTIVE_", "LOG_",
)
_BOT_TOKEN_RE = re.compile(r"^\d{5,}:[A-Za-z0-9_-]{30,}$")
_API_HASH_RE = re.compile(r"^[0-9a-fA-F]{32}$")
_CHANNEL_ID_RE = re.compile(r"^-100\d+$")


def _fail(name: str, msg: str):
    raise SystemExit(f"Konfigurasi tidak valid — {name}: {msg}")


def _bool(name: str, raw: str | None, default: bool) -> bool:
    if raw is None or raw.strip() == "":
        return default
    v = raw.strip().lower()
    if v in ("1", "true", "yes", "on"):
        return True
    if v in ("0", "false", "no", "off"):
        return False
    _fail(name, f"nilai boolean tidak valid {raw!r} (pakai true/false)")


def _check_url(name: str, url: str, invite: bool = False):
    if any(c.isspace() for c in url):
        _fail(name, f"URL tidak valid {url!r} (mengandung spasi)")
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc \
            or ("." not in parsed.netloc
                and parsed.hostname != "localhost"):
        _fail(name, f"URL tidak valid {url!r} (contoh: "
                    "https://contoh.com/halaman)")
    if invite and parsed.hostname not in ("t.me", "telegram.me"):
        _fail(name, f"URL invite harus domain t.me, bukan {url!r}")


def is_gdrive_viewer_url(url: str) -> bool:
    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or "").lower()
    path = (parsed.path or "").lower()
    return host == "drive.google.com" and (
        path.startswith("/file/") or path.startswith("/open")
        or path.startswith("/drive/"))


def _check_promo_image_url(name: str, url: str):
    _check_url(name, url)
    if is_gdrive_viewer_url(url):
        _fail(name,
              f"URL Google Drive tidak didukung ({url!r}) karena berupa "
              "halaman viewer HTML, bukan file gambar langsung. Gunakan "
              "/coveradd (reply foto), folder ./images/, Cloudflare Pages "
              "(pages.dev), atau GitHub Raw.")


def _urls(name: str, raw: str, promo_image: bool = False) -> list[str]:
    out = []
    for part in (raw or "").replace(";", ",").split(","):
        part = part.strip()
        if not part:
            continue
        if promo_image:
            _check_promo_image_url(name, part)
        else:
            _check_url(name, part)
        out.append(part)
    return out


def _ids(name: str, raw: str, kind: str) -> list[int]:
    """kind='user' -> ID positif; kind='channel' -> ID negatif (-100...)."""
    out = []
    for part in (raw or "").replace(";", ",").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            value = int(part)
        except ValueError:
            _fail(name, f"ID tidak valid {part!r} (harus angka, bukan "
                        "@username; contoh channel -1001234567890)")
        if kind == "user" and not 1 <= value <= 2**63 - 1:
            _fail(name, f"ID user harus positif dan masuk akal, "
                        f"bukan {value}")
        if kind == "channel" and not _CHANNEL_ID_RE.match(part):
            _fail(name, f"ID channel harus bentuk -100..., bukan {value}")
        out.append(value)
    return list(dict.fromkeys(out))


def _invite_links(name: str, raw: str) -> dict[int, str]:
    """Format: -100123=https://t.me/+abc,-100456=https://t.me/+def"""
    out: dict[int, str] = {}
    for part in (raw or "").split(","):
        part = part.strip()
        if not part:
            continue
        if "=" not in part:
            _fail(name, f"format salah {part!r} (contoh: "
                        "-1001234567890=https://t.me/+kodeinvite)")
        cid_raw, url = part.split("=", 1)
        try:
            cid = int(cid_raw.strip())
        except ValueError:
            _fail(name, f"ID channel tidak valid {cid_raw!r}")
        url = url.strip()
        if not _CHANNEL_ID_RE.match(cid_raw.strip()):
            _fail(name, f"ID channel harus bentuk -100..., bukan {cid}")
        _check_url(name, url, invite=True)
        out[cid] = url
    return out


def _premium_plans(name: str, raw: str) -> list[tuple[int, int]]:
    """Format: 30:100,alltime:250 -> [(30,100),(0,250)]."""
    from .parsing import parse_plans_spec
    try:
        return parse_plans_spec(raw, allow_alltime=True)
    except ValueError as e:
        _fail(name, str(e))


def _donate_amounts(name: str, raw: str) -> list[int]:
    """Format: 10,25,50,100 -> [10, 25, 50, 100]. Kosong menonaktifkan donasi."""
    if not (raw or "").strip():
        return []
    seen: set[int] = set()
    amounts: list[int] = []
    for part in raw.replace(";", ",").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            value = int(part)
        except ValueError:
            _fail(name, f"nominal harus angka, bukan {part!r}")
        if not 1 <= value <= 1_000_000:
            _fail(name, f"nominal harus antara 1 dan 1000000, bukan {value}")
        if value in seen:
            _fail(name, f"nominal {value} ditulis dua kali")
        seen.add(value)
        amounts.append(value)
    if len(amounts) > 10:
        _fail(name, "maksimal 10 pilihan nominal donasi")
    amounts.sort()
    return amounts


@dataclass
class Config:
    api_id: int
    api_hash: str
    bot_token: str
    owner_id: int
    db_channel: int
    admins: list[int] = field(default_factory=list)
    force_sub_channels: list[int] = field(default_factory=list)
    database_path: str = "data/bot.db"
    default_link_ttl: int | None = 7 * 86400
    auto_delete_seconds: int = 0  # 0 = keep delivered files
    start_message: str = (
        "Halo {first_name}\n"
        "────────────────────\n"
        "Selamat datang di koleksi file & konten pilihan.\n"
        "Punya link konten? Tinggal buka, bot langsung kirim filenya ke sini.\n\n"
        "▸ Lihat koleksi tersedia lewat Katalog\n"
        "▸ Cari cepat dari chat mana pun lewat inline bot\n"
        "────────────────────\n"
        "Mau akses instan tanpa syarat join channel & tanpa sponsor?\n"
        "Cek paket /premium (7, 15, atau 30 hari via Telegram Stars)."
    )
    force_sub_message: str = (
        "Halo {first_name}\n"
        "────────────────────\n"
        "**Akses Terkunci**\n\n"
        "Konten yang kamu pilih butuh verifikasi singkat:\n"
        "▸ Join channel di bawah terlebih dahulu\n"
        "▸ Setelah itu tap tombol **Saya Sudah Join**\n"
        "────────────────────\n"
        "Ingin langsung buka tanpa syarat join & tanpa sponsor?\n"
        "Gunakan /premium (tersedia 7, 15, dan 30 hari)."
    )
    protect_content: bool = True  # default ON: no forward/save
    video_link_ttl: int | None = None  # None = video links never expire
    video_auto_delete_seconds: int = 0  # 0 = delivered videos are kept
    ads_enabled: bool = False
    ads_count: int = 2
    ads_links: list[str] = field(default_factory=list)
    ads_button_text: str = "Sponsor — kunjungi di sini"
    # Rotasi force-subscribe
    force_sub_pool: list[int] = field(default_factory=list)
    force_sub_fixed: list[int] = field(default_factory=list)
    force_sub_active: int = 2
    force_sub_rotate_days: int = 3
    force_sub_mode: str = "balanced"  # strict | balanced | loose
    force_sub_recheck_hours: float = 6
    force_sub_lock_days: int = 30
    force_sub_invite_links: dict[int, str] = field(default_factory=dict)
    # Manajer
    notify_downloads: bool = True
    expiry_reminder_hours: float = 24
    qr_enabled: bool = True
    events_retention_days: int = 365  # 0 = simpan selamanya
    # Toko (Telegram Stars)
    premium_price_stars: int = 100
    premium_days: int = 30
    premium_plans: list[tuple[int, int]] = field(default_factory=list)
    premium_includes_paid_links: bool = True
    premium_includes_vip_channels: bool = False
    vip_all_access_plans: list[tuple[int, int]] = field(default_factory=list)
    vip_expiry_reminder_hours: float = 24
    donate_amounts: list[int] = field(
        default_factory=lambda: [10, 25, 50, 100])
    openrouter_api_key: str = ""
    openrouter_model: str = "deepseek/deepseek-chat-v3-0324"
    cs_max_daily_per_user: int = 10
    cs_max_input_chars: int = 300
    cs_max_output_tokens: int = 250
    # Auto-share channel & cover promo hybrid
    auto_share_channels: list[int] = field(default_factory=list)
    auto_share_strategy: str = "round_robin"  # all | random | round_robin
    auto_share_trigger: str = "confirm"  # confirm | auto
    auto_share_allow_admins: bool = False
    auto_share_skip_password: bool = True
    auto_share_default_caption: str = (
        "Konten baru sudah siap. Tap tombol di bawah untuk langsung "
        "buka filenya."
    )
    auto_share_promo_footer: str = (
        "Mau langsung buka tanpa ribet?\n"
        "Aktifkan Premium untuk akses instan bebas join channel & sponsor, "
        "atau gabung Channel VIP untuk koleksi private eksklusif yang update "
        "rutin."
    )
    link_preview_mode: str = "promo"  # promo | qr | none
    promo_images_dir: str = "images"
    promo_image_urls: list[str] = field(default_factory=list)
    # Clean App Mode & Log Channel
    idle_clean_minutes: int = 60  # 0 = mati; 5..2760 menit (maks 46 jam)
    single_active_panel: bool = True
    log_channel: int | None = None
    start_message_custom: bool = False

    @property
    def effective_premium_plans(self) -> list[tuple[int, int]]:
        if self.premium_plans:
            return list(self.premium_plans)
        return [(self.premium_days, self.premium_price_stars)]

    @property
    def admin_ids(self) -> set[int]:
        return {self.owner_id, *self.admins}

    @property
    def force_sub_all_channels(self) -> list[int]:
        return list(dict.fromkeys(
            [*self.force_sub_fixed, *self.force_sub_pool,
             *self.force_sub_channels]))

    @classmethod
    def from_env(cls, env_file=None) -> "Config":
        from .tokens import parse_duration

        # Semua key di file .env pasti milik bot ini: key tak dikenal
        # apa pun di sana adalah typo (termasuk tanpa prefix khas).
        if env_file is not None and pathlib.Path(env_file).is_file():
            from dotenv import dotenv_values
            unknown_file = sorted(
                k for k in dotenv_values(env_file)
                if k not in KNOWN_ENV_VARS)
            if unknown_file:
                _fail(", ".join(unknown_file),
                      "variabel tidak dikenal di file .env (typo?) — bot "
                      "menolak start daripada mengabaikannya diam-diam. "
                      "Periksa ejaannya terhadap .env.example.")

        missing = [k for k in ("API_ID", "API_HASH", "BOT_TOKEN",
                               "OWNER_ID", "DB_CHANNEL")
                   if not (os.getenv(k) or "").strip()]
        if missing:
            raise SystemExit(
                "Environment belum lengkap: " + ", ".join(missing)
                + "\nSalin .env.example menjadi .env lalu isi nilainya.")
        for name in ("API_HASH", "BOT_TOKEN"):
            if os.environ[name].strip().upper().startswith("REPLACE"):
                _fail(name, "masih berisi nilai contoh REPLACE_* dari "
                            ".env.example; isi nilai aslinya")
        unknown = sorted(
            k for k in os.environ
            if k not in KNOWN_ENV_VARS
            and k.startswith(KNOWN_ENV_PREFIXES))
        if unknown:
            _fail(", ".join(unknown),
                  "variabel tidak dikenal (typo?) — bot menolak start "
                  "daripada mengabaikannya diam-diam. Periksa ejaannya "
                  "terhadap .env.example.")
        if not _API_HASH_RE.match(os.environ["API_HASH"].strip()):
            _fail("API_HASH", "harus 32 karakter heksadesimal dari "
                              "my.telegram.org")
        if not _BOT_TOKEN_RE.match(os.environ["BOT_TOKEN"].strip()):
            _fail("BOT_TOKEN", "format tidak valid (bentuknya "
                               "123456789:AAE... dari @BotFather)")

        def _int(name, default, lo, hi):
            raw = os.getenv(name, default)
            try:
                value = int(str(raw).strip())
            except ValueError:
                _fail(name, f"harus angka, bukan {raw!r}")
            if not lo <= value <= hi:
                _fail(name, f"harus antara {lo} dan {hi}, bukan {value}")
            return value

        def _float(name, default, lo, hi):
            raw = os.getenv(name, default)
            try:
                value = float(str(raw).strip())
            except ValueError:
                _fail(name, f"harus angka, bukan {raw!r}")
            if not lo <= value <= hi:
                _fail(name, f"harus antara {lo} dan {hi}, bukan {value}")
            return value

        def _duration(name, default):
            raw = os.getenv(name, default)
            try:
                return parse_duration(raw)
            except ValueError as e:
                _fail(name, str(e))

        mode_raw = os.getenv("FORCE_SUB_MODE", "balanced")
        mode = mode_raw.strip().lower()
        if mode not in ("strict", "balanced", "loose"):
            _fail("FORCE_SUB_MODE",
                  f"harus strict/balanced/loose, bukan {mode_raw!r}")

        database_path = os.getenv("DATABASE_PATH", "data/bot.db").strip()
        # Path relatif di-resolve terhadap folder project, bukan cwd:
        # systemd/cron dari folder lain tidak membuat bot "kehilangan"
        # database-nya.
        if database_path and not pathlib.PurePath(
                database_path).parent.name:
            _fail("DATABASE_PATH",
                  "harus menyertakan folder, contoh data/bot.db — file "
                  "session & heartbeat tinggal di folder yang sama")
        if database_path and not pathlib.PurePath(
                database_path).is_absolute():
            database_path = str(PROJECT_ROOT / database_path)
        if not database_path or database_path == ":memory:":
            _fail("DATABASE_PATH", "tidak boleh kosong (database temporer "
                                   "akan menghilangkan semua data)")
        if not pathlib.PurePath(database_path).parent.name:
            _fail("DATABASE_PATH",
                  "harus menyertakan folder, contoh data/bot.db — file "
                  "session & heartbeat tinggal di folder yang sama")
        if not database_path.endswith(".db"):
            _fail("DATABASE_PATH", "harus berakhiran .db, contoh data/bot.db")

        ads_enabled = _bool("ADS_ENABLED", os.getenv("ADS_ENABLED"), False)
        ads_count = _int("ADS_COUNT", "2", 0, 10)
        ads_links = _urls("ADS_LINKS", os.getenv("ADS_LINKS", ""))
        if ads_enabled and (not ads_links or ads_count == 0):
            _fail("ADS_ENABLED", "true tetapi ADS_LINKS kosong atau "
                                 "ADS_COUNT=0; isi keduanya atau matikan "
                                 "ADS_ENABLED")

        pool = _ids("FORCE_SUB_POOL", os.getenv("FORCE_SUB_POOL", ""), "channel")
        active = _int("FORCE_SUB_ACTIVE", "2", 0, 50)
        if pool and active == 0:
            _fail("FORCE_SUB_ACTIVE", "0 padahal FORCE_SUB_POOL terisi — "
                                      "rotasi akan mati diam-diam; isi >= 1 "
                                      "atau kosongkan pool")
        if pool and active > len(pool):
            _fail("FORCE_SUB_ACTIVE",
                  f"{active} lebih besar dari jumlah channel di "
                  f"FORCE_SUB_POOL ({len(pool)}); samakan atau kurangi")

        legacy = _ids("FORCE_SUB_CHANNELS",
                      os.getenv("FORCE_SUB_CHANNELS", ""), "channel")
        fixed = _ids("FORCE_SUB_FIXED",
                     os.getenv("FORCE_SUB_FIXED", ""), "channel")
        if pool and legacy:
            _fail("FORCE_SUB_CHANNELS",
                  "terisi bersamaan dengan FORCE_SUB_POOL — daftar legacy "
                  "akan diabaikan rotasi. Kosongkan salah satu: pakai "
                  "FORCE_SUB_FIXED untuk channel yang selalu wajib.")
        db_channel_raw = os.getenv("DB_CHANNEL", "").strip()
        if not _CHANNEL_ID_RE.match(db_channel_raw):
            _fail("DB_CHANNEL", "harus ID channel bentuk -100..., "
                                f"bukan {db_channel_raw!r}")
        db_channel = int(db_channel_raw)
        if db_channel in {*fixed, *pool, *legacy}:
            _fail("DB_CHANNEL",
                  "sama dengan channel force-subscribe — pengguna yang "
                  "join demi force-sub akan melihat seluruh gudang file. "
                  "DB_CHANNEL harus channel privat terpisah.")
        invite_links = _invite_links(
            "FORCE_SUB_INVITE_LINKS",
            os.getenv("FORCE_SUB_INVITE_LINKS", ""))
        stray_invites = sorted(set(invite_links)
                               - {*fixed, *pool, *legacy})
        if stray_invites:
            _fail("FORCE_SUB_INVITE_LINKS",
                  f"invite untuk channel yang tidak ada di daftar "
                  f"force-subscribe: {stray_invites} (typo ID?)")

        def _display(name, default, limit):
            value = os.getenv(name, default).replace("\\n", "\n")
            if not value.strip():
                _fail(name, "tidak boleh kosong")
            if len(value) > limit:
                _fail(name, f"maksimal {limit} karakter")
            return value

        start_message = _display("START_MESSAGE", cls.start_message, 4096)
        start_message_custom = (
            os.getenv("START_MESSAGE") is not None
            and start_message != cls.start_message)
        force_sub_message = _display(
            "FORCE_SUB_MESSAGE", cls.force_sub_message, 4096)
        raw_ads_btn = os.getenv("ADS_BUTTON_TEXT")
        if raw_ads_btn is None or not raw_ads_btn.strip():
            ads_button_text = cls.ads_button_text
        else:
            ads_button_text = raw_ads_btn.replace("\\n", "\n").strip()
            if len(ads_button_text) > 100:
                _fail("ADS_BUTTON_TEXT", "maksimal 100 karakter")

        premium_price_stars = _int(
            "PREMIUM_PRICE_STARS", "100", 1, 1_000_000)
        premium_days = _int("PREMIUM_DAYS", "30", 1, 3650)
        raw_plans = os.getenv("PREMIUM_PLANS")
        if raw_plans is not None:
            premium_plans = (_premium_plans("PREMIUM_PLANS", raw_plans)
                             if raw_plans.strip() else [])
        elif (premium_days, premium_price_stars) == (30, 100):
            premium_plans = [(30, 100), (0, 250)]
        else:
            premium_plans = []

        raw_vip_plans = os.getenv("VIP_ALL_ACCESS_PLANS")
        if raw_vip_plans is not None:
            vip_all_access_plans = (
                _premium_plans("VIP_ALL_ACCESS_PLANS", raw_vip_plans)
                if raw_vip_plans.strip() else [])
        else:
            vip_all_access_plans = [(30, 200), (0, 350)]

        raw_donate = os.getenv("DONATE_AMOUNTS")
        if raw_donate is not None:
            donate_amounts = _donate_amounts("DONATE_AMOUNTS", raw_donate)
        else:
            donate_amounts = [10, 25, 50, 100]

        openrouter_api_key = os.getenv("OPENROUTER_API_KEY", "").strip()
        if openrouter_api_key.upper().startswith("REPLACE"):
            _fail("OPENROUTER_API_KEY",
                  "masih berisi nilai contoh REPLACE_*; isi key asli atau "
                  "kosongkan untuk menonaktifkan CS AI")
        openrouter_model = os.getenv(
            "OPENROUTER_MODEL", "deepseek/deepseek-chat-v3-0324").strip()
        if openrouter_api_key and not openrouter_model:
            _fail("OPENROUTER_MODEL",
                  "tidak boleh kosong bila OPENROUTER_API_KEY terisi")

        auto_share_channels = _ids(
            "AUTO_SHARE_CHANNELS", os.getenv("AUTO_SHARE_CHANNELS", ""),
            "channel")
        if db_channel in auto_share_channels:
            _fail("AUTO_SHARE_CHANNELS",
                  "tidak boleh berisi DB_CHANNEL — gudang file tidak boleh "
                  "menjadi target auto-share.")
        auto_share_strategy_raw = os.getenv("AUTO_SHARE_STRATEGY", "round_robin")
        auto_share_strategy = auto_share_strategy_raw.strip().lower()
        if auto_share_strategy not in ("all", "random", "round_robin"):
            _fail("AUTO_SHARE_STRATEGY",
                  f"harus all/random/round_robin, bukan "
                  f"{auto_share_strategy_raw!r}")
        auto_share_trigger_raw = os.getenv("AUTO_SHARE_TRIGGER", "confirm")
        auto_share_trigger = auto_share_trigger_raw.strip().lower()
        if auto_share_trigger not in ("confirm", "auto"):
            _fail("AUTO_SHARE_TRIGGER",
                  f"harus confirm/auto, bukan {auto_share_trigger_raw!r}")
        link_preview_mode_raw = os.getenv("LINK_PREVIEW_MODE", "promo")
        link_preview_mode = link_preview_mode_raw.strip().lower()
        if link_preview_mode not in ("promo", "qr", "none"):
            _fail("LINK_PREVIEW_MODE",
                  f"harus promo/qr/none, bukan {link_preview_mode_raw!r}")
        auto_share_default_caption = _display(
            "AUTO_SHARE_DEFAULT_CAPTION",
            cls.auto_share_default_caption, 500)
        raw_promo_footer = os.getenv("AUTO_SHARE_PROMO_FOOTER")
        if raw_promo_footer is None:
            auto_share_promo_footer = cls.auto_share_promo_footer
        else:
            auto_share_promo_footer = raw_promo_footer.replace("\\n", "\n")
            if len(auto_share_promo_footer) > 500:
                _fail("AUTO_SHARE_PROMO_FOOTER", "maksimal 500 karakter")
        promo_images_dir = os.getenv("PROMO_IMAGES_DIR", "images").strip()
        if not promo_images_dir:
            _fail("PROMO_IMAGES_DIR", "tidak boleh kosong")
        if not pathlib.PurePath(promo_images_dir).is_absolute():
            promo_images_dir = str(PROJECT_ROOT / promo_images_dir)
        promo_image_urls = _urls(
            "PROMO_IMAGE_URLS", os.getenv("PROMO_IMAGE_URLS", ""),
            promo_image=True)

        idle_clean_minutes = _int("IDLE_CLEAN_MINUTES", "60", 0, 2760)
        if 0 < idle_clean_minutes < 5:
            _fail("IDLE_CLEAN_MINUTES",
                  "harus 0 (mati) atau antara 5 dan 2760 menit "
                  "(maks 46 jam sesuai batas 48 jam Telegram)")
        single_active_panel = _bool(
            "SINGLE_ACTIVE_PANEL", os.getenv("SINGLE_ACTIVE_PANEL"), True)
        log_channel_raw = os.getenv("LOG_CHANNEL", "").strip()
        log_channel: int | None = None
        if log_channel_raw:
            if not _CHANNEL_ID_RE.match(log_channel_raw):
                _fail("LOG_CHANNEL",
                      f"harus ID channel bentuk -100..., bukan {log_channel_raw!r}")
            log_channel = int(log_channel_raw)
            if log_channel == db_channel:
                _fail("LOG_CHANNEL",
                      "tidak boleh sama dengan DB_CHANNEL — gudang file "
                      "tidak boleh dicampur dengan log operasional.")

        return cls(
            api_id=_int("API_ID", "0", 1, 2**63 - 1),
            api_hash=os.environ["API_HASH"].strip(),
            bot_token=os.environ["BOT_TOKEN"].strip(),
            owner_id=_int("OWNER_ID", "0", 1, 2**63 - 1),
            db_channel=db_channel,
            admins=_ids("ADMINS", os.getenv("ADMINS", ""), "user"),
            force_sub_channels=legacy,
            database_path=database_path,
            default_link_ttl=_duration("DEFAULT_LINK_TTL", "7d"),
            auto_delete_seconds=_int(
                "AUTO_DELETE_SECONDS", "0", 0, 30 * 86400),
            start_message=start_message,
            force_sub_message=force_sub_message,
            protect_content=_bool(
                "PROTECT_CONTENT", os.getenv("PROTECT_CONTENT"), True),
            video_link_ttl=_duration("VIDEO_LINK_TTL", "never"),
            video_auto_delete_seconds=_int(
                "VIDEO_AUTO_DELETE_SECONDS", "0", 0, 30 * 86400),
            ads_enabled=ads_enabled,
            ads_count=ads_count,
            ads_links=ads_links,
            ads_button_text=ads_button_text,
            force_sub_pool=pool,
            force_sub_fixed=fixed,
            force_sub_active=active,
            force_sub_rotate_days=_int("FORCE_SUB_ROTATE_DAYS", "3", 1, 365),
            force_sub_mode=mode,
            force_sub_recheck_hours=_float(
                "FORCE_SUB_RECHECK_HOURS", "6", 0.1, 720),
            force_sub_lock_days=_int("FORCE_SUB_LOCK_DAYS", "30", 1, 365),
            force_sub_invite_links=invite_links,
            notify_downloads=_bool(
                "NOTIFY_DOWNLOADS", os.getenv("NOTIFY_DOWNLOADS"), True),
            expiry_reminder_hours=_float(
                "EXPIRY_REMINDER_HOURS", "24", 0, 720),
            qr_enabled=_bool("QR_ENABLED", os.getenv("QR_ENABLED"), True),
            events_retention_days=_int(
                "EVENTS_RETENTION_DAYS", "365", 0, 3650),
            premium_price_stars=premium_price_stars,
            premium_days=premium_days,
            premium_plans=premium_plans,
            premium_includes_paid_links=_bool(
                "PREMIUM_INCLUDES_PAID_LINKS",
                os.getenv("PREMIUM_INCLUDES_PAID_LINKS"), True),
            premium_includes_vip_channels=_bool(
                "PREMIUM_INCLUDES_VIP_CHANNELS",
                os.getenv("PREMIUM_INCLUDES_VIP_CHANNELS"), False),
            vip_all_access_plans=vip_all_access_plans,
            vip_expiry_reminder_hours=_float(
                "VIP_EXPIRY_REMINDER_HOURS", "24", 0, 720),
            donate_amounts=donate_amounts,
            openrouter_api_key=openrouter_api_key,
            openrouter_model=openrouter_model,
            cs_max_daily_per_user=_int("CS_MAX_DAILY_PER_USER", "10", 1, 200),
            cs_max_input_chars=_int("CS_MAX_INPUT_CHARS", "300", 50, 1000),
            cs_max_output_tokens=_int("CS_MAX_OUTPUT_TOKENS", "250", 50, 1000),
            auto_share_channels=auto_share_channels,
            auto_share_strategy=auto_share_strategy,
            auto_share_trigger=auto_share_trigger,
            auto_share_allow_admins=_bool(
                "AUTO_SHARE_ALLOW_ADMINS",
                os.getenv("AUTO_SHARE_ALLOW_ADMINS"), False),
            auto_share_skip_password=_bool(
                "AUTO_SHARE_SKIP_PASSWORD",
                os.getenv("AUTO_SHARE_SKIP_PASSWORD"), True),
            auto_share_default_caption=auto_share_default_caption,
            auto_share_promo_footer=auto_share_promo_footer,
            link_preview_mode=link_preview_mode,
            promo_images_dir=promo_images_dir,
            promo_image_urls=promo_image_urls,
            idle_clean_minutes=idle_clean_minutes,
            single_active_panel=single_active_panel,
            log_channel=log_channel,
            start_message_custom=start_message_custom,
        )
