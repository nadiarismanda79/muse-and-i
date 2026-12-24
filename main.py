import asyncio
import logging
import signal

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
            await asyncio.sleep(5)


async def main() -> None:
    load_dotenv()
    cfg = Config.from_env()
    app = build_client(cfg)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, stop.set)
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
