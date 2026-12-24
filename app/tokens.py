"""Token & password helpers.

Share tokens are random, URL-safe, and only their SHA-256 hash is stored,
so a leaked database does not leak usable links.
"""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets

_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
_DURATION_RE = re.compile(r"^(\d+)([mhdw])$")
_UNIT_SECONDS = {"m": 60, "h": 3600, "d": 86400, "w": 604800}


def new_token() -> str:
    return secrets.token_urlsafe(18)  # 24 chars


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def valid_token_format(token: str) -> bool:
    return bool(_TOKEN_RE.match(token or ""))


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 120_000)
    return f"pbkdf2$120000${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, rounds, salt_hex, dk_hex = stored.split("$")
        dk = hashlib.pbkdf2_hmac(
            "sha256", password.encode(), bytes.fromhex(salt_hex), int(rounds)
        )
        return hmac.compare_digest(dk.hex(), dk_hex)
    except (ValueError, AttributeError):
        return False


def parse_duration(text: str) -> int | None:
    """'30m' | '12h' | '7d' | '2w' | 'never' -> seconds (None = never)."""
    text = (text or "").strip().lower()
    if text in ("never", "0", "-"):
        return None
    m = _DURATION_RE.match(text)
    if not m:
        raise ValueError(f"Durasi tidak valid: {text!r} (contoh: 30m, 12h, 7d, 2w, never)")
    return int(m.group(1)) * _UNIT_SECONDS[m.group(2)]


def format_duration(seconds: int | None) -> str:
    if seconds is None:
        return "tidak kedaluwarsa"
    if seconds < 3600:
        return f"{seconds // 60} menit"
    if seconds < 86400:
        return f"{seconds // 3600} jam"
    return f"{seconds // 86400} hari"
