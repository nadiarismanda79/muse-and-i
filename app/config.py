"""Environment configuration with fail-fast validation."""
from __future__ import annotations

import os
from dataclasses import dataclass, field


def _bool(raw: str, default: bool) -> bool:
    if raw is None or raw == "":
        return default
    return raw.lower() in ("1", "true", "yes", "on")


def _urls(raw: str) -> list[str]:
    return [u.strip() for u in (raw or "").replace(";", ",").split(",")
            if u.strip().startswith(("http://", "https://"))]


def _ids(raw: str) -> list[int]:
    out = []
    for part in (raw or "").replace(";", ",").split(","):
        part = part.strip()
        if part:
            out.append(int(part))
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
    start_message: str = "Halo {first_name}! Kirim /help untuk melihat menu."
    force_sub_message: str = "Join channel berikut dulu, lalu buka lagi link-nya."
    protect_content: bool = True  # default ON: no forward/save
    video_link_ttl: int | None = None  # None = video links never expire
    video_auto_delete_seconds: int = 0  # 0 = delivered videos are kept
    ads_enabled: bool = False
    ads_count: int = 2
    ads_links: list[str] = field(default_factory=list)
    ads_button_text: str = "📣 Sponsor — kunjungi di sini"
    # Fase 1: rotasi force-subscribe
    force_sub_pool: list[int] = field(default_factory=list)
    force_sub_fixed: list[int] = field(default_factory=list)
    force_sub_active: int = 2
    force_sub_rotate_days: int = 3
    force_sub_mode: str = "balanced"  # strict | balanced | loose
    force_sub_recheck_hours: float = 6
    force_sub_lock_days: int = 30
    # Fase 1: manajer
    notify_downloads: bool = True
    expiry_reminder_hours: float = 24
    qr_enabled: bool = True
    # Fase 2: Toko (Telegram Stars)
    premium_price_stars: int = 100
    premium_days: int = 30
    premium_includes_paid_links: bool = True

    @property
    def admin_ids(self) -> set[int]:
        return {self.owner_id, *self.admins}

    @classmethod
    def from_env(cls) -> "Config":
        from .tokens import parse_duration

        missing = [k for k in ("API_ID", "API_HASH", "BOT_TOKEN", "OWNER_ID", "DB_CHANNEL")
                   if not os.getenv(k)]
        if missing:
            raise SystemExit(
                "Environment belum lengkap: " + ", ".join(missing)
                + "\nSalin .env.example menjadi .env lalu isi nilainya."
            )
        ttl_raw = os.getenv("DEFAULT_LINK_TTL", "7d")
        video_ttl_raw = os.getenv("VIDEO_LINK_TTL", "never")
        return cls(
            api_id=int(os.environ["API_ID"]),
            api_hash=os.environ["API_HASH"],
            bot_token=os.environ["BOT_TOKEN"],
            owner_id=int(os.environ["OWNER_ID"]),
            db_channel=int(os.environ["DB_CHANNEL"]),
            admins=_ids(os.getenv("ADMINS", "")),
            force_sub_channels=_ids(os.getenv("FORCE_SUB_CHANNELS", "")),
            database_path=os.getenv("DATABASE_PATH", "data/bot.db"),
            default_link_ttl=parse_duration(ttl_raw),
            auto_delete_seconds=int(os.getenv("AUTO_DELETE_SECONDS", "0")),
            start_message=os.getenv("START_MESSAGE", cls.start_message).replace("\\n", "\n"),
            force_sub_message=os.getenv("FORCE_SUB_MESSAGE", cls.force_sub_message).replace("\\n", "\n"),
            protect_content=_bool(os.getenv("PROTECT_CONTENT"), True),
            video_link_ttl=parse_duration(video_ttl_raw),
            video_auto_delete_seconds=int(os.getenv("VIDEO_AUTO_DELETE_SECONDS", "0")),
            ads_enabled=_bool(os.getenv("ADS_ENABLED"), False),
            ads_count=max(0, min(10, int(os.getenv("ADS_COUNT", "2")))),
            ads_links=_urls(os.getenv("ADS_LINKS", "")),
            ads_button_text=os.getenv("ADS_BUTTON_TEXT", cls.ads_button_text),
            force_sub_pool=_ids(os.getenv("FORCE_SUB_POOL", "")),
            force_sub_fixed=_ids(os.getenv("FORCE_SUB_FIXED", "")),
            force_sub_active=max(0, int(os.getenv("FORCE_SUB_ACTIVE", "2"))),
            force_sub_rotate_days=max(1, int(os.getenv("FORCE_SUB_ROTATE_DAYS", "3"))),
            force_sub_mode=(os.getenv("FORCE_SUB_MODE", "balanced").lower()
                            if os.getenv("FORCE_SUB_MODE", "balanced").lower()
                            in ("strict", "balanced", "loose") else "balanced"),
            force_sub_recheck_hours=float(os.getenv("FORCE_SUB_RECHECK_HOURS", "6")),
            force_sub_lock_days=max(1, int(os.getenv("FORCE_SUB_LOCK_DAYS", "30"))),
            notify_downloads=_bool(os.getenv("NOTIFY_DOWNLOADS"), True),
            expiry_reminder_hours=float(os.getenv("EXPIRY_REMINDER_HOURS", "24")),
            qr_enabled=_bool(os.getenv("QR_ENABLED"), True),
            premium_price_stars=max(1, int(os.getenv("PREMIUM_PRICE_STARS", "100"))),
            premium_days=max(1, int(os.getenv("PREMIUM_DAYS", "30"))),
            premium_includes_paid_links=_bool(
                os.getenv("PREMIUM_INCLUDES_PAID_LINKS"), True),
        )
