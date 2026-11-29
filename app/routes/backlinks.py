"""Backlink verification pages, placement management and verification runs."""

from urllib.parse import urlencode

import io

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse, StreamingResponse
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from ..backlink_verifier import placements_for_scope
from ..constants import (
    ACCESS_BLOCKED,
    ANCHOR_TEXT_MISMATCH,
    ATTENTION_STATUSES,
    CONNECTION_ERROR,
    DNS_FAILURE,
    LINK_FOUND,
    LINK_MISSING,
    NEEDS_SOURCE_URL,
    NOFOLLOW,
    PARSING_ERROR,
    PENDING_VERIFICATION,
    PLACEMENT_STATUSES,
    RESPONSE_TOO_LARGE,
    SOURCE_PAGE_404,
    SOURCE_PAGE_410,
    SOURCE_PAGE_REDIRECT,
    SOURCE_PAGE_SERVER_ERROR,
    SPONSORED,
    TARGET_PAGE_ERROR,
    TIMEOUT,
    TLS_ERROR,
    UGC,
    UNSUPPORTED_CONTENT,
    VERIFICATION_INCONCLUSIVE,
    VERIFIED_STATUSES,
    WRONG_DESTINATION,
    WRONG_DESTINATION_UNRELATED,
    status_category,
)
from ..database import get_db, utcnow
from ..exporter import build_report, csv_bytes, safe_filename, xlsx_bytes
from ..jobs import cancel_run, launch_backlink_run
from ..models import (
    BacklinkCheckResult,
    BacklinkCheckRun,
    BacklinkPlacement,
    Project,
    TargetPage,
)
from ..templating import flash, render
from ..url_utils import URLValidationError, normalize_url
from ._helpers import (
    active_projects,
    flash_error,
    flash_success,
    get_project,
    page_arg,
    paginate,
    per_page_arg,
    project_arg,
    run_duration,
)

router = APIRouter()

CHECK_SCOPES = {"all", "pending", "missing", "attention", "with_source"}


def _placement_filters(stmt, *, project_id, status, q, category):
    if project_id is not None:
        stmt = stmt.where(BacklinkPlacement.project_id == project_id)
    if status:
        stmt = stmt.where(BacklinkPlacement.verification_status == status)
    if category == "problem":
        stmt = stmt.where(
            BacklinkPlacement.verification_status.in_(
                ["Link Missing", "Wrong Destination", "Anchor Text Mismatch"]
            )
        )
    elif category == "attention":
        stmt = stmt.where(
            BacklinkPlacement.verification_status.in_(sorted(ATTENTION_STATUSES))
        )
    elif category == "verified":
        stmt = stmt.where(
            BacklinkPlacement.verification_status.in_(
                ["Link Found", "Nofollow", "Sponsored", "UGC"]
            )
        )
    elif category == "pending":
        stmt = stmt.where(
            BacklinkPlacement.verification_status.in_(
                [NEEDS_SOURCE_URL, PENDING_VERIFICATION]
            )
        )
    elif category == "missing_source":
        stmt = stmt.where(
            or_(
                BacklinkPlacement.source_page_url.is_(None),
                BacklinkPlacement.source_page_url == "",
            )
        )
    if q.strip():
        term = f"%{q.strip()}%"
        stmt = stmt.where(
            or_(
                BacklinkPlacement.target_url.ilike(term),
                BacklinkPlacement.source_page_url.ilike(term),
                BacklinkPlacement.expected_anchor_text.ilike(term),
                BacklinkPlacement.actual_anchor_text.ilike(term),
            )
        )
    return stmt


