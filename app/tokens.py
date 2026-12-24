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
MAX_DURATION_SECONDS = 10 * 365 * 86400  # 10 tahun; lebih dari itu = typo
PBKDF2_ROUNDS = 600_000  # rekomendasi OWASP untuk PBKDF2-HMAC-SHA256
_MAX_VERIFY_ROUNDS = 2_000_000  # baris DB yang diubah tidak boleh jadi DoS


def new_token() -> str:
    return secrets.token_urlsafe(18)  # 24 chars, 144 bit


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def valid_token_format(token: str) -> bool:
    return bool(_TOKEN_RE.match(token or ""))


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, PBKDF2_ROUNDS)
    return f"pbkdf2${PBKDF2_ROUNDS}${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, rounds_raw, salt_hex, dk_hex = stored.split("$")
        rounds = int(rounds_raw)
        if rounds < 1 or rounds > _MAX_VERIFY_ROUNDS:
            return False
        dk = hashlib.pbkdf2_hmac(
            "sha256", password.encode(), bytes.fromhex(salt_hex), rounds
        )
        return hmac.compare_digest(dk.hex(), dk_hex)
    except (ValueError, AttributeError):
        return False


def parse_duration(text: str) -> int | None:
    """'30m' | '12h' | '7d' | '2w' | 'never' -> seconds (None = never).

    Durasi 0 DITOLAK: dulu 0 diam-diam berarti "tidak pernah kedaluwarsa",
    kebalikan dari yang biasanya dimaksud admin.
    """
    text = (text or "").strip().lower()
    if text in ("never", "-"):
        return None
    m = _DURATION_RE.match(text)
    if not m:
        raise ValueError(
            f"Durasi tidak valid: {text!r} (contoh: 30m, 12h, 7d, 2w, never)")
    seconds = int(m.group(1)) * _UNIT_SECONDS[m.group(2)]
    if seconds <= 0:
        raise ValueError(
            "Durasi 0 tidak boleh. Pakai 'never' bila memang ingin "
            "link tidak pernah kedaluwarsa.")
    if seconds > MAX_DURATION_SECONDS:
        raise ValueError(f"Durasi terlalu besar: {text!r} (maksimal 10 tahun).")
    return seconds


def format_duration(seconds: int | None) -> str:
    if seconds is None:
        return "tidak kedaluwarsa"
    seconds = int(seconds)
    if seconds < 60:
        return f"{max(seconds, 0)} detik"
    if seconds < 3600:
        return f"{seconds // 60} menit"
    if seconds < 86400:
        hours, minutes = divmod(seconds // 60, 60)
        return f"{hours} jam" + (f" {minutes} menit" if minutes else "")
    days, hours = divmod(seconds // 3600, 24)
    return f"{days} hari" + (f" {hours} jam" if hours else "")
