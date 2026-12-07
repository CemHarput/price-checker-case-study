"""Pure functions that turn raw CoinGecko tickers into an averaged price.

Kept free of I/O so the data-quality rules can be unit tested directly.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation
from statistics import mean, median
from typing import Any


@dataclass
class Source:
    exchange: str
    price: Decimal
    traded_at: datetime


@dataclass
class CoinResult:
    coin_id: str
    pair: str
    price: Decimal | None
    sources: list[Source] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)


@dataclass
class Rules:
    quote_symbol: str
    top_n_exchanges: int
    stale_after_seconds: int
    max_deviation_pct: float
    min_exchanges: int
    # Averages are rounded (banker's rounding) to this many decimal places.
    price_decimal_places: int = 12


def parse_ts(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else None


def to_decimal(value: Any) -> Decimal | None:
    """Exact Decimal for a JSON number, or None if it isn't a finite number.

    The CoinGecko client already parses floats as Decimal; ints and floats are
    converted through str() so no binary rounding error sneaks in.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        return None
    try:
        d = value if isinstance(value, Decimal) else Decimal(str(value))
    except InvalidOperation:
        return None
    return d if d.is_finite() else None


def reject_reason(ticker: dict[str, Any], now: datetime, rules: Rules) -> str | None:
    """Why a (relevant) ticker can't be used, or None if it is fine."""
    last = to_decimal(ticker.get("last"))
    if last is None or last <= 0:
        return "invalid price"
    if ticker.get("is_anomaly"):
        return "flagged anomaly"
    if ticker.get("is_stale"):
        return "flagged stale"
    traded_at = parse_ts(ticker.get("last_traded_at"))
    if traded_at is None:
        return "missing trade time"
    age = (now - traded_at).total_seconds()
    if age > rules.stale_after_seconds:
        return f"stale ({int(age)}s old)"
    return None


def pick_ticker(
    tickers: list[dict[str, Any]], coin_id: str, now: datetime, rules: Rules
) -> tuple[Source | None, list[str]]:
    """Best usable <coin>/USDT ticker on one exchange, plus rejection reasons.

    Tickers are matched on CoinGecko's coin_id, not on the base symbol, because
    exchanges use their own symbols (Kraken lists bitcoin as XBT).
    """
    reasons: list[str] = []
    best: tuple[Decimal, Source] | None = None
    for t in tickers:
        if t.get("coin_id") != coin_id or str(t.get("target", "")).upper() != rules.quote_symbol:
            continue
        reason = reject_reason(t, now, rules)
        if reason:
            reasons.append(reason)
            continue
        volume = to_decimal((t.get("converted_volume") or {}).get("usd")) or Decimal(0)
        src = Source(
            exchange=t["market"]["identifier"],
            price=to_decimal(t["last"]),  # type: ignore[arg-type]
            traded_at=parse_ts(t["last_traded_at"]),  # type: ignore[arg-type]
        )
        if best is None or volume > best[0]:
            best = (volume, src)
    return (best[1] if best else None), reasons


def aggregate_coin(
    coin_id: str,
    symbol: str,
    ranked_exchanges: list[str],
    tickers_by_exchange: dict[str, list[dict[str, Any]] | None],
    now: datetime,
    rules: Rules,
) -> CoinResult:
    """Average the price over the top-N exchanges that have a usable ticker.

    Exchanges are walked in CoinGecko rank order. When one of the top exchanges
    failed or has no usable ticker, the next ranked one is used instead.
    """
    result = CoinResult(coin_id=coin_id, pair=f"{symbol.upper()}-{rules.quote_symbol}", price=None)

    for ex in ranked_exchanges:
        if len(result.sources) >= rules.top_n_exchanges:
            break
        tickers = tickers_by_exchange.get(ex)
        if tickers is None:
            result.issues.append(f"{ex}: fetch failed")
            continue
        src, reasons = pick_ticker(tickers, coin_id, now, rules)
        if src is None:
            detail = f" ({', '.join(sorted(set(reasons)))})" if reasons else ""
            result.issues.append(f"{ex}: no usable {rules.quote_symbol} ticker{detail}")
            continue
        result.sources.append(src)

    if len(result.sources) >= 3:
        mid = median(s.price for s in result.sources)
        kept = []
        for s in result.sources:
            dev = abs(s.price - mid) / mid * 100
            if dev > Decimal(str(rules.max_deviation_pct)):
                result.issues.append(f"{s.exchange}: outlier dropped ({dev:.1f}% from median)")
            else:
                kept.append(s)
        result.sources = kept

    if len(result.sources) < rules.min_exchanges:
        result.issues.append(
            f"not enough exchanges ({len(result.sources)} < {rules.min_exchanges}), price not stored"
        )
        return result

    avg = mean(s.price for s in result.sources)
    result.price = avg.quantize(Decimal(1).scaleb(-rules.price_decimal_places), ROUND_HALF_EVEN)
    return result
