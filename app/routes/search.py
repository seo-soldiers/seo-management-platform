"""Autocomplete suggestions for every live filter/search field.

The list screens render results through ``data-filter-results`` and live-update
through ``filters.js``. This endpoint powers the dropdown that pops up while the
user types, so the same term can be accepted into the search box immediately.
"""

from __future__ import annotations

import re
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..database import get_db
from ..dependencies import current_user
from ..models import (
    BacklinkPlacement,
    CrawlPage,
    DiscoveredLink,
    ImportBatch,
    Payout,
    Submission,
    TargetPage,
    User,
)
from ..routes._helpers import active_projects, assigned_page_ids

router = APIRouter()

SUGGEST_LIMIT = 8
_PROJECT_ROUTE_RE = re.compile(r"^/projects/(\d+)(?:/edit)?$")


def _scope_kind(path: str) -> str:
    if path.startswith("/pages"):
        return "pages"
    if path.startswith("/projects") or path == "/projects":
        return "projects"
    if path.startswith("/submissions"):
        return "submissions"
    if path.startswith("/placements") or path.startswith("/backlink-checker"):
        return "placements"
    if path.startswith("/imports"):
        return "imports"
    if path.startswith("/payouts") or path.startswith("/payments"):
        return "money"
    if path.startswith("/users"):
        return "users"
    if path.startswith("/trash"):
        return "trash"
    if path.startswith("/coverage") or path.startswith("/rechecks") or path.startswith("/history"):
        return "crawl"
    if path.startswith("/reports") or path.startswith("/changes") or path.startswith("/broken-links") or path.startswith("/redirects"):
        return "crawl"
    if path.startswith("/crawler") or path.startswith("/checks") or path.startswith("/http-checker"):
        return "crawl"
    if path.startswith("/"):
        return path.strip("/").replace("-", "_")
    return "generic"


def _push_unique(items: list[dict[str, Any]], seen: set[str], item: dict[str, Any]) -> None:
    key = (item.get("value") or "").strip().lower()
    if not key or key in seen:
        return
    seen.add(key)
    items.append(item)


def _page_values(
    db: Session, term: str, project_ids: list[int], user=None
) -> list[dict[str, Any]]:
    stmt = select(TargetPage).where(
        TargetPage.deleted_at.is_(None),
        TargetPage.project_id.in_(project_ids or [-1]),
    )
    if user is not None and user.role != "admin":
        stmt = stmt.where(TargetPage.id.in_(assigned_page_ids(user)))
    rows = db.execute(stmt).scalars().all()
    scored: list[tuple[int, str, str]] = []
    seen: set[str] = set()
    needle = term.strip().lower()
    for row in rows:
        values: list[str] = []
        for value in (row.url, row.primary_keyword, row.page_label):
            text = (value or "").strip()
            if not text or text.lower() in seen:
                continue
            if needle and needle not in text.lower():
                continue
            seen.add(text.lower())
            values.append(text)
        for value in values:
            scored.append(
                (
                    1 if value.lower().startswith(term.lower()) else 0,
                    value,
                    (row.url or "").strip(),
                )
            )
    scored.sort(key=lambda item: (-item[0], item[1].lower()))
    return [
        {"value": item[1], "label": item[2] or item[1], "kind": "page"}
        for item in scored[:SUGGEST_LIMIT]
    ]


def _project_values(db: Session, term: str, user) -> list[dict[str, Any]]:
    projects = active_projects(db, user=user)
    rows = [
        project
        for project in projects
        if (project.name or "").lower().find(term.lower()) >= 0
        or (project.website_url or "").lower().find(term.lower()) >= 0
    ]
    rows.sort(key=lambda p: p.name or "")
    return [
        {
            "value": (p.name or "").strip(),
            "label": (p.name or "").strip(),
            "kind": "project",
        }
        for p in rows[:SUGGEST_LIMIT]
    ]


