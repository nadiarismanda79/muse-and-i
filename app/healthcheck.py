"""Healthcheck Docker: bot sehat hanya bila heartbeat-nya segar.

Heartbeat ditulis di akhir putaran cleanup yang SUKSES (tiap ~30 detik);
file basi = cleanup macet/gagal berulang. Catatan: status unhealthy
tidak otomatis me-restart container — itu tugas monitoring eksternal.
"""
from __future__ import annotations

import os
import pathlib
import sys
import time

MAX_AGE_SECONDS = 120


def main() -> int:
    database_path = os.getenv("DATABASE_PATH", "data/bot.db")
    path = pathlib.Path(database_path)
    if not path.is_absolute():
        path = pathlib.Path(__file__).resolve().parent.parent / path
    heartbeat = path.parent / "heartbeat"
    try:
        stamp = int(heartbeat.read_text().strip())
    except (OSError, ValueError):
        return 1
    age = time.time() - stamp
    # Timestamp masa depan (jam melompat/file rusak) bukan sehat.
    return 0 if -60 <= age <= MAX_AGE_SECONDS else 1


if __name__ == "__main__":
    sys.exit(main())
