import re
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from app.api.schemas import HistoryOut, PairList, PriceList, PriceOut, RunList, RunOut
from app.db.repository import Repository
from app.services.pipeline import Pipeline, PipelineBusy

router = APIRouter()

PAIR_RE = re.compile(r"^([A-Za-z0-9]{1,20})-([A-Za-z0-9]{1,20})$")


def _repo(request: Request) -> Repository:
    return request.app.state.repo


def _pipeline(request: Request) -> Pipeline:
    return request.app.state.pipeline


def parse_pair(raw: str, quote: str) -> str:
    m = PAIR_RE.match(raw)
    if not m:
        raise HTTPException(400, f"Invalid pair '{raw}', expected format BASE-{quote} (e.g. BTC-{quote})")
    base, q = m.group(1).upper(), m.group(2).upper()
    if q != quote:
        raise HTTPException(400, f"Unsupported quote currency '{q}', only {quote} pairs are tracked")
    return f"{base}-{q}"


def _utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def to_out(doc: dict[str, Any], stale_after: int) -> PriceOut:
    age = (datetime.now(UTC) - doc["ts"]).total_seconds()
    return PriceOut(
        pair=doc["pair"],
        price=doc["price"],
        timestamp=doc["ts"],
        age_seconds=round(age, 1),
        is_stale=age > stale_after,
        sources=doc["sources"],
    )


@router.get("/health")
async def health(request: Request) -> dict:
    await _repo(request).ping()
    return {"status": "ok", "pipeline_running": _pipeline(request).running}


@router.get("/pairs", response_model=PairList)
async def list_pairs(request: Request):
    return {"data": await _repo(request).pairs()}


@router.get("/prices", response_model=PriceList)
async def latest_prices(request: Request):
    stale = request.app.state.settings.stale_after_seconds
    docs = await _repo(request).latest_all()
    return {"data": [to_out(d, stale) for d in docs]}


@router.get("/prices/{pair}", response_model=PriceOut)
async def latest_price(pair: str, request: Request):
    settings = request.app.state.settings
    norm = parse_pair(pair, settings.quote_symbol.upper())
    doc = await _repo(request).latest(norm)
    if doc is None:
        raise HTTPException(404, f"No price data for pair '{norm}'")
    return to_out(doc, settings.stale_after_seconds)


@router.get("/prices/{pair}/history", response_model=HistoryOut)
async def price_history(
    pair: str,
    request: Request,
    start: datetime | None = Query(None, description="ISO-8601, inclusive (UTC if no offset)"),
    end: datetime | None = Query(None, description="ISO-8601, inclusive (UTC if no offset)"),
    limit: int = Query(100, ge=1, le=1000),
):
    settings = request.app.state.settings
    norm = parse_pair(pair, settings.quote_symbol.upper())
    start, end = _utc(start), _utc(end)
    if start and end and start > end:
        raise HTTPException(400, "'start' must be before 'end'")
    repo = _repo(request)
    if not await repo.pair_exists(norm):
        raise HTTPException(404, f"No price data for pair '{norm}'")
    docs = await repo.history(norm, start, end, limit)
    data = [to_out(d, settings.stale_after_seconds) for d in docs]
    return {"pair": norm, "count": len(data), "data": data}


@router.post("/pipeline/run", response_model=RunOut, responses={409: {}, 502: {}})
async def run_pipeline(request: Request):
    """Trigger a collection run on demand (outside the schedule)."""
    try:
        report = await _pipeline(request).run(trigger="manual")
    except PipelineBusy:
        raise HTTPException(409, "A pipeline run is already in progress")
    if report["status"] == "failed":
        return JSONResponse(status_code=502, content=RunOut(**report).model_dump(mode="json"))
    return report


@router.get("/pipeline/runs", response_model=RunList)
async def pipeline_runs(request: Request, limit: int = Query(20, ge=1, le=200)):
    return {"data": await _repo(request).recent_runs(limit)}