@router.get("/backlink-checker")
def backlink_checker_page(
    request: Request,
    db: Session = Depends(get_db),
    category: str = "",
    q: str = "",
    status: str = "",
    sort: str = "id",
    order: str = "asc",
):
    selected = project_arg(request)
    per_page = min(per_page_arg(request, 100), 200)
    page_no = page_arg(request)
    base_stmt = _placement_filters(
        select(BacklinkPlacement).where(BacklinkPlacement.is_active.is_(True)),
        project_id=selected,
        status=status,
        q=q,
        category=category,
    )
    count_stmt = _placement_filters(
        select(BacklinkPlacement.verification_status, func.count())
        .where(BacklinkPlacement.is_active.is_(True))
        .group_by(BacklinkPlacement.verification_status),
        project_id=selected,
        status=status,
        q=q,
        category=category,
    )
    counts = {
        "total": 0,
        "verified": 0,
        "missing": 0,
        "attention": 0,
        "pending": 0,
        "missing_source": 0,
    }
    for item_status, item_count in db.execute(count_stmt).all():
        item_count = int(item_count or 0)
        counts["total"] += item_count
        category_name = status_category(item_status)
        if category_name == "success":
            counts["verified"] += item_count
        if item_status == LINK_MISSING:
            counts["missing"] += item_count
        if category_name in {"problem", "attention", "inconclusive"} and item_status != LINK_MISSING:
            counts["attention"] += item_count
        if item_status in {NEEDS_SOURCE_URL, PENDING_VERIFICATION}:
            counts["pending"] += item_count
    missing_source_stmt = _placement_filters(
        select(func.count())
        .select_from(BacklinkPlacement)
        .where(
            BacklinkPlacement.is_active.is_(True),
            or_(
                BacklinkPlacement.source_page_url.is_(None),
                BacklinkPlacement.source_page_url == "",
            ),
        ),
        project_id=selected,
        status=status,
        q=q,
        category=category,
    )
    counts["missing_source"] = int(db.execute(missing_source_stmt).scalar_one() or 0)

    sort_key = sort if sort in {"id", "project", "target", "source", "anchor", "status", "checked"} else "id"
    ascending = order == "asc"
    stmt = base_stmt
    if sort_key == "project":
        stmt = stmt.join(Project, Project.id == BacklinkPlacement.project_id)
        sort_column = Project.name
    elif sort_key == "target":
        sort_column = BacklinkPlacement.target_url
    elif sort_key == "source":
        sort_column = BacklinkPlacement.source_page_url
    elif sort_key == "anchor":
        sort_column = BacklinkPlacement.expected_anchor_text
    elif sort_key == "status":
        sort_column = BacklinkPlacement.verification_status
    elif sort_key == "checked":
        sort_column = BacklinkPlacement.last_checked_at
    else:
        sort_column = BacklinkPlacement.id
    order_by = [sort_column.asc() if ascending else sort_column.desc()]
    if sort_key != "id":
        order_by.append(BacklinkPlacement.id.desc())
    total = counts["total"]
    pages = max(1, (total + per_page - 1) // per_page)
    page_no = min(max(1, page_no), pages)
    start = (page_no - 1) * per_page
    items = list(
        db.execute(stmt.order_by(*order_by).offset(start).limit(per_page)).scalars().all()
    )
    page = {
        "items": items,
        "total": total,
        "page": page_no,
        "per_page": per_page,
        "pages": pages,
        "has_prev": page_no > 1,
        "has_next": page_no < pages,
        "start": start + 1 if total else 0,
        "end": min(start + per_page, total),
    }
    runs_stmt = (
        select(BacklinkCheckRun)
        .where(BacklinkCheckRun.deleted_at.is_(None))
        .order_by(BacklinkCheckRun.created_at.desc())
        .limit(15)
    )
    if selected:
        runs_stmt = runs_stmt.where(BacklinkCheckRun.project_id == selected)
    runs = db.execute(runs_stmt).scalars().all()
    return render(
        request,
        "backlink_checker.html",
        {
            "page_title": "Backlink Checker",
            "active_project": db.get(Project, selected) if selected else None,
            "projects": active_projects(db),
            "page": page,
            "runs": runs,
            "counts": counts,
            "category": category,
            "status": status,
            "statuses": PLACEMENT_STATUSES,
            "q": q,
            "selected_project_id": selected,
            "sort": sort if sort in {"id", "project", "target", "source", "anchor", "status", "checked"} else "id",
            "order": "asc" if order == "asc" else "desc",
            "base_qs": urlencode({k: v for k, v in request.query_params.items() if k not in {"sort", "order", "page"}}),
        },
    )


@router.get("/backlink-checker/active-run")
def backlink_checker_active_run(
    db: Session = Depends(get_db), project_id: int | None = None
):
    stmt = (
        select(BacklinkCheckRun)
        .where(
            BacklinkCheckRun.deleted_at.is_(None),
            BacklinkCheckRun.status.in_(["pending", "running"]),
        )
        .order_by(BacklinkCheckRun.created_at.desc())
        .limit(1)
    )
    if project_id is not None:
        stmt = stmt.where(BacklinkCheckRun.project_id == project_id)
    run = db.execute(stmt).scalar_one_or_none()
    if run is None:
        return JSONResponse({"active": False})
    total = int(run.total_placements or 0)
    checked = int(run.checked_count or 0)
    pct = int((checked / total) * 100) if total else 0
    return JSONResponse(
        {
            "active": True,
            "id": run.id,
            "status": run.status,
            "label": run.label or "Backlink verification",
            "total": total,
            "checked": checked,
            "found": int(run.found_count or 0),
            "missing": int(run.missing_count or 0),
            "attention": int(run.attention_count or 0),
            "percent": pct,
            "url": f"/backlink-checker/runs/{run.id}",
        }
    )


@router.post("/backlink-checker/start")
def backlink_checker_start(
    request: Request,
    db: Session = Depends(get_db),
    project_id: int | None = Form(None),
    scope: str = Form("all"),
    anchor_mode: str = Form("strict"),
    check_target: str | None = Form("on"),
    label: str = Form(""),
):
    project = get_project(db, project_id) if project_id else None
    scope = scope if scope in CHECK_SCOPES else "all"
    anchor_mode = "relaxed" if anchor_mode == "relaxed" else "strict"
    placements = placements_for_scope(db, project.id if project else None, scope)
    placements = [p for p in placements if p.source_page_url or scope != "with_source"]
    if not placements:
        flash_error(
            request,
            "No placements matched this scope. Add source URLs or change the scope.",
        )
        return RedirectResponse("/backlink-checker", status_code=303)
    waiting = [p for p in placements if not p.source_page_url]
    run = BacklinkCheckRun(
        project_id=project.id if project else None,
        run_type="manual",
        status="pending",
        label=label.strip() or f"Backlink check ({len(placements)} placements)",
        scope=scope,
        anchor_match_mode=anchor_mode,
        total_placements=len(placements),
        pending_count=len(waiting),
        triggered_by="team",
    )
    db.add(run)
    db.commit()
    launch_backlink_run(
        run.id,
        [p.id for p in placements],
        anchor_mode=anchor_mode,
        check_target=(check_target == "on"),
    )
    if waiting:
        flash(
            request,
            f"{len(waiting)} placement(s) without a source URL will be marked "
            "Needs Source URL; they are never reported as missing backlinks.",
            "info",
        )
    flash_success(
        request, f"Backlink verification started for {len(placements)} placement(s)."
    )
    return RedirectResponse(f"/backlink-checker/runs/{run.id}", status_code=303)


@router.get("/backlink-checker/runs/{run_id}")
def backlink_run_detail(
    request: Request,
    run_id: int,
    db: Session = Depends(get_db),
    status_filter: str = "",
):
    run = db.get(BacklinkCheckRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Backlink run not found")
    from sqlalchemy import func

    status_counts_rows = db.execute(
        select(BacklinkCheckResult.status, func.count())
        .where(BacklinkCheckResult.run_id == run.id)
        .group_by(BacklinkCheckResult.status)
    ).all()
    status_counts = {status: count for status, count in status_counts_rows}
    status_counts["__total__"] = sum(status_counts.values())
    stmt = (
        select(BacklinkCheckResult)
        .where(BacklinkCheckResult.run_id == run.id)
        .order_by(BacklinkCheckResult.id)
    )
    if status_filter:
        stmt = stmt.where(BacklinkCheckResult.status == status_filter)
    page = paginate(db, stmt, page_arg(request), per_page_arg(request, 100))
    project = db.get(Project, run.project_id) if run.project_id else None
    return render(
        request,
        "backlink_run_detail.html",
        {
            "page_title": f"Backlink run #{run.id}",
            "active_project": project,
            "project": project,
            "run": run,
            "page": page,
            "status_filter": status_filter,
            "status_counts": status_counts,
            "duration": run_duration(run.started_at, run.completed_at),
            "progress": int(100 * run.checked_count / max(1, run.total_placements)),
        },
    )


@router.post("/backlink-checker/runs/{run_id}/cancel")
def backlink_cancel(request: Request, run_id: int, db: Session = Depends(get_db)):
    run = db.get(BacklinkCheckRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Backlink run not found")
    if cancel_run("backlink", run.id):
        flash_success(request, "Cancellation requested.")
    else:
        flash_error(request, "This run cannot be cancelled.")
    return RedirectResponse(f"/backlink-checker/runs/{run.id}", status_code=303)


@router.post("/backlink-checker/runs/{run_id}/delete")
def backlink_delete(request: Request, run_id: int, db: Session = Depends(get_db), next: str = Form("/backlink-checker")):
    run = db.get(BacklinkCheckRun, run_id)
    if run is None or run.deleted_at is not None:
        raise HTTPException(status_code=404, detail="Backlink run not found")
    if run.status in {"pending", "running"}:
        cancel_run("backlink", run.id)
    from ..trash import soft_delete_backlink_run

    soft_delete_backlink_run(db, run)
    flash_success(request, f"Backlink run #{run_id} moved to Trash.")
    target = "/history" if str(next or "").startswith("/history") else "/backlink-checker"
    return RedirectResponse(target, status_code=303)


@router.get("/backlink-checker/runs/{run_id}/export/{fmt}")
def backlink_export(run_id: int, fmt: str, db: Session = Depends(get_db)):
    report = build_report(db, "scan-run", run_type="backlink", run_id=run_id)
    filename = safe_filename(report.filename)
    if fmt == "xlsx":
        return StreamingResponse(
            io.BytesIO(xlsx_bytes(report)),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="{filename}.xlsx"'},
        )
    if fmt == "csv":
        return StreamingResponse(
            io.BytesIO(csv_bytes(report)),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}.csv"'},
        )
    raise HTTPException(status_code=404, detail="Unsupported export format")


@router.get("/placements")
def placements_list(
    request: Request,
    db: Session = Depends(get_db),
    category: str = "",
    status: str = "",
    q: str = "",
    sort: str = "updated",
    order: str = "desc",
):
    # Read the scope from the raw query string so the form's "All projects"
    # value ("all") works. FastAPI would reject it as an int parameter.
    selected = project_arg(request)
    sort_map = {
        "id": BacklinkPlacement.id,
        "project": BacklinkPlacement.project_id,
        "target": BacklinkPlacement.target_url,
        "source": BacklinkPlacement.source_page_url,
        "anchor": BacklinkPlacement.expected_anchor_text,
        "destination": BacklinkPlacement.target_url,
        "status": BacklinkPlacement.verification_status,
        "updated": BacklinkPlacement.updated_at,
    }
    sort_key = sort if sort in sort_map else "updated"
    sort_column = sort_map[sort_key]
    ascending = order == "asc"
    base_order = [sort_column.asc() if ascending else sort_column.desc()]
    if sort_key != "id":
        base_order.append(BacklinkPlacement.id.desc())
    stmt = _placement_filters(
        select(BacklinkPlacement).where(BacklinkPlacement.is_active.is_(True)),
        project_id=selected,
        status=status,
        q=q,
        category=category,
    ).order_by(*base_order)
    page = paginate(db, stmt, page_arg(request), per_page_arg(request, 100))
    names = {
        p.id: p.name
        for p in db.execute(select(Project)).scalars().all()
    }
    return render(
        request,
        "placements.html",
        {
            "page_title": "Backlink Placements",
            "active_project": db.get(Project, selected) if selected else None,
            "projects": active_projects(db),
            "page": page,
            "names": names,
            "category": category,
            "status": status,
            "statuses": PLACEMENT_STATUSES,
            "q": q,
            "sort": sort_key,
            "order": "asc" if ascending else "desc",
            "base_qs": urlencode({k: v for k, v in request.query_params.items() if k not in {"sort", "order", "page"}}),
            "selected_project_id": selected,
        },
    )


@router.get("/placements/{placement_id}")
def placement_detail(
    request: Request,
    placement_id: int,
    db: Session = Depends(get_db),
):
    placement = db.get(BacklinkPlacement, placement_id)
    if placement is None:
        raise HTTPException(status_code=404, detail="Placement not found")
    project = db.get(Project, placement.project_id)
    history = db.execute(
        select(BacklinkCheckResult)
        .where(BacklinkCheckResult.placement_id == placement.id)
        .order_by(BacklinkCheckResult.checked_at.desc())
        .limit(40)
    ).scalars().all()
    target = db.get(TargetPage, placement.target_page_id) if placement.target_page_id else None
    from ..constants import (
        ANCHOR_TYPES,
        ANCHOR_TYPE_LABELS,
        GSC_LINK_STATUSES,
        GSC_LINK_STATUS_LABELS,
        INDEX_STATUSES,
        INDEX_STATUS_LABELS,
    )
    from ..link_impact import classify_anchor, gate_summary

    impact = placement.impact_score
    return render(
        request,
        "placement_detail.html",
        {
            "page_title": f"Placement #{placement.id}",
            "active_project": project,
            "project": project,
            "placement": placement,
            "target": target,
            "history": history,
            "impact": impact,
            "gates": gate_summary(impact, placement) if impact else None,
            "anchor_type_default": (
                impact.anchor_type if impact else classify_anchor(placement)
            ),
            "anchor_types": ANCHOR_TYPES,
            "anchor_labels": ANCHOR_TYPE_LABELS,
            "index_statuses": INDEX_STATUSES,
            "index_labels": INDEX_STATUS_LABELS,
            "gsc_statuses": GSC_LINK_STATUSES,
            "gsc_labels": GSC_LINK_STATUS_LABELS,
        },
    )


@router.post("/placements/{placement_id}/edit")
def placement_edit(
    request: Request,
    placement_id: int,
    db: Session = Depends(get_db),
    source_page_url: str = Form(""),
    target_url: str = Form(""),
    expected_anchor_text: str = Form(""),
    expected_destination_url: str = Form(""),
    notes: str = Form(""),
    is_active: str | None = Form(None),
):
    placement = db.get(BacklinkPlacement, placement_id)
    if placement is None:
        raise HTTPException(status_code=404, detail="Placement not found")
    try:
        target = normalize_url(target_url) if target_url.strip() else placement.target_url
    except URLValidationError as exc:
        flash_error(request, f"Invalid target URL: {exc}")
        return RedirectResponse(f"/placements/{placement.id}", status_code=303)
    source = None
    if source_page_url.strip():
        try:
            source = normalize_url(source_page_url)
        except URLValidationError as exc:
            flash_error(request, f"Invalid source URL: {exc}")
            return RedirectResponse(f"/placements/{placement.id}", status_code=303)
    destination = None
    if expected_destination_url.strip():
        try:
            destination = normalize_url(expected_destination_url)
        except URLValidationError as exc:
            flash_error(request, f"Invalid expected destination: {exc}")
            return RedirectResponse(f"/placements/{placement.id}", status_code=303)

    placement.target_url = target
    placement.source_page_url = source
    placement.source_page_url_original = source_page_url.strip() or None
    placement.expected_anchor_text = expected_anchor_text.strip() or None
    placement.expected_destination_url = destination or target
    placement.notes = notes.strip() or None
    placement.is_active = is_active == "on"
    if source is None:
        placement.verification_status = NEEDS_SOURCE_URL
        placement.error_details = (
            "No source page URL was supplied; no backlink can be verified."
        )
    elif placement.verification_status == NEEDS_SOURCE_URL:
        placement.verification_status = PENDING_VERIFICATION
        placement.error_details = None
    db.commit()
    flash_success(request, "Placement updated.")
    return RedirectResponse(f"/placements/{placement.id}", status_code=303)


@router.post("/placements/{placement_id}/manual-verify")
def placement_manual_verify(
    request: Request,
    placement_id: int,
    db: Session = Depends(get_db),
    status: str = Form(...),
    note: str = Form(""),
):
    placement = db.get(BacklinkPlacement, placement_id)
    if placement is None:
        raise HTTPException(status_code=404, detail="Placement not found")
    allowed = {
        LINK_FOUND, NOFOLLOW, SPONSORED, UGC,
        LINK_MISSING, ANCHOR_TEXT_MISMATCH, WRONG_DESTINATION, WRONG_DESTINATION_UNRELATED,
        ACCESS_BLOCKED, VERIFICATION_INCONCLUSIVE, TIMEOUT, DNS_FAILURE, TLS_ERROR,
        CONNECTION_ERROR, SOURCE_PAGE_404, SOURCE_PAGE_410, SOURCE_PAGE_SERVER_ERROR,
        SOURCE_PAGE_REDIRECT, UNSUPPORTED_CONTENT, PARSING_ERROR, RESPONSE_TOO_LARGE,
        NEEDS_SOURCE_URL, PENDING_VERIFICATION, TARGET_PAGE_ERROR,
    }
    if status not in allowed:
        flash_error(request, "Invalid manual verification status.")
        return RedirectResponse(f"/placements/{placement_id}", status_code=303)
    previous = placement.verification_status
    placement.previous_verification_status = previous
    placement.verification_status = status
    placement.last_checked_at = utcnow()
    placement.error_details = (note.strip() or "Manually verified by admin.") + " [manual]"
    placement.change_type = "manual_override"
    if status in VERIFIED_STATUSES:
        placement.first_verified_at = placement.first_verified_at or placement.last_checked_at
        placement.last_verified_at = placement.last_checked_at
    db.commit()
    flash_success(request, f"Placement manually set to {status}.")
    return RedirectResponse(f"/placements/{placement_id}", status_code=303)


@router.post("/placements/{placement_id}/verify")
def placement_verify(
    request: Request,
    placement_id: int,
    db: Session = Depends(get_db),
    anchor_mode: str = Form("strict"),
):
    placement = db.get(BacklinkPlacement, placement_id)
    if placement is None:
        raise HTTPException(status_code=404, detail="Placement not found")
    run = BacklinkCheckRun(
        project_id=placement.project_id,
        run_type="single",
        status="pending",
        label=f"Verify placement #{placement.id}",
        scope="single",
        anchor_match_mode=anchor_mode,
        total_placements=1,
        triggered_by="team",
    )
    db.add(run)
    db.commit()
    launch_backlink_run(run.id, [placement.id], anchor_mode=anchor_mode)
    flash_success(request, "Verification started for this placement.")
    return RedirectResponse(f"/placements/{placement.id}", status_code=303)


@router.post("/placements/{placement_id}/delete")
def placement_delete(
    request: Request,
    placement_id: int,
    db: Session = Depends(get_db),
):
    placement = db.get(BacklinkPlacement, placement_id)
    if placement is None:
        raise HTTPException(status_code=404, detail="Placement not found")
    project_id = placement.project_id
    db.delete(placement)
    db.commit()
    flash_success(request, "Placement and its verification history deleted.")
    return RedirectResponse(f"/projects/{project_id}", status_code=303)


@router.get("/placements/export/{fmt}")
def placements_export(
    fmt: str,
    request: Request,
    db: Session = Depends(get_db),
    report_type: str = "placements",
):
    if report_type not in {"placements", "missing-backlinks"}:
        raise HTTPException(status_code=404, detail="Unknown report")
    report = build_report(db, report_type, project_id=project_arg(request))
    filename = safe_filename(report.filename)
    if fmt == "xlsx":
        return StreamingResponse(
            io.BytesIO(xlsx_bytes(report)),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="{filename}.xlsx"'},
        )
    if fmt == "csv":
        return StreamingResponse(
            io.BytesIO(csv_bytes(report)),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}.csv"'},
        )
    raise HTTPException(status_code=404, detail="Unsupported export format")
