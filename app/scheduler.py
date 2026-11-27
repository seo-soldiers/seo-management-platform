"""Scheduled scan calculator and standalone scheduler process."""

from __future__ import annotations

import calendar
import logging
import time
from datetime import datetime, time as dt_time, timedelta, timezone
from typing import Any

from sqlalchemy import select

from .config import get_settings
from .crawler import CrawlOptions
from .database import SessionLocal, utcnow
from .http_checker import urls_from_project
from .jobs import launch_backlink_run, launch_crawl_run, launch_full_scan, launch_http_run
from .models import (
    BacklinkCheckRun,
    BacklinkPlacement,
    CrawlRun,
    HttpCheckRun,
    Project,
    ScanSchedule,
)

logger = logging.getLogger(__name__)


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _parse_time(value: str) -> dt_time:
    try:
        hour, minute = value.split(":", 1)
        return dt_time(int(hour), int(minute))
    except (ValueError, AttributeError):
        return dt_time(2, 0)


def compute_next_run(schedule: ScanSchedule, after: datetime | None = None) -> datetime | None:
    """Compute the next run in the schedule's timezone, returned as UTC."""
    from zoneinfo import ZoneInfo

    if schedule.frequency == "manual":
        return None
    tz = ZoneInfo(schedule.timezone or "Asia/Kolkata")
    now_utc = _aware(after) or utcnow()
    local = now_utc.astimezone(tz)
    clock = _parse_time(schedule.time_of_day)

    if schedule.frequency == "daily":
        candidate = local.replace(
            hour=clock.hour, minute=clock.minute, second=0, microsecond=0
        )
        if candidate <= local:
            candidate += timedelta(days=1)
    elif schedule.frequency == "weekly":
        weekday = schedule.weekday if schedule.weekday is not None else 0
        days_ahead = (weekday - local.weekday()) % 7
        candidate = (local + timedelta(days=days_ahead)).replace(
            hour=clock.hour, minute=clock.minute, second=0, microsecond=0
        )
        if candidate <= local:
            candidate += timedelta(days=7)
    elif schedule.frequency == "monthly":
        day = schedule.day_of_month or 1
        year, month = local.year, local.month
        last_day = calendar.monthrange(year, month)[1]
        candidate = local.replace(
            day=min(day, last_day),
            hour=clock.hour,
            minute=clock.minute,
            second=0,
            microsecond=0,
        )
        if candidate <= local:
            month += 1
            if month > 12:
                month = 1
                year += 1
            last_day = calendar.monthrange(year, month)[1]
            candidate = local.replace(
                year=year,
                month=month,
                day=min(day, last_day),
                hour=clock.hour,
                minute=clock.minute,
                second=0,
                microsecond=0,
            )
    else:
        return None
    return candidate.astimezone(timezone.utc)


def _has_active_run(db, schedule: ScanSchedule) -> bool:
    for model in (HttpCheckRun, BacklinkCheckRun, CrawlRun):
        active = db.execute(
            select(model.id).where(
                model.scan_schedule_id == schedule.id,
                model.status.in_(["pending", "running"]),
            )
        ).first() if model is not CrawlRun else db.execute(
            select(model.id).where(
                model.project_id == schedule.project_id,
                model.status.in_(["pending", "running"]),
            )
        ).first()
        if active:
            return True
    return False


