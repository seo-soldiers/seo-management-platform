"""Helpers shared by HTML routes."""

from __future__ import annotations

import math
import re
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import openpyxl
from fastapi import HTTPException, Request, UploadFile
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import (
    AuditEvent,
    BacklinkPlacement,
    Project,
    Submission,
    TargetPage,
    User,
)
from ..templating import flash
from ..url_utils import URLValidationError, normalize_url

URL_RE = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)
PROJECT_SESSION_KEY = "active_project_id"


def paginate(db: Session, stmt, page: int = 1, per_page: int = 50) -> dict[str, Any]:
    page = max(1, int(page or 1))
    per_page = max(10, int(per_page or 100))
    show_all = per_page > 1000
    if show_all:
        per_page = 100000  # "all" sentinel, kept for the page-size selector
    count_stmt = select(func.count()).select_from(stmt.order_by(None).subquery())
    total = int(db.execute(count_stmt).scalar_one() or 0)
    if show_all:
        # Never truncate "All" at 100,000 rows. A crawl can easily hold more
        # discovered links than the sentinel value.
        pages = 1
        page = 1
        limit_rows = total
    else:
        pages = max(1, math.ceil(total / per_page))
        page = min(page, pages)
        limit_rows = per_page
    items = list(
        db.execute(stmt.offset((page - 1) * per_page).limit(limit_rows)).scalars().all()
    )
    return {
        "items": items,
        "total": total,
        "page": page,
        "per_page": per_page,
        "pages": pages,
        "has_prev": page > 1,
        "has_next": page < pages,
        "start": (page - 1) * per_page + 1 if total else 0,
        "end": total if show_all else min(page * per_page, total),
    }


def page_arg(request: Request, default: int = 1, param: str = "page") -> int:
    try:
        return max(1, int(request.query_params.get(param, default)))
    except (TypeError, ValueError):
        return default


def per_page_arg(request: Request, default: int = 100, param: str = "per_page") -> int:
    raw = request.query_params.get(param, default)
    if isinstance(raw, str) and raw.lower() == "all":
        return 100000
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return default
    return min(1000, max(10, value))


def project_arg(request: Request) -> int | None:
    value = request.query_params.get("project_id")
    if not value or value == "all":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def can_access_project(user: User | None, project: Project) -> bool:
    if user is None:
        return False
    if user.role == "admin":
        return True
    return project.owner_id == user.id


def get_project(
    db: Session, project_id: int, user: User | None = None
) -> Project:
    project = db.get(Project, project_id)
    if (
        project is None
        or project.deleted_at is not None
        or (user is not None and not can_access_project(user, project))
    ):
        raise HTTPException(status_code=404, detail="Project not found")
    return project


def active_projects(
    db: Session,
    include_archived: bool = False,
    user: User | None = None,
    include_deleted: bool = False,
) -> list[Project]:
    stmt = select(Project).order_by(Project.name)
    if not include_archived:
        stmt = stmt.where(Project.is_archived.is_(False))
    if not include_deleted:
        stmt = stmt.where(Project.deleted_at.is_(None))
    if user is not None and user.role != "admin":
        stmt = stmt.where(Project.owner_id == user.id)
    return list(db.execute(stmt).scalars().all())


def project_context(
    request: Request,
    db: Session,
    user: User | None = None,
    *,
    allow_all: bool = True,
) -> dict[str, Any]:
    """Resolve and persist the selected project, Ubersuggest-style.

    ``?project_id=all`` clears the selection. A valid id is remembered in the
    session so every menu keeps the same scope. Publishers with a single project
    land on it automatically; admins default to the aggregate view.
    """
    projects = active_projects(db, user=user)
    allowed = {project.id for project in projects}
    raw = request.query_params.get("project_id")
    if raw is not None:
        if raw in {"", "all"}:
            request.session[PROJECT_SESSION_KEY] = None
        elif raw.isdigit() and int(raw) in allowed:
            request.session[PROJECT_SESSION_KEY] = int(raw)
        elif raw.isdigit():
            request.session[PROJECT_SESSION_KEY] = None

    selected = request.session.get(PROJECT_SESSION_KEY)
    try:
        selected = int(selected) if selected is not None else None
    except (TypeError, ValueError):
        selected = None
    if selected not in allowed:
        selected = None
    if (
        selected is None
        and user is not None
        and user.role != "admin"
        and len(projects) > 0
    ):
        # Publishers never get an aggregate view. They always land on one of
        # the projects assigned to them so every screen stays narrow.
        selected = projects[0].id
    if selected is None and not allow_all and projects:
        selected = projects[0].id
    active = next((project for project in projects if project.id == selected), None)
    return {
        "projects": projects,
        "active_project": active,
        "active_project_id": active.id if active else None,
        "showing_all_projects": active is None,
        "allow_all_projects": allow_all and (user is None or user.role == "admin"),
    }


