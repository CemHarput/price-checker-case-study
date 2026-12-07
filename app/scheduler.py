import logging
from datetime import UTC, datetime

from apscheduler.schedulers.asyncio import AsyncIOScheduler

from app.services.pipeline import Pipeline, PipelineBusy

logger = logging.getLogger(__name__)


def build_scheduler(pipeline: Pipeline, interval_seconds: int) -> AsyncIOScheduler:
    async def job() -> None:
        try:
            report = await pipeline.run(trigger="schedule")
            logger.info("scheduled run %s, stored=%s", report["status"], report["stored"])
        except PipelineBusy:
            logger.info("skipping scheduled run, another run is in progress")

    scheduler = AsyncIOScheduler()
    scheduler.add_job(
        job,
        "interval",
        seconds=interval_seconds,
        id="collect_prices",
        max_instances=1,
        coalesce=True,
        next_run_time=datetime.now(UTC),  # first run right away, then every interval
    )
    return scheduler
