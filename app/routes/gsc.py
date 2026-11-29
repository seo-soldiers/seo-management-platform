"""Google Search Console: property mapping and Search Analytics."""

from __future__ import annotations

from datetime import date, timedelta

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import gsc as gsc_api
from ..database import get_db
from ..dependencies import admin_user
from ..models import GscPerformanceRow, Project, TargetPage, User
from ..templating import render
from ._helpers import flash_error, flash_success, project_context

router = APIRouter()

PRESETS = {
    "24h": ("Last 24 hours", 2),
    "7d": ("Last 7 days", 7),
    "28d": ("Last 28 days", 28),
    "90d": ("Last 3 months", 90),
}


def _projects(db: Session) -> list[Project]:
    return list(
        db.execute(select(Project).where(Project.deleted_at.is_(None)).order_by(Project.name))
        .scalars()
        .all()
    )


def _resolve_dates(preset: str, start_date: str, end_date: str) -> tuple[str, str, str]:
    if preset in PRESETS:
        days = PRESETS[preset][1]
        end = date.today() - timedelta(days=1)
        start = end - timedelta(days=max(days - 1, 0))
        return preset, start.isoformat(), end.isoformat()
    preset = "custom"
    end = date.today() - timedelta(days=1)
    start = end - timedelta(days=27)
    return preset, (start_date or start.isoformat()).strip(), (end_date or end.isoformat()).strip()


def _target_urls(db: Session, project: Project) -> list[str]:
    return [
        row[0]
        for row in db.execute(
            select(TargetPage.url)
            .where(TargetPage.project_id == project.id, TargetPage.deleted_at.is_(None))
            .order_by(TargetPage.id)
        ).all()
        if row[0]
    ]


def _gsc_status(db: Session) -> dict:
    status = {
        "configured": gsc_api.is_configured(),
        "connected": bool(gsc_api.load_token(db)) if gsc_api.is_configured() else False,
        "sites": [],
        "error": None,
    }
    if status["connected"]:
        try:
            status["sites"] = gsc_api.list_sites(db)
        except Exception as exc:  # noqa: BLE001
            status["error"] = str(exc)
    return status


def _stored_stats(db: Session, project: Project | None) -> dict:
    if project is None:
        return {"rows": 0, "last_pulled_at": None, "last_date": None}
    from sqlalchemy import func
    row = db.execute(
        select(
            func.count(GscPerformanceRow.id),
            func.max(GscPerformanceRow.pulled_at),
            func.max(GscPerformanceRow.date),
        ).where(GscPerformanceRow.project_id == project.id)
    ).one()
    return {"rows": int(row[0] or 0), "last_pulled_at": row[1], "last_date": row[2]}


def _totals(rows: list[dict]) -> dict:
    clicks = sum(int(r.get("clicks", 0) or 0) for r in rows)
    impressions = sum(int(r.get("impressions", 0) or 0) for r in rows)
    ctr = (clicks / impressions) if impressions else 0
    # Weighted average position by impressions
    pos_weight = sum(float(r.get("position", 0) or 0) * int(r.get("impressions", 0) or 0) for r in rows)
    position = (pos_weight / impressions) if impressions else 0
    return {"clicks": clicks, "impressions": impressions, "ctr": ctr, "position": position}


@router.get("/gsc")
def gsc_page(
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
):
    ctx = project_context(request, db, admin, allow_all=False)
    projects = list(ctx.get("projects") or [])
    selected = ctx.get("active_project") or (projects[0] if projects else None)
    preset, start_date, end_date = _resolve_dates("28d", "", "")
    return render(
        request,
        "gsc.html",
        {
            "page_title": "Google Search Console",
            "projects": projects,
            "selected_project": selected,
            "active_project": selected,
            "gsc": _gsc_status(db),
            "preset": preset,
            "presets": PRESETS,
            "start_date": start_date,
            "end_date": end_date,
            "analytics_rows": [],
            "chart_rows": [],
            "totals": {"clicks": 0, "impressions": 0, "ctr": 0, "position": 0},
            "analytics_dimension": "query",
            "analytics_mode": "top",
            "target_urls": _target_urls(db, selected) if selected else [],
            "stored": _stored_stats(db, selected),
        },
    )


@router.post("/gsc/property")
def gsc_save_property(
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
    project_id: int = Form(...),
    gsc_property: str = Form(""),
):
    project = db.get(Project, project_id)
    if project is None or project.deleted_at is not None:
        flash_error(request, "Project not found.")
        return RedirectResponse("/gsc", status_code=303)
    project.gsc_property = gsc_property.strip() or None
    db.commit()
    flash_success(request, f"GSC property saved for {project.name}.")
    return RedirectResponse(f"/gsc?project_id={project.id}", status_code=303)


