"""Healthcheck Docker: bot sehat hanya bila heartbeat-nya segar.

Heartbeat ditulis cleanup loop tiap 30 detik; file basi = proses macet /
disconnect, bukan sekadar "modul bisa diimpor".
"""
from __future__ import annotations

import os
import pathlib
import sys
import time

MAX_AGE_SECONDS = 120


def main() -> int:
    database_path = os.getenv("DATABASE_PATH", "data/bot.db")
    heartbeat = pathlib.Path(database_path).parent / "heartbeat"
    try:
        stamp = int(heartbeat.read_text().strip())
    except (OSError, ValueError):
        return 1
    return 0 if time.time() - stamp <= MAX_AGE_SECONDS else 1


if __name__ == "__main__":
    sys.exit(main())
