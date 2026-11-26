"""Job queue abstraction, job entry points and scheduler.

JOB_MODE=sync   runs jobs inline (tests)
JOB_MODE=inline starts a local thread (single-process development only)
JOB_MODE=rq     enqueues to Redis/RQ (production, separate worker)
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from sqlalchemy import select

from .backlink_verifier import run_backlink_check
from .config import get_settings
from .crawler import CrawlOptions, run_crawl
from .database import SessionLocal, utcnow
from .http_checker import UrlItem, run_http_check, urls_from_project
from .models import (
    BacklinkCheckRun,
    BacklinkPlacement,
    CrawlRun,
    HttpCheckRun,
    LinkImpactRun,
    Project,
    ScanJobEvent,
)

logger = logging.getLogger(__name__)
_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="backlinks-job")


def queue_name() -> str:
    return get_settings().queue_name


def _redis_connection():
    import redis

    settings = get_settings()
    if not settings.redis_url:
        raise RuntimeError("REDIS_URL is not configured")
    return redis.Redis.from_url(settings.redis_url, decode_responses=False)


def _enqueue_rq(function_path: str, args: list[Any], *, job_id: str, timeout: int = 3600):
    from rq import Queue

    connection = _redis_connection()
    queue = Queue(queue_name(), connection=connection)
    job = queue.enqueue(
        function_path,
        *args,
        job_id=job_id,
        job_timeout=timeout,
        result_ttl=86400,
        failure_ttl=604800,
    )
    return job.id


def _run_sync(function, *args, **kwargs):
    """Run a job inline, off the event loop when one is already running."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return function(*args, **kwargs)
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="sync-job") as pool:
        return pool.submit(function, *args, **kwargs).result()


def _submit(function, *args, **kwargs) -> str | None:
    """Dispatch a job according to JOB_MODE. Returns an RQ job id if any."""
    settings = get_settings()
    if settings.job_mode == "sync":
        _run_sync(function, *args, **kwargs)
        return None
    if settings.job_mode == "rq":
        raise RuntimeError("Use the typed enqueue helpers for RQ mode")
    future = _executor.submit(function, *args, **kwargs)
    future.add_done_callback(_log_future_error)
    return None


def _log_future_error(future) -> None:  # noqa: ANN001
    try:
        exc = future.exception()
    except Exception:  # noqa: BLE001
        return
    if exc:
        logger.exception("Inline job failed", exc_info=exc)


# --------------------------------------------------------------------- jobs
def http_check_job(
    run_id: int,
    items: list[dict[str, Any]],
    retry_count: int = 0,
) -> dict[str, Any]:
    return run_http_check(run_id, items, retry_count=retry_count)


def backlink_check_job(
    run_id: int,
    placement_ids: list[int] | None,
    anchor_mode: str = "strict",
    check_target: bool = True,
) -> dict[str, Any]:
    result = run_backlink_check(
        run_id,
        placement_ids,
        anchor_mode=anchor_mode,
        check_target=check_target,
    )
    _finalize_submission(run_id)
    return result


def _finalize_submission(run_id: int) -> None:
    """Move a submission into review after its verification run finishes."""
    try:
        from .submissions import finalize_run

        finalize_run(run_id)
    except Exception:  # noqa: BLE001 - never fail the check job for bookkeeping
        logger.exception("Could not finalize submission for run %s", run_id)
    try:
        from .submissions import finalize_recheck_run

        finalize_recheck_run(run_id)
    except Exception:  # noqa: BLE001 - never fail the check job for bookkeeping
        logger.exception("Could not finalize recheck issue for run %s", run_id)


def crawl_job(crawl_run_id: int, options: dict[str, Any]) -> dict[str, Any]:
    return run_crawl(crawl_run_id, CrawlOptions(**options))


def index_check_job(run_id: int, placement_ids: list[int] | None = None) -> dict[str, Any]:
    from .link_impact import run_index_checks

    return run_index_checks(run_id, placement_ids)


