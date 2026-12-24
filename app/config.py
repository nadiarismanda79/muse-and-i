"""Environment configuration with fail-fast validation."""
from __future__ import annotations

import os
from dataclasses import dataclass, field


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
    protect_content: bool = False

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
            protect_content=os.getenv("PROTECT_CONTENT", "false").lower() in ("1", "true", "yes"),
        )
