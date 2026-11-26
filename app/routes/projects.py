"""Project management, target pages and manual backlink placements.

Admins create projects, assign an owner, set the payout rate and maintain target
pages. Users only see the projects assigned to them.
"""

from __future__ import annotations

import re
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..constants import NEEDS_SOURCE_URL, PENDING_VERIFICATION
from ..database import get_db
from ..dependencies import admin_user
from ..jobs import launch_full_scan, launch_project_crawl
from ..metrics import domain_for_url
from ..models import (
    BacklinkPlacement,
    CrawlRun,
    HttpCheckRun,
    Project,
    Submission,
    TargetPage,
    User,
)
from ..permissions import require_permission
from ..search import text_clause
from ..templating import render, truncate_url
from ..trash import soft_delete_page, soft_delete_placement, soft_delete_project
from ..url_utils import URLValidationError, normalize_url
from ._helpers import (
    PROJECT_SESSION_KEY,
    assigned_page_ids,
    flash_error,
    flash_success,
    get_project,
    page_arg,
    paginate,
    per_page_arg,
    project_context,
    project_counts,
)

router = APIRouter()


def _slugify(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-") or "project"


def _unique_slug(db: Session, base: str, exclude_id: int | None = None) -> str:
    slug = _slugify(base)
    existing = set(
        db.execute(
            select(Project.slug).where(Project.id != (exclude_id or -1))
        ).scalars().all()
    )
    if slug not in existing:
        return slug
    counter = 2
    while f"{slug}-{counter}" in existing:
        counter += 1
    return f"{slug}-{counter}"


def _owner_options(db: Session) -> list[User]:
    return list(
        db.execute(
            select(User).where(User.role == "user", User.is_active.is_(True)).order_by(User.username)
        ).scalars().all()
    )


def _parse_rate(value: str | float | None) -> float:
    try:
        rate = float(str(value).replace(",", "").strip() or 0)
    except (TypeError, ValueError):
        return 0.0
    return round(max(0.0, rate), 2)


def _safe_return_to(value: str | None, fallback: str) -> str:
    """Only accept local paths so a saved form cannot redirect off-site."""

    candidate = (value or "").strip()
    if candidate.startswith("/") and not candidate.startswith("//"):
        return candidate
    return fallback


def _apply_page_update(
    db: Session,
    project: Project,
    target: TargetPage,
    *,
    raw_url: str,
    page_label: str | None,
    primary_keyword: str | None,
    notes: str | None,
) -> tuple[bool, str]:
    """Validate and apply a page edit shared by the form and inline editing."""

    raw_url = raw_url.strip()
    if not raw_url:
        return False, "Page URL is required."
    try:
        normalized = normalize_url(raw_url)
    except URLValidationError as exc:
        return False, f"Invalid page URL: {exc}"
    duplicate = (
        db.execute(
            select(TargetPage).where(
                TargetPage.project_id == project.id,
                TargetPage.url == normalized,
                TargetPage.id != target.id,
                TargetPage.deleted_at.is_(None),
            )
        )
        .scalars()
        .first()
    )

    placements = _target_placements(db, target)
    url_changed = normalized != target.url
    if url_changed:
        locked = [
            item
            for item in placements
            if item.review_status == "approved"
            or item.first_verified_at is not None
            or item.submission_id is not None
            or item.paid_at is not None
            or item.payout_id is not None
        ]
        if locked:
            return (
                False,
                f"This page has {len(locked)} verified, submitted or paid link(s). "
                "Its URL cannot be replaced until those links are removed or returned.",
            )

    old_keyword = target.primary_keyword
    new_keyword = (
        (primary_keyword.strip() or None)
        if primary_keyword is not None
        else old_keyword
    )
    target.url = normalized
    if url_changed:
        target.original_url = raw_url
    if page_label is not None:
        target.page_label = page_label.strip() or None
    target.primary_keyword = new_keyword
    if notes is not None:
        target.notes = notes.strip() or None
    target.is_duplicate = duplicate is not None
    target.duplicate_of_id = duplicate.id if duplicate else None

    if url_changed:
        for item in placements:
            item.target_url = normalized
            item.expected_destination_url = normalized
            item.actual_destination_url = None
            item.change_type = None
            item.error_details = None
            item.last_checked_at = None
            item.verification_status = (
                PENDING_VERIFICATION if item.source_page_url else NEEDS_SOURCE_URL
            )
    if new_keyword != old_keyword:
        for item in placements:
            if (
                item.submission_id is None
                and item.review_status != "approved"
                and item.paid_at is None
                and item.payout_id is None
            ):
                if item.keyword == old_keyword or not item.keyword:
                    item.keyword = new_keyword
                if item.expected_anchor_text == old_keyword or not item.expected_anchor_text:
                    item.expected_anchor_text = new_keyword

    db.commit()
    return (
        True,
        "Page updated."
        + (
            " Its planned backlinks now point to the new URL and will be rechecked."
            if url_changed
            else ""
        ),
    )


def _target_pages_data(
    db: Session,
    project: Project,
    q: str,
    page_number: int,
    per_page: int = 50,
    user: User | None = None,
) -> tuple[dict, list[dict]]:
    """Shared page table for the project detail and edit screens."""

    stmt = (
        select(TargetPage)
        .where(
            TargetPage.project_id == project.id,
            TargetPage.deleted_at.is_(None),
        )
        .order_by(TargetPage.id)
    )
    if user is not None and user.role != "admin":
        stmt = stmt.where(TargetPage.id.in_(assigned_page_ids(user)))
    if q.strip():
        term = f"%{q.strip()}%"
        stmt = stmt.where(
            or_(
                TargetPage.url.ilike(term),
                TargetPage.page_label.ilike(term),
                TargetPage.primary_keyword.ilike(term),
            )
        )
    page = paginate(db, stmt, page_number, per_page)
    approved_by_target = dict(
        db.execute(
            select(
                BacklinkPlacement.target_page_id,
                func.count(),
            )
            .where(
                BacklinkPlacement.project_id == project.id,
                BacklinkPlacement.review_status == "approved",
                BacklinkPlacement.deleted_at.is_(None),
                *([] if user is None or user.role == "admin" else [BacklinkPlacement.submission.has(Submission.user_id == user.id)]),
            )
            .group_by(BacklinkPlacement.target_page_id)
        ).all()
    )
    coverage = [
        {"target": target, "approved": approved_by_target.get(target.id, 0)}
        for target in page["items"]
    ]
    return page, coverage


@router.get("/projects")
def projects_list(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission("projects")),
    q: str = "",
    archived: int = 0,
):
    stmt = select(Project).outerjoin(User, User.id == Project.owner_id).where(
        Project.deleted_at.is_(None)
    ).order_by(Project.is_archived, Project.name)
    if user.role != "admin":
        stmt = stmt.where(Project.owner_id == user.id)
    if not archived:
        stmt = stmt.where(Project.is_archived.is_(False))
    search = text_clause(
        db,
        q,
        (
            Project.name,
            Project.website_url,
            Project.notes,
            User.username,
            User.display_name,
        ),
    )
    if search is not None:
        stmt = stmt.where(search)
    page = paginate(db, stmt, page_arg(request), per_page_arg(request))
    rows = []
    for project in page["items"]:
        rows.append({"project": project, "counts": project_counts(db, project.id, user=user)})
    context = project_context(request, db, user)
    return render(
        request,
        "projects.html",
        {
            "page_title": "Projects",
            "page": page,
            "rows": rows,
            "q": q,
            "archived": bool(archived),
            **context,
        },
    )


