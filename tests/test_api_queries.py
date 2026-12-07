"""E2E: query endpoints against a real MongoDB, data produced by a real pipeline run."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

EXPECTED_PAIRS = ["BNB-USDT", "BTC-USDT", "ETH-USDT", "USDC-USDT", "XRP-USDT"]


async def run(client):
    r = await client.post("/pipeline/run")
    assert r.status_code == 200, r.text
    return r.json()


# --- empty database ----------------------------------------------------------

async def test_health(client):
    r = await client.get("/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"


async def test_empty_db_returns_empty_lists(client):
    assert (await client.get("/pairs")).json() == {"data": []}
    assert (await client.get("/prices")).json() == {"data": []}


async def test_empty_db_pair_is_404(client):
    r = await client.get("/prices/BTC-USDT")
    assert r.status_code == 404
    assert "BTC-USDT" in r.json()["detail"]


# --- successful queries ------------------------------------------------------

async def test_latest_prices_after_run(client):
    await run(client)
    assert (await client.get("/pairs")).json()["data"] == EXPECTED_PAIRS

    data = (await client.get("/prices")).json()["data"]
    assert [p["pair"] for p in data] == EXPECTED_PAIRS
    for p in data:
        assert len(p["sources"]) == 3
        assert p["is_stale"] is False


async def test_latest_single_pair_average_and_sources(client):
    await run(client)
    r = await client.get("/prices/BTC-USDT")
    assert r.status_code == 200
    body = r.json()
    # fake prices: gdax +0.0%, okex +0.1%, kraken +0.2% -> mean +0.1%
    # prices are exact decimals, serialised as strings
    assert isinstance(body["price"], str)
    assert Decimal(body["price"]) == Decimal("50050")
    assert [s["exchange"] for s in body["sources"]] == ["gdax", "okex", "kraken"]
    assert {"exchange", "price", "traded_at"} <= body["sources"][0].keys()


async def test_pair_is_case_insensitive(client):
    await run(client)
    r = await client.get("/prices/btc-usdt")
    assert r.status_code == 200
    assert r.json()["pair"] == "BTC-USDT"


async def test_history_newest_first_and_limit(client):
    await run(client)
    await run(client)
    body = (await client.get("/prices/ETH-USDT/history")).json()
    assert body["pair"] == "ETH-USDT"
    assert body["count"] == 2
    ts = [d["timestamp"] for d in body["data"]]
    assert ts == sorted(ts, reverse=True)

    body = (await client.get("/prices/ETH-USDT/history", params={"limit": 1})).json()
    assert body["count"] == 1


async def test_history_time_window(client):
    await run(client)
    future = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    past = (datetime.now(UTC) - timedelta(hours=1)).isoformat()

    r = await client.get("/prices/ETH-USDT/history", params={"start": past})
    assert r.json()["count"] == 1
    # known pair, window with no data -> 200 with empty list (not 404)
    r = await client.get("/prices/ETH-USDT/history", params={"start": future})
    assert r.status_code == 200
    assert r.json() == {"pair": "ETH-USDT", "count": 0, "data": []}


async def test_stale_flag_on_old_data(client, settings):
    await run(client)
    settings.stale_after_seconds = -1  # everything counts as old now
    assert (await client.get("/prices/BTC-USDT")).json()["is_stale"] is True


# --- invalid input -----------------------------------------------------------

@pytest.mark.parametrize("pair", ["BTCUSDT", "BTC-", "-USDT", "BTC-USDT-X", "B$C-USDT"])
async def test_invalid_pair_format_is_400(client, pair):
    r = await client.get(f"/prices/{pair}")
    assert r.status_code == 400
    assert "Invalid pair" in r.json()["detail"]


@pytest.mark.parametrize("pair", ["BTC-EUR", "BTC-USD", "ETH-BTC"])
async def test_unsupported_quote_is_400(client, pair):
    r = await client.get(f"/prices/{pair}")
    assert r.status_code == 400
    assert "Unsupported quote" in r.json()["detail"]


async def test_unknown_but_valid_pair_is_404(client):
    await run(client)
    assert (await client.get("/prices/DOGE-USDT")).status_code == 404
    assert (await client.get("/prices/DOGE-USDT/history")).status_code == 404


async def test_history_invalid_params(client):
    await run(client)
    assert (await client.get("/prices/BTC-USDT/history", params={"limit": 0})).status_code == 422
    assert (await client.get("/prices/BTC-USDT/history", params={"limit": 5000})).status_code == 422
    assert (await client.get("/prices/BTC-USDT/history", params={"start": "yesterday"})).status_code == 422
    r = await client.get(
        "/prices/BTC-USDT/history",
        params={"start": "2026-01-02T00:00:00Z", "end": "2026-01-01T00:00:00Z"},
    )
    assert r.status_code == 400
