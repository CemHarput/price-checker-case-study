import logging
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pymongo.errors import PyMongoError

from app.api.routes import router
from app.config import Settings, get_settings
from app.db.repository import Repository
from app.scheduler import build_scheduler
from app.services.coingecko import CoinGeckoClient
from app.services.pipeline import Pipeline

logger = logging.getLogger(__name__)


def create_app(
    settings: Settings | None = None,
    coingecko_transport: httpx.AsyncBaseTransport | None = None,
) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        repo = Repository(settings)
        client = CoinGeckoClient(settings, transport=coingecko_transport)
        pipeline = Pipeline(settings, repo, client)
        app.state.settings = settings
        app.state.repo = repo
        app.state.pipeline = pipeline

        try:
            await repo.init()
        except PyMongoError:
            # Start anyway; endpoints answer 503 until MongoDB is reachable.
            logger.exception("MongoDB init failed")

        scheduler = None
        if settings.scheduler_enabled:
            scheduler = build_scheduler(pipeline, settings.schedule_interval_seconds)
            scheduler.start()
        try:
            yield
        finally:
            if scheduler:
                scheduler.shutdown(wait=False)
            await client.aclose()
            await repo.close()

    app = FastAPI(title="Crypto Price Aggregator", version="1.0.0", lifespan=lifespan)
    app.include_router(router)

    @app.exception_handler(PyMongoError)
    async def mongo_error(_: Request, exc: PyMongoError):
        logger.error("database error: %s", exc)
        return JSONResponse(status_code=503, content={"detail": "Database unavailable"})

    return app


logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
app = create_app()