def _launch_scheduled(db, schedule: ScanSchedule) -> dict[str, Any]:
    project = db.get(Project, schedule.project_id)
    if project is None:
        return {"schedule_id": schedule.id, "status": "skipped", "reason": "project missing"}
    if schedule.scan_type == "full":
        result = launch_full_scan(
            project.id,
            label=f"Scheduled full scan — {schedule.name}",
            schedule_id=schedule.id,
        )
        return {"schedule_id": schedule.id, "status": "launched", **result}
    if schedule.scan_type == "http":
        items = urls_from_project(db, project.id)
        run = HttpCheckRun(
            project_id=project.id,
            run_type="scheduled",
            status="pending",
            label=f"Scheduled HTTP check — {schedule.name}",
            total_urls=len(items),
            scan_schedule_id=schedule.id,
        )
        db.add(run)
        db.commit()
        job_id = launch_http_run(run.id, items)
        return {
            "schedule_id": schedule.id,
            "status": "launched",
            "http_run_id": run.id,
            "job_id": job_id,
        }
    if schedule.scan_type == "backlink":
        placements = db.execute(
            select(BacklinkPlacement).where(
                BacklinkPlacement.project_id == project.id,
                BacklinkPlacement.is_active.is_(True),
                BacklinkPlacement.deleted_at.is_(None),
            )
        ).scalars().all()
        run = BacklinkCheckRun(
            project_id=project.id,
            run_type="scheduled",
            status="pending",
            label=f"Scheduled backlink check — {schedule.name}",
            total_placements=len(placements),
            scan_schedule_id=schedule.id,
        )
        db.add(run)
        db.commit()
        job_id = launch_backlink_run(run.id, [p.id for p in placements])
        return {
            "schedule_id": schedule.id,
            "status": "launched",
            "backlink_run_id": run.id,
            "job_id": job_id,
        }
    if schedule.scan_type == "crawl":
        options = CrawlOptions(
            start_url=project.website_url or "",
            allowed_hosts=[],
            max_depth=project.crawl_max_depth,
            max_pages=project.crawl_max_pages,
            concurrency=project.crawl_concurrency,
            per_host_delay=project.crawl_per_host_delay,
            include_patterns=project.crawl_include_patterns or "",
            exclude_patterns=project.crawl_exclude_patterns or "",
            include_subdomains=project.crawl_include_subdomains,
            respect_robots=project.crawl_respect_robots,
            use_sitemap=project.crawl_use_sitemap,
        )
        run = CrawlRun(
            project_id=project.id,
            start_url=options.start_url,
            allowed_hosts=[],
            status="pending",
            max_depth=options.max_depth,
            max_pages=options.max_pages,
            concurrency=options.concurrency,
            per_host_delay=options.per_host_delay,
            include_patterns=options.include_patterns,
            exclude_patterns=options.exclude_patterns,
            include_subdomains=options.include_subdomains,
            respect_robots=options.respect_robots,
            use_sitemap=options.use_sitemap,
            triggered_by="scheduler",
        )
        db.add(run)
        db.commit()
        job_id = launch_crawl_run(run.id, options)
        return {
            "schedule_id": schedule.id,
            "status": "launched",
            "crawl_run_id": run.id,
            "job_id": job_id,
        }
    return {"schedule_id": schedule.id, "status": "skipped", "reason": "unknown scan type"}


def run_scheduler_once(now: datetime | None = None) -> list[dict[str, Any]]:
    now = _aware(now) or utcnow()
    results: list[dict[str, Any]] = []
    with SessionLocal() as db:
        schedules = db.execute(
            select(ScanSchedule).where(
                ScanSchedule.is_enabled.is_(True),
                ScanSchedule.next_run_at.is_not(None),
            )
        ).scalars().all()
        for schedule in schedules:
            next_run = _aware(schedule.next_run_at)
            if next_run is None or next_run > now:
                continue
            if _has_active_run(db, schedule):
                schedule.next_run_at = compute_next_run(schedule, now)
                db.commit()
                results.append(
                    {
                        "schedule_id": schedule.id,
                        "status": "skipped",
                        "reason": "an active run already exists",
                    }
                )
                continue
            try:
                result = _launch_scheduled(db, schedule)
                schedule.last_run_at = now
                schedule.next_run_at = compute_next_run(schedule, now)
                db.commit()
                results.append(result)
            except Exception as exc:  # noqa: BLE001
                db.rollback()
                logger.exception("Failed to launch scheduled scan %s", schedule.id)
                schedule = db.get(ScanSchedule, schedule.id)
                if schedule:
                    schedule.last_run_at = now
                    schedule.next_run_at = compute_next_run(schedule, now)
                    db.commit()
                results.append(
                    {
                        "schedule_id": schedule.id if schedule else None,
                        "status": "error",
                        "error": f"{type(exc).__name__}: {exc}",
                    }
                )
    return results


SCHEDULER_LOCK_KEY = "blc:scheduler:tick-lock"


def _acquire_tick_lock(settings: Any) -> bool:
    """Best-effort single-instance guard for the scheduler.

    With RQ/Redis in production the tick lock is shared by every scheduler
    replica, so only one of them launches due scans. Development and
    single-process runs skip the lock entirely.
    """

    if settings.job_mode != "rq" or not settings.redis_url:
        return True
    try:
        import redis

        client = redis.Redis.from_url(
            settings.redis_url,
            socket_connect_timeout=1,
            socket_timeout=1,
        )
        ttl = max(120, settings.scheduler_poll_seconds * 2)
        return bool(client.set(SCHEDULER_LOCK_KEY, "1", nx=True, ex=ttl))
    except Exception:  # noqa: BLE001 - never stop scheduling on Redis errors
        logger.warning("Scheduler lock unavailable; assuming a single instance")
        return True


def scheduler_loop() -> None:
    settings = get_settings()
    logger.info("Scheduler started (poll=%ss)", settings.scheduler_poll_seconds)
    while True:
        if not _acquire_tick_lock(settings):
            logger.debug("Another scheduler instance holds the lock; skipping this tick")
            time.sleep(max(10, settings.scheduler_poll_seconds))
            continue
        try:
            results = run_scheduler_once()
            for result in results:
                logger.info("Scheduler result: %s", result)
        except Exception:  # noqa: BLE001
            logger.exception("Scheduler loop error")
        time.sleep(max(10, settings.scheduler_poll_seconds))


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    scheduler_loop()
