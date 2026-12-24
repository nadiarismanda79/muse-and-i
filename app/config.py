"""Environment configuration with total fail-fast validation.

Prinsip: nilai yang salah/tidak masuk akal = bot menolak start dengan pesan
yang menyebut variabelnya. TIDAK ada clamp diam-diam — typo tidak boleh
mengubah mode keamanan, harga, atau masa aktif tanpa sepengetahuan owner.
"""
from __future__ import annotations

import os
import pathlib
from dataclasses import dataclass, field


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


def _urls(name: str, raw: str) -> list[str]:
    out = []
    for part in (raw or "").replace(";", ",").split(","):
        part = part.strip()
        if not part:
            continue
        if not part.startswith(("http://", "https://")):
            _fail(name, f"URL tidak valid {part!r} (harus diawali http:// "
                        "atau https://)")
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
        if kind == "user" and value <= 0:
            _fail(name, f"ID user harus positif, bukan {value}")
        if kind == "channel" and value >= 0:
            _fail(name, f"ID channel harus negatif (bentuk -100...), "
                        f"bukan {value}")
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
        if cid >= 0:
            _fail(name, f"ID channel harus negatif, bukan {cid}")
        if not url.startswith(("http://", "https://")):
            _fail(name, f"URL invite tidak valid {url!r}")
        out[cid] = url
    return out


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
    start_message: str = "Halo {first_name}!\nKirim /help untuk melihat menu."
    force_sub_message: str = "Join channel berikut dulu, lalu buka lagi link-nya."
    protect_content: bool = True  # default ON: no forward/save
    video_link_ttl: int | None = None  # None = video links never expire
    video_auto_delete_seconds: int = 0  # 0 = delivered videos are kept
    ads_enabled: bool = False
    ads_count: int = 2
    ads_links: list[str] = field(default_factory=list)
    ads_button_text: str = "📣 Sponsor — kunjungi di sini"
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
    premium_includes_paid_links: bool = True

    @property
    def admin_ids(self) -> set[int]:
        return {self.owner_id, *self.admins}

    @property
    def force_sub_all_channels(self) -> list[int]:
        return list(dict.fromkeys(
            [*self.force_sub_fixed, *self.force_sub_pool,
             *self.force_sub_channels]))

    @classmethod
    def from_env(cls) -> "Config":
        from .tokens import parse_duration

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
        if not database_path or database_path == ":memory:":
            _fail("DATABASE_PATH", "tidak boleh kosong (database temporer "
                                   "akan menghilangkan semua data)")
        if not pathlib.PurePath(database_path).parent.name and \
                not pathlib.PurePath(database_path).is_absolute():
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

        return cls(
            api_id=_int("API_ID", "0", 1, 2**63 - 1),
            api_hash=os.environ["API_HASH"].strip(),
            bot_token=os.environ["BOT_TOKEN"].strip(),
            owner_id=_int("OWNER_ID", "0", 1, 2**63 - 1),
            db_channel=_int("DB_CHANNEL", "0", -(2**63), -1),
            admins=_ids("ADMINS", os.getenv("ADMINS", ""), "user"),
            force_sub_channels=_ids(
                "FORCE_SUB_CHANNELS", os.getenv("FORCE_SUB_CHANNELS", ""),
                "channel"),
            database_path=database_path,
            default_link_ttl=_duration("DEFAULT_LINK_TTL", "7d"),
            auto_delete_seconds=_int(
                "AUTO_DELETE_SECONDS", "0", 0, 30 * 86400),
            start_message=os.getenv(
                "START_MESSAGE", cls.start_message).replace("\\n", "\n"),
            force_sub_message=os.getenv(
                "FORCE_SUB_MESSAGE", cls.force_sub_message).replace("\\n", "\n"),
            protect_content=_bool(
                "PROTECT_CONTENT", os.getenv("PROTECT_CONTENT"), True),
            video_link_ttl=_duration("VIDEO_LINK_TTL", "never"),
            video_auto_delete_seconds=_int(
                "VIDEO_AUTO_DELETE_SECONDS", "0", 0, 30 * 86400),
            ads_enabled=ads_enabled,
            ads_count=ads_count,
            ads_links=ads_links,
            ads_button_text=os.getenv("ADS_BUTTON_TEXT", cls.ads_button_text),
            force_sub_pool=pool,
            force_sub_fixed=_ids(
                "FORCE_SUB_FIXED", os.getenv("FORCE_SUB_FIXED", ""), "channel"),
            force_sub_active=active,
            force_sub_rotate_days=_int("FORCE_SUB_ROTATE_DAYS", "3", 1, 365),
            force_sub_mode=mode,
            force_sub_recheck_hours=_float(
                "FORCE_SUB_RECHECK_HOURS", "6", 0.1, 720),
            force_sub_lock_days=_int("FORCE_SUB_LOCK_DAYS", "30", 1, 365),
            force_sub_invite_links=_invite_links(
                "FORCE_SUB_INVITE_LINKS",
                os.getenv("FORCE_SUB_INVITE_LINKS", "")),
            notify_downloads=_bool(
                "NOTIFY_DOWNLOADS", os.getenv("NOTIFY_DOWNLOADS"), True),
            expiry_reminder_hours=_float(
                "EXPIRY_REMINDER_HOURS", "24", 0, 720),
            qr_enabled=_bool("QR_ENABLED", os.getenv("QR_ENABLED"), True),
            events_retention_days=_int(
                "EVENTS_RETENTION_DAYS", "365", 0, 3650),
            premium_price_stars=_int(
                "PREMIUM_PRICE_STARS", "100", 1, 1_000_000),
            premium_days=_int("PREMIUM_DAYS", "30", 1, 3650),
            premium_includes_paid_links=_bool(
                "PREMIUM_INCLUDES_PAID_LINKS",
                os.getenv("PREMIUM_INCLUDES_PAID_LINKS"), True),
        )
