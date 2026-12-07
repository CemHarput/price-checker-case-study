from datetime import datetime

from pydantic import BaseModel


class SourceOut(BaseModel):
    exchange: str
    price: float
    traded_at: datetime


class PriceOut(BaseModel):
    pair: str
    price: float
    timestamp: datetime
    age_seconds: float
    is_stale: bool
    sources: list[SourceOut]


class PriceList(BaseModel):
    data: list[PriceOut]


class HistoryOut(BaseModel):
    pair: str
    count: int
    data: list[PriceOut]


class PairList(BaseModel):
    data: list[str]


class RunOut(BaseModel):
    started_at: datetime
    finished_at: datetime
    trigger: str
    status: str
    stored: int
    prices: dict[str, float | None]
    issues: list[str]


class RunList(BaseModel):
    data: list[RunOut]
