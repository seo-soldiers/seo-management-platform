"""Scan history across HTTP, backlink and crawl runs."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import (
    BacklinkCheckResult,
    BacklinkCheckRun,
    CrawlRun,
    HttpCheckResult,
    HttpCheckRun,
    Project,
)
from ..search import matches
from ..templating import render
from ._helpers import (
    active_projects,
    page_arg,
    per_page_arg,
    project_arg,
    run_duration,
)

router = APIRouter()


def _normalize(value: datetime | None) -> datetime:
    if value is None:
        return datetime.min.replace(tzinfo=timezone.utc)
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


@router.get("/history")
def history(
    request: Request,
    db: Session = Depends(get_db),
    kind: str = "",
    status: str = "",
    changed: int = 0,
    q: str = "",
):
    selected = project_arg(request)
    names = {p.id: p.name for p in db.execute(select(Project)).scalars().all()}
    items: list[dict] = []
    if kind in {"", "http"}:
        stmt = select(HttpCheckRun).order_by(HttpCheckRun.created_at.desc()).limit(200)
        if selected:
            stmt = stmt.where(HttpCheckRun.project_id == selected)
        stmt = stmt.where(HttpCheckRun.deleted_at.is_(None))
        if status:
            stmt = stmt.where(HttpCheckRun.status == status)
        if changed:
            stmt = stmt.where(HttpCheckRun.changed_count > 0)
        for run in db.execute(stmt).scalars().all():
            items.append(
                {
                    "kind": "http",
                    "id": run.id,
                    "label": run.label or f"HTTP check #{run.id}",
                    "status": run.status,
                    "run_type": run.run_type,
                    "created_at": run.created_at,
                    "completed_at": run.completed_at,
                    "total": run.total_urls,
                    "checked": run.checked_count,
                    "changed": run.changed_count,
                    "error": run.error_message,
                    "url": f"/http-checker/runs/{run.id}",
                    "duration": run_duration(run.started_at, run.completed_at),
                    "project_id": run.project_id,
                }
            )
    if kind in {"", "backlink"}:
        stmt = (
            select(BacklinkCheckRun)
            .order_by(BacklinkCheckRun.created_at.desc())
            .limit(200)
        )
        if selected:
            stmt = stmt.where(BacklinkCheckRun.project_id == selected)
        stmt = stmt.where(BacklinkCheckRun.deleted_at.is_(None))
        if status:
            stmt = stmt.where(BacklinkCheckRun.status == status)
        if changed:
            stmt = stmt.where(BacklinkCheckRun.changed_count > 0)
        for run in db.execute(stmt).scalars().all():
            items.append(
                {
                    "kind": "backlink",
                    "id": run.id,
                    "label": run.label or f"Backlink check #{run.id}",
                    "status": run.status,
                    "run_type": run.run_type,
                    "created_at": run.created_at,
                    "completed_at": run.completed_at,
                    "total": run.total_placements,
                    "checked": run.checked_count,
                    "changed": run.changed_count,
                    "error": run.error_message,
                    "url": f"/backlink-checker/runs/{run.id}",
                    "duration": run_duration(run.started_at, run.completed_at),
                    "project_id": run.project_id,
                }
            )
    if kind in {"", "crawl"}:
        stmt = select(CrawlRun).order_by(CrawlRun.created_at.desc()).limit(200)
        if selected:
            stmt = stmt.where(CrawlRun.project_id == selected)
        stmt = stmt.where(CrawlRun.deleted_at.is_(None))
        if status:
            stmt = stmt.where(CrawlRun.status == status)
        for run in db.execute(stmt).scalars().all():
            items.append(
                {
                    "kind": "crawl",
                    "id": run.id,
                    "label": f"Crawl {run.start_url}",
                    "status": run.status,
                    "run_type": run.run_type if hasattr(run, "run_type") else "manual",
                    "created_at": run.created_at,
                    "completed_at": run.completed_at,
                    "total": run.total_pages,
                    "checked": run.crawled_count,
                    "changed": 0,
                    "error": run.error_message,
                    "url": f"/crawler/runs/{run.id}",
                    "duration": run_duration(run.started_at, run.completed_at),
                    "project_id": run.project_id,
                }
            )
    if q.strip():
        items = [
            item
            for item in items
            if matches(
                q,
                item["label"],
                item["kind"],
                item["status"],
                item["run_type"],
                item["error"],
                names.get(item["project_id"], ""),
            )
        ]
    items.sort(key=lambda item: _normalize(item["created_at"]), reverse=True)
    total = len(items)
    per_page = per_page_arg(request, 100)
    pages = max(1, (total + per_page - 1) // per_page)
    page_no = min(max(1, page_arg(request)), pages)
    start = (page_no - 1) * per_page
    page = {
        "items": items[start : start + per_page],
        "total": total,
        "page": page_no,
        "per_page": per_page,
        "pages": pages,
        "has_prev": page_no > 1,
        "has_next": page_no < pages,
        "start": start + 1 if total else 0,
        "end": min(start + per_page, total),
    }
    return render(
        request,
        "history.html",
        {
            "page_title": "Scan History",
            "active_project": db.get(Project, selected) if selected else None,
            "projects": active_projects(db),
            "page": page,
            "names": names,
            "kind": kind,
            "status": status,
            "changed": bool(changed),
            "q": q,
            "selected_project_id": selected,
        },
    )


@router.get("/changes")
def changes(
    request: Request,
    db: Session = Depends(get_db),
    days: int = 30,
):
    selected = project_arg(request)
    days = max(1, min(365, int(days or 30)))
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    http_changes = db.execute(
        select(HttpCheckResult)
        .where(
            HttpCheckResult.status_changed.is_(True),
            HttpCheckResult.checked_at >= cutoff,
        )
        .order_by(HttpCheckResult.checked_at.desc())
        .limit(100)
    ).scalars().all()
    if selected:
        http_changes = [c for c in http_changes if c.project_id == selected]
    link_changes = db.execute(
        select(BacklinkCheckResult)
        .where(
            BacklinkCheckResult.change_type.in_(
                [
                    "link_newly_found",
                    "link_newly_missing",
                    "previously_inaccessible_recovered",
                    "anchor_text_changed",
                    "rel_attributes_changed",
                    "status_changed",
                    "source_status_changed",
                    "target_status_changed",
                ]
            ),
            BacklinkCheckResult.checked_at >= cutoff,
        )
        .order_by(BacklinkCheckResult.checked_at.desc())
        .limit(200)
    ).scalars().all()
    if selected:
        link_changes = [c for c in link_changes if c.project_id == selected]
    names = {p.id: p.name for p in db.execute(select(Project)).scalars().all()}
    return render(
        request,
        "changes.html",
        {
            "page_title": "Change Monitoring",
            "active_project": db.get(Project, selected) if selected else None,
            "projects": active_projects(db),
            "http_changes": http_changes,
            "link_changes": link_changes,
            "names": names,
            "days": days,
            "selected_project_id": selected,
        },
    )