@router.get("/gsc/analytics")
def gsc_analytics_get(request: Request, project_id: int | None = None):
    target = "/gsc"
    if project_id is not None:
        target = f"/gsc?project_id={project_id}"
    return RedirectResponse(target, status_code=303)


@router.post("/gsc/analytics")
def gsc_analytics(
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
    project_id: int = Form(...),
    preset: str = Form("28d"),
    start_date: str = Form(""),
    end_date: str = Form(""),
    dimension: str = Form("query"),
    mode: str = Form("top"),
    row_limit: int = Form(25),
):
    project = db.get(Project, project_id)
    projects = _projects(db)
    if project is None or project.deleted_at is not None:
        flash_error(request, "Project not found.")
        return RedirectResponse("/gsc", status_code=303)
    if not project.gsc_property:
        flash_error(request, "Map a GSC property to this project first.")
        return RedirectResponse(f"/gsc?project_id={project.id}", status_code=303)

    preset, start_date, end_date = _resolve_dates(preset, start_date, end_date)
    if dimension not in {"page", "query", "country", "device"}:
        dimension = "query"
    if mode not in {"top", "targets"}:
        mode = "top"
    row_limit = max(1, min(int(row_limit or 25), 500))
    target_urls = _target_urls(db, project)
    page_urls = target_urls if mode == "targets" else None
    if mode == "targets" and not page_urls:
        flash_error(request, "This project has no target page URLs to query.")
        return RedirectResponse(f"/gsc?project_id={project.id}", status_code=303)

    analytics_rows = []
    chart_rows = []
    totals = {"clicks": 0, "impressions": 0, "ctr": 0, "position": 0}
    status = _gsc_status(db)
    try:
        analytics_rows = gsc_api.search_analytics(
            db,
            project.gsc_property,
            start_date,
            end_date,
            dimensions=[dimension],
            row_limit=row_limit,
            page_urls=page_urls,
        )
        # Date series for chart
        chart_rows = gsc_api.search_analytics(
            db,
            project.gsc_property,
            start_date,
            end_date,
            dimensions=["date"],
            row_limit=5000,
            page_urls=page_urls,
        )
        chart_rows = sorted(chart_rows, key=lambda r: (r.get("date") or r.get("keys", [""])[0]))
        totals = _totals(chart_rows) if chart_rows else _totals(analytics_rows)
        if analytics_rows:
            flash_success(request, f"Fetched {len(analytics_rows)} row(s) for {start_date} to {end_date}.")
        else:
            flash_success(request, "No Search Analytics data for the selected range/filters.")
    except Exception as exc:  # noqa: BLE001
        status["error"] = str(exc)
        flash_error(request, f"GSC Search Analytics failed: {exc}")

    return render(
        request,
        "gsc.html",
        {
            "page_title": "Google Search Console",
            "projects": projects,
            "selected_project": project,
            "active_project": project,
            "gsc": status,
            "preset": preset,
            "presets": PRESETS,
            "start_date": start_date,
            "end_date": end_date,
            "analytics_rows": analytics_rows,
            "chart_rows": chart_rows,
            "totals": totals,
            "analytics_dimension": dimension,
            "analytics_mode": mode,
            "target_urls": target_urls,
            "stored": _stored_stats(db, project),
        },
    )


@router.post("/gsc/sync")
def gsc_sync(
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
    project_id: int = Form(...),
    preset: str = Form("28d"),
    start_date: str = Form(""),
    end_date: str = Form(""),
    mode: str = Form("top"),
):
    project = db.get(Project, project_id)
    if project is None or project.deleted_at is not None:
        flash_error(request, "Project not found.")
        return RedirectResponse("/gsc", status_code=303)
    if not project.gsc_property:
        flash_error(request, "Map a GSC property to this project first.")
        return RedirectResponse(f"/gsc?project_id={project.id}", status_code=303)
    preset, start_date, end_date = _resolve_dates(preset, start_date, end_date)
    target_urls = _target_urls(db, project)
    page_urls = target_urls if mode == "targets" else None
    try:
        summary = gsc_api.sync_gsc_performance(
            db,
            project_id=project.id,
            property_url=project.gsc_property,
            start_date=start_date,
            end_date=end_date,
            dimensions=["query", "page", "country", "device"],
            page_urls=page_urls,
            data_state="final",
            refresh_days=3,
        )
        flash_success(
            request,
            f"Synced {summary['rows']} GSC row(s) across {summary['days']} day(s) ({summary['start_date']} to {summary['end_date']}).",
        )
    except Exception as exc:  # noqa: BLE001
        flash_error(request, f"GSC sync failed: {exc}")
    return RedirectResponse(f"/gsc?project_id={project.id}", status_code=303)
