"""Scan schedule management."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..database import get_db, utcnow
from ..models import Project, ScanSchedule
from ..scheduler import (
    _has_active_run,
    _launch_scheduled,
    compute_next_run,
    run_scheduler_once,
)
from ..templating import render
from ._helpers import (
    active_projects,
    flash_error,
    flash_success,
    get_project,
    page_arg,
    paginate,
    per_page_arg,
    project_arg,
    truthy,
)

router = APIRouter()

logger = logging.getLogger(__name__)

FREQUENCIES = {"daily", "weekly", "monthly", "manual"}
SCAN_TYPES = {"full", "http", "backlink", "crawl"}


def _parse_schedule_form(
    name: str,
    scan_type: str,
    frequency: str,
    time_of_day: str,
    weekday: int,
    day_of_month: int,
    timezone: str,
    retry_count: int,
    is_enabled: bool,
) -> dict:
    frequency = frequency if frequency in FREQUENCIES else "weekly"
    scan_type = scan_type if scan_type in SCAN_TYPES else "full"
    try:
        hour, minute = time_of_day.split(":", 1)
        if not (0 <= int(hour) <= 23 and 0 <= int(minute) <= 59):
            raise ValueError
        normalized_time = f"{int(hour):02d}:{int(minute):02d}"
    except (ValueError, AttributeError):
        normalized_time = "02:00"
    return {
        "name": name.strip()[:200],
        "scan_type": scan_type,
        "frequency": frequency,
        "time_of_day": normalized_time,
        "weekday": max(0, min(6, int(weekday))),
        "day_of_month": max(1, min(31, int(day_of_month))),
        "timezone": timezone.strip() or "Asia/Kolkata",
        "retry_count": max(0, min(5, int(retry_count))),
        "is_enabled": is_enabled,
    }


@router.get("/schedules")
def schedules_list(
    request: Request,
    db: Session = Depends(get_db),
):
    selected = project_arg(request)
    stmt = select(ScanSchedule).order_by(ScanSchedule.next_run_at, ScanSchedule.id)
    if selected:
        stmt = stmt.where(ScanSchedule.project_id == selected)
    page = paginate(db, stmt, page_arg(request), per_page_arg(request, 100))
    names = {p.id: p.name for p in db.execute(select(Project)).scalars().all()}
    return render(
        request,
        "schedules.html",
        {
            "page_title": "Scheduled Scans",
            "active_project": db.get(Project, selected) if selected else None,
            "page": page,
            "projects": active_projects(db),
            "names": names,
            "selected_project_id": selected,
        },
    )


@router.get("/schedules/new")
def schedule_new(request: Request, db: Session = Depends(get_db)):
    selected = project_arg(request)
    return render(
        request,
        "schedule_form.html",
        {
            "page_title": "New schedule",
            "schedule": None,
            "projects": active_projects(db),
            "selected_project_id": selected,
        },
    )


@router.post("/schedules/new")
def schedule_create(
    request: Request,
    db: Session = Depends(get_db),
    project_id: int = Form(...),
    name: str = Form(...),
    scan_type: str = Form("full"),
    frequency: str = Form("weekly"),
    time_of_day: str = Form("02:00"),
    weekday: int = Form(0),
    day_of_month: int = Form(1),
    timezone: str = Form("Asia/Kolkata"),
    retry_count: int = Form(1),
    is_enabled: str | None = Form("on"),
):
    project = get_project(db, project_id)
    values = _parse_schedule_form(
        name,
        scan_type,
        frequency,
        time_of_day,
        weekday,
        day_of_month,
        timezone,
        retry_count,
        truthy(is_enabled),
    )
    if not values["name"]:
        flash_error(request, "Schedule name is required.")
        return RedirectResponse(f"/schedules/new?project_id={project.id}", status_code=303)
    existing = db.execute(
        select(ScanSchedule).where(
            ScanSchedule.project_id == project.id,
            ScanSchedule.scan_type == values["scan_type"],
        )
    ).scalar_one_or_none()
    if existing:
        flash_error(
            request,
            f"This project already has a {values['scan_type']} schedule. "
            "Edit the existing schedule instead.",
        )
        return RedirectResponse(f"/schedules/{existing.id}/edit", status_code=303)
    schedule = ScanSchedule(project_id=project.id, **values)
    schedule.next_run_at = compute_next_run(schedule)
    db.add(schedule)
    db.commit()
    flash_success(request, "Schedule created.")
    return RedirectResponse("/schedules", status_code=303)


@router.get("/schedules/{schedule_id}/edit")
def schedule_edit_page(
    request: Request,
    schedule_id: int,
    db: Session = Depends(get_db),
):
    schedule = db.get(ScanSchedule, schedule_id)
    if schedule is None:
        raise HTTPException(status_code=404, detail="Schedule not found")
    return render(
        request,
        "schedule_form.html",
        {
            "page_title": f"Edit {schedule.name}",
            "schedule": schedule,
            "projects": active_projects(db),
            "selected_project_id": schedule.project_id,
        },
    )


@router.post("/schedules/{schedule_id}/edit")
def schedule_edit(
    request: Request,
    schedule_id: int,
    db: Session = Depends(get_db),
    project_id: int = Form(...),
    name: str = Form(...),
    scan_type: str = Form("full"),
    frequency: str = Form("weekly"),
    time_of_day: str = Form("02:00"),
    weekday: int = Form(0),
    day_of_month: int = Form(1),
    timezone: str = Form("Asia/Kolkata"),
    retry_count: int = Form(1),
    is_enabled: str | None = Form(None),
):
    schedule = db.get(ScanSchedule, schedule_id)
    if schedule is None:
        raise HTTPException(status_code=404, detail="Schedule not found")
    project = get_project(db, project_id)
    values = _parse_schedule_form(
        name,
        scan_type,
        frequency,
        time_of_day,
        weekday,
        day_of_month,
        timezone,
        retry_count,
        truthy(is_enabled),
    )
    conflict = db.execute(
        select(ScanSchedule).where(
            ScanSchedule.project_id == project.id,
            ScanSchedule.scan_type == values["scan_type"],
            ScanSchedule.id != schedule.id,
        )
    ).scalar_one_or_none()
    if conflict:
        flash_error(
            request,
            "Another schedule for this project already uses that scan type.",
        )
        return RedirectResponse(f"/schedules/{schedule.id}/edit", status_code=303)
    schedule.project_id = project.id
    for key, value in values.items():
        setattr(schedule, key, value)
    schedule.next_run_at = (
        compute_next_run(schedule) if schedule.is_enabled else None
    )
    db.commit()
    flash_success(request, "Schedule updated.")
    return RedirectResponse("/schedules", status_code=303)


@router.post("/schedules/{schedule_id}/toggle")
def schedule_toggle(
    request: Request,
    schedule_id: int,
    db: Session = Depends(get_db),
):
    schedule = db.get(ScanSchedule, schedule_id)
    if schedule is None:
        raise HTTPException(status_code=404, detail="Schedule not found")
    schedule.is_enabled = not schedule.is_enabled
    schedule.next_run_at = compute_next_run(schedule) if schedule.is_enabled else None
    db.commit()
    flash_success(
        request, f"Schedule {'enabled' if schedule.is_enabled else 'disabled'}."
    )
    return RedirectResponse("/schedules", status_code=303)


@router.post("/schedules/{schedule_id}/run")
def schedule_run_now(
    request: Request,
    schedule_id: int,
    db: Session = Depends(get_db),
):
    """Launch this schedule's scan immediately, without waiting for next_run_at."""
    schedule = db.get(ScanSchedule, schedule_id)
    if schedule is None:
        raise HTTPException(status_code=404, detail="Schedule not found")
    if _has_active_run(db, schedule):
        flash_error(
            request,
            "An active run already exists for this project. Wait for it to finish.",
        )
        return RedirectResponse("/schedules", status_code=303)
    scan_type = schedule.scan_type
    try:
        result = _launch_scheduled(db, schedule)
    except Exception as exc:  # noqa: BLE001 - surface queue/config errors to the user
        db.rollback()
        logger.exception("Failed to run schedule %s now", schedule.id)
        flash_error(request, f"Could not start the scan: {type(exc).__name__}: {exc}")
        return RedirectResponse("/schedules", status_code=303)

    schedule = db.get(ScanSchedule, schedule_id)
    if schedule is not None:
        schedule.last_run_at = utcnow()
        if schedule.is_enabled and schedule.frequency != "manual":
            schedule.next_run_at = compute_next_run(schedule)
        db.commit()

    if result.get("status") != "launched":
        flash_error(
            request,
            f"Nothing started: {result.get('reason', 'unknown reason')}.",
        )
        return RedirectResponse("/schedules", status_code=303)

    flash_success(request, f"{scan_type.title()} scan started.")
    if result.get("crawl_run_id"):
        return RedirectResponse(
            f"/crawler/runs/{result['crawl_run_id']}", status_code=303
        )
    if result.get("http_run_id"):
        return RedirectResponse(
            f"/http-checker/runs/{result['http_run_id']}", status_code=303
        )
    if result.get("backlink_run_id"):
        return RedirectResponse(
            f"/backlink-checker/runs/{result['backlink_run_id']}", status_code=303
        )
    return RedirectResponse("/history", status_code=303)


@router.post("/schedules/{schedule_id}/delete")
def schedule_delete(
    request: Request,
    schedule_id: int,
    db: Session = Depends(get_db),
):
    schedule = db.get(ScanSchedule, schedule_id)
    if schedule is None:
        raise HTTPException(status_code=404, detail="Schedule not found")
    db.delete(schedule)
    db.commit()
    flash_success(request, "Schedule deleted. Existing scan runs are preserved.")
    return RedirectResponse("/schedules", status_code=303)


@router.post("/schedules/run-due")
def schedules_run_due(request: Request):
    results = run_scheduler_once()
    launched = sum(1 for r in results if r.get("status") == "launched")
    skipped = sum(1 for r in results if r.get("status") == "skipped")
    errors = sum(1 for r in results if r.get("status") == "error")
    flash_success(
        request,
        f"Scheduler check finished: {launched} launched, {skipped} skipped, "
        f"{errors} error(s).",
    )
    return RedirectResponse("/schedules", status_code=303)