@router.get("/projects/new")
def project_new(
    request: Request, db: Session = Depends(get_db), admin: User = Depends(admin_user)
):
    return render(
        request,
        "project_form.html",
        {
            "page_title": "New project",
            "project": None,
            "owners": _owner_options(db),
        },
    )


@router.post("/projects/new")
def project_create(
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
    name: str = Form(...),
    website_url: str = Form(""),
    gsc_property: str = Form(""),
    notes: str = Form(""),
    owner_id: int | None = Form(None),
    payout_rate: str = Form("0"),
):
    name = name.strip()
    if not name:
        flash_error(request, "Project name is required.")
        return RedirectResponse("/projects/new", status_code=303)
    normalized_website = None
    if website_url.strip():
        try:
            normalized_website = normalize_url(website_url)
        except URLValidationError as exc:
            flash_error(request, f"Invalid website URL: {exc}")
            return RedirectResponse("/projects/new", status_code=303)
    existing = db.execute(
        select(Project).where(func.lower(Project.name) == name.lower())
    ).scalar_one_or_none()
    if existing:
        flash_error(request, "A project with that name already exists.")
        return RedirectResponse("/projects/new", status_code=303)
    owner = db.get(User, owner_id) if owner_id else None
    project = Project(
        name=name,
        slug=_unique_slug(db, name),
        website_url=normalized_website,
        gsc_property=gsc_property.strip() or None,
        notes=notes.strip() or None,
        owner_id=owner.id if owner else None,
        payout_rate=_parse_rate(payout_rate),
    )
    db.add(project)
    db.commit()
    flash_success(request, f"Project “{project.name}” created.")
    return RedirectResponse(f"/projects/{project.id}", status_code=303)


