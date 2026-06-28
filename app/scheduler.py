from __future__ import annotations

from datetime import datetime, timezone

from apscheduler.schedulers.asyncio import AsyncIOScheduler

from app.collector import collect_due_sites, probe_due_model_configs
from app.config import Settings
from app.database import Database


def create_scheduler(db: Database, settings: Settings) -> AsyncIOScheduler:
    scheduler = AsyncIOScheduler(timezone="UTC")

    async def balance_job() -> None:
        await collect_due_sites(db, settings)

    async def model_probe_job() -> None:
        await probe_due_model_configs(db, settings)

    scheduler.add_job(
        balance_job,
        "interval",
        minutes=1,
        next_run_time=datetime.now(timezone.utc),
        id="balance_refresh",
    )
    scheduler.add_job(
        model_probe_job,
        "interval",
        minutes=1,
        next_run_time=datetime.now(timezone.utc),
        id="model_probe_refresh",
    )
    return scheduler
