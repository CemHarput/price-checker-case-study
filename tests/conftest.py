import os
import uuid

import httpx
import pytest
from pymongo import MongoClient
from pymongo.errors import PyMongoError

from app.config import Settings
from app.main import create_app
from tests.fake_coingecko import FakeCoinGecko

MONGO_URI = os.getenv("TEST_MONGO_URI", "mongodb://localhost:27017")


@pytest.fixture(scope="session", autouse=True)
def _require_mongo():
    try:
        MongoClient(MONGO_URI, serverSelectionTimeoutMS=2000).admin.command("ping")
    except PyMongoError:
        pytest.exit(f"MongoDB not reachable at {MONGO_URI}. Start it with: docker compose up -d", 2)


def make_settings(**overrides) -> Settings:
    base = dict(
        mongo_uri=MONGO_URI,
        mongo_db=f"price_checker_test_{uuid.uuid4().hex[:8]}",
        coingecko_base_url="https://cg.test/api/v3",
        scheduler_enabled=False,
        retry_backoff_seconds=0,
        max_retries=2,
        rate_limit_per_minute=0,  # limiter has its own tests; keep e2e fast
        coin_list_cache_seconds=0,
        exchange_list_cache_seconds=0,
    )
    base.update(overrides)
    return Settings(_env_file=None, **base)


@pytest.fixture
def fake_cg() -> FakeCoinGecko:
    return FakeCoinGecko()


@pytest.fixture
def settings() -> Settings:
    return make_settings()


@pytest.fixture
async def client(settings, fake_cg):
    app = create_app(settings, coingecko_transport=fake_cg.transport())
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            c.app = app
            yield c
    MongoClient(MONGO_URI).drop_database(settings.mongo_db)