@router.get("/projects/{project_id}")
def project_detail(
    request: Request,
    project_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission("projects")),
    q: str = "",
):
    project = get_project(db, project_id, user)
    request.session[PROJECT_SESSION_KEY] = project.id
    page, coverage = _target_pages_data(
        db, project, q, page_arg(request), per_page_arg(request), user=user
    )
    submissions_stmt = select(Submission).where(
        Submission.project_id == project.id,
        Submission.deleted_at.is_(None),
    )
    if user.role != "admin":
        submissions_stmt = submissions_stmt.where(Submission.user_id == user.id)
    submissions = db.execute(
        submissions_stmt.order_by(Submission.created_at.desc()).limit(10)
    ).scalars().all()
    approved_links = int(
        db.execute(
            select(func.count())
            .select_from(BacklinkPlacement)
            .where(
                BacklinkPlacement.project_id == project.id,
                BacklinkPlacement.review_status == "approved",
                BacklinkPlacement.deleted_at.is_(None),
                *(
                    []
                    if user.role == "admin"
                    else [
                        BacklinkPlacement.submission.has(
                            Submission.user_id == user.id
                        )
                    ]
                ),
            )
        ).scalar_one()
        or 0
    )
    return render(
        request,
        "project_detail.html",
        {
            "page_title": project.name,
            "project": project,
            "active_project": project,
            "counts": project_counts(db, project.id, user=user),
            "page": page,
            "q": q,
            "submissions": submissions,
            "approved_links": approved_links,
            "coverage": coverage,
            "return_to": request.url.path
            + (f"?{request.url.query}" if request.url.query else ""),
        },
    )


@router.get("/projects/{project_id}/edit")
def project_edit_page(
    request: Request,
    project_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
    q: str = "",
):
    project = get_project(db, project_id, admin)
    page, coverage = _target_pages_data(
        db, project, q, page_arg(request), per_page_arg(request)
    )
    return render(
        request,
        "project_form.html",
        {
            "page_title": f"Edit {project.name}",
            "project": project,
            "owners": _owner_options(db),
            "active_project": project,
            "page": page,
            "coverage": coverage,
            "q": q,
            "targets_from_edit": True,
            "return_to": request.url.path
            + (f"?{request.url.query}" if request.url.query else ""),
        },
    )


