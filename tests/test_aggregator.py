"""Unit tests for the pure aggregation / data-quality rules."""

from datetime import UTC, datetime

import pytest

from app.services.aggregator import Rules, aggregate_coin, parse_ts, reject_reason
from tests.fake_coingecko import ticker

RULES = Rules(quote_symbol="USDT", top_n_exchanges=3, stale_after_seconds=300,
              max_deviation_pct=5.0, min_exchanges=1)
NOW = datetime.now(UTC)


def agg(tickers_by_exchange, rules=RULES):
    return aggregate_coin("bitcoin", "btc", list(tickers_by_exchange), tickers_by_exchange, NOW, rules)


def test_average_of_top_three_in_rank_order():
    r = agg({ex: [ticker("bitcoin", ex, p)] for ex, p in
             [("a", 100), ("b", 102), ("c", 104), ("d", 1)]})
    assert r.pair == "BTC-USDT"
    assert r.price == pytest.approx(102)
    assert [s.exchange for s in r.sources] == ["a", "b", "c"]


def test_highest_volume_ticker_wins_within_exchange():
    r = agg({"a": [ticker("bitcoin", "a", 100, volume_usd=10), ticker("bitcoin", "a", 101, volume_usd=99)]})
    assert r.price == 101


def test_failed_exchange_recorded_and_skipped():
    r = agg({"a": None, "b": [ticker("bitcoin", "b", 100)]})
    assert r.price == 100
    assert r.issues == ["a: fetch failed"]


def test_min_exchanges_not_met():
    rules = Rules("USDT", 3, 300, 5.0, min_exchanges=2)
    r = agg({"a": [ticker("bitcoin", "a", 100)], "b": []}, rules)
    assert r.price is None
    assert "not enough exchanges" in r.issues[-1]


def test_outlier_check_needs_three_sources():
    # with only two sources there is no majority, so nothing is dropped
    r = agg({"a": [ticker("bitcoin", "a", 100)], "b": [ticker("bitcoin", "b", 200)]})
    assert r.price == 150


@pytest.mark.parametrize("kwargs,reason", [
    ({"last": 0}, "invalid price"),
    ({"last": -5}, "invalid price"),
    ({"last": None}, "invalid price"),
    ({"is_anomaly": True}, "flagged anomaly"),
    ({"is_stale": True}, "flagged stale"),
    ({"last_traded_at": None}, "missing trade time"),
    ({"last_traded_at": "not-a-date"}, "missing trade time"),
])
def test_reject_reasons(kwargs, reason):
    t = ticker("bitcoin", "a", 100)
    t.update(kwargs)
    assert reject_reason(t, NOW, RULES) == reason


def test_old_trade_is_stale():
    t = ticker("bitcoin", "a", 100, age_seconds=301)
    assert reject_reason(t, NOW, RULES).startswith("stale")


def test_parse_ts():
    assert parse_ts("2026-01-01T00:00:00Z") == datetime(2026, 1, 1, tzinfo=UTC)
    assert parse_ts("2026-01-01T00:00:00") is None  # naive timestamps are not trusted
    assert parse_ts(123) is None


def test_decimal_average_is_exact_and_rounded_half_even():
    from decimal import Decimal

    r = agg({ex: [ticker("bitcoin", ex, p)] for ex, p in [("a", 0.1), ("b", 0.2), ("c", 0.3)]},
            Rules("USDT", 3, 300, 100.0, 1))
    assert r.price == Decimal("0.2") and isinstance(r.price, Decimal)
    # 1/3 rounded to 12 places, not a float approximation
    r = agg({ex: [ticker("bitcoin", ex, p)] for ex, p in [("a", 1), ("b", 1), ("c", 2)]},
            Rules("USDT", 3, 300, 100.0, 1))
    assert str(r.price) == "1.333333333333"
    r = agg({"a": [ticker("bitcoin", "a", 1)]}, Rules("USDT", 3, 300, 5.0, 1, price_decimal_places=2))
    assert str(r.price) == "1.00"


@pytest.mark.parametrize("value", [float("nan"), float("inf"), "100", True])
def test_non_numeric_or_non_finite_prices_rejected(value):
    t = ticker("bitcoin", "a", 100)
    t["last"] = value
    assert reject_reason(t, NOW, RULES) == "invalid price"
