"""MongoDB access. All queries live here so the rest of the app stays storage-agnostic.

Collections
-----------
prices         time-series collection (timeField=ts, metaField=pair)
               {ts, pair, price, sources: [{exchange, price, traded_at}]}
               prices are Decimal128
pipeline_runs  one small document per pipeline run, expired by a TTL index
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from bson.codec_options import TypeCodec, TypeRegistry
from bson.decimal128 import Decimal128
from pymongo import ASCENDING, DESCENDING, AsyncMongoClient
from pymongo.asynchronous.database import AsyncDatabase

from app.config import Settings
from app.services.aggregator import CoinResult

PRICES = "prices"
RUNS = "pipeline_runs"


class DecimalCodec(TypeCodec):
    """Store Python Decimal as BSON Decimal128 (exact base-10, 34 digits) and
    read it back as Decimal, so prices never become binary floats."""

    python_type = Decimal
    bson_type = Decimal128

    def transform_python(self, value: Decimal) -> Decimal128:
        return Decimal128(value)

    def transform_bson(self, value: Decimal128) -> Decimal:
        return value.to_decimal()


class Repository:
    def __init__(self, settings: Settings):
        self._settings = settings
        self.client: AsyncMongoClient = AsyncMongoClient(
            settings.mongo_uri,
            serverSelectionTimeoutMS=settings.mongo_timeout_ms,
            tz_aware=True,
            type_registry=TypeRegistry([DecimalCodec()]),
        )
        self.db: AsyncDatabase = self.client[settings.mongo_db]

    async def close(self) -> None:
        await self.client.close()

    async def ping(self) -> None:
        await self.client.admin.command("ping")

    async def init(self) -> None:
        """Create collections and indexes (idempotent)."""
        existing = set(await self.db.list_collection_names())
        if PRICES not in existing:
            opts: dict[str, Any] = {
                "timeseries": {"timeField": "ts", "metaField": "pair", "granularity": "seconds"}
            }
            if self._settings.price_retention_days:
                opts["expireAfterSeconds"] = self._settings.price_retention_days * 86400
            await self.db.create_collection(PRICES, **opts)
        await self.db[PRICES].create_index([("pair", ASCENDING), ("ts", DESCENDING)])

        await self.db[RUNS].create_index(
            "started_at", expireAfterSeconds=self._settings.run_log_retention_days * 86400
        )

    # --- writes ---------------------------------------------------------

    async def insert_prices(self, ts: datetime, results: list[CoinResult]) -> int:
        docs = [
            {
                "ts": ts,
                "pair": r.pair,
                "price": r.price,
                "sources": [
                    {"exchange": s.exchange, "price": s.price, "traded_at": s.traded_at}
                    for s in r.sources
                ],
            }
            for r in results
            if r.price is not None
        ]
        if docs:
            await self.db[PRICES].insert_many(docs)
        return len(docs)

    async def insert_run(self, run: dict[str, Any]) -> None:
        await self.db[RUNS].insert_one(dict(run))

    # --- reads ----------------------------------------------------------

    async def pairs(self) -> list[str]:
        return sorted(await self.db[PRICES].distinct("pair"))

    async def pair_exists(self, pair: str) -> bool:
        return await self.db[PRICES].find_one({"pair": pair}, {"_id": 1}) is not None

    async def latest(self, pair: str) -> dict[str, Any] | None:
        return await self.db[PRICES].find_one(
            {"pair": pair}, {"_id": 0}, sort=[("ts", DESCENDING)]
        )

    async def latest_all(self) -> list[dict[str, Any]]:
        cursor = await self.db[PRICES].aggregate(
            [
                {"$sort": {"pair": 1, "ts": -1}},
                {"$group": {"_id": "$pair", "doc": {"$first": "$$ROOT"}}},
                {"$replaceRoot": {"newRoot": "$doc"}},
                {"$project": {"_id": 0}},
                {"$sort": {"pair": 1}},
            ]
        )
        return await cursor.to_list()

    async def history(
        self, pair: str, start: datetime | None, end: datetime | None, limit: int
    ) -> list[dict[str, Any]]:
        query: dict[str, Any] = {"pair": pair}
        ts_filter: dict[str, Any] = {}
        if start:
            ts_filter["$gte"] = start
        if end:
            ts_filter["$lte"] = end
        if ts_filter:
            query["ts"] = ts_filter
        cursor = self.db[PRICES].find(query, {"_id": 0}).sort("ts", DESCENDING).limit(limit)
        return await cursor.to_list()

    async def recent_runs(self, limit: int) -> list[dict[str, Any]]:
        cursor = self.db[RUNS].find({}, {"_id": 0}).sort("started_at", DESCENDING).limit(limit)
        return await cursor.to_list()