@router.post("/projects/{project_id}/edit")
def project_edit(
    request: Request,
    project_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
    name: str = Form(...),
    website_url: str = Form(""),
    gsc_property: str = Form(""),
    notes: str = Form(""),
    owner_id: int | None = Form(None),
    payout_rate: str = Form("0"),
):
    project = get_project(db, project_id, admin)
    name = name.strip()
    if not name:
        flash_error(request, "Project name is required.")
        return RedirectResponse(f"/projects/{project.id}/edit", status_code=303)
    duplicate = db.execute(
        select(Project).where(
            func.lower(Project.name) == name.lower(),
            Project.id != project.id,
        )
    ).scalar_one_or_none()
    if duplicate:
        flash_error(request, "Another project already uses that name.")
        return RedirectResponse(f"/projects/{project.id}/edit", status_code=303)
    if website_url.strip():
        try:
            project.website_url = normalize_url(website_url)
        except URLValidationError as exc:
            flash_error(request, f"Invalid website URL: {exc}")
            return RedirectResponse(f"/projects/{project.id}/edit", status_code=303)
    else:
        project.website_url = None
    project.gsc_property = gsc_property.strip() or None
    owner = db.get(User, owner_id) if owner_id else None
    project.name = name
    project.slug = _unique_slug(db, name, exclude_id=project.id)
    project.notes = notes.strip() or None
    project.owner_id = owner.id if owner else None
    project.payout_rate = _parse_rate(payout_rate)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        flash_error(request, "Project could not be saved because of a duplicate value.")
        return RedirectResponse(f"/projects/{project.id}/edit", status_code=303)
    flash_success(request, "Project updated.")
    return RedirectResponse(f"/projects/{project.id}", status_code=303)


@router.post("/projects/{project_id}/archive")
def project_archive(
    request: Request,
    project_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
):
    project = get_project(db, project_id, admin)
    project.is_archived = not project.is_archived
    db.commit()
    flash_success(
        request,
        f"Project “{project.name}” {'archived' if project.is_archived else 'restored'}.",
    )
    return RedirectResponse("/projects", status_code=303)


@router.post("/projects/{project_id}/delete")
def project_delete(
    request: Request,
    project_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
):
    project = get_project(db, project_id, admin)
    soft_delete_project(db, project)
    flash_success(
        request,
        f"Project “{project.name}” moved to Trash. It can be restored by an admin.",
    )
    return RedirectResponse("/projects", status_code=303)


@router.post("/projects/{project_id}/targets")
def target_create(
    request: Request,
    project_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
    url: str = Form(...),
    page_label: str = Form(""),
    primary_keyword: str = Form(""),
    placements: int = Form(0),
    notes: str = Form(""),
    from_edit: int = Form(0),
):
    project = get_project(db, project_id, admin)
    try:
        normalized = normalize_url(url)
    except URLValidationError as exc:
        flash_error(request, f"Invalid target URL: {exc}")
        return RedirectResponse(f"/projects/{project.id}", status_code=303)
    existing = db.execute(
        select(TargetPage).where(
            TargetPage.project_id == project.id, TargetPage.url == normalized
        )
    ).scalars().first()
    target = TargetPage(
        project_id=project.id,
        url=normalized,
        original_url=url.strip(),
        page_label=page_label.strip() or None,
        primary_keyword=primary_keyword.strip() or None,
        notes=notes.strip() or None,
        is_duplicate=existing is not None,
        duplicate_of_id=existing.id if existing else None,
    )
    db.add(target)
    db.flush()
    count = max(0, min(100, placements))
    for index in range(count):
        db.add(
            BacklinkPlacement(
                project_id=project.id,
                target_page_id=target.id,
                target_url=normalized,
                keyword=target.primary_keyword,
                expected_destination_url=normalized,
                expected_anchor_text=target.primary_keyword,
                verification_status=NEEDS_SOURCE_URL,
                review_status="planned",
                placement_index=index + 1,
            )
        )
    db.commit()
    flash_success(
        request,
        f"Target URL added{' and flagged as a duplicate' if existing else ''}."
        + (f" {count} planned placement(s) created." if count else ""),
    )
    destination = f"/projects/{project.id}/edit" if from_edit else f"/projects/{project.id}"
    return RedirectResponse(destination, status_code=303)


