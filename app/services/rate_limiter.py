"""Client-side rate limiter: stay under CoinGecko's per-minute quota instead of
finding out via HTTP 429."""

from __future__ import annotations

import asyncio
import time
from collections import deque
from typing import Awaitable, Callable


class RateLimiter:
    """Sliding-window limiter: at most ``max_calls`` acquisitions per ``period`` seconds.

    Callers that would exceed the quota wait (in FIFO order, because the lock is
    held while sleeping) until the oldest call leaves the window. Every HTTP
    attempt, retries included, goes through ``acquire``.
    """

    def __init__(
        self,
        max_calls: int,
        period: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ):
        if max_calls < 1:
            raise ValueError("max_calls must be >= 1")
        self.max_calls = max_calls
        self.period = period
        self._clock = clock
        self._sleep = sleep
        self._calls: deque[float] = deque()
        self._lock = asyncio.Lock()

    async def acquire(self) -> float:
        """Wait for a free slot. Returns how long the caller waited (seconds)."""
        waited = 0.0
        async with self._lock:
            while True:
                now = self._clock()
                while self._calls and self._calls[0] <= now - self.period:
                    self._calls.popleft()
                if len(self._calls) < self.max_calls:
                    self._calls.append(now)
                    return waited
                wait = self._calls[0] + self.period - now
                waited += wait
                await self._sleep(wait)
