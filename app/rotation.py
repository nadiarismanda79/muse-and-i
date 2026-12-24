"""Rotasi channel force-subscribe yang deterministik.

Channel aktif dipilih dari tanggal (epoch), bukan dari jadwal yang disimpan,
jadi rotasi tetap benar walau bot restart atau server mati beberapa hari:
periode yang sama selalu menghasilkan channel yang sama.
"""
from __future__ import annotations

import time


def active_pool_channels(pool: list[int], active: int, rotate_days: int,
                         now: int | None = None) -> list[int]:
    """Ambil `active` channel dari `pool`, bergilir setiap `rotate_days` hari."""
    pool = list(dict.fromkeys(pool))
    if not pool or active <= 0:
        return []
    active = min(active, len(pool))
    period = int(time.time() if now is None else now) // (max(1, rotate_days) * 86400)
    start = (period * active) % len(pool)
    return [pool[(start + i) % len(pool)] for i in range(active)]


def required_channels(fixed: list[int], pool: list[int], active: int,
                      rotate_days: int, legacy: list[int],
                      now: int | None = None) -> list[int]:
    """Channel wajib join saat ini: fixed + hasil rotasi (+ legacy bila pool kosong)."""
    if not pool:
        return list(dict.fromkeys([*fixed, *legacy]))
    return list(dict.fromkeys(
        [*fixed, *active_pool_channels(pool, active, rotate_days, now)]))
