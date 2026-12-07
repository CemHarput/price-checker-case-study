"""Unit tests for the client-side rate limiter (fake clock, no real sleeping)."""

import asyncio

import httpx
import pytest

from app.services.coingecko import CoinGeckoClient
from app.services.rate_limiter import RateLimiter
from tests.conftest import make_settings
from tests.fake_coingecko import FakeCoinGecko


class FakeTime:
    def __init__(self):
        self.now = 0.0
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def limiter(max_calls=3, period=60.0):
    t = FakeTime()
    return RateLimiter(max_calls, period, clock=t.clock, sleep=t.sleep), t


async def test_calls_within_quota_do_not_wait():
    rl, t = limiter(3)
    for _ in range(3):
        assert await rl.acquire() == 0
    assert t.sleeps == []


async def test_call_over_quota_waits_until_oldest_leaves_window():
    rl, t = limiter(3)
    for step in (0, 10, 20):
        t.now = step
        await rl.acquire()
    t.now = 25
    waited = await rl.acquire()
    assert waited == pytest.approx(35)  # first call at t=0 expires at t=60
    assert t.now == pytest.approx(60)


async def test_window_slides():
    rl, t = limiter(2, period=10)
    await rl.acquire()
    await rl.acquire()
    t.now = 10.5  # both calls are out of the window again
    assert await rl.acquire() == 0


async def test_concurrent_callers_never_exceed_quota():
    rl, t = limiter(3, period=60)
    stamps = []

    async def call():
        await rl.acquire()
        stamps.append(t.now)

    await asyncio.gather(*(call() for _ in range(7)))
    assert len(stamps) == 7
    # any 60 s window contains at most 3 calls
    for s in stamps:
        assert sum(1 for x in stamps if s <= x < s + 60) <= 3


def test_invalid_quota():
    with pytest.raises(ValueError):
        RateLimiter(0)


@pytest.mark.parametrize("key,override,expected", [
    (None, None, 5), ("CG-x", None, 30), (None, 12, 12), ("CG-x", 0, 0),
])
def test_effective_rate_limit(key, override, expected):
    s = make_settings(coingecko_api_key=key, rate_limit_per_minute=override)
    assert s.effective_rate_limit == expected


async def test_client_sends_every_attempt_through_limiter():
    """Retries count against the quota too."""
    rl, t = limiter(2)
    fake = FakeCoinGecko()
    fake.fail("/exchanges", 500, times=2)
    settings = make_settings(retry_backoff_seconds=0, max_retries=2)
    client = CoinGeckoClient(settings, transport=fake.transport(), limiter=rl)
    try:
        await client.top_exchanges(3)
    finally:
        await client.aclose()
    assert fake.calls == ["/exchanges"] * 3
    assert t.sleeps == [pytest.approx(60)]  # third attempt had to wait for a slot


async def test_disabled_limiter():
    client = CoinGeckoClient(make_settings(rate_limit_per_minute=0), transport=httpx.MockTransport(
        lambda r: httpx.Response(200, json=[])))
    assert client._limiter is None
    await client.aclose()
