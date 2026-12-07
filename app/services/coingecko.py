"""Thin async client for the CoinGecko public API with retry handling."""

from __future__ import annotations

import asyncio
import logging
import random
from decimal import Decimal
from typing import Any

import httpx

from app.config import Settings
from app.services.rate_limiter import RateLimiter

logger = logging.getLogger(__name__)

RETRYABLE_STATUS = {429, 500, 502, 503, 504}


class CoinGeckoError(Exception):
    """Raised when CoinGecko cannot be reached or returns an unusable response."""


class CoinGeckoClient:
    def __init__(
        self,
        settings: Settings,
        transport: httpx.AsyncBaseTransport | None = None,
        rng: random.Random | None = None,
        limiter: RateLimiter | None = None,
    ):
        self._rng = rng or random.Random()
        if limiter is None and settings.effective_rate_limit > 0:
            limiter = RateLimiter(settings.effective_rate_limit, period=60.0)
        self._limiter = limiter
        headers = {"accept": "application/json"}
        if settings.coingecko_api_key:
            headers["x-cg-demo-api-key"] = settings.coingecko_api_key
        self._settings = settings
        self._http = httpx.AsyncClient(
            base_url=settings.coingecko_base_url,
            headers=headers,
            timeout=settings.request_timeout_seconds,
            transport=transport,
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        s = self._settings
        last_error: str = ""
        for attempt in range(s.max_retries + 1):
            retry_after: float | None = None
            if self._limiter:
                waited = await self._limiter.acquire()
                if waited:
                    logger.info("rate limiter: waited %.1fs before %s", waited, path)
            try:
                resp = await self._http.get(path, params=params)
            except httpx.HTTPError as exc:
                last_error = f"network error: {exc.__class__.__name__}"
            else:
                if resp.status_code == 200:
                    try:
                        # Parse JSON numbers straight into Decimal so prices
                        # never pass through binary floating point.
                        return resp.json(parse_float=Decimal)
                    except ValueError as exc:
                        raise CoinGeckoError(f"{path}: invalid JSON") from exc
                if resp.status_code not in RETRYABLE_STATUS:
                    raise CoinGeckoError(f"{path}: HTTP {resp.status_code}")
                last_error = f"HTTP {resp.status_code}"
                retry_after = _retry_after(resp)

            if attempt >= s.max_retries:
                break
            wait = retry_delay(
                attempt,
                retry_after,
                base=s.retry_backoff_seconds,
                cap=s.max_retry_wait_seconds,
                rng=self._rng,
            )
            if wait is None:
                # The server asks us to wait longer than we are willing to block a
                # run for; another attempt now would just get 429 again.
                last_error += f", Retry-After {retry_after:.0f}s exceeds limit"
                break
            logger.warning("CoinGecko %s failed (%s), retry in %.2fs", path, last_error, wait)
            await asyncio.sleep(wait)
        raise CoinGeckoError(f"{path}: {last_error} after {attempt + 1} attempt(s)")

    async def top_coins(self, limit: int) -> list[dict[str, Any]]:
        data = await self._get(
            "/coins/markets",
            {"vs_currency": "usd", "order": "market_cap_desc", "per_page": limit, "page": 1},
        )
        if not isinstance(data, list):
            raise CoinGeckoError("/coins/markets: unexpected payload")
        return data

    async def top_exchanges(self, limit: int) -> list[dict[str, Any]]:
        data = await self._get("/exchanges", {"per_page": limit, "page": 1})
        if not isinstance(data, list):
            raise CoinGeckoError("/exchanges: unexpected payload")
        return data

    async def exchange_tickers(self, exchange_id: str, coin_ids: list[str]) -> list[dict[str, Any]]:
        data = await self._get(
            f"/exchanges/{exchange_id}/tickers",
            {"coin_ids": ",".join(coin_ids), "order": "volume_desc"},
        )
        tickers = data.get("tickers") if isinstance(data, dict) else None
        if not isinstance(tickers, list):
            raise CoinGeckoError(f"/exchanges/{exchange_id}/tickers: unexpected payload")
        return tickers


def retry_delay(
    attempt: int,
    retry_after: float | None,
    *,
    base: float,
    cap: float,
    rng: random.Random,
) -> float | None:
    """Seconds to wait before retry number ``attempt + 1``, or None to give up.

    - No Retry-After: exponential backoff with "full jitter",
      uniform(0, min(cap, base * 2**attempt)). Spreading retries randomly keeps
      clients (and the per-exchange requests of one run) from hitting
      CoinGecko again at the same moment, which would trigger another 429.
    - Retry-After given: wait at least that long, plus up to ``base`` seconds of
      jitter. If it is longer than ``cap``, return None: waiting less is
      pointless and waiting longer would stall the 30 s schedule.
    """
    if retry_after is not None:
        if retry_after > cap:
            return None
        return min(cap, retry_after + rng.uniform(0, base))
    return rng.uniform(0, min(cap, base * (2**attempt)))


def _retry_after(resp: httpx.Response) -> float | None:
    value = resp.headers.get("retry-after")
    try:
        return float(value) if value is not None else None
    except ValueError:
        return None
