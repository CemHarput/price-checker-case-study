"""E2E: on-demand pipeline runs through the API, with CoinGecko misbehaving."""

import asyncio

import httpx
import pytest

from app.main import create_app
from tests.conftest import make_settings
from tests.fake_coingecko import ticker


async def latest(client, pair):
    return (await client.get(f"/prices/{pair}")).json()


async def test_manual_run_report(client, fake_cg):
    r = await client.post("/pipeline/run")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "success"
    assert body["trigger"] == "manual"
    assert body["stored"] == 5
    assert body["issues"] == []

    runs = (await client.get("/pipeline/runs")).json()["data"]
    assert len(runs) == 1 and runs[0]["status"] == "success"


async def test_quote_asset_is_excluded_from_top_coins(client):
    body = (await client.post("/pipeline/run")).json()
    assert "USDT-USDT" not in body["prices"]
    assert len(body["prices"]) == 5  # sixth coin (XRP) fills the slot


async def test_falls_back_to_next_exchange_when_one_fails(client, fake_cg):
    fake_cg.fail("/exchanges/okex/tickers", 500)
    body = (await client.post("/pipeline/run")).json()
    assert body["status"] == "success"
    assert any("okex" in i for i in body["issues"])
    btc = await latest(client, "BTC-USDT")
    assert [s["exchange"] for s in btc["sources"]] == ["gdax", "kraken", "binance"]


async def test_lower_ranked_exchanges_not_called_when_not_needed(client, fake_cg):
    await client.post("/pipeline/run")
    ticker_calls = [c for c in fake_cg.calls if c.endswith("/tickers")]
    assert ticker_calls == [f"/exchanges/{ex}/tickers" for ex in ["gdax", "okex", "kraken"]]


async def test_fallback_exchange_only_asked_for_missing_coins(client, fake_cg):
    fake_cg.tickers["gdax"] = [t for t in fake_cg.tickers["gdax"] if t["coin_id"] != "ripple"]
    seen = {}
    original = fake_cg.handler

    def spy(request):
        seen[request.url.path] = request.url.params.get("coin_ids")
        return original(request)

    client.app.state.pipeline._client._http._transport = httpx.MockTransport(spy)
    await client.post("/pipeline/run")
    assert seen["/api/v3/exchanges/binance/tickers"] == "ripple"
    assert "/api/v3/exchanges/gate/tickers" not in seen


async def test_retries_on_rate_limit(client, fake_cg):
    fake_cg.fail("/coins/markets", 429, times=2, headers={"Retry-After": "0"})
    body = (await client.post("/pipeline/run")).json()
    assert body["status"] == "success"
    assert fake_cg.calls.count("/coins/markets") == 3


async def test_long_retry_after_fails_fast_and_falls_back(client, fake_cg):
    # CoinGecko says "come back in 60s": don't stall the run, use the next exchange
    fake_cg.fail("/exchanges/okex/tickers", 429, headers={"Retry-After": "60"})
    body = (await client.post("/pipeline/run")).json()
    assert body["status"] == "success"
    assert fake_cg.calls.count("/exchanges/okex/tickers") == 1
    assert any("Retry-After 60s exceeds limit" in i for i in body["issues"])
    btc = await latest(client, "BTC-USDT")
    assert [s["exchange"] for s in btc["sources"]] == ["gdax", "kraken", "binance"]


async def test_bad_tickers_are_skipped(client, fake_cg):
    cid = "bitcoin"
    fake_cg.tickers["gdax"] = [ticker(cid, "gdax", 50000, is_stale=True)]
    fake_cg.tickers["okex"] = [ticker(cid, "okex", 50000, is_anomaly=True)]
    fake_cg.tickers["kraken"] = [ticker(cid, "kraken", 50000, age_seconds=3600)]
    fake_cg.tickers["binance"] = [ticker(cid, "binance", 0)]
    fake_cg.tickers["gate"] = [ticker(cid, "gate", 50010)]

    body = (await client.post("/pipeline/run")).json()
    btc = await latest(client, "BTC-USDT")
    assert btc["price"] == "50010.000000000000"
    assert [s["exchange"] for s in btc["sources"]] == ["gate"]
    issues = " | ".join(body["issues"])
    for reason in ["flagged stale", "flagged anomaly", "stale (", "invalid price"]:
        assert reason in issues


async def test_matches_by_coin_id_not_symbol(client, fake_cg):
    # Kraken quotes bitcoin as XBT/USDT
    fake_cg.tickers["kraken"] = [ticker("bitcoin", "kraken", 50100, base="XBT")]
    await client.post("/pipeline/run")
    btc = await latest(client, "BTC-USDT")
    assert "kraken" in [s["exchange"] for s in btc["sources"]]


async def test_non_usdt_tickers_ignored(client, fake_cg):
    fake_cg.tickers["gdax"] = [ticker("bitcoin", "gdax", 49000, target="USD")]
    await client.post("/pipeline/run")
    btc = await latest(client, "BTC-USDT")
    assert "gdax" not in [s["exchange"] for s in btc["sources"]]