def full_scan_job(
    http_run_id: int | None,
    backlink_run_id: int | None,
    items: list[dict[str, Any]],
    placement_ids: list[int] | None,
    anchor_mode: str = "strict",
) -> dict[str, Any]:
    results: dict[str, Any] = {}
    if http_run_id:
        results["http"] = run_http_check(http_run_id, items)
    if backlink_run_id:
        results["backlink"] = run_backlink_check(
            backlink_run_id,
            placement_ids,
            anchor_mode=anchor_mode,
            check_target=True,
        )
        _finalize_submission(backlink_run_id)
    return results


def launch_http_run(run_id: int, items: list[UrlItem]) -> str | None:
    settings = get_settings()
    serializable = [
        {
            "url": item.url,
            "target_page_id": item.target_page_id,
            "original_url": item.original_url,
        }
        for item in items
    ]
    job_id = f"http-{run_id}-{uuid.uuid4().hex[:10]}"
    with SessionLocal() as db:
        run = db.get(HttpCheckRun, run_id)
        if run is None:
            raise ValueError("HTTP run not found")
        run.job_id = job_id
        run.total_urls = len(items)
        db.commit()
    if settings.job_mode == "rq":
        try:
            _enqueue_rq("app.jobs.http_check_job", [run_id, serializable], job_id=job_id)
        except Exception as exc:  # noqa: BLE001
            _mark_failed("http", run_id, exc)
            raise
    else:
        _submit(http_check_job, run_id, serializable)
    return job_id


def launch_backlink_run(
    run_id: int,
    placement_ids: list[int] | None = None,
    *,
    anchor_mode: str = "strict",
    check_target: bool = True,
) -> str | None:
    settings = get_settings()
    job_id = f"backlink-{run_id}-{uuid.uuid4().hex[:10]}"
    with SessionLocal() as db:
        run = db.get(BacklinkCheckRun, run_id)
        if run is None:
            raise ValueError("Backlink run not found")
        run.job_id = job_id
        db.commit()
    if settings.job_mode == "rq":
        try:
            _enqueue_rq(
                "app.jobs.backlink_check_job",
                [run_id, placement_ids, anchor_mode, check_target],
                job_id=job_id,
            )
        except Exception as exc:  # noqa: BLE001
            _mark_failed("backlink", run_id, exc)
            raise
    else:
        _submit(
            backlink_check_job,
            run_id,
            placement_ids,
            anchor_mode,
            check_target,
        )
    return job_id


def launch_crawl_run(crawl_run_id: int, options: CrawlOptions) -> str | None:
    settings = get_settings()
    job_id = f"crawl-{crawl_run_id}-{uuid.uuid4().hex[:10]}"
    with SessionLocal() as db:
        run = db.get(CrawlRun, crawl_run_id)
        if run is None:
            raise ValueError("Crawl run not found")
        run.job_id = job_id
        db.commit()
    if settings.job_mode == "rq":
        try:
            _enqueue_rq(
                "app.jobs.crawl_job",
                [crawl_run_id, options.__dict__],
                job_id=job_id,
                timeout=max(1800, options.max_runtime_seconds + 300),
            )
        except Exception as exc:  # noqa: BLE001
            _mark_failed("crawl", crawl_run_id, exc)
            raise
    else:
        _submit(crawl_job, crawl_run_id, options.__dict__)
    return job_id


def launch_index_check_run(
    run_id: int, placement_ids: list[int] | None = None
) -> str | None:
    settings = get_settings()
    job_id = f"impact-{run_id}-{uuid.uuid4().hex[:10]}"
    with SessionLocal() as db:
        run = db.get(LinkImpactRun, run_id)
        if run is None:
            raise ValueError("Link impact run not found")
        run.job_id = job_id
        db.commit()
    if settings.job_mode == "rq":
        try:
            _enqueue_rq(
                "app.jobs.index_check_job",
                [run_id, placement_ids],
                job_id=job_id,
                timeout=3600,
            )
        except Exception as exc:  # noqa: BLE001
            _mark_failed("impact", run_id, exc)
            raise
    else:
        _submit(index_check_job, run_id, placement_ids)
    return job_id