@router.post("/projects/{project_id}/targets/bulk-delete")
def targets_bulk_delete(
    request: Request,
    project_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
    target_ids: list[int] = Form(default=[]),
    from_edit: int = Form(0),
):
    project = get_project(db, project_id, admin)
    destination = f"/projects/{project.id}/edit" if from_edit else f"/projects/{project.id}"
    if not target_ids:
        flash_error(request, "Select at least one page to delete.")
        return RedirectResponse(destination, status_code=303)
    targets = (
        db.execute(
            select(TargetPage).where(
                TargetPage.project_id == project.id,
                TargetPage.id.in_(target_ids),
                TargetPage.deleted_at.is_(None),
            )
        )
        .scalars()
        .all()
    )
    if not targets:
        flash_error(request, "Those pages are no longer active in this project.")
        return RedirectResponse(destination, status_code=303)
    for target in targets:
        soft_delete_page(db, target)
    flash_success(
        request,
        f"Moved {len(targets)} page(s) to Trash. Planned links moved with them; "
        "verified, submitted or paid backlinks keep their stored target URL and "
        "verification history.",
    )
    return RedirectResponse(destination, status_code=303)


@router.get("/projects/{project_id}/targets/{target_id}/edit")
def target_edit_page(
    request: Request,
    project_id: int,
    target_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
    next: str = "",
):
    project = get_project(db, project_id, admin)
    target = _get_target_page(db, project, target_id)
    placements = _target_placements(db, target)
    return render(
        request,
        "target_form.html",
        {
            "page_title": f"Edit {target.url}",
            "project": project,
            "target": target,
            "placements": placements,
            "approved_links": sum(
                1 for item in placements if item.review_status == "approved"
            ),
            "active_project": project,
            "return_to": _safe_return_to(
                next, f"/projects/{project.id}/edit#project-pages"
            ),
        },
    )


@router.post("/projects/{project_id}/targets/{target_id}/edit")
def target_edit(
    request: Request,
    project_id: int,
    target_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
    url: str = Form(...),
    page_label: str = Form(""),
    primary_keyword: str = Form(""),
    notes: str = Form(""),
    next: str = Form(""),
):
    project = get_project(db, project_id, admin)
    target = _get_target_page(db, project, target_id)
    fallback = f"/projects/{project.id}/targets/{target.id}/edit"
    return_to = _safe_return_to(next, fallback)
    ok, message = _apply_page_update(
        db,
        project,
        target,
        raw_url=url,
        page_label=page_label,
        primary_keyword=primary_keyword,
        notes=notes,
    )
    if not ok:
        flash_error(request, message)
        destination = (
            f"{fallback}?next={quote(return_to, safe='')}"
            if return_to != fallback
            else fallback
        )
        return RedirectResponse(destination, status_code=303)
    flash_success(request, message)
    return RedirectResponse(return_to, status_code=303)


@router.post("/projects/{project_id}/targets/{target_id}/inline")
def target_inline_update(
    request: Request,
    project_id: int,
    target_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
    url: str = Form(...),
    page_label: str | None = Form(None),
    primary_keyword: str | None = Form(None),
    notes: str | None = Form(None),
):
    """Save edits made directly in a page table.

    The dashboard tables post here with ``X-Inline-Edit`` so the row can update
    in place. A normal form post still redirects to the referrer, which keeps
    the screen usable without JavaScript.
    """

    project = get_project(db, project_id, admin)
    target = _get_target_page(db, project, target_id)
    ok, message = _apply_page_update(
        db,
        project,
        target,
        raw_url=url,
        page_label=page_label,
        primary_keyword=primary_keyword,
        notes=notes,
    )
    inline = request.headers.get("x-inline-edit", "").lower() in {"1", "true"}
    if inline or "application/json" in request.headers.get("accept", "").lower():
        if not ok:
            return JSONResponse({"ok": False, "error": message}, status_code=400)
        return JSONResponse(
            {
                "ok": True,
                "url": target.url,
                "display_url": truncate_url(target.url, 64),
                "primary_keyword": target.primary_keyword or "",
                "message": message,
            },
            headers={"Cache-Control": "no-store"},
        )
    if ok:
        flash_success(request, message)
    else:
        flash_error(request, message)
    return RedirectResponse(
        _safe_return_to(
            request.headers.get("referer"), f"/projects/{project.id}/edit"
        ),
        status_code=303,
    )


