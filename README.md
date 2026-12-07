# Crypto Price Aggregator

A Python service that collects USDT prices for the top 5 cryptocurrencies from the
[CoinGecko API](https://docs.coingecko.com/), averages each price over the top 3 exchanges,
stores the result in MongoDB and serves it over an HTTP API.

- **Stack:** FastAPI, PyMongo (async API), httpx, APScheduler, pydantic-settings
- **Schedule:** runs every 30 seconds by default. You can also start a run with `POST /pipeline/run` or `python -m app.run_once`.

## Requirements

- Python 3.12+
- Docker (for MongoDB), or any MongoDB 6.3+ instance

## Setup

```bash
# 1. MongoDB
docker compose up -d

# 2. Virtual environment + dependencies
python -m venv .venv
# Windows:  .venv\Scripts\activate
# macOS/Linux: source .venv/bin/activate
pip install -r requirements-dev.txt     # requirements.txt alone is enough to run the service

# 3. Configuration (optional, defaults work against local MongoDB)
cp .env.example .env
```

### CoinGecko API key (recommended)

The keyless public API is heavily rate limited (HTTP 429 after a few calls per minute).
Without a key the built-in rate limiter keeps the service at 5 requests/minute, so no 429s occur,
but a run then happens about once a minute instead of every 30 s. For steady 30-second runs, get a free
**Demo API key** at <https://www.coingecko.com/en/api> and set `COINGECKO_API_KEY` in `.env`.

## Running the service

```bash
uvicorn app.main:app --port 8000
```

The first collection run starts right away, then repeats every `SCHEDULE_INTERVAL_SECONDS`.
Interactive API docs: <http://localhost:8000/docs>

Run the pipeline once without the server:

```bash
python -m app.run_once
```

## API

| Method | Path | Description |
|---|---|---|
| GET | `/health` | Checks the MongoDB connection; `503` if the database is down |
| GET | `/pairs` | Pairs that have data, e.g. `["BNB-USDT", "BTC-USDT", ...]` |
| GET | `/prices` | Latest price for every pair |
| GET | `/prices/{pair}` | Latest price for one pair, e.g. `/prices/BTC-USDT` (case-insensitive) |
| GET | `/prices/{pair}/history?start=&end=&limit=` | Stored prices, newest first. `start`/`end` are ISO-8601 (UTC if no offset); `limit` is 1–1000, default 100 |
| POST | `/pipeline/run` | Starts a run on demand and returns its report |
| GET | `/pipeline/runs?limit=` | Recent run reports (status, stored prices, issues) |

Example price response:

```json
{
  "pair": "BTC-USDT",
  "price": "48207.286666666667",
  "timestamp": "2026-12-07T07:31:56.013000Z",
  "age_seconds": 12.4,
  "is_stale": false,
  "sources": [
    {"exchange": "gdax",   "price": "48210.1", "traded_at": "2026-12-07T07:31:40Z"},
    {"exchange": "okex",   "price": "48201.3", "traded_at": "2026-12-07T07:31:52Z"},
    {"exchange": "kraken", "price": "48210.5", "traded_at": "2026-12-07T07:31:49Z"}
  ]
}
```

Prices are exact decimals and are returned as JSON **strings** so clients don't lose precision by parsing them as floats.

Error responses:

| Status | When |
|---|---|
| `400` | Pair format is wrong (e.g. `BTCUSDT`), the quote currency isn't USDT (e.g. `BTC-EUR`), or `start` > `end` |
| `404` | Pair is valid but has no data (e.g. `DOGE-USDT`). A known pair with an empty time window returns `200` with an empty list |
| `409` | `POST /pipeline/run` while another run is in progress |
| `422` | Query parameter has the wrong type or is out of range (e.g. `limit=0`) |
| `502` | `POST /pipeline/run` stored nothing because CoinGecko failed. The report is in the body |
| `503` | MongoDB is unavailable |

## How a run works

1. **Top coins:** `/coins/markets` sorted by market cap. Tether (USDT) is skipped because a USDT/USDT pair makes no sense, so the next coin takes its place. The list is cached for 10 minutes.
2. **Top exchanges:** `/exchanges`, which CoinGecko ranks by trust score. The top 5 are kept as candidates and the list is cached for 1 hour.
3. **Tickers:** `/exchanges/{id}/tickers?coin_ids=...` for each exchange in rank order. An exchange is only asked for coins that still have fewer than 3 usable prices. Lower-ranked exchanges are only called when needed, so a run usually costs 3–5 API calls. In live tests Coinbase (`gdax`) had no USDC/USDT or BNB/USDT pair, so a 4th exchange was needed.
4. **Aggregation:** for each coin, the first 3 ranked exchanges with a usable `<coin>/USDT` ticker are used, and the price is their arithmetic mean. All arithmetic is done with Python `Decimal`: CoinGecko's JSON numbers are parsed straight into `Decimal`, never as floats. The mean is rounded half-to-even to `PRICE_DECIMAL_PLACES` (12) decimal places.
5. **Storage:** one document per pair per run goes into `prices`, and a run report goes into `pipeline_runs`.

## Data quality handling

| Problem | Handling |
|---|---|
| Rate limit (prevention) | A client-side **sliding-window rate limiter** sends every HTTP attempt, retries included, through a per-minute quota: 5/min without an API key, 30/min with a demo key, set via `RATE_LIMIT_PER_MINUTE` (0 = off). Calls over the quota wait for a free slot instead of drawing a 429. If a run outlasts the interval, APScheduler skips the overlapping tick, so the effective cadence slows down rather than failing |
| HTTP 429 / 5xx / timeouts | Retried up to `MAX_RETRIES` (3) times with **exponential backoff and full jitter**: the wait is random in `[0, min(10 s, 1 s × 2^attempt)]`, so parallel clients and requests don't retry in sync. A `Retry-After` header is a minimum wait, plus up to 1 s of jitter. If `Retry-After` is longer than `MAX_RETRY_WAIT_SECONDS` (10 s), the client gives up right away instead of stalling the 30 s schedule. A failed exchange is then replaced by the next ranked one |
| One of the top 3 exchanges failed or has no USDT pair for a coin | The next ranked exchange is used instead. The skipped exchange and its reason are recorded in the run's `issues` |
| Stale prices | Tickers flagged `is_stale` by CoinGecko, or with `last_traded_at` older than `STALE_AFTER_SECONDS` (300 s), are rejected. The API also returns `age_seconds` and `is_stale` for stored prices |
| Anomalous prices | Tickers flagged `is_anomaly` are rejected. With 3 sources, a price more than `MAX_DEVIATION_PCT` (5 %) away from the median is dropped as an outlier |
| Bad values | Missing, zero, negative, non-numeric or non-finite (NaN, infinity) prices are rejected, as are missing or naive timestamps |
| Symbol mismatch | Tickers are matched on CoinGecko's `coin_id`, not on the base symbol, because e.g. Kraken lists bitcoin as `XBT` |
| Several USDT tickers on one exchange | The one with the highest USD volume is used |
| Not enough sources | If fewer than `MIN_EXCHANGES` remain, nothing is stored for that pair. The run is `partial`, so no misleading price is written |
| Ranking endpoints fail | The cached coin or exchange list is reused, if there is one |
| CoinGecko completely down | The run is `failed` and the API keeps serving the last stored prices |
| Overlapping runs | An `asyncio.Lock` allows one run at a time. The scheduler skips a tick, and a manual trigger returns `409` |
| MongoDB down | The service still starts. Endpoints return `503` until the database is back |

## Storage

- **`prices`** is a MongoDB **time-series collection** (`timeField: ts`, `metaField: pair`) with an index on `{pair: 1, ts: -1}`. Each document holds only `ts`, `pair`, `price` and `sources[{exchange, price, traded_at}]`. All prices are stored as **`Decimal128`**, an exact base-10 type with 34 significant digits, through a BSON type codec, so no binary floating-point rounding happens anywhere between CoinGecko and the API. Set `PRICE_RETENTION_DAYS` to expire old data automatically.
- **`pipeline_runs`** holds run reports and expires them through a TTL index (`RUN_LOG_RETENTION_DAYS`, default 7).

## Configuration

All settings come from environment variables or `.env`; see [.env.example](.env.example) and [app/config.py](app/config.py).
The most useful ones are `MONGO_URI`, `MONGO_DB`, `COINGECKO_API_KEY`, `SCHEDULE_INTERVAL_SECONDS`, `SCHEDULER_ENABLED`, `STALE_AFTER_SECONDS`, `MAX_DEVIATION_PCT`, `MIN_EXCHANGES`, `PRICE_DECIMAL_PLACES`, `RATE_LIMIT_PER_MINUTE`, `MAX_RETRIES`, `RETRY_BACKOFF_SECONDS` and `MAX_RETRY_WAIT_SECONDS`.

## Tests

```bash
docker compose up -d        # tests need a running MongoDB
pytest -v
```

- **`tests/test_api_queries.py`**: end-to-end query tests. They cover successful queries, empty results, invalid and unsupported pairs, bad query parameters, and the time-window and limit options.
- **`tests/test_pipeline_e2e.py`**: end-to-end pipeline tests through `POST /pipeline/run`. They cover CoinGecko errors, rate limits with retries, a long `Retry-After` that fails fast, falling back to the next exchange, calling lower-ranked exchanges only when needed, stale, anomalous and outlier tickers, partial and failed runs, exact `Decimal128` prices from CoinGecko to MongoDB to the API, `409` on concurrent runs, `503` when MongoDB is down, and the scheduler.
- **`tests/test_aggregator.py`**: unit tests for the aggregation and data-quality rules, including exact decimal averages and half-to-even rounding.
- **`tests/test_retry_delay.py`**: unit tests for exponential backoff with full jitter and `Retry-After` handling.
- **`tests/test_rate_limiter.py`**: unit tests for the sliding-window rate limiter. They use a fake clock, so nothing actually sleeps.

The e2e tests run the real application, with its lifespan, against a real MongoDB. Each test uses its own throwaway database. CoinGecko is replaced by an in-process fake (`tests/fake_coingecko.py`) plugged into the real httpx client through `httpx.MockTransport`, so tests are deterministic and never hit the rate limit.
Set `TEST_MONGO_URI` to use a MongoDB instance other than `mongodb://localhost:27017`.

## Project layout

```
app/
  main.py            app factory, lifespan, error handlers
  config.py          settings
  scheduler.py       APScheduler interval job
  run_once.py        CLI: run the pipeline once
  api/routes.py      HTTP endpoints
  api/schemas.py     response models
  db/repository.py   MongoDB collections, indexes, queries
  services/coingecko.py   CoinGecko client with retries (backoff + jitter)
  services/rate_limiter.py  sliding-window client-side rate limiter
  services/aggregator.py  pure data-quality and averaging rules
  services/pipeline.py    orchestration, caching, run reports
tests/
```