def scoped_project_ids(context: dict[str, Any]) -> list[int]:
    active = context.get("active_project")
    if active is not None:
        return [active.id]
    return [project.id for project in context.get("projects") or []]


def assigned_page_ids(user: User):
    """Subquery of target pages a publisher was given through their submissions.

    Publishers own projects, but they must not see the project's whole page
    inventory. A page becomes visible only when a placement in one of their
    submissions points at it.
    """

    return (
        select(BacklinkPlacement.target_page_id)
        .join(Submission, Submission.id == BacklinkPlacement.submission_id)
        .where(
            Submission.user_id == user.id,
            Submission.deleted_at.is_(None),
            BacklinkPlacement.deleted_at.is_(None),
            BacklinkPlacement.target_page_id.is_not(None),
        )
        .distinct()
    )


def record_audit(
    db: Session,
    actor: User | None,
    action: str,
    entity_type: str,
    entity_id: int | None,
    detail: str | None = None,
) -> None:
    """Queue an audit event; callers commit it with their own transaction."""

    db.add(
        AuditEvent(
            actor_id=actor.id if actor is not None else None,
            actor_name=actor.username if actor is not None else None,
            action=action,
            entity_type=entity_type,
            entity_id=entity_id,
            detail=detail,
        )
    )


def active_placement_clause():
    """Import-free filter fragment used by backlink queries."""
    from ..models import BacklinkPlacement

    return (
        BacklinkPlacement.deleted_at.is_(None),
        BacklinkPlacement.is_active.is_(True),
    )


def parse_local_datetime(value: str | None) -> datetime | None:
    """Parse an HTML datetime-local or ISO value as UTC."""
    text = (value or "").strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            parsed = datetime.strptime(text, fmt)
        except ValueError:
            continue
        return parsed.replace(tzinfo=timezone.utc)
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


DATE_PRESETS = {
    "7d": "Last 7 days",
    "30d": "Last 30 days",
    "90d": "Last 90 days",
    "month": "This month",
    "custom": "Custom range",
    "": "All time",
}


def date_range(request: Request) -> dict[str, Any]:
    """Date filter presets used by submissions, payments and rechecks."""
    preset = (request.query_params.get("range") or "").strip()
    start_raw = request.query_params.get("start_date") or request.query_params.get("start")
    end_raw = request.query_params.get("end_date") or request.query_params.get("end")
    now = datetime.now(timezone.utc)
    start: datetime | None = None
    end: datetime | None = None
    if preset == "7d":
        start = now - timedelta(days=7)
    elif preset == "30d":
        start = now - timedelta(days=30)
    elif preset == "90d":
        start = now - timedelta(days=90)
    elif preset == "month":
        start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    elif preset == "custom":
        parsed_start = parse_local_datetime(start_raw)
        parsed_end = parse_local_datetime(end_raw)
        start = parsed_start
        if parsed_end:
            end = parsed_end.replace(hour=23, minute=59, second=59, microsecond=999999)
    else:
        preset = ""
    return {
        "preset": preset,
        "start": start,
        "end": end,
        "start_date": start_raw or "",
        "end_date": end_raw or "",
        "label": DATE_PRESETS.get(preset, "All time"),
    }


def deadline_status(value: datetime | None) -> dict[str, str]:
    if value is None:
        return {"key": "none", "label": "No deadline", "badge": "badge-neutral"}
    due = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    remaining = (due - datetime.now(timezone.utc)).total_seconds()
    if remaining < 0:
        return {"key": "overdue", "label": "Overdue", "badge": "badge-problem"}
    if remaining <= 3 * 24 * 3600:
        return {"key": "soon", "label": "Due soon", "badge": "badge-attention"}
    return {"key": "ok", "label": "On track", "badge": "badge-success"}