def launch_project_crawl(
    project_id: int,
    *,
    label: str | None = None,
    triggered_by: str = "team",
) -> int:
    """Start a site crawl for a project using its saved crawler defaults."""
    with SessionLocal() as db:
        project = db.get(Project, project_id)
        if project is None:
            raise ValueError("Project not found")
        start_url = (project.website_url or "").strip()
        if not start_url:
            raise ValueError("This project has no website URL")
        options = CrawlOptions(
            start_url=start_url,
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
            label=(label or f"Crawl — {project.name}")[:300],
            start_url=start_url,
            allowed_hosts=[],
            status="pending",
            max_depth=options.max_depth,
            max_pages=options.max_pages,
            concurrency=options.concurrency,
            per_host_delay=options.per_host_delay,
            include_patterns=options.include_patterns or None,
            exclude_patterns=options.exclude_patterns or None,
            include_subdomains=options.include_subdomains,
            respect_robots=options.respect_robots,
            use_sitemap=options.use_sitemap,
            triggered_by=triggered_by,
        )
        db.add(run)
        db.commit()
        run_id = run.id
    launch_crawl_run(run_id, options)
    return run_id


def launch_seeded_crawl(
    project_id: int | None,
    start_url: str,
    seed_urls: list[str],
    *,
    label: str,
    max_depth: int = 0,
    concurrency: int = 3,
    per_host_delay: float = 1.0,
    respect_robots: bool = True,
    triggered_by: str = "team",
) -> int:
    """Recrawl an explicit set of page URLs without walking the whole site."""
    from urllib.parse import urlsplit

    seeds = [u for u in dict.fromkeys(seed_urls) if u]
    if not seeds:
        raise ValueError("No page URLs to recrawl")
    hosts = sorted(
        {(urlsplit(u).hostname or "").lower() for u in seeds if urlsplit(u).hostname}
    )
    options = CrawlOptions(
        start_url=start_url or seeds[0],
        allowed_hosts=hosts,
        seed_urls=seeds,
        max_depth=max(0, min(20, int(max_depth))),
        max_pages=max(1, len(seeds) + 1),
        concurrency=max(1, min(10, int(concurrency))),
        per_host_delay=max(0.0, min(60.0, float(per_host_delay))),
        respect_robots=bool(respect_robots),
        use_sitemap=False,
    )
    with SessionLocal() as db:
        run = CrawlRun(
            project_id=project_id,
            label=label[:300] or None,
            start_url=options.start_url,
            allowed_hosts=options.allowed_hosts,
            seed_urls=options.seed_urls,
            status="pending",
            max_depth=options.max_depth,
            max_pages=options.max_pages,
            concurrency=options.concurrency,
            per_host_delay=options.per_host_delay,
            include_subdomains=False,
            respect_robots=options.respect_robots,
            use_sitemap=False,
            triggered_by=triggered_by,
        )
        db.add(run)
        db.commit()
        run_id = run.id
    launch_crawl_run(run_id, options)
    return run_id


