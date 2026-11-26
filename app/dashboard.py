"""Dashboard aggregation and shared query helpers."""

from __future__ import annotations

from datetime import date, datetime, time, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .constants import (
    ACCESS_RESTRICTED_CODES,
    LINK_MISSING,
    MISSING_STATUSES,
    VERIFIED_STATUSES,
    status_category,
)
from .models import (
    BacklinkCheckRun,
    BacklinkPlacement,
    CrawlRun,
    HttpCheckResult,
    HttpCheckRun,
    Project,
    TargetPage,
)


def parse_date(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        return None
    return datetime.combine(parsed, time.min, tzinfo=timezone.utc)


def parse_range(start: str | None, end: str | None) -> tuple[datetime | None, datetime | None]:
    start_dt = parse_date(start)
    end_dt = parse_date(end)
    if end_dt:
        end_dt = end_dt.replace(hour=23, minute=59, second=59, microsecond=999999)
    return start_dt, end_dt


def latest_http_results(
    db: Session,
    *,
    project_id: int | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
    limit: int | None = None,
) -> list[HttpCheckResult]:
    """Latest result per (project_id, url), newest first."""
    ranked = (
        select(
            HttpCheckResult.id.label("result_id"),
            func.row_number()
            .over(
                partition_by=(HttpCheckResult.project_id, HttpCheckResult.url),
                order_by=(HttpCheckResult.checked_at.desc(), HttpCheckResult.id.desc()),
            )
            .label("rn"),
        )
        .where(HttpCheckResult.project_id.is_not(None))
        .subquery()
    )
    stmt = (
        select(HttpCheckResult)
        .join(ranked, HttpCheckResult.id == ranked.c.result_id)
        .where(ranked.c.rn == 1)
        .order_by(HttpCheckResult.checked_at.desc(), HttpCheckResult.id.desc())
    )
    if project_id is not None:
        stmt = stmt.where(HttpCheckResult.project_id == project_id)
    if start is not None:
        stmt = stmt.where(HttpCheckResult.checked_at >= start)
    if end is not None:
        stmt = stmt.where(HttpCheckResult.checked_at <= end)
    if limit:
        stmt = stmt.limit(limit)
    return list(db.execute(stmt).scalars().all())


def _run_counts(db: Session, project_id: int | None) -> dict[str, Any]:
    last_http = db.execute(
        select(HttpCheckRun)
        .where(HttpCheckRun.status.in_(["completed", "completed_with_errors"]),
                HttpCheckRun.deleted_at.is_(None))
        .order_by(HttpCheckRun.completed_at.desc())
        .limit(1)
    ).scalar_one_or_none()
    last_backlink = db.execute(
        select(BacklinkCheckRun)
        .where(BacklinkCheckRun.status.in_(["completed", "completed_with_errors"]),
                BacklinkCheckRun.deleted_at.is_(None))
        .order_by(BacklinkCheckRun.completed_at.desc())
        .limit(1)
    ).scalar_one_or_none()
    last_crawl = db.execute(
        select(CrawlRun)
        .where(CrawlRun.status.in_(["completed", "completed_with_errors"]),
                CrawlRun.deleted_at.is_(None))
        .order_by(CrawlRun.completed_at.desc())
        .limit(1)
    ).scalar_one_or_none()
    if project_id is not None:
        last_http = db.execute(
            select(HttpCheckRun)
            .where(
                HttpCheckRun.project_id == project_id,
                HttpCheckRun.status.in_(["completed", "completed_with_errors"]),
                HttpCheckRun.deleted_at.is_(None),
            )
            .order_by(HttpCheckRun.completed_at.desc())
            .limit(1)
        ).scalar_one_or_none()
        last_backlink = db.execute(
            select(BacklinkCheckRun)
            .where(
                BacklinkCheckRun.project_id == project_id,
                BacklinkCheckRun.status.in_(["completed", "completed_with_errors"]),
                BacklinkCheckRun.deleted_at.is_(None),
            )
            .order_by(BacklinkCheckRun.completed_at.desc())
            .limit(1)
        ).scalar_one_or_none()
        last_crawl = db.execute(
            select(CrawlRun)
            .where(
                CrawlRun.project_id == project_id,
                CrawlRun.status.in_(["completed", "completed_with_errors"]),
                CrawlRun.deleted_at.is_(None),
            )
            .order_by(CrawlRun.completed_at.desc())
            .limit(1)
        ).scalar_one_or_none()

    candidates = [
        run for run in (last_http, last_backlink, last_crawl) if run and run.completed_at
    ]
    last_scan = max(candidates, key=lambda r: r.completed_at) if candidates else None
    changes = sum(
        int(getattr(run, "changed_count", 0) or 0)
        for run in (last_http, last_backlink)
        if run
    )
    return {
        "last_scan_at": last_scan.completed_at if last_scan else None,
        "last_scan_type": (
            "HTTP check"
            if last_scan is last_http
            else "Backlink check"
            if last_scan is last_backlink
            else "Crawl"
            if last_scan is last_crawl
            else None
        ),
        "changes_since_last_scan": changes,
        "last_http_run": last_http,
        "last_backlink_run": last_backlink,
        "last_crawl_run": last_crawl,
    }


def get_dashboard_data(
    db: Session,
    *,
    project_id: int | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
) -> dict[str, Any]:
    start, end = parse_range(start_date, end_date)
    projects_query = select(Project).where(
        Project.is_archived.is_(False), Project.deleted_at.is_(None)
    )
    if project_id is not None:
        projects_query = projects_query.where(Project.id == project_id)
    projects = list(db.execute(projects_query.order_by(Project.name)).scalars().all())
    project_ids = [p.id for p in projects]

    target_query = select(TargetPage)
    target_query = target_query.where(TargetPage.deleted_at.is_(None))
    if project_id is not None:
        target_query = target_query.where(TargetPage.project_id == project_id)
    elif project_ids:
        target_query = target_query.where(TargetPage.project_id.in_(project_ids))
    else:
        target_query = target_query.where(TargetPage.id == -1)
    targets = list(db.execute(target_query).scalars().all())
    total_targets = len(targets)
    unique_targets = len({t.url for t in targets})

    placement_query = select(BacklinkPlacement).where(
        BacklinkPlacement.is_active.is_(True),
        BacklinkPlacement.deleted_at.is_(None),
    )
    if project_id is not None:
        placement_query = placement_query.where(BacklinkPlacement.project_id == project_id)
    elif project_ids:
        placement_query = placement_query.where(BacklinkPlacement.project_id.in_(project_ids))
    else:
        placement_query = placement_query.where(BacklinkPlacement.id == -1)
    placements = list(db.execute(placement_query).scalars().all())
    status_counts: dict[str, int] = {}
    for placement in placements:
        status_counts[placement.verification_status] = (
            status_counts.get(placement.verification_status, 0) + 1
        )

    verified = sum(count for status, count in status_counts.items() if status in VERIFIED_STATUSES)
    missing = sum(count for status, count in status_counts.items() if status in MISSING_STATUSES)
    attention = sum(
        count
        for status, count in status_counts.items()
        if status_category(status) in {"problem", "attention", "inconclusive"}
        and status != LINK_MISSING
    )
    source_missing = sum(
        1 for p in placements if not (p.source_page_url or "").strip()
    )

    latest = latest_http_results(db, project_id=project_id, start=start, end=end)
    client_errors = 0
    server_errors = 0
    redirects = 0
    inaccessible = 0
    access_restricted = 0
    for result in latest:
        status = result.http_status
        if status is not None:
            if 400 <= status < 500 and status not in ACCESS_RESTRICTED_CODES:
                client_errors += 1
            elif 500 <= status < 600:
                server_errors += 1
            if status in ACCESS_RESTRICTED_CODES:
                access_restricted += 1
        if result.redirect_hops > 0:
            redirects += 1
        if status is None or result.error_category:
            inaccessible += 1

    status_distribution = [
        {"status": status, "count": count, "category": status_category(status)}
        for status, count in sorted(status_counts.items(), key=lambda item: (-item[1], item[0]))
    ]
    http_distribution: dict[str, int] = {}
    for result in latest:
        label = (
            str(result.http_status)
            if result.http_status is not None
            else (result.error_category or "No response")
        )
        http_distribution[label] = http_distribution.get(label, 0) + 1

    runs = _run_counts(db, project_id)

    recent_http = db.execute(
        select(HttpCheckRun).where(HttpCheckRun.deleted_at.is_(None)).order_by(HttpCheckRun.created_at.desc()).limit(5)
    ).scalars().all()
    recent_backlinks = db.execute(
        select(BacklinkCheckRun).where(BacklinkCheckRun.deleted_at.is_(None)).order_by(BacklinkCheckRun.created_at.desc()).limit(5)
    ).scalars().all()
    recent_crawls = db.execute(
        select(CrawlRun).where(CrawlRun.deleted_at.is_(None)).order_by(CrawlRun.created_at.desc()).limit(5)
    ).scalars().all()
    recent_runs = sorted(
        [
            *[
                {
                    "kind": "http",
                    "id": r.id,
                    "label": r.label or f"HTTP check #{r.id}",
                    "status": r.status,
                    "created_at": r.created_at,
                    "url": f"/http-checker/runs/{r.id}",
                    "progress": int(100 * r.checked_count / max(1, r.total_urls)),
                    "project_id": r.project_id,
                }
                for r in recent_http
            ],
            *[
                {
                    "kind": "backlink",
                    "id": r.id,
                    "label": r.label or f"Backlink check #{r.id}",
                    "status": r.status,
                    "created_at": r.created_at,
                    "url": f"/backlink-checker/runs/{r.id}",
                    "progress": int(100 * r.checked_count / max(1, r.total_placements)),
                    "project_id": r.project_id,
                }
                for r in recent_backlinks
            ],
            *[
                {
                    "kind": "crawl",
                    "id": r.id,
                    "label": f"Crawl {r.start_url}",
                    "status": r.status,
                    "created_at": r.created_at,
                    "url": f"/crawler/runs/{r.id}",
                    "progress": int(100 * r.crawled_count / max(1, r.total_pages)),
                    "project_id": r.project_id,
                }
                for r in recent_crawls
            ],
        ],
        key=lambda item: item["created_at"].timestamp() if item["created_at"] else 0,
        reverse=True,
    )[:8]

    attention_query = select(BacklinkPlacement).where(
        BacklinkPlacement.is_active.is_(True),
        BacklinkPlacement.deleted_at.is_(None),
        BacklinkPlacement.verification_status.in_(
            sorted(
                {
                    s
                    for s in status_counts
                    if status_category(s) in {"problem", "attention", "inconclusive"}
                }
            )
        ),
    )
    if project_id is not None:
        attention_query = attention_query.where(BacklinkPlacement.project_id == project_id)
    elif project_ids:
        attention_query = attention_query.where(
            BacklinkPlacement.project_id.in_(project_ids)
        )
    attention_items = (
        list(
            db.execute(
                attention_query.order_by(BacklinkPlacement.last_checked_at.desc()).limit(10)
            )
            .scalars()
            .all()
        )
        if status_counts
        else []
    )

    summary = {
        "total_projects": len(projects),
        "target_urls": total_targets,
        "unique_target_urls": unique_targets,
        "planned_placements": len(placements),
        "verified": verified,
        "missing": missing,
        "attention": attention,
        "source_missing": source_missing,
        "http_4xx": client_errors,
        "http_5xx": server_errors,
        "redirects": redirects,
        "inaccessible": inaccessible,
        "access_restricted": access_restricted,
        "last_scan_at": runs["last_scan_at"],
        "last_scan_type": runs["last_scan_type"],
        "changes_since_last_scan": runs["changes_since_last_scan"],
        "success_rate": round(100 * verified / len(placements), 1) if placements else 0.0,
    }

    return {
        "summary": summary,
        "status_distribution": status_distribution,
        "http_distribution": http_distribution,
        "recent_runs": recent_runs,
        "attention_items": attention_items,
        "latest_http_results": latest[:50],
        "last_runs": runs,
        "projects": projects,
        "project_id": project_id,
        "start_date": start_date,
        "end_date": end_date,
    }