def _submission_values(db: Session, term: str, user) -> list[dict[str, Any]]:
    projects = active_projects(db, user=user)
    ids = [p.id for p in projects]
    stmt = select(Submission).where(
        Submission.deleted_at.is_(None),
        Submission.project_id.in_(ids or [-1]),
    )
    if user is not None and user.role != "admin":
        stmt = stmt.where(Submission.user_id == user.id)
    rows = db.execute(stmt).scalars().all()
    found: list[dict[str, Any]] = []
    seen: set[str] = set()
    needle = term.strip().lower()
    for submission in rows:
        for value in filter(None, [submission.period_label, submission.file_name, submission.user.username if submission.user else None]):
            value = str(value).strip()
            if not value or value.lower() in seen or needle not in value.lower():
                continue
            seen.add(value.lower())
            found.append({"value": value, "label": value, "kind": "submission"})
    return found[:SUGGEST_LIMIT]


def _placement_values(db: Session, term: str, user) -> list[dict[str, Any]]:
    projects = active_projects(db, user=user)
    ids = [p.id for p in projects]
    stmt = select(BacklinkPlacement).where(
        BacklinkPlacement.deleted_at.is_(None),
        BacklinkPlacement.project_id.in_(ids or [-1]),
    )
    if user is not None and user.role != "admin":
        stmt = stmt.where(
            BacklinkPlacement.submission_id.in_(
                select(Submission.id).where(Submission.user_id == user.id)
            )
        )
    rows = db.execute(stmt).scalars().all()
    found: list[dict[str, Any]] = []
    seen: set[str] = set()
    needle = term.strip().lower()
    for placement in rows:
        for value in filter(
            None,
            [
                placement.target_url,
                placement.source_page_url,
                placement.keyword,
                placement.expected_anchor_text,
            ],
        ):
            value = str(value or "").strip()
            if not value or value.lower() in seen or needle not in value.lower():
                continue
            seen.add(value.lower())
            found.append({"value": value, "label": value, "kind": "placement"})
    return found[:SUGGEST_LIMIT]


def _import_values(db: Session, term: str, user) -> list[dict[str, Any]]:
    if user is None or user.role != "admin":
        return []
    projects = active_projects(db, user=user)
    ids = [p.id for p in projects]
    rows = (
        db.execute(
            select(ImportBatch).where(
                ImportBatch.deleted_at.is_(None),
                ImportBatch.project_id.in_(ids or [-1]),
            )
        )
        .scalars()
        .all()
    )
    return [
        {"value": batch.file_name, "label": batch.file_name, "kind": "import"}
        for batch in rows
        if batch.file_name and batch.file_name.lower().find(term.lower()) >= 0
    ][:SUGGEST_LIMIT]


def _money_values(db: Session, term: str, user) -> list[dict[str, Any]]:
    projects = active_projects(db, user=user)
    ids = [p.id for p in projects]
    stmt = select(Payout).where(
        Payout.deleted_at.is_(None),
        Payout.project_id.in_(ids or [-1]),
    )
    if user is not None and user.role != "admin":
        stmt = stmt.where(Payout.user_id == user.id)
    rows = db.execute(stmt).scalars().all()
    found: list[dict[str, Any]] = []
    seen: set[str] = set()
    needle = term.strip().lower()
    for payout in rows:
        for value in filter(None, [payout.period_label, payout.user.username if payout.user else None]):
            value = str(value).strip()
            if not value or value.lower() in seen or needle not in value.lower():
                continue
            seen.add(value.lower())
            found.append({"value": value, "label": value, "kind": "payment"})
    return found[:SUGGEST_LIMIT]


def _user_values(db: Session, term: str, user) -> list[dict[str, Any]]:
    if user is None or user.role != "admin":
        return []
    rows = (
        db.execute(
            select(User).where(
                User.is_active.is_(True),
                (User.username.ilike(f"%{term}%"))
                | (User.display_name.ilike(f"%{term}%"))
            )
        )
        .scalars()
        .all()
    )
    found: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows:
        for value in [row.username, row.display_name]:
            value = str(value or "").strip()
            if not value or value.lower() in seen:
                continue
            seen.add(value.lower())
            found.append({"value": value, "label": value, "kind": "user"})
            break
    return found[:SUGGEST_LIMIT]


