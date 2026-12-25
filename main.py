import asyncio
import logging
import os
import pathlib
import signal
import sys

from dotenv import load_dotenv

from app import __version__
from app.bot import build_client
from app.config import Config

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("muse-and-i")


async def _supervise(name: str, coro_factory):
    while True:
        try:
            await coro_factory()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("%s mati, restart 5 detik lagi", name)
        else:
            # Kembali normal pun tidak boleh tight-loop.
            log.warning("%s berhenti tanpa error; restart 5 detik lagi",
                        name)
        await asyncio.sleep(5)


async def main() -> None:
    if hasattr(os, "umask"):
        os.umask(0o077)  # session/db/backup lahir privat
    # .env di folder project, bukan cwd proses.
    env_path = pathlib.Path(__file__).resolve().parent / ".env"
    load_dotenv(env_path)
    try:
        cfg = Config.from_env(env_file=env_path)
        app = build_client(cfg)
    except (ValueError, RuntimeError) as e:
        print(f"❌ Bot tidak bisa start: {e}", file=sys.stderr)
        raise SystemExit(2) from e
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    def _on_signal():
        if stop.is_set():
            log.warning("Sinyal kedua: keluar paksa.")
            os._exit(130)
        stop.set()

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, _on_signal)
        except NotImplementedError:  # pragma: no cover
            pass
    async with app:
        await app._preflight()
        me = await app.get_me()
        log.info("Bot @%s v%s berjalan. Tekan Ctrl+C untuk berhenti.",
                 me.username, __version__)
        tasks = [
            asyncio.create_task(_supervise("cleanup loop",
                                           app._cleanup_loop)),
            asyncio.create_task(_supervise("broadcast worker",
                                           app._broadcast_worker)),
        ]
        try:
            await stop.wait()
            log.info("Sinyal berhenti diterima; menutup dengan anggun…")
        finally:
            # Beri album yang sedang terkumpul kesempatan flush singkat.
            album_tasks = list(getattr(app, "_active_album_tasks", None)
                               or getattr(app, "_album_tasks", {}).values())
            if album_tasks:
                try:
                    await asyncio.wait_for(
                        asyncio.gather(*album_tasks,
                                       return_exceptions=True), timeout=12)
                except asyncio.TimeoutError:
                    log.warning("album pending tidak selesai saat shutdown")
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
    app._db.close()
    log.info("Bot berhenti bersih.")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