def _get_target_page(db: Session, project: Project, target_id: int) -> TargetPage:
    target = db.get(TargetPage, target_id)
    if (
        target is None
        or target.project_id != project.id
        or target.deleted_at is not None
    ):
        raise HTTPException(status_code=404, detail="Target page not found")
    return target


def _target_placements(db: Session, target: TargetPage) -> list[BacklinkPlacement]:
    return list(
        db.execute(
            select(BacklinkPlacement)
            .where(
                BacklinkPlacement.target_page_id == target.id,
                BacklinkPlacement.deleted_at.is_(None),
            )
            .order_by(BacklinkPlacement.id.desc())
        )
        .scalars()
        .all()
    )


@router.post("/projects/{project_id}/placements")
def placement_create(
    request: Request,
    project_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
    target_page_id: int | None = Form(None),
    target_url: str = Form(""),
    source_page_url: str = Form(""),
    keyword: str = Form(""),
    expected_anchor_text: str = Form(""),
    notes: str = Form(""),
):
    project = get_project(db, project_id, admin)
    target_page = db.get(TargetPage, target_page_id) if target_page_id else None
    if target_page and target_page.project_id != project.id:
        raise HTTPException(status_code=404, detail="Target page not found")
    raw_target = target_page.url if target_page else target_url.strip()
    if not raw_target:
        flash_error(request, "Select a target page or enter a target URL.")
        return RedirectResponse(f"/projects/{project.id}", status_code=303)
    try:
        normalized_target = normalize_url(raw_target)
    except URLValidationError as exc:
        flash_error(request, f"Invalid target URL: {exc}")
        return RedirectResponse(f"/projects/{project.id}", status_code=303)
    source = None
    if source_page_url.strip():
        try:
            source = normalize_url(source_page_url)
        except URLValidationError as exc:
            flash_error(request, f"Invalid source URL: {exc}")
            return RedirectResponse(f"/projects/{project.id}", status_code=303)
    placement = BacklinkPlacement(
        project_id=project.id,
        target_page_id=target_page.id if target_page else None,
        target_url=normalized_target,
        source_page_url=source,
        source_page_url_original=source_page_url.strip() or None,
        source_domain=domain_for_url(source) if source else None,
        keyword=keyword.strip() or (target_page.primary_keyword if target_page else None),
        expected_anchor_text=expected_anchor_text.strip() or None,
        expected_destination_url=normalized_target,
        verification_status=PENDING_VERIFICATION if source else NEEDS_SOURCE_URL,
        review_status="planned",
        notes=notes.strip() or None,
    )
    db.add(placement)
    db.commit()
    flash_success(request, "Backlink placement added.")
    return RedirectResponse(f"/projects/{project.id}", status_code=303)


@router.post("/projects/{project_id}/generate-placements")
def generate_placements(
    request: Request,
    project_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
):
    project = get_project(db, project_id, admin)
    per_target = max(0, min(100, project.placements_per_target))
    if per_target == 0:
        flash_error(request, "Placements per target is set to 0 for this project.")
        return RedirectResponse(f"/projects/{project.id}", status_code=303)
    targets = db.execute(
        select(TargetPage).where(
            TargetPage.project_id == project.id,
            TargetPage.deleted_at.is_(None),
        )
    ).scalars().all()
    created = 0
    for target in targets:
        current = db.execute(
            select(func.count())
            .select_from(BacklinkPlacement)
            .where(
                BacklinkPlacement.target_page_id == target.id,
                BacklinkPlacement.is_active.is_(True),
                BacklinkPlacement.deleted_at.is_(None),
            )
        ).scalar_one()
        missing = max(0, per_target - int(current or 0))
        for index in range(missing):
            db.add(
                BacklinkPlacement(
                    project_id=project.id,
                    target_page_id=target.id,
                    target_url=target.url,
                    keyword=target.primary_keyword,
                    expected_destination_url=target.url,
                    expected_anchor_text=target.primary_keyword,
                    verification_status=NEEDS_SOURCE_URL,
                    review_status="planned",
                    placement_index=int(current or 0) + index + 1,
                )
            )
            created += 1
    db.commit()
    flash_success(
        request,
        f"{created} planned placement(s) created at {per_target} per target. "
        "Source URLs remain blank until the team adds them.",
    )
    return RedirectResponse(f"/projects/{project.id}", status_code=303)