def _crawl_values(db: Session, term: str, user) -> list[dict[str, Any]]:
    # Crawl data is administrator-only; the suggestion endpoint must not become
    # a side channel that exposes every crawled URL to publishers.
    if user is None or user.role != "admin":
        return []
    pages = (
        db.execute(
            select(CrawlPage).where(CrawlPage.url.ilike(f"%{term}%")).limit(SUGGEST_LIMIT)
        )
        .scalars()
        .all()
    )
    found: list[dict[str, Any]] = []
    seen: set[str] = set()
    for page in pages:
        value = (page.url or "").strip()
        if not value or value.lower() in seen:
            continue
        seen.add(value.lower())
        found.append({"value": value, "label": (page.final_url or page.url or "").strip() or value, "kind": "url"})
    links = (
        db.execute(
            select(DiscoveredLink).where(
                DiscoveredLink.source_url.ilike(f"%{term}%"),
                DiscoveredLink.source_url != "",
            )
            .limit(SUGGEST_LIMIT)
        )
        .scalars()
        .all()
    )
    for link in links:
        value = (link.source_url or "").strip()
        if not value or value.lower() in seen:
            continue
        seen.add(value.lower())
        found.append({"value": value, "label": (link.source_domain or "") or value, "kind": "url"})
    return found[:SUGGEST_LIMIT]


def _trash_values(db: Session, term: str, user) -> list[dict[str, Any]]:
    if user is None or user.role != "admin":
        return []
    from ..trash import trash_items

    items = [item for rows in trash_items(db).values() for item in rows]
    found: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in items:
        value = str(item.get("label") or item.get("id") or "").strip()
        if not value or value.lower() in seen or term.lower() not in value.lower():
            continue
        seen.add(value.lower())
        found.append({"value": value, "label": value, "kind": "trash"})
    return found[:SUGGEST_LIMIT]


def _collect(scope_path: str, term: str, db: Session, user) -> list[dict[str, Any]]:
    # A project detail/edit screen filters that project's pages, so suggest page
    # URLs and keywords from that project instead of the project names.
    project_match = _PROJECT_ROUTE_RE.match(scope_path)
    if project_match:
        project_id = int(project_match.group(1))
        allowed = {project.id for project in active_projects(db, user=user)}
        if project_id not in allowed:
            return []
        return _page_values(db, term, [project_id], user)
    kind = _scope_kind(scope_path)
    if kind == "pages":
        project_ids = [p.id for p in active_projects(db, user=user)]
        return _page_values(db, term, project_ids, user)
    if kind == "projects":
        return _project_values(db, term, user)
    if kind == "submissions":
        return _submission_values(db, term, user)
    if kind == "placements":
        return _placement_values(db, term, user)
    if kind == "imports":
        return _import_values(db, term, user)
    if kind == "money":
        return _money_values(db, term, user)
    if kind == "users":
        return _user_values(db, term, user)
    if kind == "trash":
        return _trash_values(db, term, user)
    if kind == "crawl":
        return _crawl_values(db, term, user)
    if kind == "generic":
        return []
    return []


@router.get("/search/suggestions")
def search_suggestions(
    request: Request,
    db: Session = Depends(get_db),
    user=Depends(current_user),
    scope: str = "/dashboard",
    field: str = "q",
    q: str = "",
):
    term = (q or "").strip()[:64]
    path = (scope or "/dashboard").split("?")[0].rstrip("/") or "/"
    items: list[dict[str, Any]] = []
    if len(term) >= 1:
        items = _collect(path, term.lower(), db, user)
    return JSONResponse({"items": items, "term": term})