async def test_outlier_is_dropped(client, fake_cg):
    fake_cg.tickers["okex"] = [ticker("bitcoin", "okex", 80000)]
    body = (await client.post("/pipeline/run")).json()
    btc = await latest(client, "BTC-USDT")
    assert [s["exchange"] for s in btc["sources"]] == ["gdax", "kraken"]
    assert any("outlier" in i for i in body["issues"])


async def test_coin_without_data_gives_partial_run(client, fake_cg):
    for ex in fake_cg.tickers:
        fake_cg.tickers[ex] = [t for t in fake_cg.tickers[ex] if t["coin_id"] != "ripple"]
    body = (await client.post("/pipeline/run")).json()
    assert body["status"] == "partial"
    assert body["prices"]["XRP-USDT"] is None
    assert (await client.get("/prices/XRP-USDT")).status_code == 404


async def test_coingecko_down_returns_502_and_keeps_old_data(client, fake_cg):
    assert (await client.post("/pipeline/run")).status_code == 200
    fake_cg.fail("/coins/markets", 503)
    fake_cg.fail("/exchanges", 503)
    for ex in fake_cg.exchanges:
        fake_cg.fail(f"/exchanges/{ex}/tickers", 503)

    r = await client.post("/pipeline/run")
    assert r.status_code == 502
    assert r.json()["status"] == "failed"
    # previously stored data is still served
    assert (await client.get("/prices/BTC-USDT")).status_code == 200
    statuses = [x["status"] for x in (await client.get("/pipeline/runs")).json()["data"]]
    assert statuses == ["failed", "success"]


async def test_cached_rankings_used_when_refresh_fails(client, fake_cg):
    await client.post("/pipeline/run")
    fake_cg.fail("/coins/markets", 500)
    body = (await client.post("/pipeline/run")).json()
    assert body["status"] == "success"
    assert any("using cached coin list" in i for i in body["issues"])


async def test_concurrent_trigger_returns_409(client, fake_cg):
    gate = asyncio.Event()
    original = fake_cg.handler

    # slow down CoinGecko so the first run is still going
    async def slow(request):
        await gate.wait()
        return original(request)

    client.app.state.pipeline._client._http._transport = httpx.MockTransport(slow)
    first = asyncio.create_task(client.post("/pipeline/run"))
    await asyncio.sleep(0.05)
    second = await client.post("/pipeline/run")
    gate.set()
    assert second.status_code == 409
    assert (await first).status_code == 200


async def test_database_down_returns_503(fake_cg):
    settings = make_settings(mongo_uri="mongodb://localhost:1", mongo_timeout_ms=200)
    app = create_app(settings, coingecko_transport=fake_cg.transport())
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            r = await c.get("/prices")
            assert r.status_code == 503
            assert r.json() == {"detail": "Database unavailable"}
            assert (await c.get("/health")).status_code == 503


async def test_scheduler_runs_pipeline_periodically(fake_cg):
    settings = make_settings(scheduler_enabled=True, schedule_interval_seconds=1)
    app = create_app(settings, coingecko_transport=fake_cg.transport())
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            for _ in range(50):
                runs = (await c.get("/pipeline/runs")).json()["data"]
                if len(runs) >= 2:
                    break
                await asyncio.sleep(0.1)
            assert len(runs) >= 2
            assert {r["trigger"] for r in runs} == {"schedule"}
        await app.state.repo.client.drop_database(settings.mongo_db)


async def test_prices_are_exact_decimals_end_to_end(client, fake_cg, settings):
    """0.1 + 0.2 + 0.3 is not 0.6 in binary floats; it must be exact here."""
    from decimal import Decimal

    from bson.decimal128 import Decimal128
    from pymongo import MongoClient

    for ex, p in [("gdax", 0.1), ("okex", 0.2), ("kraken", 0.3)]:
        fake_cg.tickers[ex] = [ticker("ripple", ex, p)]
    client.app.state.pipeline.rules.max_deviation_pct = 100  # keep all three sources
    body = (await client.post("/pipeline/run")).json()
    assert body["prices"]["XRP-USDT"] == "0.200000000000"

    xrp = await latest(client, "XRP-USDT")
    assert xrp["price"] == "0.200000000000"
    assert [s["price"] for s in xrp["sources"]] == ["0.1", "0.2", "0.3"]

    raw = MongoClient(settings.mongo_uri)[settings.mongo_db].prices.find_one({"pair": "XRP-USDT"})
    assert isinstance(raw["price"], Decimal128)
    assert raw["price"].to_decimal() == Decimal("0.2")
    assert all(isinstance(s["price"], Decimal128) for s in raw["sources"])
    run = MongoClient(settings.mongo_uri)[settings.mongo_db].pipeline_runs.find_one()
    assert isinstance(run["prices"]["XRP-USDT"], Decimal128)
