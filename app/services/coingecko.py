"""Thin async client for the CoinGecko public API with retry handling."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx

from app.config import Settings

logger = logging.getLogger(__name__)

RETRYABLE_STATUS = {429, 500, 502, 503, 504}


class CoinGeckoError(Exception):
    """Raised when CoinGecko cannot be reached or returns an unusable response."""


class CoinGeckoClient:
    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None):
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
            try:
                resp = await self._http.get(path, params=params)
            except httpx.HTTPError as exc:
                last_error = f"network error: {exc.__class__.__name__}"
                wait = s.retry_backoff_seconds * (2**attempt)
            else:
                if resp.status_code == 200:
                    try:
                        return resp.json()
                    except ValueError as exc:
                        raise CoinGeckoError(f"{path}: invalid JSON") from exc
                if resp.status_code not in RETRYABLE_STATUS:
                    raise CoinGeckoError(f"{path}: HTTP {resp.status_code}")
                last_error = f"HTTP {resp.status_code}"
                wait = _retry_after(resp) or s.retry_backoff_seconds * (2**attempt)

            if attempt < s.max_retries:
                wait = min(wait, s.max_retry_wait_seconds)
                logger.warning("CoinGecko %s failed (%s), retry in %.1fs", path, last_error, wait)
                await asyncio.sleep(wait)
        raise CoinGeckoError(f"{path}: {last_error} after {s.max_retries + 1} attempts")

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


def _retry_after(resp: httpx.Response) -> float | None:
    value = resp.headers.get("retry-after")
    try:
        return float(value) if value is not None else None
    except ValueError:
        return None