def normalize_optional_url(value: str | None) -> str | None:
    value = (value or "").strip()
    if not value:
        return None
    try:
        return normalize_url(value)
    except URLValidationError as exc:
        raise HTTPException(status_code=422, detail=f"Invalid URL: {exc}") from exc


def parse_int(value: Any, default: int = 0) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


def parse_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return default


def truthy(value: Any) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def flash_success(request: Request, message: str) -> None:
    flash(request, message, "success")


def flash_error(request: Request, message: str) -> None:
    flash(request, message, "danger")


async def save_upload(
    upload: UploadFile,
    *,
    directory: Path,
    max_bytes: int,
    allowed_extensions: set[str],
) -> Path:
    filename = Path(upload.filename or "upload").name
    suffix = Path(filename).suffix.lower()
    if suffix not in allowed_extensions:
        raise HTTPException(
            status_code=415,
            detail=f"Unsupported file type {suffix or '(none)'}. Allowed: "
            + ", ".join(sorted(allowed_extensions)),
        )
    directory.mkdir(parents=True, exist_ok=True)
    destination = directory / f"{uuid.uuid4().hex}{suffix}"
    total = 0
    with destination.open("wb") as handle:
        while True:
            chunk = await upload.read(1024 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                handle.close()
                destination.unlink(missing_ok=True)
                raise HTTPException(
                    status_code=413,
                    detail=f"Uploaded file exceeds the {max_bytes} byte limit",
                )
            handle.write(chunk)
    await upload.close()
    if total == 0:
        destination.unlink(missing_ok=True)
        raise HTTPException(status_code=422, detail="Uploaded file is empty")
    return destination


def extract_urls_from_file(path: Path) -> list[str]:
    """Extract every HTTP(S) URL found in an XLSX/CSV file."""
    texts: list[str] = []
    suffix = path.suffix.lower()
    if suffix == ".csv":
        raw = path.read_bytes()
        for encoding in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
            try:
                texts.append(raw.decode(encoding))
                break
            except UnicodeDecodeError:
                continue
    else:
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        try:
            for ws in wb.worksheets:
                for row in ws.iter_rows(values_only=True):
                    for cell in row:
                        if isinstance(cell, str):
                            texts.append(cell)
        finally:
            wb.close()
    found: list[str] = []
    seen: set[str] = set()
    for text in texts:
        for match in URL_RE.findall(text or ""):
            url = match.rstrip(").,;]}\"'")
            if url not in seen:
                seen.add(url)
                found.append(url)
            if len(found) >= 10000:
                return found
    return found


def run_duration(started: datetime | None, completed: datetime | None) -> str:
    if not started:
        return "—"
    end = completed or datetime.now(timezone.utc)
    if started.tzinfo is None:
        started = started.replace(tzinfo=timezone.utc)
    if end.tzinfo is None:
        end = end.replace(tzinfo=timezone.utc)
    seconds = max(0, int((end - started).total_seconds()))
    if seconds < 60:
        return f"{seconds}s"
    minutes, seconds = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes}m {seconds}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes}m"


def project_counts(
    db: Session, project_id: int, user: User | None = None
) -> dict[str, int]:
    stmt = select(TargetPage).where(
        TargetPage.project_id == project_id,
        TargetPage.deleted_at.is_(None),
    )
    if user is not None and user.role != "admin":
        stmt = stmt.where(TargetPage.id.in_(assigned_page_ids(user)))
    targets = db.execute(stmt).scalars().all()
    from ..models import BacklinkPlacement

    placement_stmt = select(BacklinkPlacement).where(
        BacklinkPlacement.project_id == project_id,
        BacklinkPlacement.deleted_at.is_(None),
        BacklinkPlacement.is_active.is_(True),
    )
    if user is not None and user.role != "admin":
        placement_stmt = placement_stmt.where(
            BacklinkPlacement.submission.has(Submission.user_id == user.id)
        )
    placements = db.execute(placement_stmt).scalars().all()
    return {
        "targets": len(targets),
        "unique_targets": len({t.url for t in targets}),
        "duplicates": sum(1 for t in targets if t.is_duplicate),
        "placements": len(placements),
        "source_missing": sum(1 for p in placements if not p.source_page_url),
    }