@router.post("/projects/{project_id}/crawl")
def project_crawl_now(
    request: Request,
    project_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
):
    """Start an on-demand site crawl for this project's website."""
    project = get_project(db, project_id, admin)
    if not (project.website_url or "").strip():
        flash_error(request, "Add a website URL to this project before crawling it.")
        return RedirectResponse(f"/projects/{project.id}", status_code=303)
    active = db.execute(
        select(CrawlRun.id).where(
            CrawlRun.project_id == project.id,
            CrawlRun.status.in_(["pending", "running"]),
            CrawlRun.deleted_at.is_(None),
        )
    ).first()
    if active:
        flash_error(request, "A crawl is already running for this project.")
        return RedirectResponse(f"/projects/{project.id}", status_code=303)
    try:
        run_id = launch_project_crawl(project.id, label=f"Crawl — {project.name}")
    except Exception as exc:  # noqa: BLE001 - surface queue/config errors
        flash_error(request, f"Could not start the crawl: {type(exc).__name__}: {exc}")
        return RedirectResponse(f"/projects/{project.id}", status_code=303)
    flash_success(request, "Site crawl started.")
    return RedirectResponse(f"/crawler/runs/{run_id}", status_code=303)


@router.post("/projects/{project_id}/scan")
def project_scan(
    request: Request,
    project_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
):
    project = get_project(db, project_id, admin)
    active = db.execute(
        select(HttpCheckRun.id).where(
            HttpCheckRun.project_id == project.id,
            HttpCheckRun.status.in_(["pending", "running"]),
        )
    ).first()
    if active:
        flash_error(request, "A scan is already running for this project.")
        return RedirectResponse(f"/projects/{project.id}", status_code=303)
    result = launch_full_scan(project.id, label=f"Full scan — {project.name}")
    flash_success(
        request,
        f"Full scan started: HTTP run #{result['http_run_id']}, backlink run "
        f"#{result['backlink_run_id']} ({result['urls']} URLs, "
        f"{result['placements']} placements).",
    )
    return RedirectResponse(f"/projects/{project.id}", status_code=303)


@router.post("/projects/{project_id}/targets/{target_id}/delete")
def target_delete(
    request: Request,
    project_id: int,
    target_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
    from_edit: int = Form(0),
):
    project = get_project(db, project_id, admin)
    target = _get_target_page(db, project, target_id)
    soft_delete_page(db, target)
    flash_success(
        request,
        "Target page moved to Trash. Planned links moved with it; verified, submitted "
        "or paid links keep their stored target URL and verification history.",
    )
    destination = f"/projects/{project.id}/edit" if from_edit else f"/projects/{project.id}"
    return RedirectResponse(destination, status_code=303)


@router.post("/projects/{project_id}/placements/{placement_id}/delete")
def placement_delete(
    request: Request,
    project_id: int,
    placement_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
):
    project = get_project(db, project_id, admin)
    placement = db.get(BacklinkPlacement, placement_id)
    if (
        placement is None
        or placement.project_id != project.id
        or placement.deleted_at is not None
    ):
        raise HTTPException(status_code=404, detail="Placement not found")
    soft_delete_placement(db, placement)
    flash_success(request, "Placement moved to Trash with its check history.")
    return RedirectResponse(f"/projects/{project.id}", status_code=303)