def launch_full_scan(
    project_id: int,
    *,
    label: str = "Full project scan",
    schedule_id: int | None = None,
) -> dict[str, Any]:
    with SessionLocal() as db:
        project = db.get(Project, project_id)
        if project is None:
            raise ValueError("Project not found")
        items = urls_from_project(db, project_id)
        placements = db.execute(
            select(BacklinkPlacement).where(
                BacklinkPlacement.project_id == project_id,
                BacklinkPlacement.is_active.is_(True),
            )
        ).scalars().all()
        http_run = HttpCheckRun(
            project_id=project_id,
            run_type="scheduled" if schedule_id else "project",
            status="pending",
            label=label,
            total_urls=len(items),
            scan_schedule_id=schedule_id,
        )
        backlink_run = BacklinkCheckRun(
            project_id=project_id,
            run_type="scheduled" if schedule_id else "project",
            status="pending",
            label=label,
            total_placements=len(placements),
            scan_schedule_id=schedule_id,
        )
        db.add_all([http_run, backlink_run])
        db.commit()
        http_id, backlink_id = http_run.id, backlink_run.id
        placement_ids = [p.id for p in placements]
        serializable = [
            {
                "url": item.url,
                "target_page_id": item.target_page_id,
                "original_url": item.original_url,
            }
            for item in items
        ]

    settings = get_settings()
    job_id = f"full-{project_id}-{uuid.uuid4().hex[:10]}"
    with SessionLocal() as db:
        for run in (db.get(HttpCheckRun, http_id), db.get(BacklinkCheckRun, backlink_id)):
            if run:
                run.job_id = job_id
        db.commit()

    if settings.job_mode == "rq":
        _enqueue_rq(
            "app.jobs.full_scan_job",
            [http_id, backlink_id, serializable, placement_ids],
            job_id=job_id,
            timeout=7200,
        )
    else:
        _submit(
            full_scan_job,
            http_id,
            backlink_id,
            serializable,
            placement_ids,
        )
    return {
        "job_id": job_id,
        "http_run_id": http_id,
        "backlink_run_id": backlink_id,
        "urls": len(serializable),
        "placements": len(placement_ids),
    }


def _mark_failed(run_type: str, run_id: int, exc: Exception) -> None:
    with SessionLocal() as db:
        if run_type == "http":
            run = db.get(HttpCheckRun, run_id)
            label = "http"
        elif run_type == "backlink":
            run = db.get(BacklinkCheckRun, run_id)
            label = "backlink"
        elif run_type == "impact":
            run = db.get(LinkImpactRun, run_id)
            label = "impact"
        else:
            run = db.get(CrawlRun, run_id)
            label = "crawl"
        if run:
            run.status = "failed"
            run.error_message = f"Queue error: {type(exc).__name__}: {exc}"[:2000]
            run.completed_at = utcnow()
            db.add(
                ScanJobEvent(
                    run_id=run_id,
                    run_type=label,
                    project_id=getattr(run, "project_id", None),
                    event_type="failed",
                    level="error",
                    message=run.error_message,
                )
            )
            db.commit()


def cancel_run(run_type: str, run_id: int) -> bool:
    with SessionLocal() as db:
        if run_type == "http":
            run = db.get(HttpCheckRun, run_id)
        elif run_type == "backlink":
            run = db.get(BacklinkCheckRun, run_id)
        elif run_type == "crawl":
            run = db.get(CrawlRun, run_id)
        elif run_type == "impact":
            run = db.get(LinkImpactRun, run_id)
        else:
            return False
        if run is None or run.status not in {"pending", "running"}:
            return False
        run.cancel_requested = True
        job_id = run.job_id
        db.commit()
    settings = get_settings()
    if settings.job_mode == "rq" and job_id:
        try:
            from rq.job import Job

            job = Job.fetch(job_id, connection=_redis_connection())
            if job.get_status() == "queued":
                job.cancel()
        except Exception:  # noqa: BLE001
            pass
    return True


def run_sync(function, *args, **kwargs):
    """Testing helper that always runs immediately regardless of JOB_MODE."""
    return function(*args, **kwargs)


def wait_for_inline_jobs() -> None:
    """Block until in-process jobs finish.

    CLI commands such as ``scheduler --once`` exit immediately after dispatch.
    In ``inline`` mode that would tear down the asyncio default executor while
    DNS lookups are still pending, producing
    ``RuntimeError: cannot schedule new futures after interpreter shutdown``.
    Production uses ``rq``, where this is a no-op.
    """
    if get_settings().job_mode != "inline":
        return
    _executor.shutdown(wait=True)
