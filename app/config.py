from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # MongoDB
    mongo_uri: str = "mongodb://localhost:27017"
    mongo_db: str = "price_checker"
    mongo_timeout_ms: int = 3000
    # Optional retention for the price history (None = keep forever).
    price_retention_days: int | None = None
    run_log_retention_days: int = 7

    # CoinGecko
    coingecko_base_url: str = "https://api.coingecko.com/api/v3"
    coingecko_api_key: str | None = None  # demo key -> x-cg-demo-api-key header
    request_timeout_seconds: float = 10.0
    # Retries: exponential backoff with full jitter; Retry-After is honoured
    # (plus jitter) unless it exceeds max_retry_wait_seconds, then we give up.
    # Client-side request quota per minute. None = automatic: 5 without an API
    # key (keyless public API), 30 with a demo key. 0 disables the limiter.
    rate_limit_per_minute: int | None = None
    max_retries: int = 3
    retry_backoff_seconds: float = 1.0
    max_retry_wait_seconds: float = 10.0

    # Pipeline
    quote_symbol: str = "USDT"
    quote_coin_id: str = "tether"
    top_n_coins: int = 5
    top_n_exchanges: int = 3
    # How many top-ranked exchanges to consider so we can fall back when one of
    # the top 3 has no usable USDT ticker for a coin.
    exchange_candidates: int = 5
    stale_after_seconds: int = 300
    max_deviation_pct: float = 5.0
    min_exchanges: int = 1
    # Stored average price is rounded half-to-even to this many decimal places.
    price_decimal_places: int = Field(default=12, ge=0, le=18)
    coin_list_cache_seconds: int = 600
    exchange_list_cache_seconds: int = 3600

    # Scheduler
    scheduler_enabled: bool = True
    schedule_interval_seconds: int = Field(default=30, ge=1)

    @property
    def effective_rate_limit(self) -> int:
        if self.rate_limit_per_minute is not None:
            return self.rate_limit_per_minute
        return 30 if self.coingecko_api_key else 5


@lru_cache
def get_settings() -> Settings:
    return Settings()
