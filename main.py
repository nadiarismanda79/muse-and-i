import asyncio
import logging
import os

from dotenv import load_dotenv

from app.bot import build_client
from app.config import Config

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")


async def main() -> None:
    load_dotenv()
    cfg = Config.from_env()
    app = build_client(cfg)
    async with app:
        me = await app.get_me()
        logging.info("Bot @%s berjalan. Tekan Ctrl+C untuk berhenti.", me.username)
        task = asyncio.create_task(app._cleanup_loop())
        try:
            await asyncio.Event().wait()
        finally:
            task.cancel()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
