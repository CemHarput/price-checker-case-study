"""Unit tests for the backoff + jitter calculation."""

import random

import pytest

from app.services.coingecko import retry_delay


def delays(attempt, retry_after=None, n=500, base=1.0, cap=10.0):
    rng = random.Random(42)
    return [retry_delay(attempt, retry_after, base=base, cap=cap, rng=rng) for _ in range(n)]


@pytest.mark.parametrize("attempt,upper", [(0, 1), (1, 2), (2, 4), (3, 8)])
def test_full_jitter_stays_within_exponential_window(attempt, upper):
    d = delays(attempt)
    assert all(0 <= x <= upper for x in d)
    # values are spread over the window, not clustered at the top
    assert min(d) < upper * 0.1 and max(d) > upper * 0.9


def test_exponential_window_is_capped():
    assert all(x <= 10 for x in delays(attempt=10))


def test_jitter_differs_between_calls():
    assert len(set(delays(1, n=20))) == 20


def test_retry_after_is_a_lower_bound_plus_jitter():
    d = delays(0, retry_after=3)
    assert all(3 <= x <= 4 for x in d)
    assert len(set(d)) > 1


def test_retry_after_longer_than_cap_gives_up():
    assert delays(0, retry_after=56, n=1) == [None]


def test_zero_base_means_no_wait():
    assert delays(2, base=0, n=5) == [0, 0, 0, 0, 0]
