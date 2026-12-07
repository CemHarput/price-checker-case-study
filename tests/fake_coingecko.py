"""In-process fake of the CoinGecko endpoints the service uses.

Plugged into the real CoinGeckoClient through httpx.MockTransport, so the whole
stack (HTTP client, retries, parsing, aggregation, MongoDB, API) runs for real.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

COINS = [
    ("bitcoin", "btc"),
    ("ethereum", "eth"),
    ("tether", "usdt"),
    ("usd-coin", "usdc"),
    ("binancecoin", "bnb"),
    ("ripple", "xrp"),
]
EXCHANGES = ["gdax", "okex", "kraken", "binance", "gate"]
BASE_PRICES = {"bitcoin": 50000.0, "ethereum": 3000.0, "usd-coin": 1.0, "binancecoin": 600.0, "ripple": 0.5}


def ticker(coin_id: str, exchange: str, last: float, *, base: str | None = None, target: str = "USDT",
           age_seconds: float = 5, is_stale: bool = False, is_anomaly: bool = False,
           volume_usd: float = 1_000_000) -> dict[str, Any]:
    traded = (datetime.now(UTC) - timedelta(seconds=age_seconds)).isoformat()
    symbol = dict(COINS).get(coin_id, coin_id).upper()
    return {
        "base": base or symbol,
        "target": target,
        "market": {"name": exchange.title(), "identifier": exchange},
        "last": last,
        "converted_volume": {"usd": volume_usd},
        "last_traded_at": traded,
        "timestamp": traded,
        "is_stale": is_stale,
        "is_anomaly": is_anomaly,
        "coin_id": coin_id,
    }


class FakeCoinGecko:
    def __init__(self) -> None:
        self.coins = list(COINS)
        self.exchanges = list(EXCHANGES)
        # exchange -> list of tickers; by default every exchange quotes every
        # coin at base price + a small exchange-specific offset.
        self.tickers: dict[str, list[dict[str, Any]]] = {
            ex: [ticker(cid, ex, round(BASE_PRICES[cid] * (1 + i / 1000), 8)) for cid in BASE_PRICES]
            for i, ex in enumerate(self.exchanges)
        }
        # path -> list of (status, headers) responses to return before the real one
        self.failures: dict[str, list[tuple[int, dict[str, str]]]] = {}
        self.calls: list[str] = []

    def fail(self, path: str, status: int, times: int = 99, headers: dict[str, str] | None = None) -> None:
        self.failures[path] = [(status, headers or {})] * times

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/api/v3")
        self.calls.append(path)
        queued = self.failures.get(path)
        if queued:
            status, headers = queued.pop(0)
            return httpx.Response(status, headers=headers, json={"status": {"error_code": status}})

        if path == "/coins/markets":
            n = int(request.url.params.get("per_page", 100))
            return httpx.Response(200, json=[
                {"id": cid, "symbol": sym, "market_cap_rank": i + 1}
                for i, (cid, sym) in enumerate(self.coins[:n])
            ])
        if path == "/exchanges":
            n = int(request.url.params.get("per_page", 100))
            return httpx.Response(200, json=[
                {"id": ex, "trust_score_rank": i + 1} for i, ex in enumerate(self.exchanges[:n])
            ])
        if path.startswith("/exchanges/") and path.endswith("/tickers"):
            ex = path.split("/")[2]
            wanted = set(request.url.params.get("coin_ids", "").split(","))
            tickers = [t for t in self.tickers.get(ex, []) if t["coin_id"] in wanted]
            return httpx.Response(200, json={"name": ex, "tickers": tickers})
        return httpx.Response(404, json={"error": "not found"})

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)
