"""Scan history across HTTP, backlink and crawl runs."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Request
from sqlalchemy import func, literal, select, union_all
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
from ..search import text_clause
from ..templating import render
from ._helpers import (
    active_projects,
    page_arg,
    per_page_arg,
    project_arg,
    run_duration,
)

router = APIRouter()


def _history_runs():
    """Union the three run tables into one paginatable result set."""

    http = (
        select(
            literal("http").label("kind"),
            HttpCheckRun.id.label("id"),
            HttpCheckRun.label.label("label"),
            HttpCheckRun.status.label("status"),
            HttpCheckRun.run_type.label("run_type"),
            HttpCheckRun.created_at.label("created_at"),
            HttpCheckRun.completed_at.label("completed_at"),
            HttpCheckRun.total_urls.label("total"),
            HttpCheckRun.checked_count.label("checked"),
            HttpCheckRun.changed_count.label("changed"),
            HttpCheckRun.error_message.label("error"),
            HttpCheckRun.started_at.label("started_at"),
            HttpCheckRun.project_id.label("project_id"),
            Project.name.label("project_name"),
        )
        .join(Project, Project.id == HttpCheckRun.project_id, isouter=True)
        .where(HttpCheckRun.deleted_at.is_(None))
    )
    backlink = (
        select(
            literal("backlink").label("kind"),
            BacklinkCheckRun.id.label("id"),
            BacklinkCheckRun.label.label("label"),
            BacklinkCheckRun.status.label("status"),
            BacklinkCheckRun.run_type.label("run_type"),
            BacklinkCheckRun.created_at.label("created_at"),
            BacklinkCheckRun.completed_at.label("completed_at"),
            BacklinkCheckRun.total_placements.label("total"),
            BacklinkCheckRun.checked_count.label("checked"),
            BacklinkCheckRun.changed_count.label("changed"),
            BacklinkCheckRun.error_message.label("error"),
            BacklinkCheckRun.started_at.label("started_at"),
            BacklinkCheckRun.project_id.label("project_id"),
            Project.name.label("project_name"),
        )
        .join(Project, Project.id == BacklinkCheckRun.project_id, isouter=True)
        .where(BacklinkCheckRun.deleted_at.is_(None))
    )
    crawl = (
        select(
            literal("crawl").label("kind"),
            CrawlRun.id.label("id"),
            CrawlRun.start_url.label("label"),
            CrawlRun.status.label("status"),
            literal("manual").label("run_type"),
            CrawlRun.created_at.label("created_at"),
            CrawlRun.completed_at.label("completed_at"),
            CrawlRun.total_pages.label("total"),
            CrawlRun.crawled_count.label("checked"),
            literal(0).label("changed"),
            CrawlRun.error_message.label("error"),
            CrawlRun.started_at.label("started_at"),
            CrawlRun.project_id.label("project_id"),
            Project.name.label("project_name"),
        )
        .join(Project, Project.id == CrawlRun.project_id, isouter=True)
        .where(CrawlRun.deleted_at.is_(None))
    )
    return union_all(http, backlink, crawl).subquery("history_runs")


def _history_item(row) -> dict:
    kind = row["kind"]
    if kind == "http":
        label = row["label"] or f"HTTP check #{row['id']}"
        url = f"/http-checker/runs/{row['id']}"
    elif kind == "backlink":
        label = row["label"] or f"Backlink check #{row['id']}"
        url = f"/backlink-checker/runs/{row['id']}"
    else:
        label = f"Crawl {row['label']}" if row["label"] else f"Crawl #{row['id']}"
        url = f"/crawler/runs/{row['id']}"
    return {
        "kind": kind,
        "id": row["id"],
        "label": label,
        "status": row["status"],
        "run_type": row["run_type"],
        "created_at": row["created_at"],
        "completed_at": row["completed_at"],
        "total": row["total"],
        "checked": row["checked"],
        "changed": row["changed"],
        "error": row["error"],
        "url": url,
        "duration": run_duration(row["started_at"], row["completed_at"]),
        "project_id": row["project_id"],
    }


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
    runs = _history_runs()
    clauses = []
    if kind in {"http", "backlink", "crawl"}:
        clauses.append(runs.c.kind == kind)
    if selected:
        clauses.append(runs.c.project_id == selected)
    if status:
        clauses.append(runs.c.status == status)
    if changed:
        clauses.append(runs.c.changed > 0)
    search_clause = text_clause(
        db,
        q,
        [
            runs.c.label,
            runs.c.kind,
            runs.c.status,
            runs.c.run_type,
            runs.c.error,
            runs.c.project_name,
        ],
    )
    if search_clause is not None:
        clauses.append(search_clause)

    count_stmt = select(func.count()).select_from(runs)
    stmt = select(runs)
    if clauses:
        count_stmt = count_stmt.where(*clauses)
        stmt = stmt.where(*clauses)
    total = int(db.execute(count_stmt).scalar_one() or 0)
    per_page = min(per_page_arg(request, 100), 200)
    pages = max(1, (total + per_page - 1) // per_page)
    page_no = min(max(1, page_arg(request)), pages)
    start = (page_no - 1) * per_page
    rows = db.execute(
        stmt.order_by(runs.c.created_at.desc(), runs.c.id.desc())
        .offset(start)
        .limit(per_page)
    ).mappings().all()
    page = {
        "items": [_history_item(row) for row in rows],
        "total": total,
        "page": page_no,
        "per_page": per_page,
        "pages": pages,
        "has_prev": page_no > 1,
        "has_next": page_no < pages,
        "start": start + 1 if total else 0,
        "end": min(start + per_page, total),
    }
    names = {p.id: p.name for p in db.execute(select(Project)).scalars().all()}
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
