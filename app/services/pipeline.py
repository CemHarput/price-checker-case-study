"""Collection pipeline: CoinGecko -> aggregation -> MongoDB."""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Callable

from app.config import Settings
from app.db.repository import Repository
from app.services.aggregator import CoinResult, Rules, aggregate_coin, pick_ticker
from app.services.coingecko import CoinGeckoClient, CoinGeckoError

logger = logging.getLogger(__name__)


class PipelineBusy(Exception):
    """A run is already in progress."""


@dataclass
class _Cached:
    value: list[Any]
    fetched_at: float


class Pipeline:
    def __init__(
        self,
        settings: Settings,
        repo: Repository,
        client: CoinGeckoClient,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ):
        self._s = settings
        self._repo = repo
        self._client = client
        self._clock = clock
        self._lock = asyncio.Lock()
        self._coins: _Cached | None = None
        self._exchanges: _Cached | None = None
        self.rules = Rules(
            quote_symbol=settings.quote_symbol.upper(),
            top_n_exchanges=settings.top_n_exchanges,
            stale_after_seconds=settings.stale_after_seconds,
            max_deviation_pct=settings.max_deviation_pct,
            min_exchanges=settings.min_exchanges,
            price_decimal_places=settings.price_decimal_places,
        )

    @property
    def running(self) -> bool:
        return self._lock.locked()

    async def run(self, trigger: str) -> dict[str, Any]:
        """Run once. Raises PipelineBusy instead of queueing a second run."""
        if self._lock.locked():
            raise PipelineBusy()
        async with self._lock:
            return await self._run(trigger)

    async def _run(self, trigger: str) -> dict[str, Any]:
        started = self._clock()
        issues: list[str] = []
        results: list[CoinResult] = []
        status = "failed"
        try:
            coins = await self._top_coins(issues)
            exchanges = await self._top_exchanges(issues)
            coin_ids = [c["id"] for c in coins]

            tickers = await self._fetch_tickers(coin_ids, exchanges, issues)

            now = self._clock()
            for coin in coins:
                r = aggregate_coin(coin["id"], coin["symbol"], exchanges, tickers, now, self.rules)
                results.append(r)
                issues.extend(f"{r.pair} {i}" for i in r.issues)

            stored = await self._repo.insert_prices(now, results)
            if stored == 0:
                status = "failed"
            elif stored < len(coins):
                status = "partial"
            else:
                status = "success"
        except CoinGeckoError as exc:
            issues.append(str(exc))
        except Exception as exc:  # never let one bad run kill the scheduler
            logger.exception("pipeline run crashed")
            issues.append(f"internal error: {exc.__class__.__name__}")

        report = {
            "started_at": started,
            "finished_at": self._clock(),
            "trigger": trigger,
            "status": status,
            "stored": sum(1 for r in results if r.price is not None),
            "prices": {r.pair: r.price for r in results},
            "issues": issues,
        }
        if status != "success":
            logger.warning("pipeline %s: %s", status, issues)
        try:
            await self._repo.insert_run(report)
        except Exception:
            logger.exception("could not store run log")
        return report

    async def _fetch_tickers(
        self, coin_ids: list[str], exchanges: list[str], issues: list[str]
    ) -> dict[str, list[dict[str, Any]] | None]:
        """Fetch tickers exchange by exchange in rank order, and only for coins
        that still lack enough usable sources. Usually the top 3 exchanges cover
        every coin, so lower-ranked exchanges cost no API calls (rate limit)."""
        tickers: dict[str, list[dict[str, Any]] | None] = {}
        found = {cid: 0 for cid in coin_ids}
        for ex in exchanges:
            needed = [cid for cid, n in found.items() if n < self.rules.top_n_exchanges]
            if not needed:
                break
            try:
                tickers[ex] = await self._client.exchange_tickers(ex, needed)
            except CoinGeckoError as exc:
                tickers[ex] = None
                issues.append(str(exc))
                continue
            now = self._clock()
            for cid in needed:
                if pick_ticker(tickers[ex], cid, now, self.rules)[0] is not None:
                    found[cid] += 1
        return tickers

    async def _top_coins(self, issues: list[str]) -> list[dict[str, Any]]:
        """Top N coins by market cap, excluding the quote asset itself (USDT/USDT is meaningless)."""

        async def fetch() -> list[dict[str, Any]]:
            raw = await self._client.top_coins(self._s.top_n_coins + 1)
            coins = [
                {"id": c["id"], "symbol": c["symbol"]}
                for c in raw
                if isinstance(c, dict) and c.get("id") and c.get("symbol")
                and c["id"] != self._s.quote_coin_id
            ]
            return coins[: self._s.top_n_coins]

        self._coins = await self._cached(self._coins, self._s.coin_list_cache_seconds, fetch, "coin list", issues)
        return self._coins.value

    async def _top_exchanges(self, issues: list[str]) -> list[str]:
        async def fetch() -> list[str]:
            raw = await self._client.top_exchanges(self._s.exchange_candidates)
            return [e["id"] for e in raw if isinstance(e, dict) and e.get("id")]

        self._exchanges = await self._cached(
            self._exchanges, self._s.exchange_list_cache_seconds, fetch, "exchange list", issues
        )
        return self._exchanges.value

    async def _cached(self, cached, ttl, fetch, name, issues) -> _Cached:
        """Rankings change slowly: cache them to save rate limit, and fall back to
        the previous value if a refresh fails."""
        if cached and time.monotonic() - cached.fetched_at < ttl:
            return cached
        try:
            value = await fetch()
            if not value:
                raise CoinGeckoError(f"{name}: empty response")
            return _Cached(value, time.monotonic())
        except CoinGeckoError as exc:
            if cached:
                issues.append(f"{exc}; using cached {name}")
                return cached
            raise
