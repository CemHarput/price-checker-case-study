"""Run the collection pipeline once from the command line: python -m app.run_once"""

import asyncio
import json
import logging

from app.config import get_settings
from app.db.repository import Repository
from app.services.coingecko import CoinGeckoClient
from app.services.pipeline import Pipeline


async def main() -> int:
    settings = get_settings()
    repo = Repository(settings)
    client = CoinGeckoClient(settings)
    try:
        await repo.init()
        report = await Pipeline(settings, repo, client).run(trigger="cli")
    finally:
        await client.aclose()
        await repo.close()
    print(json.dumps(report, default=str, indent=2))
    return 0 if report["status"] != "failed" else 1


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    raise SystemExit(asyncio.run(main()))
