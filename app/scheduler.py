"""APScheduler wiring.

One job per enabled search, at its own interval with jitter, plus a small
maintenance job. `run_now()` is shared by the “Run” button (dry run) and the
scheduler (real notifications).
"""

from __future__ import annotations

import logging
import random
from datetime import datetime, timedelta, timezone

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from sqlmodel import select

from app.db.models import Search
from app.db.session import session_scope
from app.util import tz

log = logging.getLogger(__name__)

MIN_INTERVAL_MINUTES = 5


class Scheduler:
    def __init__(self) -> None:
        self.scheduler = AsyncIOScheduler(timezone=tz())
        self.started = False

    def start(self) -> None:
        if self.started:
            return
        self.scheduler.start()
        self.started = True
        self.sync_searches()
        # Nightly cleanup of old log rows and digest flush every 5 minutes.
        self.scheduler.add_job(
            self._maintenance,
            CronTrigger(hour=3, minute=17),
            id="maintenance",
            replace_existing=True,
            coalesce=True,
        )
        self.scheduler.add_job(
            self.flush_digest,
            IntervalTrigger(minutes=5, jitter=30),
            id="digest",
            replace_existing=True,
            coalesce=True,
            max_instances=1,
        )
        log.info("Scheduler started with %d search job(s)", len(self.scheduler.get_jobs()))

    def shutdown(self) -> None:
        if self.started:
            self.scheduler.shutdown(wait=False)
            self.started = False

    # -- jobs -------------------------------------------------------------
    def sync_searches(self) -> None:
        """Make the set of jobs match the enabled searches in the DB."""
        if not self.started:
            return
        with session_scope() as session:
            searches = session.exec(select(Search).where(Search.enabled == True)).all()  # noqa: E712
            desired = {s.id: s for s in searches if s.id}

        for job in self.scheduler.get_jobs():
            if job.id.startswith("search:"):
                sid = int(job.id.split(":", 1)[1])
                if sid not in desired:
                    self.scheduler.remove_job(job.id)

        for sid, search in desired.items():
            minutes = max(MIN_INTERVAL_MINUTES, int(search.interval_minutes or 15))
            jitter = min(180, max(15, int(minutes * 60 * 0.15)))
            existing = self.scheduler.get_job(f"search:{sid}")
            if existing is not None:
                current = existing.trigger.interval.total_seconds() // 60 if isinstance(existing.trigger, IntervalTrigger) else None
                if current == minutes:
                    continue
            # Stagger the first run of many searches instead of a thundering herd.
            first_run = datetime.now(timezone.utc) + timedelta(seconds=random.uniform(10, 90))
            self.scheduler.add_job(
                self._run_job,
                IntervalTrigger(minutes=minutes, jitter=jitter),
                args=[sid],
                id=f"search:{sid}",
                replace_existing=True,
                coalesce=True,
                max_instances=1,
                misfire_grace_time=300,
                next_run_time=first_run,
            )

    async def _run_job(self, search_id: int) -> None:
        from app.pipeline.runner import run_search

        try:
            await run_search(search_id, notify=True, trigger="schedule")
        except Exception:
            log.exception("Search %s crashed", search_id)

    async def run_now(self, search_id: int) -> "object":
        from app.pipeline.runner import run_search

        return await run_search(search_id, notify=False, trigger="manual")

    async def _maintenance(self) -> None:
        from app.db.session import prune_logs

        try:
            removed = prune_logs(keep_days=14)
            if removed:
                log.info("Pruned %s old log rows", removed)
        except Exception:
            log.exception("Maintenance job failed")

    async def flush_digest(self) -> None:
        from app.notify.digest import flush_pending

        try:
            sent = await flush_pending()
            if sent:
                log.info("Digest flushed %s held alert(s)", sent)
        except Exception:
            log.exception("Digest flush failed")
