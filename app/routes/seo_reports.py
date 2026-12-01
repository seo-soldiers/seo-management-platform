"""Separate SEO Report module - independent from Backlink projects."""

from __future__ import annotations

import asyncio
import io
import threading
import uuid
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlsplit

import httpx

from fastapi import APIRouter, BackgroundTasks, Depends, Form, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse, StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..crawler import _safe_xml_entries, load_robots
from ..security import safe_fetch
from ..url_utils import host_in_scope
from ..database import SessionLocal, get_db
from ..dependencies import admin_user
import json

from ..exporter import ReportData, csv_bytes, safe_filename, xlsx_bytes
from ..services import weekly_report as weekly_report_service
from ..models import SeoReportDabl, SeoReportImpression, SeoReportPage, SeoReportProject, SeoReportRankingTarget, SeoReportRankingUpdate, SeoReportTeamMember, SeoReportTeamMemberLeave, SeoReportWeeklyReport, User
from ..templating import render
from ..url_utils import URLValidationError, normalize_url
from ._helpers import flash_error, flash_success

router = APIRouter()


def _parse_date(value: str | None) -> date | None:
    raw = (value or "").strip()
    if not raw:
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError:
        return None


def _team_member_options(db: Session) -> list[SeoReportTeamMember]:
    return list(db.execute(select(SeoReportTeamMember).order_by(SeoReportTeamMember.name)).scalars().all())


@router.get("/seo-reports")
def seo_reports_index(
    request: Request,
    db: Session = Depends(get_db),
    _admin: User = Depends(admin_user),
):
    projects = list(
        db.execute(select(SeoReportProject).order_by(SeoReportProject.created_at.desc())).scalars().all()
    )
    return render(
        request,
        "seo_reports/projects.html",
        {
            "page_title": "SEO Report Module",
            "seo_projects": projects,
            "team_members": _team_member_options(db),
        },
    )


@router.get("/seo-reports/overview")
def seo_reports_overview(
    request: Request,
    db: Session = Depends(get_db),
    _admin: User = Depends(admin_user),
    demo: str = "",
    project_id: int | None = None,
):
    projects = list(
        db.execute(select(SeoReportProject).order_by(SeoReportProject.name.asc())).scalars().all()
    )

    # Latest ranking update per target
    latest_rank_sq = (
        select(
            SeoReportRankingUpdate.target_id.label("target_id"),
            func.max(SeoReportRankingUpdate.checked_date).label("max_date"),
        )
        .group_by(SeoReportRankingUpdate.target_id)
        .subquery()
    )
    latest_updates = {
        r.target_id: r
        for r in db.execute(
            select(SeoReportRankingUpdate).join(
                latest_rank_sq,
                (SeoReportRankingUpdate.target_id == latest_rank_sq.c.target_id)
                & (SeoReportRankingUpdate.checked_date == latest_rank_sq.c.max_date),
            )
        )
        .scalars()
        .all()
    }

    targets = list(db.execute(select(SeoReportRankingTarget)).scalars().all())
    targets_by_project: dict[int, list[SeoReportRankingTarget]] = {}
    for t in targets:
        targets_by_project.setdefault(t.project_id, []).append(t)

    # Latest DABL per project
    latest_dabl_sq = (
        select(
            SeoReportDabl.project_id.label("project_id"),
            func.max(SeoReportDabl.date).label("max_date"),
        )
        .group_by(SeoReportDabl.project_id)
        .subquery()
    )
    latest_dabl = {
        r.project_id: r
        for r in db.execute(
            select(SeoReportDabl).join(
                latest_dabl_sq,
                (SeoReportDabl.project_id == latest_dabl_sq.c.project_id)
                & (SeoReportDabl.date == latest_dabl_sq.c.max_date),
            )
        )
        .scalars()
        .all()
    }

    rows = []
    totals = {"total": 0, "ranking": 0, "not_ranking": 0}
    for i, p in enumerate(projects, start=1):
        pts = targets_by_project.get(p.id, [])
        total_primary = len(pts)
        ranking = 0
        for t in pts:
            lu = latest_updates.get(t.id)
            pos = lu.position if lu else None
            status = (lu.status if lu else "not_ranking") or "not_ranking"
            is_ranked = bool(pos is not None and int(pos) > 0 and status != "not_ranking")
            if is_ranked:
                ranking += 1
        not_ranking = total_primary - ranking
        ranking_percent = (ranking / total_primary * 100) if total_primary else 0.0
        dabl = latest_dabl.get(p.id)
        rows.append(
            {
                "sno": i,
                "project": p,
                "team_member": p.team_member.name if p.team_member else "",
                "total_primary": total_primary,
                "ranking": ranking,
                "not_ranking": not_ranking,
                "ranking_percent": ranking_percent,
                "da": dabl.domain_authority if dabl and dabl.domain_authority is not None else None,
                "backlinks": dabl.backlinks if dabl else None,
                "ref_domains": dabl.referring_domains if dabl else None,
                "da_date": dabl.date if dabl else None,
            }
        )
        totals["total"] += total_primary
        totals["ranking"] += ranking
        totals["not_ranking"] += not_ranking

    totals["ranking_percent"] = (totals["ranking"] / totals["total"] * 100) if totals["total"] else 0.0
    totals["not_ranking_percent"] = (100 - totals["ranking_percent"]) if totals["total"] else 0.0

    force_demo = str(demo).strip() == "1"
    show_demo = force_demo or (not rows)
    if show_demo:
        sample = [
            ("Freshora Digital Technologies", "Joyel", "active", 104, 64, 47, "5.3k", 568),
            ("KV Cleaning Group", "Midhun", "active", 59, 47, 47, "292k", 670),
            ("Wellspring Talent Solutions", "Ragavi", "active", 39, 29, 45, "298k", 704),
            ("Trichy Web Development", "Vijayalakshmi", "active", 24, 24, 34, "3.2k", 400),
            ("Trichy Digital Marketing", "Joyel", "active", 22, 20, 33, "270k", 129),
            ("Madurai Meenakshi Travels", "Vijayalakshmi", "active", 34, 27, 32, "298k", 463),
        ]
        rows = []
        totals = {"total": 0, "ranking": 0, "not_ranking": 0}
        for i, (name, tm, status, total_primary, ranking, da, backlinks, ref_domains) in enumerate(sample, start=1):
            not_ranking = max(0, total_primary - ranking)
            ranking_percent = (ranking / total_primary * 100) if total_primary else 0.0
            rows.append({
                "sno": i,
                "project": type("P", (), {"id": i, "name": name, "website_url": "", "status": status})(),
                "team_member": tm,
                "total_primary": total_primary,
                "ranking": ranking,
                "not_ranking": not_ranking,
                "ranking_percent": ranking_percent,
                "da": da,
                "backlinks": backlinks,
                "ref_domains": str(ref_domains),
                "da_date": date.today(),
            })
            totals["total"] += total_primary
            totals["ranking"] += ranking
            totals["not_ranking"] += not_ranking
        totals["ranking_percent"] = (totals["ranking"] / totals["total"] * 100) if totals["total"] else 0.0
        totals["not_ranking_percent"] = (100 - totals["ranking_percent"]) if totals["total"] else 0.0

    all_projects = projects
    selected_project_id = project_id
    if selected_project_id:
        rows = [r for r in rows if getattr(r.get("project"), "id", None) == selected_project_id]
        totals = {"total": 0, "ranking": 0, "not_ranking": 0}
        for r in rows:
            totals["total"] += r.get("total_primary", 0)
            totals["ranking"] += r.get("ranking", 0)
            totals["not_ranking"] += r.get("not_ranking", 0)
        totals["ranking_percent"] = (totals["ranking"] / totals["total"] * 100) if totals["total"] else 0.0
        totals["not_ranking_percent"] = (100 - totals["ranking_percent"]) if totals["total"] else 0.0

    def _num(v):
        if v is None:
            return None
        s = str(v).strip().lower().replace(",", "")
        try:
            if s.endswith("k"):
                return float(s[:-1]) * 1000
            if s.endswith("m"):
                return float(s[:-1]) * 1000000
            return float(s)
        except Exception:
            return None

    chart = {
        "labels": [r["project"].name for r in rows],
        "ranking": [r["ranking"] for r in rows],
        "not_ranking": [r["not_ranking"] for r in rows],
        "ranking_percent": [round(r["ranking_percent"], 1) for r in rows],
        "da": [r["da"] for r in rows],
        "backlinks": [_num(r["backlinks"]) for r in rows],
        "ref_domains": [_num(r["ref_domains"]) for r in rows],
    }
    return render(
        request,
        "seo_reports/overview.html",
        {
            "page_title": "SEO Overview",
            "rows": rows,
            "totals": totals,
            "chart": chart,
            "all_projects": all_projects,
            "selected_project_id": selected_project_id,
            "is_demo": show_demo and not any(hasattr(r.get("project"), "__table__") for r in rows),
        },
    )


def _norm_serp_url(u: str | None) -> str:
    if not u:
        return ""
    try:
        raw = str(u).strip()
        if not raw:
            return ""
        if "://" not in raw:
            raw = "https://" + raw
        p = urlsplit(raw)
        host = (p.hostname or "").lower()
        if host.startswith("www."):
            host = host[4:]
        path = (p.path or "/").rstrip("/") or "/"
        return f"{host}{path}".lower()
    except Exception:
        return str(u or "").strip().lower().rstrip("/")



@router.get("/seo-reports/projects/new")
def seo_report_project_new(
    _request: Request,
    _admin: User = Depends(admin_user),
):
    return RedirectResponse("/seo-reports", status_code=303)


@router.post("/seo-reports/projects/new")
def seo_report_project_create(
    request: Request,
    db: Session = Depends(get_db),
    _admin: User = Depends(admin_user),
    name: str = Form(""),
    website_url: str = Form(""),
    status: str = Form("active"),
    team_member_id: str = Form(""),
    start_date: str = Form(""),
    end_date: str = Form(""),
):
    name = name.strip()
    if not name:
        flash_error(request, "Project name is required.")
        return RedirectResponse("/seo-reports/projects/new", status_code=303)

    normalized_website = None
    if website_url.strip():
        try:
            normalized_website = normalize_url(website_url)
        except URLValidationError as exc:
            flash_error(request, f"Invalid website URL: {exc}")
            return RedirectResponse("/seo-reports/projects/new", status_code=303)

    parsed_start = _parse_date(start_date)
    parsed_end = _parse_date(end_date)
    if start_date.strip() and parsed_start is None:
        flash_error(request, "Start date is invalid. Please use a valid date.")
        return RedirectResponse("/seo-reports/projects/new", status_code=303)
    if end_date.strip() and parsed_end is None:
        flash_error(request, "End date is invalid. Please use a valid date.")
        return RedirectResponse("/seo-reports/projects/new", status_code=303)
    if parsed_start and parsed_end and parsed_end < parsed_start:
        flash_error(request, "End date cannot be earlier than start date.")
        return RedirectResponse("/seo-reports/projects/new", status_code=303)

    member_id: int | None = None
    raw_member = (team_member_id or "").strip()
    if raw_member:
        try:
            member_id = int(raw_member)
        except Exception:
            member_id = None
    member = db.get(SeoReportTeamMember, member_id) if member_id else None
    project = SeoReportProject(
        name=name,
        website_url=normalized_website,
        status="archived" if (status or "").strip().lower() == "archived" else "active",
        team_member_id=member.id if member else None,
        start_date=parsed_start,
        end_date=parsed_end,
    )
    db.add(project)
    db.commit()
    flash_success(request, f'Project "{project.name}" created.')
    return RedirectResponse("/seo-reports", status_code=303)


@router.get("/seo-reports/projects/{project_id}/edit")
def seo_report_project_edit_page(
    request: Request,
    project_id: int,
    db: Session = Depends(get_db),
    _admin: User = Depends(admin_user),
):
    project = db.get(SeoReportProject, project_id)
    if project is None:
        flash_error(request, "SEO report project not found.")
        return RedirectResponse("/seo-reports", status_code=303)
    return render(
        request,
        "seo_reports/project_form.html",
        {
            "page_title": f"Edit {project.name}",
            "project": project,
            "team_members": _team_member_options(db),
        },
    )


@router.post("/seo-reports/projects/{project_id}/edit")
def seo_report_project_edit(
    request: Request,
    project_id: int,
    db: Session = Depends(get_db),
    _admin: User = Depends(admin_user),
    name: str = Form(""),
    website_url: str = Form(""),
    status: str = Form("active"),
    team_member_id: str = Form(""),
    start_date: str = Form(""),
    end_date: str = Form(""),
):
    project = db.get(SeoReportProject, project_id)
    if project is None:
        flash_error(request, "SEO report project not found.")
        return RedirectResponse("/seo-reports", status_code=303)

    name = name.strip()
    if not name:
        flash_error(request, "Project name is required.")
        return RedirectResponse(f"/seo-reports/projects/{project.id}/edit", status_code=303)

    if website_url.strip():
        try:
            project.website_url = normalize_url(website_url)
        except URLValidationError as exc:
            flash_error(request, f"Invalid website URL: {exc}")
            return RedirectResponse(f"/seo-reports/projects/{project.id}/edit", status_code=303)
    else:
        project.website_url = None

    parsed_start = _parse_date(start_date)
    parsed_end = _parse_date(end_date)
    if start_date.strip() and parsed_start is None:
        flash_error(request, "Start date is invalid. Please use a valid date.")
        return RedirectResponse(f"/seo-reports/projects/{project.id}/edit", status_code=303)
    if end_date.strip() and parsed_end is None:
        flash_error(request, "End date is invalid. Please use a valid date.")
        return RedirectResponse(f"/seo-reports/projects/{project.id}/edit", status_code=303)
    if parsed_start and parsed_end and parsed_end < parsed_start:
        flash_error(request, "End date cannot be earlier than start date.")
        return RedirectResponse(f"/seo-reports/projects/{project.id}/edit", status_code=303)

    member_id: int | None = None
    raw_member = (team_member_id or "").strip()
    if raw_member:
        try:
            member_id = int(raw_member)
        except Exception:
            member_id = None
    member = db.get(SeoReportTeamMember, member_id) if member_id else None
    project.name = name
    project.status = "archived" if (status or "").strip().lower() == "archived" else "active"
    project.team_member_id = member.id if member else None
    project.start_date = parsed_start
    project.end_date = parsed_end
    db.commit()
    flash_success(request, "Project updated.")
    return RedirectResponse("/seo-reports", status_code=303)


@router.post("/seo-reports/projects/{project_id}/delete")
def seo_report_project_delete(
    request: Request,
    project_id: int,
    db: Session = Depends(get_db),
    _admin: User = Depends(admin_user),
):
    project = db.get(SeoReportProject, project_id)
    if project is None:
        flash_error(request, "SEO report project not found.")
        return RedirectResponse("/seo-reports", status_code=303)
    name = project.name
    db.delete(project)
    db.commit()
    flash_success(request, f"Project “{name}” deleted.")
    return RedirectResponse("/seo-reports", status_code=303)


def _leave_start(lv: SeoReportTeamMemberLeave):
    return lv.start_date or lv.date

def _leave_end(lv: SeoReportTeamMemberLeave):
    return lv.end_date or lv.start_date or lv.date

def _leave_days(lv: SeoReportTeamMemberLeave) -> float:
    try:
        d = float(lv.duration_days if lv.duration_days is not None else 1.0)
    except Exception:
        d = 1.0
    return d if d > 0 else 0.0

def _member_effective_status(member: SeoReportTeamMember, leaves: list[SeoReportTeamMemberLeave], today: date | None = None) -> tuple[str, SeoReportTeamMemberLeave | None]:
    today = today or date.today()
    active_leave = None
    for lv in leaves:
        s = _leave_start(lv)
        e = _leave_end(lv)
        if s and e and s <= today <= e and (lv.leave_type or "").lower() not in {"active"}:
            active_leave = lv
            break
    if active_leave:
        return (active_leave.leave_type or "leave").lower(), active_leave
    return "active", None

def _team_member_rows(db: Session):
    members = list(db.execute(select(SeoReportTeamMember).order_by(SeoReportTeamMember.name)).scalars().all())
    counts = dict(
        db.execute(
            select(SeoReportProject.team_member_id, func.count(SeoReportProject.id))
            .where(SeoReportProject.team_member_id.is_not(None))
            .group_by(SeoReportProject.team_member_id)
        ).all()
    )
    leaves = list(db.execute(select(SeoReportTeamMemberLeave)).scalars().all())
    leave_by_member: dict[int, list[SeoReportTeamMemberLeave]] = {}
    for lv in leaves:
        leave_by_member.setdefault(lv.team_member_id, []).append(lv)
    rows = []
    today = date.today()
    for m in members:
        m_leaves = sorted(leave_by_member.get(m.id, []), key=lambda x: (_leave_start(x) or date.min), reverse=True)
        leave_days = sum(_leave_days(lv) for lv in m_leaves if (lv.leave_type or '').lower() in {'planned','sick','absent','leave'})
        other_days = sum(_leave_days(lv) for lv in m_leaves if (lv.leave_type or '').lower() not in {'planned','sick','absent','leave'})
        effective_status, active_leave = _member_effective_status(m, m_leaves, today=today)
        rows.append({
            "member": m,
            "project_count": int(counts.get(m.id, 0)),
            "leave_count": round(leave_days, 2),
            "other_count": round(other_days, 2),
            "leave_records": len(m_leaves),
            "effective_status": effective_status,
            "active_leave": active_leave,
        })
    return rows


@router.get("/seo-reports/team-members")
def seo_report_team_members(
    request: Request,
    db: Session = Depends(get_db),
    _admin: User = Depends(admin_user),
):
    return render(
        request,
        "seo_reports/team_members.html",
        {
            "page_title": "Team Members",
            "member_rows": _team_member_rows(db),
        },
    )


@router.get("/seo-reports/team-members/new")
def seo_report_team_member_new(_request: Request, _admin: User = Depends(admin_user)):
    return RedirectResponse("/seo-reports/team-members", status_code=303)


@router.post("/seo-reports/team-members/new")
def seo_report_team_member_create(
    request: Request,
    db: Session = Depends(get_db),
    _admin: User = Depends(admin_user),
    name: str = Form(""),
    status: str = Form("active"),
    leave_date: str = Form(""),
):
    name = name.strip()
    if not name:
        flash_error(request, "Name is required.")
        return RedirectResponse("/seo-reports/team-members", status_code=303)
    existing = db.execute(
        select(SeoReportTeamMember).where(SeoReportTeamMember.name.ilike(name))
    ).scalar_one_or_none()
    if existing:
        flash_error(request, "A team member with that name already exists.")
        return RedirectResponse("/seo-reports/team-members", status_code=303)
    status = (status or "active").strip().lower()
    if not status:
        status = "active"
    status = status[:20]
    ld = None
    if leave_date and leave_date.strip():
        try: ld = date.fromisoformat(leave_date.strip())
        except Exception: ld = None
    db.add(SeoReportTeamMember(name=name, status=status, leave_date=ld))
    db.commit()
    flash_success(request, f"Team member “{name}” added.")
    return RedirectResponse("/seo-reports/team-members", status_code=303)


@router.post("/seo-reports/team-members/{member_id}/edit")
def seo_report_team_member_edit(
    request: Request,
    member_id: int,
    db: Session = Depends(get_db),
    _admin: User = Depends(admin_user),
    name: str = Form(""),
    status: str = Form("active"),
    leave_date: str = Form(""),
):
    member = db.get(SeoReportTeamMember, member_id)
    if member is None:
        flash_error(request, "Team member not found.")
        return RedirectResponse("/seo-reports/team-members", status_code=303)
    name = name.strip()
    if not name:
        flash_error(request, "Name is required.")
        return RedirectResponse("/seo-reports/team-members", status_code=303)
    existing = db.execute(
        select(SeoReportTeamMember).where(
            SeoReportTeamMember.name.ilike(name),
            SeoReportTeamMember.id != member.id,
        )
    ).scalar_one_or_none()
    if existing:
        flash_error(request, "A team member with that name already exists.")
        return RedirectResponse("/seo-reports/team-members", status_code=303)
    status = (status or "active").strip().lower()
    if not status:
        status = "active"
    status = status[:20]
    ld = None
    if leave_date and leave_date.strip():
        try: ld = date.fromisoformat(leave_date.strip())
        except Exception: ld = None
    member.name = name
    member.status = status
    member.leave_date = ld
    db.commit()
    flash_success(request, "Team member updated.")
    return RedirectResponse("/seo-reports/team-members", status_code=303)


@router.post("/seo-reports/team-members/{member_id}/delete")
def seo_report_team_member_delete(
    request: Request,
    member_id: int,
    db: Session = Depends(get_db),
    _admin: User = Depends(admin_user),
):
    member = db.get(SeoReportTeamMember, member_id)
    if member is None:
        flash_error(request, "Team member not found.")
        return RedirectResponse("/seo-reports/team-members", status_code=303)
    name = member.name
    db.delete(member)
    db.commit()
    flash_success(request, f"Team member “{name}” deleted.")
    return RedirectResponse("/seo-reports/team-members", status_code=303)


def _parse_duration_days(value: str, unit: str) -> float:
    try:
        v = float((value or "1").strip())
    except Exception:
        v = 1.0
    if v <= 0:
        v = 1.0
    unit = (unit or "days").strip().lower()
    if unit == "hours":
        return round(v / 8.0, 4)  # 8-hour workday
    return round(v, 4)

@router.post("/seo-reports/team-members/leave")
def seo_report_team_member_leave(
    request: Request,
    db: Session = Depends(get_db),
    _admin: User = Depends(admin_user),
    member_id: int = Form(...),
    leave_id: str = Form(""),
    leave_date: str = Form(""),
    start_date: str = Form(""),
    end_date: str = Form(""),
    leave_type: str = Form("planned"),
    status_type: str = Form(""),
    custom_status: str = Form(""),
    reason: str = Form(""),
    duration_value: str = Form("1"),
    duration_unit: str = Form("days"),
):
    member = db.get(SeoReportTeamMember, member_id)
    if member is None:
        flash_error(request, "Team member not found.")
        return RedirectResponse("/seo-reports/team-members", status_code=303)
    # compat: old form fields
    lt = (leave_type or status_type or "leave").strip().lower()
    if lt == "custom":
        lt = (custom_status or "other").strip().lower() or "other"
    if lt == "leave":
        lt = "planned"
    if lt not in {"planned","sick","half_day","absent","other","active"}:
        lt = lt[:40] or "planned"
    reason_txt = (reason or "").strip() or None
    if lt == "other" and not reason_txt:
        flash_error(request, "Reason/Notes is required for Other type.")
        ref = request.headers.get("referer", "/seo-reports/team-members")
        return RedirectResponse(ref, status_code=303)
    sd = _parse_date(start_date) or _parse_date(leave_date)
    ed = _parse_date(end_date) or sd
    if sd and ed and ed < sd:
        sd, ed = ed, sd
    dur = _parse_duration_days(duration_value, duration_unit)
    if lt == "half_day" and (duration_value or "").strip() in ("", "1") and (duration_unit or "days") == "days":
        dur = 0.5
    if sd is None:
        flash_error(request, "Start date is required.")
        ref = request.headers.get("referer", "/seo-reports/team-members")
        return RedirectResponse(ref, status_code=303)
    ed = ed or sd
    # compute default duration for multi-day planned range if user left default 1
    if sd != ed and (duration_value or "").strip() in ("", "1") and duration_unit == "days" and lt in {"planned","absent"}:
        dur = float((ed - sd).days + 1)
    lid = int(leave_id) if (leave_id or "").strip().isdigit() else None
    lv = db.get(SeoReportTeamMemberLeave, lid) if lid else None
    if lv and lv.team_member_id != member.id:
        lv = None
    if lv is None:
        lv = SeoReportTeamMemberLeave(team_member_id=member.id)
        db.add(lv)
    lv.date = sd  # compat
    lv.start_date = sd
    lv.end_date = ed
    lv.leave_type = lt
    lv.reason = reason_txt
    lv.duration_days = dur
    # update member snapshot for compat, but effective status is computed from leave records
    today = date.today()
    effective, _ = _member_effective_status(member, [lv] + list(db.execute(select(SeoReportTeamMemberLeave).where(SeoReportTeamMemberLeave.team_member_id==member.id, SeoReportTeamMemberLeave.id!=lv.id if lv.id else True)).scalars().all()), today=today)
    member.status = "leave" if effective != "active" else "active"
    member.leave_date = sd if effective != "active" else None
    db.commit()
    flash_success(request, f"Leave record saved for {member.name}.")
    ref = request.headers.get("referer", "")
    if "/seo-reports/team-members/leaves" in ref and f"/seo-reports/team-members/{member.id}/leaves" not in ref:
        return RedirectResponse("/seo-reports/team-members/leaves", status_code=303)
    if f"/seo-reports/team-members/{member.id}/leaves" in ref:
        return RedirectResponse(f"/seo-reports/team-members/{member.id}/leaves", status_code=303)
    return RedirectResponse("/seo-reports/team-members", status_code=303)


def _team_members_report(db: Session) -> ReportData:
    rows = _team_member_rows(db)
    report = ReportData(
        report_type="seo-report-team-members",
        title="SEO Report Team Members",
        generated_at=datetime.now(timezone.utc),
        filename="seo-report-team-members",
        summary=[
            ("Total team members", str(len(rows))),
            ("Total assigned projects", str(sum(r["project_count"] for r in rows))),
            ("Total leave days", str(round(sum(r["leave_count"] for r in rows), 2))),
        ],
        headers=["Name", "Current Status", "Leave Days", "Assigned Projects", "Created"],
        notes=["SEO Report module team members."],
    )
    for r in rows:
        m = r["member"]
        st = (r.get("effective_status") or m.status or "active").replace('_', ' ').title()
        report.rows.append([
            m.name,
            st,
            str(r.get("leave_count", 0)),
            r["project_count"],
            m.created_at.strftime("%Y-%m-%d %H:%M UTC") if m.created_at else "",
        ])
    return report


@router.get("/seo-reports/team-members/export")
def seo_report_team_members_export(
    request: Request,
    fmt: str = "csv",
    db: Session = Depends(get_db),
    _admin: User = Depends(admin_user),
):
    fmt = (fmt or "csv").lower().strip()
    if fmt not in {"xlsx", "csv"}:
        flash_error(request, "Unsupported export format.")
        return RedirectResponse("/seo-reports/team-members", status_code=303)
    report = _team_members_report(db)
    filename = safe_filename(report.filename)
    if fmt == "xlsx":
        return StreamingResponse(
            io.BytesIO(xlsx_bytes(report)),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="{filename}.xlsx"'},
        )
    return StreamingResponse(
        io.BytesIO(csv_bytes(report)),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}.csv"'},
    )


@router.post("/seo-reports/projects/{project_id}/pages/delete")
def seo_report_project_pages_delete(
    request: Request,
    project_id: int,
    db: Session = Depends(get_db),
    _admin: User = Depends(admin_user),
    page_ids: list[int] = Form(default=[]),
):
    project = db.get(SeoReportProject, project_id)
    if project is None:
        flash_error(request, "SEO report project not found.")
        return RedirectResponse("/seo-reports", status_code=303)
    ids = [int(i) for i in (page_ids or []) if str(i).strip()]
    if not ids:
        flash_error(request, "Select at least one page to delete.")
        return RedirectResponse(f"/seo-reports/projects/{project.id}/pages", status_code=303)
    rows = list(
        db.execute(
            select(SeoReportPage).where(
                SeoReportPage.project_id == project.id,
                SeoReportPage.id.in_(ids),
            )
        ).scalars().all()
    )
    for row in rows:
        db.delete(row)
    db.commit()
    flash_success(request, f"Deleted {len(rows)} selected page(s).")
    return RedirectResponse(f"/seo-reports/projects/{project.id}/pages", status_code=303)


def _seo_reports_report(db: Session) -> ReportData:
    projects = list(
        db.execute(select(SeoReportProject).order_by(SeoReportProject.created_at.desc())).scalars().all()
    )
    report = ReportData(
        report_type="seo-report-projects",
        title="SEO Report Projects",
        generated_at=datetime.now(timezone.utc),
        filename="seo-report-projects",
        summary=[
            ("Total projects", str(len(projects))),
            ("Active", str(sum(1 for p in projects if p.status == "active"))),
            ("Archived", str(sum(1 for p in projects if p.status == "archived"))),
        ],
        headers=["Project Name", "Website URL", "Assigned To", "Status", "Start Date", "End Date", "Created"],
        notes=["SEO Report module projects. This export is separate from Backlink module projects."],
    )
    for p in projects:
        report.rows.append([
            p.name,
            p.website_url or "",
            p.team_member.name if p.team_member else "",
            p.status.title(),
            p.start_date.isoformat() if p.start_date else "",
            p.end_date.isoformat() if p.end_date else "",
            p.created_at.strftime("%Y-%m-%d %H:%M UTC") if p.created_at else "",
        ])
    return report


@router.get("/seo-reports/export")
def seo_report_projects_export(
    request: Request,
    fmt: str = "xlsx",
    db: Session = Depends(get_db),
    _admin: User = Depends(admin_user),
):
    fmt = (fmt or "xlsx").lower().strip()
    if fmt not in {"xlsx", "csv", "sheet"}:
        flash_error(request, "Unsupported export format.")
        return RedirectResponse("/seo-reports", status_code=303)
    report = _seo_reports_report(db)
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
    return render(
        request,
        "seo_reports/google_sheet.html",
        {
            "page_title": "Open in Google Sheets",
            "report": report,
        },
    )


import re


def _sitemap_group_label(sitemap_url: str) -> str:
    """Derive a human-friendly group label from a sitemap URL/filename."""
    path = urlsplit(sitemap_url).path.lower()
    name = path.rsplit("/", 1)[-1]
    name = re.sub(r"\.xml(\.gz)?$", "", name)
    name = re.sub(r"^sitemap[-_]", "", name)
    name = re.sub(r"[-_]\d+$", "", name)  # sitemap-blogs-1 -> blogs
    name = name.replace("-", " ").replace("_", " ").strip()
    return name.title() if name else "Sitemap"


def _sitemap_group_slug(label: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", (label or "").lower()).strip("_")
    return slug or "other"



def _sitemap_group_label(sitemap_url: str) -> str:
    """Derive a human-friendly group label from a sitemap URL/filename."""
    path = urlsplit(sitemap_url).path.lower()
    name = path.rsplit("/", 1)[-1]
    name = re.sub(r"\.xml(\.gz)?$", "", name)
    name = re.sub(r"^sitemap[-_]", "", name)
    name = re.sub(r"[-_]\d+$", "", name)  # sitemap-blogs-1 -> blogs
    name = name.replace("-", " ").replace("_", " ").strip()
    return name.title() if name else "Sitemap"


def _sitemap_group_slug(label: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", (label or "").lower()).strip("_")
    return slug or "other"


def _extract_primary_keyword(title: str | None, h1: str | None, url: str) -> str | None:
    text = (h1 or title or "").strip()
    if not text:
        # fallback from URL slug
        path = urlsplit(url).path.strip("/")
        if not path:
            return None
        slug = path.split("/")[-1]
        slug = re.sub(r"[-_]+", " ", slug).strip()
        return slug.title()[:300] if slug else None
    # split on separators and take first meaningful part
    parts = re.split(r"\s*[:|\-–—]\s*", text)
    candidate = parts[0].strip() if parts else text
    # remove common prefixes
    prefixes = [
        r"^(trichy['’]s\s+trusted\s+)",
        r"^(leading\s+)", r"^(best\s+)", r"^(top\s+)", r"^(trusted\s+)",
        r"^(professional\s+)", r"^(premier\s+)", r"^(expert\s+)",
        r"^(no\.?\s*1\s+)", r"^(#1\s+)",
    ]
    for p in prefixes:
        candidate = re.sub(p, "", candidate, flags=re.I).strip()
    # remove trailing marketing clauses
    candidate = re.split(r"\s+\b(focused on|for|to help|that helps|designed for|built for)\b", candidate, maxsplit=1, flags=re.I)[0].strip()
    # normalize possessive location "Trichy's X" leftover not needed; also "in Trichy" may already be there
    # if location missing but original had Trichy, add it
    if "trichy" in text.lower() and "trichy" not in candidate.lower():
        candidate = f"{candidate} in Trichy"
    candidate = re.sub(r"\s+", " ", candidate).strip(" -|:,")
    if len(candidate) < 3:
        candidate = parts[0].strip()
    return candidate[:300] if candidate else None


def _classify_by_path(url: str) -> str:
    path = urlsplit(url).path.lower()
    if any(t in path for t in ["/case-study", "/case-studies", "/case_study"]):
        return "Case Studies"
    if any(t in path for t in ["/blog/", "/blogs/", "/article", "/news/"]):
        return "Blog"
    return "Pages"


async def _discover_sitemap_pages(start_url: str, robots, *, settings, allowed_hosts, include_subdomains=False, allow_private=None):
    """Return list of (page_url, group_label) discovered from sitemaps."""
    parts = urlsplit(start_url)
    candidates = [f"{parts.scheme}://{parts.netloc}/sitemap.xml"]
    if robots is not None:
        try:
            for line in getattr(robots, "site_maps", lambda: [])() or []:
                if line:
                    candidates.append(line.strip())
        except Exception:
            pass

    found: list[tuple[str, str, str | None]] = []
    notes: list[str] = []
    seen_sitemaps: set[str] = set()
    queue: list[tuple[str, str | None]] = [(u, None) for u in candidates[:10]]  # (url, group_label or None)

    while queue and len(seen_sitemaps) < 30:
        sm_url, group_label = queue.pop(0)
        if sm_url in seen_sitemaps:
            continue
        seen_sitemaps.add(sm_url)
        result = await safe_fetch(
            sm_url,
            settings=settings,
            method="GET",
            want_body=True,
            max_bytes=settings.sitemap_max_bytes,
            allow_private=allow_private,
        )
        if result.status_code != 200 or not result.body:
            notes.append(f"{sm_url}: HTTP {result.status_code or result.error_category}")
            continue
        try:
            entries, is_index = _safe_xml_entries(result.body)
        except Exception as exc:
            notes.append(f"{sm_url}: invalid XML ({type(exc).__name__})")
            continue

        this_group = group_label or _sitemap_group_label(sm_url)
        if is_index:
            for entry in entries[:20]:
                loc = entry.get("loc") or ""
                if not loc:
                    continue
                child_group = _sitemap_group_label(loc)
                queue.append((loc, child_group))
            notes.append(f"{sm_url}: index {len(entries)}")
        else:
            count = 0
            for entry in entries:
                loc = entry.get("loc") or ""
                try:
                    normalized = normalize_url(loc)
                except URLValidationError:
                    continue
                if host_in_scope(normalized, allowed_hosts, include_subdomains):
                    found.append((normalized, this_group, entry.get("lastmod")))
                    count += 1
            notes.append(f"{sm_url}: {count} urls")

    return found, "; ".join(notes)[:1200]


async def _sync_seo_report_pages(project: SeoReportProject) -> dict:
    settings = get_settings()
    start_url = project.website_url or ""
    if not start_url:
        return {"ok": False, "error": "Project website URL is required to sync sitemap/pages.", "discovered": 0}
    try:
        start_url = normalize_url(start_url)
    except URLValidationError as exc:
        return {"ok": False, "error": f"Invalid website URL: {exc}", "discovered": 0}

    robots, robots_note = await load_robots(
        start_url, settings=settings, allow_private=settings.ssrf_allow_private_networks
    )
    allowed_hosts = {urlsplit(start_url).hostname.lower()} if urlsplit(start_url).hostname else set()
    discovered_pairs, sitemap_note = await _discover_sitemap_pages(
        start_url,
        robots,
        settings=settings,
        allowed_hosts=allowed_hosts,
        include_subdomains=False,
        allow_private=settings.ssrf_allow_private_networks,
    )

    def _parse_lastmod(value: str | None):
        if not value:
            return None
        v = value.strip()
        if not v:
            return None
        if v.endswith("Z"):
            v = v[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(v)
        except Exception:
            for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
                try:
                    dt = datetime.strptime(v, fmt)
                    break
                except Exception:
                    dt = None
            if dt is None:
                return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt

    # Always include homepage
    discovered_pairs = [(start_url, "Pages", None)] + discovered_pairs

    # dedupe preserving first seen group/lastmod
    seen: set[str] = set()
    unique: list[tuple[str, str, str | None]] = []
    for url, group, lastmod in discovered_pairs:
        try:
            nu = normalize_url(url)
        except URLValidationError:
            continue
        key = nu.lower().rstrip("/")
        if key in seen:
            continue
        seen.add(key)
        unique.append((nu, group, lastmod))

    sem = asyncio.Semaphore(10)

    async def _check_status(url: str) -> int | None:
        async with sem:
            try:
                r = await safe_fetch(
                    url, settings=settings, method="HEAD", want_body=False,
                    allow_private=settings.ssrf_allow_private_networks, timeout=15,
                )
                code = r.status_code
                if code in (405, 403) or code is None:
                    r = await safe_fetch(
                        url, settings=settings, method="GET", want_body=False,
                        allow_private=settings.ssrf_allow_private_networks, timeout=15,
                    )
                    code = r.status_code
                return int(code) if code is not None else None
            except Exception:
                return None

    status_results = await asyncio.gather(*[_check_status(u) for u, _, _ in unique])
    status_by_key = {
        u.lower().rstrip("/"): status_results[i]
        for i, (u, _, _) in enumerate(unique)
    }

    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        db_project = db.get(SeoReportProject, project.id)
        if db_project is None:
            return {"ok": False, "error": "Project not found.", "discovered": 0}
        existing = {
            (p.url or "").lower().rstrip("/"): p
            for p in db.execute(
                select(SeoReportPage).where(SeoReportPage.project_id == db_project.id)
            ).scalars().all()
        }
        added = 0
        updated = 0
        discovered_keys = set()
        for url, group_label, lastmod_raw in unique:
            key = url.lower().rstrip("/")
            discovered_keys.add(key)
            page_type = _sitemap_group_slug(group_label)
            lastmod_dt = _parse_lastmod(lastmod_raw)
            http_status = status_by_key.get(key)
            row = existing.get(key)
            if row is None:
                db.add(SeoReportPage(
                    project_id=db_project.id,
                    url=url,
                    page_type=page_type,
                    source=group_label,
                    last_crawled_at=now,
                    sitemap_lastmod=lastmod_dt,
                    http_status=http_status,
                ))
                added += 1
            else:
                row.page_type = page_type
                row.source = group_label
                row.last_crawled_at = now
                row.sitemap_lastmod = lastmod_dt
                row.http_status = http_status
                updated += 1
        # Remove pages no longer present in sitemap discovery
        removed = 0
        for key, row in existing.items():
            if key not in discovered_keys:
                db.delete(row)
                removed += 1
        db.commit()
    return {
        "ok": True,
        "discovered": len(unique),
        "added": added,
        "updated": updated,
        "removed": removed,
        "robots_note": robots_note,
        "sitemap_note": sitemap_note,
    }


@router.get("/seo-reports/projects/{project_id}/pages")
def seo_report_project_pages(
    request: Request,
    project_id: int,
    db: Session = Depends(get_db),
    _admin: User = Depends(admin_user),
):
    project = db.get(SeoReportProject, project_id)
    if project is None:
        flash_error(request, "SEO report project not found.")
        return RedirectResponse("/seo-reports", status_code=303)
    pages = list(
        db.execute(
            select(SeoReportPage)
            .where(SeoReportPage.project_id == project.id)
            .order_by(SeoReportPage.source, SeoReportPage.url)
        ).scalars().all()
    )
    group_counts: dict[str, int] = {}
    status_counts: dict[str, int] = {}
    for p in pages:
        label = p.source or "Other"
        group_counts[label] = group_counts.get(label, 0) + 1
        sc = p.http_status
        key = str(sc) if sc is not None else "No Response"
        status_counts[key] = status_counts.get(key, 0) + 1
    groups = sorted(
        [{"label": k, "count": v} for k, v in group_counts.items()],
        key=lambda g: (-g["count"], g["label"].lower()),
    )
    status_groups = sorted(
        [{"label": k, "count": v, "code": k} for k, v in status_counts.items()],
        key=lambda g: (0 if g["label"] == "No Response" else 1, g["label"]),
    )
    return render(
        request,
        "seo_reports/pages.html",
        {
            "page_title": f"{project.name} - Sitemap/Pages",
            "project": project,
            "pages": pages,
            "counts": {"total": len(pages)},
            "groups": groups,
            "status_groups": status_groups,
        },
    )


@router.post("/seo-reports/projects/{project_id}/pages/sync")
async def seo_report_project_pages_sync(
    request: Request,
    project_id: int,
    db: Session = Depends(get_db),
    _admin: User = Depends(admin_user),
):
    project = db.get(SeoReportProject, project_id)
    if project is None:
        flash_error(request, "SEO report project not found.")
        return RedirectResponse("/seo-reports", status_code=303)
    result = await _sync_seo_report_pages(project)
    if not result.get("ok"):
        flash_error(request, result.get("error") or "Could not sync sitemap/pages.")
    else:
        flash_success(
            request,
            f"Sitemap synced: {result.get('discovered', 0)} URL(s) found, {result.get('added', 0)} added, {result.get('updated', 0)} updated, {result.get('removed', 0)} removed.",
        )
    return RedirectResponse(f"/seo-reports/projects/{project.id}/pages", status_code=303)


@router.get("/seo-reports/projects/{project_id}/pages/export")
def seo_report_project_pages_export(
    request: Request,
    project_id: int,
    fmt: str = "csv",
    db: Session = Depends(get_db),
    _admin: User = Depends(admin_user),
):
    project = db.get(SeoReportProject, project_id)
    if project is None:
        flash_error(request, "SEO report project not found.")
        return RedirectResponse("/seo-reports", status_code=303)
    fmt = (fmt or "csv").lower().strip()
    if fmt not in {"xlsx", "csv"}:
        flash_error(request, "Unsupported export format.")
        return RedirectResponse(f"/seo-reports/projects/{project.id}/pages", status_code=303)

    pages = list(
        db.execute(
            select(SeoReportPage)
            .where(SeoReportPage.project_id == project.id)
            .order_by(SeoReportPage.source, SeoReportPage.url)
        ).scalars().all()
    )
    report = ReportData(
        report_type="seo-report-pages",
        title=f"{project.name} - Sitemap/Pages",
        generated_at=datetime.now(timezone.utc),
        filename=f"{project.name}-sitemap-pages",
        summary=[
            ("Project", project.name),
            ("Total pages", str(len(pages))),
        ],
        headers=["URL", "Type", "Status", "Source", "Last Modified (Sitemap)"],
        notes=["SEO Report module sitemap/pages export."],
    )
    for p in pages:
        report.rows.append([
            p.url,
            p.source or p.page_type or "",
            p.http_status if p.http_status is not None else "",
            "Sitemap",
            p.sitemap_lastmod.strftime("%Y-%m-%d %H:%M UTC") if p.sitemap_lastmod else "",
        ])
    filename = safe_filename(report.filename)
    if fmt == "xlsx":
        return StreamingResponse(
            io.BytesIO(xlsx_bytes(report)),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="{filename}.xlsx"'},
        )
    return StreamingResponse(
        io.BytesIO(csv_bytes(report)),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}.csv"'},
    )


@router.post("/seo-reports/projects/{project_id}/pages/{page_id}/edit")
def seo_report_project_page_edit(
    request: Request,
    project_id: int,
    page_id: int,
    db: Session = Depends(get_db),
    _admin: User = Depends(admin_user),
    primary_keyword: str = Form(""),
    keyword_verified: str = Form(""),
):
    project = db.get(SeoReportProject, project_id)
    if project is None:
        flash_error(request, "SEO report project not found.")
        return RedirectResponse("/seo-reports", status_code=303)
    page = db.get(SeoReportPage, page_id)
    if page is None or page.project_id != project.id:
        flash_error(request, "Page not found.")
        return RedirectResponse(f"/seo-reports/projects/{project.id}/pages", status_code=303)
    kw = (primary_keyword or "").strip()[:300] or None
    page.primary_keyword = kw
    page.keyword_verified = str(keyword_verified).lower() in {"1", "true", "on", "yes"}
    db.commit()
    flash_success(request, "Page keyword updated.")
    return RedirectResponse(f"/seo-reports/projects/{project.id}/pages", status_code=303)


@router.post("/seo-reports/projects/{project_id}/pages/verify-all")
def seo_report_project_pages_verify_all(
    request: Request,
    project_id: int,
    db: Session = Depends(get_db),
    _admin: User = Depends(admin_user),
):
    project = db.get(SeoReportProject, project_id)
    if project is None:
        flash_error(request, "SEO report project not found.")
        return RedirectResponse("/seo-reports", status_code=303)
    rows = list(db.execute(select(SeoReportPage).where(SeoReportPage.project_id == project.id)).scalars().all())
    for r in rows:
        if r.primary_keyword:
            r.keyword_verified = True
    db.commit()
    flash_success(request, "All pages with keywords marked as verified.")
    return RedirectResponse(f"/seo-reports/projects/{project.id}/pages", status_code=303)


@router.get("/seo-reports/impressions")
def seo_report_impressions(
    request: Request,
    project_id: int | None = None,
    db: Session = Depends(get_db),
    _admin: User = Depends(admin_user),
):
    projects = list(db.execute(select(SeoReportProject).where(SeoReportProject.status == 'active').order_by(SeoReportProject.name)).scalars().all())
    selected = db.get(SeoReportProject, project_id) if project_id else (projects[0] if projects else None)
    if selected and selected.status != 'active':
        selected = projects[0] if projects else None
    entries = []
    chart_labels = []
    chart_values = []
    chart_changes = []
    chart_dates = []
    analysis = {"avg": 0, "best": 0, "best_date": None, "growth": None}
    today_impressions = None
    if selected:
        rows = list(
            db.execute(
                select(SeoReportImpression)
                .where(SeoReportImpression.project_id == selected.id)
                .order_by(SeoReportImpression.date.asc())
            ).scalars().all()
        )
        prev = None
        for r in rows:
            change = None
            if prev is not None and prev != 0:
                change = round(((r.impressions - prev) / prev) * 100, 1)
            entries.append({"row": r, "change": change})
            chart_labels.append(r.date.strftime("%d-%b"))
            chart_values.append(r.impressions)
            chart_changes.append(change)
            chart_dates.append(r.date.isoformat())
            prev = r.impressions
        if rows:
            vals = [r.impressions for r in rows]
            analysis["avg"] = round(sum(vals) / len(vals))
            best_row = max(rows, key=lambda x: x.impressions)
            analysis["best"] = best_row.impressions
            analysis["best_date"] = best_row.date.strftime("%d-%b-%Y")
            first, last = vals[0], vals[-1]
            if first != 0:
                analysis["growth"] = round(((last - first) / first) * 100, 1)
            today = date.today()
            for r in rows:
                if r.date == today:
                    today_impressions = r.impressions
                    break
        entries.reverse()  # newest first for table
    return render(
        request,
        "seo_reports/impressions.html",
        {
            "page_title": "Impressions",
            "projects": projects,
            "selected_project": selected,
            "entries": entries,
            "chart_labels": chart_labels,
            "chart_values": chart_values,
            "chart_changes": chart_changes,
            "chart_dates": chart_dates,
            "analysis": analysis,
            "today_impressions": today_impressions,
        },
    )


@router.post("/seo-reports/impressions/new")
def seo_report_impression_create(
    request: Request,
    db: Session = Depends(get_db),
    _admin: User = Depends(admin_user),
    project_id: int = Form(...),
    date_value: str = Form(...),
    impressions: int = Form(...),
):
    project = db.get(SeoReportProject, project_id)
    if project is None:
        flash_error(request, "Project not found.")
        return RedirectResponse("/seo-reports/impressions", status_code=303)
    try:
        d = date.fromisoformat(date_value)
    except Exception:
        flash_error(request, "Invalid date.")
        return RedirectResponse(f"/seo-reports/impressions?project_id={project_id}", status_code=303)
    if impressions < 0:
        flash_error(request, "Impressions must be 0 or greater.")
        return RedirectResponse(f"/seo-reports/impressions?project_id={project_id}", status_code=303)
    existing = db.execute(
        select(SeoReportImpression).where(
            SeoReportImpression.project_id == project_id,
            SeoReportImpression.date == d,
        )
    ).scalar_one_or_none()
    if existing:
        existing.impressions = impressions
        flash_success(request, "Impression updated for that date.")
    else:
        db.add(SeoReportImpression(project_id=project_id, date=d, impressions=impressions))
        flash_success(request, "Impression added.")
    db.commit()
    return RedirectResponse(f"/seo-reports/impressions?project_id={project_id}", status_code=303)


@router.post("/seo-reports/impressions/{entry_id}/edit")
def seo_report_impression_edit(
    request: Request,
    entry_id: int,
    db: Session = Depends(get_db),
    _admin: User = Depends(admin_user),
    project_id: int = Form(...),
    date_value: str = Form(...),
    impressions: int = Form(...),
):
    entry = db.get(SeoReportImpression, entry_id)
    if entry is None:
        flash_error(request, "Impression entry not found.")
        return RedirectResponse("/seo-reports/impressions", status_code=303)
    project = db.get(SeoReportProject, project_id)
    if project is None:
        flash_error(request, "Project not found.")
        return RedirectResponse("/seo-reports/impressions", status_code=303)
    try:
        d = date.fromisoformat(date_value)
    except Exception:
        flash_error(request, "Invalid date.")
        return RedirectResponse(f"/seo-reports/impressions?project_id={project_id}", status_code=303)
    if impressions < 0:
        flash_error(request, "Impressions must be 0 or greater.")
        return RedirectResponse(f"/seo-reports/impressions?project_id={project_id}", status_code=303)
    conflict = db.execute(
        select(SeoReportImpression).where(
            SeoReportImpression.project_id == project_id,
            SeoReportImpression.date == d,
            SeoReportImpression.id != entry.id,
        )
    ).scalar_one_or_none()
    if conflict:
        conflict.impressions = impressions
        db.delete(entry)
        db.commit()
        flash_success(request, "Impression updated (merged with existing date entry).")
        return RedirectResponse(f"/seo-reports/impressions?project_id={project_id}", status_code=303)
    entry.project_id = project_id
    entry.date = d
    entry.impressions = impressions
    db.commit()
    flash_success(request, "Impression updated.")
    return RedirectResponse(f"/seo-reports/impressions?project_id={project_id}", status_code=303)


@router.post("/seo-reports/impressions/{entry_id}/delete")
def seo_report_impression_delete(
    request: Request,
    entry_id: int,
    db: Session = Depends(get_db),
    _admin: User = Depends(admin_user),
):
    entry = db.get(SeoReportImpression, entry_id)
    if entry is None:
        flash_error(request, "Impression entry not found.")
        return RedirectResponse("/seo-reports/impressions", status_code=303)
    pid = entry.project_id
    db.delete(entry)
    db.commit()
    flash_success(request, "Impression entry deleted.")
    return RedirectResponse(f"/seo-reports/impressions?project_id={pid}", status_code=303)


@router.get("/seo-reports/impressions/by-date")
def seo_report_impressions_by_date(
    date_value: str,
    db: Session = Depends(get_db),
    _admin: User = Depends(admin_user),
):
    try:
        d = date.fromisoformat(date_value)
    except Exception:
        return {"ok": False, "items": []}
    rows = list(db.execute(select(SeoReportImpression).where(SeoReportImpression.date == d)).scalars().all())
    return {"ok": True, "items": [{"project_id": r.project_id, "impressions": r.impressions} for r in rows]}


@router.get("/seo-reports/impressions/export")
def seo_report_impressions_export(
    request: Request,
    project_id: int | None = None,
    fmt: str = "csv",
    db: Session = Depends(get_db),
    _admin: User = Depends(admin_user),
):
    fmt = (fmt or "csv").lower().strip()
    if fmt not in {"csv"}:
        flash_error(request, "Unsupported export format.")
        return RedirectResponse("/seo-reports/impressions", status_code=303)
    project = db.get(SeoReportProject, project_id) if project_id else None
    if project is None:
        flash_error(request, "Project not found.")
        return RedirectResponse("/seo-reports/impressions", status_code=303)
    rows = list(db.execute(
        select(SeoReportImpression).where(SeoReportImpression.project_id == project.id).order_by(SeoReportImpression.date.asc())
    ).scalars().all())
    report = ReportData(
        report_type="seo-report-impressions",
        title=f"{project.name} - Impressions",
        generated_at=datetime.now(timezone.utc),
        filename=f"{project.name}-impressions",
        summary=[("Project", project.name), ("Entries", str(len(rows)))],
        headers=["Date", "Impressions", "% Change"],
        notes=["SEO Report module impressions export."],
    )
    prev = None
    for r in rows:
        change = ""
        if prev is not None and prev != 0:
            change = f"{round(((r.impressions - prev) / prev) * 100, 1)}%"
        report.rows.append([r.date.isoformat(), r.impressions, change])
        prev = r.impressions
    filename = safe_filename(report.filename)
    return StreamingResponse(
        io.BytesIO(csv_bytes(report)),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}.csv"'},
    )


@router.post("/seo-reports/impressions/bulk")
async def seo_report_impressions_bulk(
    request: Request,
    db: Session = Depends(get_db),
    _admin: User = Depends(admin_user),
):
    form = await request.form()
    date_value = str(form.get("date_value") or "").strip()
    try:
        d = date.fromisoformat(date_value)
    except Exception:
        flash_error(request, "Invalid date.")
        return RedirectResponse("/seo-reports/impressions", status_code=303)
    saved = 0
    projects = list(db.execute(select(SeoReportProject)).scalars().all())
    for p in projects:
        key = f"impressions_{p.id}"
        raw = form.get(key)
        if raw is None or str(raw).strip() == "":
            continue
        try:
            val = int(str(raw).strip().replace(",", ""))
        except Exception:
            continue
        if val < 0:
            continue
        existing = db.execute(
            select(SeoReportImpression).where(
                SeoReportImpression.project_id == p.id,
                SeoReportImpression.date == d,
            )
        ).scalar_one_or_none()
        if existing:
            existing.impressions = val
        else:
            db.add(SeoReportImpression(project_id=p.id, date=d, impressions=val))
        saved += 1
    db.commit()
    flash_success(request, f"Saved impressions for {saved} project(s) on {d.isoformat()}.")
    pid = form.get("project_id")
    suffix = f"?project_id={pid}" if pid else ""
    return RedirectResponse(f"/seo-reports/impressions{suffix}", status_code=303)


# ---------------------------------------------------------------------------
# DA / BL (Domain Authority & Backlinks) report
# ---------------------------------------------------------------------------

_DABL_FIELDS = [
    "domain_authority", "backlinks", "backlinks_dofollow", "referring_domains", "referring_domains_dofollow",
    "domain_authority_nowww", "backlinks_nowww", "backlinks_dofollow_nowww", "referring_domains_nowww", "referring_domains_dofollow_nowww",
]
_DABL_DOFOLLOW_FIELDS = {"backlinks_dofollow", "referring_domains_dofollow", "backlinks_dofollow_nowww", "referring_domains_dofollow_nowww"}


def _normalize_dabl_value(field: str, val: str | None):
    if val is None:
        return None
    v = str(val).strip()
    if not v or v == "-":
        return None
    if field.startswith("domain_authority"):
        if not v.lstrip("-").isdigit():
            return None
        n = int(v)
        return max(0, min(100, n))
    if field in _DABL_DOFOLLOW_FIELDS:
        # accept 45, 45%, 0.45? keep simple: if numeric, append %
        if v.endswith("%"):
            return v
        try:
            float(v.replace(",", ""))
            return f"{v}%"
        except Exception:
            return v
    return v


def _dabl_payload(form, prefix=""):
    data = {}
    for f in _DABL_FIELDS:
        key = f"{prefix}{f}"
        raw = form.get(key)
        data[f] = _normalize_dabl_value(f, raw)
    return data


@router.get("/seo-reports/dabl")
def seo_report_dabl(
    request: Request,
    project_id: int | None = None,
    db: Session = Depends(get_db),
    _admin: User = Depends(admin_user),
):
    projects = list(db.execute(select(SeoReportProject).where(SeoReportProject.status == 'active').order_by(SeoReportProject.name)).scalars().all())
    selected = db.get(SeoReportProject, project_id) if project_id else (projects[0] if projects else None)
    if selected and selected.status != 'active':
        selected = projects[0] if projects else None
    entries = []
    chart_labels, chart_da, chart_backlinks = [], [], []
    latest = None
    def _dabl_num(val):
        if val is None:
            return None
        s = str(val).replace(",", "").strip().lower().replace("%", "")
        if not s or s == "-":
            return None
        try:
            if s.endswith("k"):
                return float(s[:-1]) * 1000
            if s.endswith("m"):
                return float(s[:-1]) * 1000000
            return float(s)
        except Exception:
            return None

    def _dabl_change(cur, prev):
        c, p = _dabl_num(cur), _dabl_num(prev)
        if c is None or p is None:
            return None
        if p == 0:
            return 0.0 if c == 0 else None
        return round(((c - p) / p) * 100, 1)

    latest_changes = {}
    if selected:
        rows = list(db.execute(
            select(SeoReportDabl).where(SeoReportDabl.project_id == selected.id).order_by(SeoReportDabl.date.asc())
        ).scalars().all())
        for r in rows:
            chart_labels.append(r.date.strftime("%d-%b"))
            chart_da.append(r.domain_authority)
            chart_backlinks.append(_dabl_num(r.backlinks))
        entries = list(reversed(rows))
        latest = rows[-1] if rows else None
        prev_entry = rows[-2] if len(rows) > 1 else None
        if latest:
            pairs = {
                "domain_authority": (latest.domain_authority, prev_entry.domain_authority if prev_entry else None),
                "backlinks": (latest.backlinks, prev_entry.backlinks if prev_entry else None),
                "referring_domains": (latest.referring_domains, prev_entry.referring_domains if prev_entry else None),
                "backlinks_dofollow": (latest.backlinks_dofollow, prev_entry.backlinks_dofollow if prev_entry else None),
                "backlinks_nowww": (latest.backlinks_nowww, prev_entry.backlinks_nowww if prev_entry else None),
                "referring_domains_nowww": (latest.referring_domains_nowww, prev_entry.referring_domains_nowww if prev_entry else None),
                "backlinks_dofollow_nowww": (latest.backlinks_dofollow_nowww, prev_entry.backlinks_dofollow_nowww if prev_entry else None),
                "referring_domains_dofollow_nowww": (latest.referring_domains_dofollow_nowww, prev_entry.referring_domains_dofollow_nowww if prev_entry else None),
            }
            latest_changes = {k: _dabl_change(c, p) for k, (c, p) in pairs.items()}

    # All-project summary: latest DA and change vs previous
    project_summaries = []
    for p in projects:
        prow = list(db.execute(
            select(SeoReportDabl).where(SeoReportDabl.project_id == p.id).order_by(SeoReportDabl.date.desc()).limit(2)
        ).scalars().all())
        cur = prow[0] if prow else None
        prev = prow[1] if len(prow) > 1 else None
        da_change = None
        if cur and prev and cur.domain_authority is not None and prev.domain_authority is not None and prev.domain_authority != 0:
            da_change = round(((cur.domain_authority - prev.domain_authority) / prev.domain_authority) * 100, 1)
        elif cur and prev and cur.domain_authority is not None and prev.domain_authority is not None:
            da_change = 0.0
        project_summaries.append({
            "project": p,
            "latest": cur,
            "previous": prev,
            "da_change": da_change,
        })

    return render(
        request,
        "seo_reports/dabl.html",
        {
            "page_title": "DA / Backlinks",
            "projects": projects,
            "selected_project": selected,
            "entries": entries,
            "latest": latest,
            "latest_changes": latest_changes,
            "chart_labels": chart_labels,
            "chart_da": chart_da,
            "chart_backlinks": chart_backlinks,
            "project_summaries": project_summaries,
            "today": date.today(),
        },
    )


@router.post("/seo-reports/dabl/bulk")
async def seo_report_dabl_bulk(
    request: Request,
    db: Session = Depends(get_db),
    _admin: User = Depends(admin_user),
):
    form = await request.form()
    date_value = str(form.get("date_value") or "").strip()
    try:
        d = date.fromisoformat(date_value)
    except Exception:
        flash_error(request, "Invalid date.")
        return RedirectResponse("/seo-reports/dabl", status_code=303)
    saved = 0
    projects = list(db.execute(select(SeoReportProject)).scalars().all())
    for p in projects:
        # only save if any field provided
        any_val = False
        data = {}
        for f in _DABL_FIELDS:
            raw = form.get(f"{f}_{p.id}")
            val = str(raw).strip() if raw is not None else ""
            if val:
                any_val = True
            data[f] = _normalize_dabl_value(f, raw)
        if not any_val:
            continue
        existing = db.execute(select(SeoReportDabl).where(SeoReportDabl.project_id == p.id, SeoReportDabl.date == d)).scalar_one_or_none()
        if existing:
            for f, v in data.items():
                setattr(existing, f, v)
        else:
            db.add(SeoReportDabl(project_id=p.id, date=d, **data))
        saved += 1
    db.commit()
    flash_success(request, f"Saved DA/BL for {saved} project(s) on {d.isoformat()}.")
    pid = form.get("project_id")
    suffix = f"?project_id={pid}" if pid else ""
    return RedirectResponse(f"/seo-reports/dabl{suffix}", status_code=303)


@router.post("/seo-reports/dabl/{entry_id}/edit")
async def seo_report_dabl_edit(
    request: Request,
    entry_id: int,
    db: Session = Depends(get_db),
    _admin: User = Depends(admin_user),
):
    entry = db.get(SeoReportDabl, entry_id)
    if entry is None:
        flash_error(request, "DA/BL entry not found.")
        return RedirectResponse("/seo-reports/dabl", status_code=303)
    form = await request.form()
    project_id = int(str(form.get("project_id") or entry.project_id))
    project = db.get(SeoReportProject, project_id)
    if project is None:
        flash_error(request, "Project not found.")
        return RedirectResponse("/seo-reports/dabl", status_code=303)
    try:
        d = date.fromisoformat(str(form.get("date_value") or ""))
    except Exception:
        flash_error(request, "Invalid date.")
        return RedirectResponse(f"/seo-reports/dabl?project_id={project_id}", status_code=303)
    conflict = db.execute(select(SeoReportDabl).where(SeoReportDabl.project_id == project_id, SeoReportDabl.date == d, SeoReportDabl.id != entry.id)).scalar_one_or_none()
    data = _dabl_payload(form)
    if conflict:
        for f, v in data.items():
            setattr(conflict, f, v)
        db.delete(entry)
        db.commit()
        flash_success(request, "DA/BL updated (merged with existing date entry).")
        return RedirectResponse(f"/seo-reports/dabl?project_id={project_id}", status_code=303)
    entry.project_id = project_id
    entry.date = d
    for f, v in data.items():
        setattr(entry, f, v)
    db.commit()
    flash_success(request, "DA/BL entry updated.")
    return RedirectResponse(f"/seo-reports/dabl?project_id={project_id}", status_code=303)


@router.post("/seo-reports/dabl/{entry_id}/delete")
def seo_report_dabl_delete(
    request: Request,
    entry_id: int,
    db: Session = Depends(get_db),
    _admin: User = Depends(admin_user),
):
    entry = db.get(SeoReportDabl, entry_id)
    if entry is None:
        flash_error(request, "DA/BL entry not found.")
        return RedirectResponse("/seo-reports/dabl", status_code=303)
    pid = entry.project_id
    db.delete(entry)
    db.commit()
    flash_success(request, "DA/BL entry deleted.")
    return RedirectResponse(f"/seo-reports/dabl?project_id={pid}", status_code=303)


@router.post("/seo-reports/dabl/bulk-delete")
async def seo_report_dabl_bulk_delete(
    request: Request,
    db: Session = Depends(get_db),
    _admin: User = Depends(admin_user),
):
    form = await request.form()
    raw_ids = form.getlist("entry_ids")
    project_id = str(form.get("project_id") or "").strip()
    ids: list[int] = []
    for raw in raw_ids:
        try:
            ids.append(int(str(raw)))
        except Exception:
            continue
    ids = list(dict.fromkeys(ids))
    if not ids:
        flash_error(request, "Select at least one DA/BL entry to delete.")
        suffix = f"?project_id={project_id}" if project_id else ""
        return RedirectResponse(f"/seo-reports/dabl{suffix}", status_code=303)

    rows = list(db.execute(select(SeoReportDabl).where(SeoReportDabl.id.in_(ids))).scalars().all())
    deleted = 0
    pid = project_id
    for row in rows:
        pid = str(row.project_id)
        db.delete(row)
        deleted += 1
    db.commit()
    flash_success(request, f"Deleted {deleted} DA/BL entr{'y' if deleted == 1 else 'ies'}.")
    suffix = f"?project_id={pid}" if pid else ""
    return RedirectResponse(f"/seo-reports/dabl{suffix}", status_code=303)


@router.get("/seo-reports/dabl/by-date")
def seo_report_dabl_by_date(
    date_value: str,
    db: Session = Depends(get_db),
    _admin: User = Depends(admin_user),
):
    try:
        d = date.fromisoformat(date_value)
    except Exception:
        return {"ok": False, "items": []}
    rows = list(db.execute(select(SeoReportDabl).where(SeoReportDabl.date == d)).scalars().all())
    items = []
    for r in rows:
        item = {"project_id": r.project_id}
        for f in _DABL_FIELDS:
            item[f] = getattr(r, f)
        items.append(item)
    return {"ok": True, "items": items}


@router.get("/seo-reports/dabl/view")
def seo_report_dabl_view(
    request: Request,
    project_id: int | None = None,
    db: Session = Depends(get_db),
    _admin: User = Depends(admin_user),
):
    projects = list(db.execute(select(SeoReportProject).where(SeoReportProject.status == 'active').order_by(SeoReportProject.name)).scalars().all())
    selected = db.get(SeoReportProject, project_id) if project_id else (projects[0] if projects else None)
    # Build date -> {project_id: row}
    all_rows = list(db.execute(select(SeoReportDabl).order_by(SeoReportDabl.date.asc())).scalars().all())
    dates = sorted({r.date for r in all_rows})
    by_date = {}
    for r in all_rows:
        by_date.setdefault(r.date, {})[r.project_id] = r
    return render(
        request,
        "seo_reports/dabl_view.html",
        {
            "page_title": "DA / Backlinks - View",
            "projects": projects,
            "selected_project": selected,
            "dates": dates,
            "by_date": by_date,
        },
    )


@router.get("/seo-reports/dabl/export")
def seo_report_dabl_export(
    request: Request,
    project_id: int | None = None,
    fmt: str = "xlsx",
    db: Session = Depends(get_db),
    _admin: User = Depends(admin_user),
):
    fmt = (fmt or "xlsx").lower().strip()
    if fmt not in {"xlsx", "excel"}:
        flash_error(request, "Only Excel export is supported.")
        return RedirectResponse("/seo-reports/dabl", status_code=303)
    project = db.get(SeoReportProject, project_id) if project_id else None
    if project is None:
        flash_error(request, "Project not found.")
        return RedirectResponse("/seo-reports/dabl", status_code=303)
    rows = list(db.execute(select(SeoReportDabl).where(SeoReportDabl.project_id == project.id).order_by(SeoReportDabl.date.asc())).scalars().all())
    headers = ["Date", "DA", "Backlinks", "BL Dofollow", "RD", "RD Dofollow", "DA (no www)", "Backlinks (no www)", "BL Dofollow (no www)", "RD (no www)", "RD Dofollow (no www)"]
    report = ReportData(
        report_type="seo-report-dabl",
        title=f"{project.name} - DA / Backlinks",
        generated_at=datetime.now(timezone.utc),
        filename=f"{project.name}-da-bl",
        summary=[("Project", project.name), ("Entries", str(len(rows)))],
        headers=headers,
        notes=["SEO Report module DA/Backlinks export."],
    )
    for r in rows:
        report.rows.append([
            r.date.isoformat(), r.domain_authority, r.backlinks, r.backlinks_dofollow, r.referring_domains, r.referring_domains_dofollow,
            r.domain_authority_nowww, r.backlinks_nowww, r.backlinks_dofollow_nowww, r.referring_domains_nowww, r.referring_domains_dofollow_nowww,
        ])
    filename = safe_filename(report.filename)
    return StreamingResponse(
        io.BytesIO(xlsx_bytes(report)),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}.xlsx"'},
    )


def _leave_filter_range(range_name: str, date_from: str, date_to: str):
    today = date.today()
    start = end = None
    if range_name == "all":
        start = end = None
    elif range_name == "today":
        start = end = today
    elif range_name == "tomorrow":
        start = end = today + timedelta(days=1)
    elif range_name == "7d":
        start = today - timedelta(days=6); end = today
    elif range_name == "this_month":
        start = today.replace(day=1)
        next_month = (start.replace(day=28) + timedelta(days=4)).replace(day=1)
        end = next_month - timedelta(days=1)
    elif range_name == "last_month":
        first_this = today.replace(day=1)
        end = first_this - timedelta(days=1)
        start = end.replace(day=1)
    elif range_name == "custom":
        try: start = date.fromisoformat(date_from) if date_from else None
        except Exception: start = None
        try: end = date.fromisoformat(date_to) if date_to else None
        except Exception: end = None
    return start, end

@router.get("/seo-reports/team-members/leaves")
def seo_report_all_team_member_leaves(
    request: Request,
    range: str = "all",
    date_from: str = "",
    date_to: str = "",
    member_id: str = "",
    db: Session = Depends(get_db),
    _admin: User = Depends(admin_user),
):
    start, end = _leave_filter_range(range, date_from, date_to)
    mid = None
    try: mid = int(member_id) if str(member_id).strip() else None
    except Exception: mid = None
    q = select(SeoReportTeamMemberLeave, SeoReportTeamMember).join(
        SeoReportTeamMember, SeoReportTeamMemberLeave.team_member_id == SeoReportTeamMember.id
    )
    if mid:
        q = q.where(SeoReportTeamMemberLeave.team_member_id == mid)
    sd_col = func.coalesce(SeoReportTeamMemberLeave.start_date, SeoReportTeamMemberLeave.date)
    ed_col = func.coalesce(SeoReportTeamMemberLeave.end_date, SeoReportTeamMemberLeave.start_date, SeoReportTeamMemberLeave.date)
    if start:
        q = q.where(ed_col >= start)
    if end:
        q = q.where(sd_col <= end)
    q = q.order_by(sd_col.desc(), SeoReportTeamMember.name.asc())
    rows = db.execute(q).all()
    leaves = [{"leave": lv, "member": m} for lv, m in rows]
    members = list(db.execute(select(SeoReportTeamMember).order_by(SeoReportTeamMember.name)).scalars().all())
    leave_days = round(sum(_leave_days(lv) for lv, _ in rows if (lv.leave_type or '').lower() in {'planned','sick','absent','leave'}), 2)
    other_days = round(sum(_leave_days(lv) for lv, _ in rows if (lv.leave_type or '').lower() not in {'planned','sick','absent','leave'}), 2)
    return render(request, "seo_reports/team_member_leaves_all.html", {
        "page_title": "Team Leaves",
        "members": members,
        "leaves": leaves,
        "range": range,
        "date_from": date_from,
        "date_to": date_to,
        "selected_member_id": mid,
        "leave_count": leave_days,
        "other_count": other_days,
    })


@router.get("/seo-reports/team-members/leaves/export")
def seo_report_all_team_member_leaves_export(
    request: Request,
    range: str = "all",
    date_from: str = "",
    date_to: str = "",
    member_id: str = "",
    fmt: str = "csv",
    db: Session = Depends(get_db),
    _admin: User = Depends(admin_user),
):
    fmt = (fmt or "csv").lower().strip()
    if fmt not in {"csv"}:
        flash_error(request, "Unsupported export format.")
        return RedirectResponse("/seo-reports/team-members/leaves", status_code=303)
    start, end = _leave_filter_range(range, date_from, date_to)
    mid = None
    try: mid = int(member_id) if str(member_id).strip() else None
    except Exception: mid = None
    q = select(SeoReportTeamMemberLeave, SeoReportTeamMember).join(
        SeoReportTeamMember, SeoReportTeamMemberLeave.team_member_id == SeoReportTeamMember.id
    )
    if mid: q = q.where(SeoReportTeamMemberLeave.team_member_id == mid)
    sd_col = func.coalesce(SeoReportTeamMemberLeave.start_date, SeoReportTeamMemberLeave.date)
    ed_col = func.coalesce(SeoReportTeamMemberLeave.end_date, SeoReportTeamMemberLeave.start_date, SeoReportTeamMemberLeave.date)
    if start: q = q.where(ed_col >= start)
    if end: q = q.where(sd_col <= end)
    q = q.order_by(sd_col.desc(), SeoReportTeamMember.name.asc())
    rows = db.execute(q).all()
    report = ReportData(
        report_type="seo-team-leaves",
        title="Team Member Leaves",
        generated_at=datetime.now(timezone.utc),
        filename="team-member-leaves",
        summary=[("Total leave records", str(len(rows))), ("Leave days", str(round(sum(_leave_days(lv) for lv,_ in rows if (lv.leave_type or '').lower() in {'planned','sick','absent','leave'}),2))), ("Other days", str(round(sum(_leave_days(lv) for lv,_ in rows if (lv.leave_type or '').lower() not in {'planned','sick','absent','leave'}),2)))],
        headers=["Team Member", "Start Date", "End Date", "Type", "Duration (days)", "Reason"],
        notes=["SEO Report module team member leaves export."],
    )
    for lv, m in rows:
        sd = _leave_start(lv)
        edd = _leave_end(lv)
        report.rows.append([m.name, sd.isoformat() if sd else "", edd.isoformat() if edd else "", lv.leave_type, str(_leave_days(lv)), lv.reason or ""])
    filename = safe_filename(report.filename)
    return StreamingResponse(
        io.BytesIO(csv_bytes(report)),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}.csv"'},
    )


@router.get("/seo-reports/team-members/{member_id}/leaves")
def seo_report_team_member_leaves(
    request: Request,
    member_id: int,
    range: str = "all",
    date_from: str = "",
    date_to: str = "",
    db: Session = Depends(get_db),
    _admin: User = Depends(admin_user),
):
    member = db.get(SeoReportTeamMember, member_id)
    if member is None:
        flash_error(request, "Team member not found.")
        return RedirectResponse("/seo-reports/team-members", status_code=303)
    start, end = _leave_filter_range(range, date_from, date_to)
    q = select(SeoReportTeamMemberLeave).where(SeoReportTeamMemberLeave.team_member_id == member.id)
    sd_col = func.coalesce(SeoReportTeamMemberLeave.start_date, SeoReportTeamMemberLeave.date)
    ed_col = func.coalesce(SeoReportTeamMemberLeave.end_date, SeoReportTeamMemberLeave.start_date, SeoReportTeamMemberLeave.date)
    if start:
        q = q.where(ed_col >= start)
    if end:
        q = q.where(sd_col <= end)
    q = q.order_by(sd_col.desc())
    leaves = list(db.execute(q).scalars().all())
    return render(request, "seo_reports/team_member_leaves.html", {
        "page_title": f"{member.name} - Leaves",
        "member": member,
        "leaves": leaves,
        "range": range,
        "date_from": date_from,
        "date_to": date_to,
        "leave_count": round(sum(_leave_days(lv) for lv in leaves if (lv.leave_type or '').lower() in {'planned','sick','absent','leave'}), 2),
        "other_count": round(sum(_leave_days(lv) for lv in leaves if (lv.leave_type or '').lower() not in {'planned','sick','absent','leave'}), 2),
    })


@router.post("/seo-reports/team-members/{member_id}/leaves/{leave_id}/edit")
def seo_report_team_member_leave_edit(
    request: Request,
    member_id: int,
    leave_id: int,
    db: Session = Depends(get_db),
    _admin: User = Depends(admin_user),
    leave_date: str = Form(""),
    start_date: str = Form(""),
    end_date: str = Form(""),
    leave_type: str = Form("planned"),
    status_type: str = Form(""),
    custom_status: str = Form(""),
    reason: str = Form(""),
    duration_value: str = Form("1"),
    duration_unit: str = Form("days"),
):
    leave = db.get(SeoReportTeamMemberLeave, leave_id)
    if leave is None or leave.team_member_id != member_id:
        flash_error(request, "Leave record not found.")
        return RedirectResponse(f"/seo-reports/team-members/{member_id}/leaves", status_code=303)
    lt = (leave_type or status_type or "leave").strip().lower()
    if lt == "custom":
        lt = (custom_status or "other").strip().lower() or "other"
    if lt == "leave":
        lt = "planned"
    lt = lt[:40] or "planned"
    reason_txt = (reason or "").strip() or None
    if lt == "other" and not reason_txt:
        flash_error(request, "Reason/Notes is required for Other type.")
        return RedirectResponse(f"/seo-reports/team-members/{member_id}/leaves", status_code=303)
    sd = _parse_date(start_date) or _parse_date(leave_date)
    ed = _parse_date(end_date) or sd
    if sd is None:
        flash_error(request, "Valid date is required.")
        return RedirectResponse(f"/seo-reports/team-members/{member_id}/leaves", status_code=303)
    if ed and ed < sd:
        sd, ed = ed, sd
    ed = ed or sd
    dur = _parse_duration_days(duration_value, duration_unit)
    if lt == "half_day" and (duration_value or "").strip() in ("", "1") and duration_unit == "days":
        dur = 0.5
    if sd != ed and (duration_value or "").strip() in ("", "1") and duration_unit == "days" and lt in {"planned","absent"}:
        dur = float((ed - sd).days + 1)
    leave.date = sd
    leave.start_date = sd
    leave.end_date = ed
    leave.leave_type = lt
    leave.reason = reason_txt
    leave.duration_days = dur
    member = db.get(SeoReportTeamMember, member_id)
    if member:
        all_leaves = list(db.execute(select(SeoReportTeamMemberLeave).where(SeoReportTeamMemberLeave.team_member_id==member.id)).scalars().all())
        effective, _ = _member_effective_status(member, all_leaves, today=date.today())
        member.status = "leave" if effective != "active" else "active"
        member.leave_date = next((_leave_start(lv) for lv in all_leaves if _leave_start(lv) and _leave_end(lv) and _leave_start(lv) <= date.today() <= _leave_end(lv) and lv.leave_type != 'active'), None)
    db.commit()
    flash_success(request, "Leave record updated.")
    ref = request.headers.get("referer", "")
    if "/seo-reports/team-members/leaves" in ref and f"/seo-reports/team-members/{member_id}/leaves" not in ref:
        return RedirectResponse("/seo-reports/team-members/leaves", status_code=303)
    return RedirectResponse(f"/seo-reports/team-members/{member_id}/leaves", status_code=303)


@router.post("/seo-reports/team-members/{member_id}/leaves/{leave_id}/delete")
def seo_report_team_member_leave_delete(
    request: Request,
    member_id: int,
    leave_id: int,
    db: Session = Depends(get_db),
    _admin: User = Depends(admin_user),
):
    leave = db.get(SeoReportTeamMemberLeave, leave_id)
    if leave is None or leave.team_member_id != member_id:
        flash_error(request, "Leave record not found.")
        return RedirectResponse(f"/seo-reports/team-members/{member_id}/leaves", status_code=303)
    db.delete(leave)
    db.commit()
    flash_success(request, "Leave record deleted.")
    ref = request.headers.get("referer", "")
    if "/seo-reports/team-members/leaves" in ref and f"/seo-reports/team-members/{member_id}/leaves" not in ref:
        return RedirectResponse("/seo-reports/team-members/leaves", status_code=303)
    return RedirectResponse(f"/seo-reports/team-members/{member_id}/leaves", status_code=303)

# ------------------------- Project Ranking Tracking -------------------------

def _is_not_ranking(position: int | None, serp_page: int | None) -> bool:
    # 0 or not filled = not ranking
    return position is None or position == 0


def _project_or_redirect(project_id: int, db: Session, request: Request):
    project = db.get(SeoReportProject, project_id)
    if project is None:
        flash_error(request, "SEO report project not found.")
        return None, RedirectResponse("/seo-reports", status_code=303)
    return project, None


@router.get("/seo-reports/projects/{project_id}/rankings")
def seo_report_project_rankings(
    request: Request,
    project_id: int,
    status: str = "all",
    q: str = "",
    tracking: str = "all",
    db: Session = Depends(get_db),
    _admin: User = Depends(admin_user),
):
    project, resp = _project_or_redirect(project_id, db, request)
    if resp: return resp
    targets = list(db.execute(select(SeoReportRankingTarget).where(SeoReportRankingTarget.project_id == project.id).order_by(SeoReportRankingTarget.created_at.asc(), SeoReportRankingTarget.id.asc())).scalars().all())
    latest_by_target: dict[int, SeoReportRankingUpdate] = {}
    prev_by_target: dict[int, SeoReportRankingUpdate] = {}
    if targets:
        ids = [t.id for t in targets]
        updates = list(db.execute(select(SeoReportRankingUpdate).where(SeoReportRankingUpdate.target_id.in_(ids)).order_by(SeoReportRankingUpdate.checked_date.desc(), SeoReportRankingUpdate.id.desc())).scalars().all())
        for u in updates:
            if u.target_id not in latest_by_target:
                latest_by_target[u.target_id] = u
            elif u.target_id not in prev_by_target:
                prev_by_target[u.target_id] = u
    today = date.today(); week_ago = today - timedelta(days=7)
    rows = []; all_rows = []
    counts = {"all": 0, "not_ranking": 0, "not_updated": 0, "page1": 0, "page2": 0, "page3": 0, "page4": 0, "page5plus": 0}
    prev_counts = {"all": 0, "not_ranking": 0, "page1": 0, "page2": 0, "page3": 0, "page4": 0, "page5plus": 0}
    ql = (q or "").strip().lower()
    for t in targets:
        lu = latest_by_target.get(t.id)
        pu = prev_by_target.get(t.id)
        not_ranking = _is_not_ranking(lu.position if lu else None, lu.serp_page if lu else None) if lu else True
        not_updated = (lu is None) or (lu.checked_date < week_ago)
        sp = lu.serp_page if lu and lu.serp_page is not None else None
        prev_not_ranking = _is_not_ranking(pu.position if pu else None, pu.serp_page if pu else None) if pu else True
        prev_sp = pu.serp_page if pu and pu.serp_page is not None else None
        # change: lower position is better
        change = None
        if lu and pu and lu.position is not None and pu.position is not None:
            diff = pu.position - lu.position  # positive = improved
            change = {"diff": diff, "prev": pu.position, "now": lu.position}
        row = {"target": t, "latest": lu, "prev": pu, "change": change, "not_ranking": not_ranking, "not_updated": not_updated}
        all_rows.append(row)
        counts["all"] += 1
        prev_counts["all"] += 1
        if not_ranking: counts["not_ranking"] += 1
        if prev_not_ranking: prev_counts["not_ranking"] += 1
        if not_updated: counts["not_updated"] += 1
        if sp == 1: counts["page1"] += 1
        elif sp == 2: counts["page2"] += 1
        elif sp == 3: counts["page3"] += 1
        elif sp == 4: counts["page4"] += 1
        elif sp is not None and sp >= 5: counts["page5plus"] += 1
        if prev_sp == 1: prev_counts["page1"] += 1
        elif prev_sp == 2: prev_counts["page2"] += 1
        elif prev_sp == 3: prev_counts["page3"] += 1
        elif prev_sp == 4: prev_counts["page4"] += 1
        elif prev_sp is not None and prev_sp >= 5: prev_counts["page5plus"] += 1
        if ql and ql not in (t.url or "").lower() and ql not in (t.keyword or "").lower():
            continue
        if status == "not_updated" and not not_updated: continue
        if status == "not_ranking" and not not_ranking: continue
        if status == "page1" and sp != 1: continue
        if status == "page2" and sp != 2: continue
        if status == "page3" and sp != 3: continue
        if status == "page4" and sp != 4: continue
        if status == "page5plus" and not (sp is not None and sp >= 5): continue
        if tracking == "tracked" and not bool(t.is_active): continue
        if tracking == "not_tracked" and bool(t.is_active): continue
        rows.append(row)
    count_changes = {}
    for k in counts.keys():
        if k == "not_updated":
            count_changes[k] = None
            continue
        prev = prev_counts.get(k)
        cur = counts.get(k, 0)
        if prev is None:
            count_changes[k] = None
        elif prev == 0:
            count_changes[k] = 100.0 if cur > 0 else 0.0
        else:
            count_changes[k] = round(((cur - prev) / prev) * 100, 1)
    settings = get_settings()
    serper_api_key = (getattr(settings, "serper_api_key", "") or "").strip()
    serper_balance = None
    if serper_api_key:
        try:
            acct = httpx.get("https://google.serper.dev/account", headers={"X-API-KEY": serper_api_key}, timeout=8.0)
            if acct.status_code < 400:
                serper_balance = (acct.json() or {}).get("balance")
        except Exception:
            pass
    return render(request, "seo_reports/rankings.html", {
        "page_title": f"{project.name} - Ranking Tracking",
        "project": project,
        "rows": rows,
        "all_rows": all_rows,
        "status": status,
        "q": q,
        "tracking": tracking,
        "counts": counts,
        "count_changes": count_changes,
        "today": today.isoformat(),
        "serper_configured": bool(serper_api_key),
        "serper_balance": serper_balance,
    })


@router.post("/seo-reports/projects/{project_id}/rankings/import")
async def seo_report_project_rankings_import(
    request: Request,
    project_id: int,
    db: Session = Depends(get_db),
    _admin: User = Depends(admin_user),
):
    project, resp = _project_or_redirect(project_id, db, request)
    if resp: return resp
    form = await request.form()
    csv_text = (form.get("csv_text") or "").strip()
    upload = form.get("csv_file")
    rows_data = []
    if upload and hasattr(upload, "read"):
        try:
            raw = await upload.read()
            fname = (getattr(upload, "filename", "") or "").lower()
            if raw:
                if fname.endswith(".xlsx") or fname.endswith(".xlsm"):
                    try:
                        import openpyxl
                        wb = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
                        ws = wb.active
                        vals = list(ws.iter_rows(values_only=True))
                        wb.close()
                        if vals:
                            headers = [str(h or "").strip() for h in vals[0]]
                            for row in vals[1:]:
                                rows_data.append({headers[i]: ("" if row[i] is None else str(row[i]).strip()) for i in range(min(len(headers), len(row)))})
                    except Exception:
                        rows_data = []
                if not rows_data:
                    csv_text = raw.decode("utf-8-sig", errors="ignore")
        except Exception:
            pass
    if not rows_data:
        if not csv_text:
            flash_error(request, "Provide CSV text or upload a CSV/XLSX file.")
            return RedirectResponse(f"/seo-reports/projects/{project.id}/rankings", status_code=303)
        import csv as _csv, io as _io
        sample = csv_text[:4096]
        try:
            dialect = _csv.Sniffer().sniff(sample, delimiters=",\t;|")
        except Exception:
            dialect = _csv.excel
        reader = _csv.DictReader(_io.StringIO(csv_text), dialect=dialect)
        if not reader.fieldnames:
            flash_error(request, "CSV header missing. Required columns: url, keyword.")
            return RedirectResponse(f"/seo-reports/projects/{project.id}/rankings", status_code=303)
        rows_data = [dict(r) for r in reader]
        # if no data rows and headers themselves look like url,keyword data, treat as headerless single row
        if not rows_data and reader.fieldnames:
            fns = [str(f or "").strip() for f in reader.fieldnames]
            if len(fns) >= 2 and ("http" in fns[0].lower() or "." in fns[0]) and not any(x in fns[0].lower() for x in ["url","website","page"]):
                rows_data = [{"url": fns[0], "keyword": fns[1]}]

    def _find_keys(keys):
        fm = {(str(k) or "").strip().lower().lstrip("\ufeff"): k for k in keys}
        u = fm.get("url") or fm.get("website") or fm.get("page") or fm.get("page url")
        k = fm.get("keyword") or fm.get("primary_keyword") or fm.get("primary keyword") or fm.get("keywords") or fm.get("target keyword")
        return u, k

    url_key = kw_key = None
    if rows_data:
        url_key, kw_key = _find_keys(rows_data[0].keys())
    # if headers not found, try to detect headerless 2-col data or title row
    if (not url_key or not kw_key) and rows_data:
        # try skipping first row if it looks like a title/report name
        if len(rows_data) > 1:
            url_key2, kw_key2 = _find_keys(rows_data[1].keys())
            if url_key2 and kw_key2:
                rows_data = rows_data[1:]
                url_key, kw_key = url_key2, kw_key2
    if (not url_key or not kw_key) and rows_data:
        # headerless: if first row has 2 values and first looks like URL/domain
        vals = [str(v or "").strip() for v in rows_data[0].values()]
        vals = [v for v in vals if v != ""]
        if len(vals) >= 2 and ("http" in vals[0].lower() or "." in vals[0]):
            # original fieldnames might actually be first data row
            orig = [str(k or "").strip() for k in (rows_data[0].keys())]
            rebuilt = []
            if len(orig) >= 2 and ("http" in orig[0].lower() or "." in orig[0]) and not any(x in orig[0].lower() for x in ["url","website","page","keyword"]):
                rebuilt.append({"url": orig[0], "keyword": orig[1]})
            for r in rows_data:
                rv = list(r.values())
                rebuilt.append({"url": str(rv[0] or "").strip(), "keyword": str(rv[1] or "").strip() if len(rv)>1 else ""})
            rows_data = rebuilt
            url_key, kw_key = "url", "keyword"
    if not url_key or not kw_key:
        # final fallback: parse raw lines as url,keyword
        raw_text = csv_text or ""
        if not raw_text and rows_data:
            raw_text = "\n".join([",".join([str(v or '') for v in r.values()]) for r in rows_data])
        lines = [ln.strip() for ln in raw_text.splitlines() if ln.strip()]
        parsed = []
        import csv as _csv2, io as _io2
        for ln in lines:
            try:
                parts = next(_csv2.reader(_io2.StringIO(ln)))
            except Exception:
                parts = [p.strip() for p in ln.split(",", 1)]
            parts = [p.strip().lstrip("\ufeff") for p in parts if p is not None]
            if len(parts) < 2:
                continue
            a, b = parts[0], parts[1]
            if a.lower() in {"url","website","page","page url"} and b.lower() in {"keyword","primary_keyword","primary keyword","keywords","target keyword"}:
                continue
            if "http" in a.lower() or "." in a:
                parsed.append({"url": a, "keyword": b})
        if parsed:
            rows_data = parsed
            url_key, kw_key = "url", "keyword"
        else:
            found = list(rows_data[0].keys()) if rows_data else []
            flash_error(request, f"CSV must include url and keyword columns. Found headers: {', '.join([str(f) for f in found])}. Use format: url,keyword")
            return RedirectResponse(f"/seo-reports/projects/{project.id}/rankings", status_code=303)
    added = updated = skipped = 0
    seen_urls = set((r[0] for r in db.execute(select(SeoReportRankingTarget.url).where(SeoReportRankingTarget.project_id==project.id)).all()))
    seen_kws = set(((r[0] or "").strip().lower() for r in db.execute(select(SeoReportRankingTarget.keyword).where(SeoReportRankingTarget.project_id==project.id)).all()))
    for r in rows_data:
        url = (r.get(url_key) or "").strip(); kw = (r.get(kw_key) or "").strip()
        if not url or not kw: skipped += 1; continue
        try: url = normalize_url(url)
        except Exception: skipped += 1; continue
        kw_key_norm = kw.strip().lower()
        if url in seen_urls or kw_key_norm in seen_kws:
            skipped += 1
            continue
        db.add(SeoReportRankingTarget(project_id=project.id, url=url, keyword=kw[:500], is_active=True))
        seen_urls.add(url); seen_kws.add(kw_key_norm); added += 1
    db.commit()
    flash_success(request, f"Import complete: {added} added, {skipped} skipped (duplicates/invalid).")
    return RedirectResponse(f"/seo-reports/projects/{project.id}/rankings", status_code=303)


@router.post("/seo-reports/projects/{project_id}/rankings/add")
def seo_report_project_rankings_add(request: Request, project_id: int, db: Session = Depends(get_db), _admin: User = Depends(admin_user), url: str = Form(""), keyword: str = Form("")):
    project, resp = _project_or_redirect(project_id, db, request)
    if resp: return resp
    url = (url or "").strip(); keyword = (keyword or "").strip()
    if not url or not keyword:
        flash_error(request, "URL and keyword are required.")
        return RedirectResponse(f"/seo-reports/projects/{project.id}/rankings", status_code=303)
    try: url = normalize_url(url)
    except Exception as e:
        flash_error(request, f"Invalid URL: {e}")
        return RedirectResponse(f"/seo-reports/projects/{project.id}/rankings", status_code=303)
    kw_norm = keyword.strip().lower()
    dup_combo = db.execute(select(SeoReportRankingTarget).where(SeoReportRankingTarget.project_id==project.id, SeoReportRankingTarget.url==url, func.lower(SeoReportRankingTarget.keyword)==kw_norm)).scalars().first()
    if dup_combo:
        flash_error(request, "Duplicate: this URL + keyword already exists for this project.")
        return RedirectResponse(f"/seo-reports/projects/{project.id}/rankings", status_code=303)
    dup_url = db.execute(select(SeoReportRankingTarget).where(SeoReportRankingTarget.project_id==project.id, SeoReportRankingTarget.url==url)).scalars().first()
    if dup_url:
        flash_error(request, "This URL is already added for this project.")
        return RedirectResponse(f"/seo-reports/projects/{project.id}/rankings", status_code=303)
    dup_kw = db.execute(select(SeoReportRankingTarget).where(SeoReportRankingTarget.project_id==project.id, func.lower(SeoReportRankingTarget.keyword)==kw_norm)).scalars().first()
    if dup_kw:
        flash_error(request, "This keyword is already added for this project.")
        return RedirectResponse(f"/seo-reports/projects/{project.id}/rankings", status_code=303)
    db.add(SeoReportRankingTarget(project_id=project.id, url=url, keyword=keyword[:500], is_active=True))
    db.commit(); flash_success(request, "Ranking target added.")
    return RedirectResponse(f"/seo-reports/projects/{project.id}/rankings", status_code=303)


@router.post("/seo-reports/projects/{project_id}/rankings/{target_id}/edit")
def seo_report_project_rankings_edit(request: Request, project_id: int, target_id: int, db: Session = Depends(get_db), _admin: User = Depends(admin_user), url: str = Form(""), keyword: str = Form("")):
    project, resp = _project_or_redirect(project_id, db, request)
    if resp: return resp
    t = db.get(SeoReportRankingTarget, target_id)
    if not t or t.project_id != project.id:
        flash_error(request, "Target not found."); return RedirectResponse(f"/seo-reports/projects/{project.id}/rankings", status_code=303)
    url = (url or "").strip(); keyword = (keyword or "").strip()
    if not url or not keyword:
        flash_error(request, "URL and keyword are required."); return RedirectResponse(f"/seo-reports/projects/{project.id}/rankings", status_code=303)
    try: url = normalize_url(url)
    except Exception as e:
        flash_error(request, f"Invalid URL: {e}"); return RedirectResponse(f"/seo-reports/projects/{project.id}/rankings", status_code=303)
    kw_norm = keyword.strip().lower()
    dup_combo = db.execute(select(SeoReportRankingTarget).where(SeoReportRankingTarget.project_id==project.id, SeoReportRankingTarget.url==url, func.lower(SeoReportRankingTarget.keyword)==kw_norm, SeoReportRankingTarget.id != t.id)).scalars().first()
    if dup_combo:
        flash_error(request, "Duplicate: this URL + keyword already exists for this project.")
        return RedirectResponse(f"/seo-reports/projects/{project.id}/rankings", status_code=303)
    dup_url = db.execute(select(SeoReportRankingTarget).where(SeoReportRankingTarget.project_id==project.id, SeoReportRankingTarget.url==url, SeoReportRankingTarget.id != t.id)).scalars().first()
    if dup_url:
        flash_error(request, "This URL is already added for this project.")
        return RedirectResponse(f"/seo-reports/projects/{project.id}/rankings", status_code=303)
    dup_kw = db.execute(select(SeoReportRankingTarget).where(SeoReportRankingTarget.project_id==project.id, func.lower(SeoReportRankingTarget.keyword)==kw_norm, SeoReportRankingTarget.id != t.id)).scalars().first()
    if dup_kw:
        flash_error(request, "This keyword is already added for this project.")
        return RedirectResponse(f"/seo-reports/projects/{project.id}/rankings", status_code=303)
    t.url = url; t.keyword = keyword[:500]; db.commit(); flash_success(request, "Target updated.")
    return RedirectResponse(f"/seo-reports/projects/{project.id}/rankings", status_code=303)


@router.post("/seo-reports/projects/{project_id}/rankings/{target_id}/delete")
def seo_report_project_rankings_delete(request: Request, project_id: int, target_id: int, db: Session = Depends(get_db), _admin: User = Depends(admin_user)):
    project, resp = _project_or_redirect(project_id, db, request)
    if resp: return resp
    t = db.get(SeoReportRankingTarget, target_id)
    if not t or t.project_id != project.id:
        flash_error(request, "Target not found."); return RedirectResponse(f"/seo-reports/projects/{project.id}/rankings", status_code=303)
    db.delete(t); db.commit(); flash_success(request, "Ranking target deleted.")
    return RedirectResponse(f"/seo-reports/projects/{project.id}/rankings", status_code=303)


@router.post("/seo-reports/projects/{project_id}/rankings/{target_id}/toggle-tracking")
def seo_report_project_rankings_toggle_tracking(request: Request, project_id: int, target_id: int, db: Session = Depends(get_db), _admin: User = Depends(admin_user)):
    project, resp = _project_or_redirect(project_id, db, request)
    if resp: return resp
    t = db.get(SeoReportRankingTarget, target_id)
    if not t or t.project_id != project.id:
        flash_error(request, "Target not found.")
        return RedirectResponse(f"/seo-reports/projects/{project.id}/rankings", status_code=303)
    t.is_active = not bool(t.is_active)
    db.commit()
    flash_success(request, f"Tracking {'enabled' if t.is_active else 'disabled'} for this keyword.")
    return RedirectResponse(request.headers.get("referer") or f"/seo-reports/projects/{project.id}/rankings", status_code=303)


# --- Location suggestions (Google-first, Serper, bundled fallback) ---
_SERPER_LOCATION_FALLBACK = [
    "Chennai, Tamil Nadu, India","Coimbatore, Tamil Nadu, India","Madurai, Tamil Nadu, India","Tiruchirappalli, Tamil Nadu, India","Salem, Tamil Nadu, India","Tirunelveli, Tamil Nadu, India","Erode, Tamil Nadu, India","Vellore, Tamil Nadu, India","Thoothukudi, Tamil Nadu, India","Thanjavur, Tamil Nadu, India",
    "Bengaluru, Karnataka, India","Mysuru, Karnataka, India","Mangaluru, Karnataka, India","Hubballi, Karnataka, India",
    "Hyderabad, Telangana, India","Warangal, Telangana, India",
    "Mumbai, Maharashtra, India","Pune, Maharashtra, India","Nagpur, Maharashtra, India","Nashik, Maharashtra, India",
    "Delhi, India","New Delhi, Delhi, India","Gurugram, Haryana, India","Noida, Uttar Pradesh, India","Ghaziabad, Uttar Pradesh, India","Lucknow, Uttar Pradesh, India","Kanpur, Uttar Pradesh, India","Agra, Uttar Pradesh, India","Varanasi, Uttar Pradesh, India",
    "Kolkata, West Bengal, India","Ahmedabad, Gujarat, India","Surat, Gujarat, India","Jaipur, Rajasthan, India","Kochi, Kerala, India","Thiruvananthapuram, Kerala, India","Bhopal, Madhya Pradesh, India","Indore, Madhya Pradesh, India","Patna, Bihar, India","Chandigarh, India","Bhubaneswar, Odisha, India","Visakhapatnam, Andhra Pradesh, India","Vijayawada, Andhra Pradesh, India",
    "Tamil Nadu, India","Karnataka, India","Kerala, India","Maharashtra, India","Delhi, India","Gujarat, India","Telangana, India","West Bengal, India","Rajasthan, India","Uttar Pradesh, India","Andhra Pradesh, India",
    "India","United States","United Kingdom","Australia","Canada","Singapore","United Arab Emirates",
    "Sydney, New South Wales, Australia","Melbourne, Victoria, Australia","Brisbane, Queensland, Australia","Perth, Western Australia, Australia","Adelaide, South Australia, Australia",
    "London, England, United Kingdom","Manchester, England, United Kingdom","Birmingham, England, United Kingdom",
    "New York, New York, United States","Los Angeles, California, United States","Chicago, Illinois, United States","Houston, Texas, United States","San Francisco, California, United States",
    "Dubai, Dubai, United Arab Emirates","Abu Dhabi, Abu Dhabi, United Arab Emirates","Singapore",
]

def _location_suggestions(q: str, *, google_api_key: str = "", serper_api_key: str = "") -> list[dict]:
    q = (q or "").strip()
    if len(q) < 2:
        return []
    # 1) Google Places Autocomplete (if key configured)
    if google_api_key:
        try:
            r = httpx.get(
                "https://maps.googleapis.com/maps/api/place/autocomplete/json",
                params={"input": q, "key": google_api_key, "types": "(regions)"},
                timeout=8.0,
            )
            if r.status_code < 400:
                data = r.json() or {}
                preds = data.get("predictions") or []
                out = []
                for p in preds:
                    name = str((p or {}).get("description") or "").strip()
                    if name:
                        out.append({"name": name})
                if out:
                    return out[:10]
        except Exception:
            pass
    # 2) Serper locations (if available)
    if serper_api_key:
        for url, params in [
            ("https://google.serper.dev/locations", {"q": q}),
        ]:
            try:
                r = httpx.get(url, params=params, headers={"X-API-KEY": serper_api_key}, timeout=8.0)
                if r.status_code >= 400:
                    continue
                data = r.json()
                items = data if isinstance(data, list) else data.get("locations") or data.get("results") or []
                out = []
                for it in items:
                    if isinstance(it, str):
                        name = it
                    elif isinstance(it, dict):
                        name = it.get("name") or it.get("location") or it.get("canonicalName") or ""
                    else:
                        name = ""
                    name = str(name).strip()
                    if name:
                        out.append({"name": name})
                if out:
                    seen=set(); dedup=[]
                    for o in out:
                        k=o["name"].lower()
                        if k in seen: continue
                        seen.add(k); dedup.append(o)
                    return dedup[:10]
            except Exception:
                continue
    # 3) Bundled fallback
    ql = q.lower()
    matches = [loc for loc in _SERPER_LOCATION_FALLBACK if ql in loc.lower()]
    matches.sort(key=lambda s: (0 if s.lower().startswith(ql) else 1, s.lower()))
    return [{"name": m} for m in matches[:10]]


@router.get("/seo-reports/serper/locations")
def seo_reports_serper_locations(q: str = "", _admin: User = Depends(admin_user)):
    settings = get_settings()
    google_api_key = (getattr(settings, "google_maps_api_key", "") or "").strip()
    serper_api_key = (getattr(settings, "serper_api_key", "") or "").strip()
    return {"locations": _location_suggestions(q, google_api_key=google_api_key, serper_api_key=serper_api_key)}


_SERPER_JOBS: dict[str, dict] = {}
_SERPER_JOBS_LOCK = threading.Lock()


def _serper_job_snapshot(job_id: str) -> dict | None:
    with _SERPER_JOBS_LOCK:
        job = _SERPER_JOBS.get(job_id)
        return dict(job) if job else None


def _serper_job_update(job_id: str, **fields):
    with _SERPER_JOBS_LOCK:
        job = _SERPER_JOBS.get(job_id)
        if job:
            job.update(fields)


def _run_serper_job(job_id: str, project_id: int, target_ids: list[int], checked_date: date, location: str, gl: str, hl: str, max_pages: int):
    db = SessionLocal()
    try:
        settings = get_settings()
        api_key = (getattr(settings, "serper_api_key", "") or "").strip()
        if not api_key:
            _serper_job_update(job_id, status="error", message="SERPER_API_KEY not configured.", finished=True)
            return
        targets = list(db.execute(
            select(SeoReportRankingTarget).where(
                SeoReportRankingTarget.id.in_(target_ids),
                SeoReportRankingTarget.project_id == project_id,
            )
        ).scalars().all())
        total = len(targets)
        _serper_job_update(job_id, total=total, status="running")
        updated = not_found = errors = credits_used = 0
        with httpx.Client(timeout=60.0) as client:
            for idx, t in enumerate(targets, start=1):
                snap = _serper_job_snapshot(job_id)
                if snap and snap.get("cancel_requested"):
                    _serper_job_update(job_id, status="cancelled", message="Cancelled by user.", finished=True, updated=updated, not_found=not_found, errors=errors, credits_used=credits_used, processed=idx-1)
                    db.commit()
                    return
                _serper_job_update(job_id, current=idx, current_keyword=t.keyword)
                try:
                    found_abs = found_page = found_pos = None
                    alt_found = None  # (url, page, pos_on_page, abs)
                    resp = None
                    for page in range(1, max_pages + 1):
                        snap = _serper_job_snapshot(job_id)
                        if snap and snap.get("cancel_requested"):
                            _serper_job_update(job_id, status="cancelled", message="Cancelled by user.", finished=True, updated=updated, not_found=not_found, errors=errors, credits_used=credits_used, processed=idx-1)
                            db.commit()
                            return
                        payload = {"q": t.keyword, "page": page, "num": 10, "hl": hl}
                        if gl: payload["gl"] = gl
                        if location: payload["location"] = location
                        resp = client.post(
                            "https://google.serper.dev/search",
                            headers={"X-API-KEY": api_key, "Content-Type": "application/json"},
                            json=payload,
                        )
                        if resp.status_code >= 400:
                            errors += 1
                            found_abs = found_page = found_pos = None
                            break
                        data = resp.json() if resp.content else {}
                        credits_used += int(data.get("credits") or 1)
                        organic = data.get("organic") or []
                        if not organic:
                            break
                        target_norm = _norm_serp_url(t.url)
                        target_host = target_norm.split("/")[0] if target_norm else ""
                        for item in organic:
                            raw_link = str(item.get("link") or "")
                            link = _norm_serp_url(raw_link)
                            pos = item.get("position")
                            if not link or pos is None:
                                continue
                            try:
                                pos_i = int(pos)
                            except Exception:
                                continue
                            abs_pos = (page - 1) * 10 + pos_i
                            # Exact target URL match - stop
                            if link == target_norm or link.startswith(target_norm) or target_norm.startswith(link):
                                found_page = page
                                found_pos = pos_i
                                found_abs = abs_pos
                                break
                            # Same domain, different URL - record first alternate, keep searching for exact
                            link_host = link.split("/")[0] if link else ""
                            if target_host and link_host == target_host and alt_found is None:
                                alt_found = (raw_link, page, pos_i, abs_pos)
                        if found_abs is not None:
                            break
                    if resp is not None and resp.status_code >= 400:
                        db.commit()
                        _serper_job_update(job_id, updated=updated, not_found=not_found, errors=errors, credits_used=credits_used, processed=idx)
                        continue
                    if found_abs is None:
                        pos_val, serp_page, status = 0, 0, "not_ranking"
                        not_found += 1
                        note = None
                        if alt_found:
                            alt_url, alt_page, alt_pos, _alt_abs = alt_found
                            note = f"Different URL ranked: {alt_url} (page {alt_page}, pos {alt_pos})"
                    else:
                        pos_val, serp_page, status = found_abs, found_page, "ranking"
                        note = None
                    existing = db.execute(
                        select(SeoReportRankingUpdate).where(
                            SeoReportRankingUpdate.target_id == t.id,
                            SeoReportRankingUpdate.checked_date == checked_date,
                        )
                    ).scalar_one_or_none()
                    if existing:
                        existing.position = pos_val
                        existing.serp_page = serp_page
                        existing.status = status
                        existing.note = note
                    else:
                        db.add(SeoReportRankingUpdate(
                            target_id=t.id, checked_date=checked_date,
                            position=pos_val, serp_page=serp_page, status=status, note=note,
                        ))
                    updated += 1
                    db.commit()  # save partial results per target
                except Exception:
                    db.rollback()
                    errors += 1
                _serper_job_update(job_id, updated=updated, not_found=not_found, errors=errors, credits_used=credits_used, processed=idx)
            # final balance
            balance = None
            try:
                acct = client.get("https://google.serper.dev/account", headers={"X-API-KEY": api_key})
                if acct.status_code < 400:
                    balance = (acct.json() or {}).get("balance")
            except Exception:
                pass
            _serper_job_update(job_id, status="done", finished=True, balance=balance, updated=updated, not_found=not_found, errors=errors, credits_used=credits_used, processed=total,
                               message=f"SERP check complete: {updated} updated, {not_found} not in top {max_pages * 10}, {credits_used} credits used" + (f", {balance} credits remaining" if balance is not None else "") + (f", {errors} errors" if errors else "") + f" ({checked_date.isoformat()}).")
    except Exception as e:
        try: db.rollback()
        except Exception: pass
        _serper_job_update(job_id, status="error", finished=True, message=str(e))
    finally:
        db.close()


@router.post("/seo-reports/projects/{project_id}/rankings/check-serper")
async def seo_report_project_rankings_check_serper(request: Request, project_id: int, db: Session = Depends(get_db), _admin: User = Depends(admin_user)):
    project, resp = _project_or_redirect(project_id, db, request)
    if resp: return resp
    settings = get_settings()
    api_key = (getattr(settings, "serper_api_key", "") or "").strip()
    if not api_key:
        return JSONResponse({"ok": False, "error": "Serper API key is not configured. Set SERPER_API_KEY in environment/config."}, status_code=400)

    form = await request.form()
    raw_ids = form.getlist("target_ids")
    target_ids: list[int] = []
    for v in raw_ids:
        try: target_ids.append(int(v))
        except Exception: pass
    target_ids = list(dict.fromkeys(target_ids))
    if not target_ids:
        return JSONResponse({"ok": False, "error": "Select at least one keyword to check."}, status_code=400)

    checked_date_raw = (form.get("checked_date") or "").strip()
    try:
        checked_date = date.fromisoformat(checked_date_raw) if checked_date_raw else date.today()
    except Exception:
        checked_date = date.today()
    if checked_date > date.today():
        return JSONResponse({"ok": False, "error": "Future date is not allowed."}, status_code=400)

    location = (form.get("location") or "").strip()
    gl = (form.get("gl") or "").strip().lower()
    hl = (form.get("hl") or "en").strip().lower() or "en"
    try:
        max_pages = max(1, min(15, int(form.get("max_pages") or 10)))
    except Exception:
        max_pages = 10

    # validate targets belong to project
    valid_ids = [tid for (tid,) in db.execute(select(SeoReportRankingTarget.id).where(SeoReportRankingTarget.project_id == project.id, SeoReportRankingTarget.id.in_(target_ids))).all()]
    if not valid_ids:
        return JSONResponse({"ok": False, "error": "No valid targets selected for this project."}, status_code=400)

    job_id = uuid.uuid4().hex
    with _SERPER_JOBS_LOCK:
        _SERPER_JOBS[job_id] = {
            "job_id": job_id, "project_id": project.id, "status": "queued", "finished": False,
            "cancel_requested": False, "total": len(valid_ids), "processed": 0,
            "updated": 0, "not_found": 0, "errors": 0, "credits_used": 0,
            "balance": None, "message": "Starting...", "current_keyword": "",
        }
    thread = threading.Thread(target=_run_serper_job, args=(job_id, project.id, valid_ids, checked_date, location, gl, hl, max_pages), daemon=True)
    thread.start()
    return JSONResponse({"ok": True, "job_id": job_id, "total": len(valid_ids)})


@router.get("/seo-reports/serper-jobs/{job_id}")
def seo_reports_serper_job_status(job_id: str, _admin: User = Depends(admin_user)):
    job = _serper_job_snapshot(job_id)
    if not job:
        return JSONResponse({"ok": False, "error": "Job not found."}, status_code=404)
    return JSONResponse({"ok": True, **job})


@router.post("/seo-reports/serper-jobs/{job_id}/cancel")
def seo_reports_serper_job_cancel(job_id: str, _admin: User = Depends(admin_user)):
    job = _serper_job_snapshot(job_id)
    if not job:
        return JSONResponse({"ok": False, "error": "Job not found."}, status_code=404)
    _serper_job_update(job_id, cancel_requested=True, message="Cancel requested...")
    return JSONResponse({"ok": True})


@router.get("/seo-reports/projects/{project_id}/rankings/updates/by-date")
def seo_report_project_rankings_updates_by_date(request: Request, project_id: int, date_value: str, db: Session = Depends(get_db), _admin: User = Depends(admin_user)):
    project, resp = _project_or_redirect(project_id, db, request)
    if resp: return JSONResponse({"ok": False, "items": []})
    try:
        d = date.fromisoformat(date_value)
    except Exception:
        return JSONResponse({"ok": False, "items": []})
    targets = list(db.execute(select(SeoReportRankingTarget).where(SeoReportRankingTarget.project_id==project.id)).scalars().all())
    ids = [t.id for t in targets]
    rows = list(db.execute(select(SeoReportRankingUpdate).where(SeoReportRankingUpdate.target_id.in_(ids or [-1]), SeoReportRankingUpdate.checked_date==d)).scalars().all()) if ids else []
    return JSONResponse({"ok": True, "items": [{"target_id": r.target_id, "position": r.position, "serp_page": r.serp_page} for r in rows]})


@router.post("/seo-reports/projects/{project_id}/rankings/updates/bulk")
async def seo_report_project_rankings_updates_bulk(request: Request, project_id: int, db: Session = Depends(get_db), _admin: User = Depends(admin_user)):
    project, resp = _project_or_redirect(project_id, db, request)
    if resp: return resp
    form = await request.form()
    checked_date_raw = (form.get("checked_date") or "").strip()
    try: checked_date = date.fromisoformat(checked_date_raw)
    except Exception:
        flash_error(request, "Invalid checked date.")
        return RedirectResponse(f"/seo-reports/projects/{project.id}/rankings", status_code=303)
    if checked_date > date.today():
        flash_error(request, "Future date is not allowed. Use today or a past date.")
        return RedirectResponse(f"/seo-reports/projects/{project.id}/rankings", status_code=303)
    targets = list(db.execute(select(SeoReportRankingTarget).where(SeoReportRankingTarget.project_id==project.id, SeoReportRankingTarget.is_active == True)).scalars().all())  # noqa: E712
    saved = 0
    for t in targets:
        pos_raw = (form.get(f"position_{t.id}") or "").strip()
        page_raw = (form.get(f"serp_page_{t.id}") or "").strip()
        note_raw = (form.get(f"note_{t.id}") or "").strip()
        if pos_raw == "" and page_raw == "" and note_raw == "":
            continue
        try: pos = int(pos_raw)
        except Exception: pos = 0
        try: sp = int(page_raw)
        except Exception: sp = 0
        # validate: Position 0-30, SERP Page 0-10
        if pos < 0 or pos > 30:
            flash_error(request, "Position must be between 0 and 30.")
            return RedirectResponse(f"/seo-reports/projects/{project.id}/rankings", status_code=303)
        if sp < 0 or sp > 10:
            flash_error(request, "SERP Page must be between 0 and 10.")
            return RedirectResponse(f"/seo-reports/projects/{project.id}/rankings", status_code=303)
        st = "not_ranking" if pos == 0 else "ranked"
        existing = db.execute(select(SeoReportRankingUpdate).where(SeoReportRankingUpdate.target_id==t.id, SeoReportRankingUpdate.checked_date==checked_date)).scalar_one_or_none()
        if existing:
            existing.position = pos; existing.serp_page = sp; existing.status = st; existing.note = note_raw[:500] if note_raw else None
        else:
            db.add(SeoReportRankingUpdate(target_id=t.id, checked_date=checked_date, position=pos, serp_page=sp, status=st, note=note_raw[:500] if note_raw else None))
        saved += 1
    db.commit(); flash_success(request, f"SERP update saved for {saved} target(s) on {checked_date.isoformat()}.")
    return RedirectResponse(f"/seo-reports/projects/{project.id}/rankings", status_code=303)


def _ranking_history_pivot(project, db):
    targets = list(db.execute(select(SeoReportRankingTarget).where(SeoReportRankingTarget.project_id==project.id).order_by(SeoReportRankingTarget.created_at.asc(), SeoReportRankingTarget.id.asc())).scalars().all())
    updates = list(db.execute(
        select(SeoReportRankingUpdate).where(SeoReportRankingUpdate.target_id.in_([t.id for t in targets] or [-1]))
        .order_by(SeoReportRankingUpdate.checked_date.desc(), SeoReportRankingUpdate.id.desc())
    ).scalars().all()) if targets else []
    dates = sorted({u.checked_date for u in updates}, reverse=True)
    by_target = {}
    for u in updates:
        by_target.setdefault(u.target_id, {})[u.checked_date] = u
    rows = []
    for t in targets:
        cells = []
        for d in dates:
            u = by_target.get(t.id, {}).get(d)
            cells.append({"date": d, "serp_page": u.serp_page if u else None, "position": u.position if u else None, "status": u.status if u else None})
        rows.append({"target": t, "cells": cells})
    return targets, dates, rows


@router.get("/seo-reports/projects/{project_id}/rankings/history")
def seo_report_project_rankings_history_all(request: Request, project_id: int, db: Session = Depends(get_db), _admin: User = Depends(admin_user)):
    project, resp = _project_or_redirect(project_id, db, request)
    if resp: return resp
    _, dates, rows = _ranking_history_pivot(project, db)
    return render(request, "seo_reports/rankings_history.html", {
        "page_title": f"{project.name} - Ranking History",
        "project": project,
        "dates": dates,
        "rows": rows,
    })


@router.get("/seo-reports/projects/{project_id}/rankings/history/export")
def seo_report_project_rankings_history_export(request: Request, project_id: int, fmt: str = "csv", db: Session = Depends(get_db), _admin: User = Depends(admin_user)):
    project, resp = _project_or_redirect(project_id, db, request)
    if resp: return resp
    _, dates, rows = _ranking_history_pivot(project, db)
    out = io.StringIO()
    import csv as _csv
    w = _csv.writer(out)
    header = ["URL","Primary Keyword"]
    for d in dates:
        ds = d.strftime("%d/%m/%Y")
        header += [f"{ds} Page", f"{ds} Position"]
    w.writerow(header)
    for r in rows:
        t = r["target"]
        row = [t.url, t.keyword]
        for c in r["cells"]:
            sp = c["serp_page"]
            pos = c["position"]
            if pos is not None and pos != 0 and sp is not None and sp != 0:
                pos_on_page = pos - ((sp - 1) * 10)
            else:
                pos_on_page = ""
            row += [sp if sp is not None and sp != 0 else "", pos_on_page]
        w.writerow(row)
    filename = safe_filename(f"{project.name}-ranking-history")
    return StreamingResponse(io.BytesIO(("\ufeff" + out.getvalue()).encode("utf-8")), media_type="text/csv; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="{filename}.csv"'})


@router.get("/seo-reports/projects/{project_id}/rankings/{target_id}/history")
def seo_report_project_rankings_history(request: Request, project_id: int, target_id: int, db: Session = Depends(get_db), _admin: User = Depends(admin_user)):
    project, resp = _project_or_redirect(project_id, db, request)
    if resp: return resp
    t = db.get(SeoReportRankingTarget, target_id)
    if not t or t.project_id != project.id:
        return JSONResponse({"ok": False, "error": "Target not found."}, status_code=404)
    updates = list(db.execute(select(SeoReportRankingUpdate).where(SeoReportRankingUpdate.target_id==t.id).order_by(SeoReportRankingUpdate.checked_date.desc(), SeoReportRankingUpdate.id.desc())).scalars().all())
    out = []
    for i, u in enumerate(updates):
        prev = updates[i+1] if i+1 < len(updates) else None
        diff = None
        pos = u.position
        sp = u.serp_page
        pos_on_page = (pos - ((sp - 1) * 10)) if (pos is not None and pos != 0 and sp is not None and sp != 0) else None
        prev_pos = prev.position if prev else None
        prev_sp = prev.serp_page if prev else None
        prev_pos_on_page = (prev_pos - ((prev_sp - 1) * 10)) if (prev_pos is not None and prev_pos != 0 and prev_sp is not None and prev_sp != 0) else None
        if pos_on_page is not None and prev_pos_on_page is not None and sp == prev_sp:
            diff = prev_pos_on_page - pos_on_page  # positive = improved on same page
        elif pos is not None and prev_pos is not None:
            diff = prev_pos - pos
        out.append({
            "date": u.checked_date.isoformat(),
            "position": pos_on_page,
            "absolute_position": pos,
            "serp_page": sp,
            "diff": diff,
            "prev": prev_pos_on_page if prev_pos_on_page is not None else prev_pos,
        })
    return JSONResponse({"ok": True, "target": {"url": t.url, "keyword": t.keyword}, "updates": out})


@router.get("/seo-reports/projects/{project_id}/rankings/export")
def seo_report_project_rankings_export(request: Request, project_id: int, fmt: str = "csv", db: Session = Depends(get_db), _admin: User = Depends(admin_user)):
    project, resp = _project_or_redirect(project_id, db, request)
    if resp: return resp
    targets = list(db.execute(select(SeoReportRankingTarget).where(SeoReportRankingTarget.project_id==project.id).order_by(SeoReportRankingTarget.created_at.asc(), SeoReportRankingTarget.id.asc())).scalars().all())
    latest_by_target = {}
    if targets:
        ids = [t.id for t in targets]
        updates = list(db.execute(select(SeoReportRankingUpdate).where(SeoReportRankingUpdate.target_id.in_(ids)).order_by(SeoReportRankingUpdate.checked_date.desc(), SeoReportRankingUpdate.id.desc())).scalars().all())
        for u in updates:
            if u.target_id not in latest_by_target: latest_by_target[u.target_id] = u
    # Plain CSV format
    out = io.StringIO()
    import csv as _csv
    w = _csv.writer(out)
    w.writerow(["URL","Keyword","Last SERP","Page","Position","Change"])
    for t in targets:
        lu = latest_by_target.get(t.id)
        change = ""
        # compute change vs previous
        prev = db.execute(select(SeoReportRankingUpdate).where(SeoReportRankingUpdate.target_id==t.id).order_by(SeoReportRankingUpdate.checked_date.desc(), SeoReportRankingUpdate.id.desc()).offset(1).limit(1)).scalars().first()
        if lu and prev and lu.position is not None and prev.position is not None:
            diff = prev.position - lu.position
            if diff > 0: change = f"+{diff}"
            elif diff < 0: change = str(diff)
            else: change = "0"
        w.writerow([t.url, t.keyword, lu.checked_date.isoformat() if lu else "", lu.serp_page if lu and lu.serp_page is not None else "", lu.position if lu and lu.position is not None else "", change])
    filename = safe_filename(f"{project.name}-ranking-tracking")
    return StreamingResponse(io.BytesIO(("\ufeff" + out.getvalue()).encode("utf-8")), media_type="text/csv; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="{filename}.csv"'})


# ------------------------- Project Not Ranking -------------------------

@router.get("/seo-reports/projects/{project_id}/not-ranking")
def seo_report_project_not_ranking(request: Request, project_id: int, q: str = "", db: Session = Depends(get_db), _admin: User = Depends(admin_user)):
    project, resp = _project_or_redirect(project_id, db, request)
    if resp: return resp
    targets = list(db.execute(select(SeoReportRankingTarget).where(SeoReportRankingTarget.project_id==project.id).order_by(SeoReportRankingTarget.created_at.asc(), SeoReportRankingTarget.id.asc())).scalars().all())
    latest_by_target = {}
    if targets:
        ids = [t.id for t in targets]
        updates = list(db.execute(select(SeoReportRankingUpdate).where(SeoReportRankingUpdate.target_id.in_(ids)).order_by(SeoReportRankingUpdate.checked_date.desc(), SeoReportRankingUpdate.id.desc())).scalars().all())
        for u in updates:
            if u.target_id not in latest_by_target:
                latest_by_target[u.target_id] = u
    ql = (q or "").strip().lower()
    rows = []
    total = 0
    counts = {"not_ranking": 0, "optimized": 0, "ranked": 0}
    for t in targets:
        lu = latest_by_target.get(t.id)
        pos = lu.position if lu else None
        not_ranking = (lu is None) or (pos is None) or (pos == 0)
        if not not_ranking:
            continue
        total += 1
        st = (lu.status if lu else "not_ranking") or "not_ranking"
        if st in {"not_worked","not_optimized","not_updated"}: st = "not_ranking"
        if st not in {"not_ranking", "optimized", "ranked"}: st = "not_ranking"
        counts[st] = counts.get(st, 0) + 1
        if ql and ql not in (t.url or "").lower() and ql not in (t.keyword or "").lower():
            continue
        rows.append({"target": t, "latest": lu, "status": st})
    return render(request, "seo_reports/not_ranking.html", {
        "page_title": f"{project.name} - Not Ranking",
        "project": project,
        "rows": rows,
        "q": q,
        "total_count": total,
        "counts": counts,
        "today": date.today().isoformat(),
    })


@router.get("/seo-reports/projects/{project_id}/not-ranking/export")
def seo_report_project_not_ranking_export(request: Request, project_id: int, q: str = "", fmt: str = "csv", db: Session = Depends(get_db), _admin: User = Depends(admin_user)):
    project, resp = _project_or_redirect(project_id, db, request)
    if resp: return resp
    targets = list(db.execute(select(SeoReportRankingTarget).where(SeoReportRankingTarget.project_id==project.id).order_by(SeoReportRankingTarget.created_at.asc(), SeoReportRankingTarget.id.asc())).scalars().all())
    latest_by_target = {}
    if targets:
        ids = [t.id for t in targets]
        updates = list(db.execute(select(SeoReportRankingUpdate).where(SeoReportRankingUpdate.target_id.in_(ids)).order_by(SeoReportRankingUpdate.checked_date.desc(), SeoReportRankingUpdate.id.desc())).scalars().all())
        for u in updates:
            if u.target_id not in latest_by_target: latest_by_target[u.target_id] = u
    ql = (q or "").strip().lower()
    out = io.StringIO(); import csv as _csv; w=_csv.writer(out)
    w.writerow(["URL","Keyword","Last SERP","Status","Status Updated"])
    for t in targets:
        lu = latest_by_target.get(t.id)
        pos = lu.position if lu else None
        not_ranking = (lu is None) or (pos is None) or (pos == 0)
        if not not_ranking: continue
        st = (lu.status if lu else "not_ranking") or "not_ranking"
        if st in {"not_worked","not_optimized","not_updated"}: st = "not_ranking"
        if st not in {"not_ranking","optimized","ranked"}: st = "not_ranking"
        if ql and ql not in (t.url or "").lower() and ql not in (t.keyword or "").lower(): continue
        label = "Ranked" if st=="ranked" else ("Optimized" if st=="optimized" else "Not Ranking")
        upd_dt = (lu.status_date or lu.checked_date) if lu else None
        updated = upd_dt.strftime('%d/%m/%Y') if upd_dt else ""
        w.writerow([t.url, t.keyword, lu.checked_date.isoformat() if lu else "", label, updated])
    filename = safe_filename(f"{project.name}-not-ranking")
    return StreamingResponse(io.BytesIO(("\ufeff"+out.getvalue()).encode("utf-8")), media_type="text/csv; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="{filename}.csv"'})


@router.post("/seo-reports/projects/{project_id}/not-ranking/{target_id}/status")
async def seo_report_project_not_ranking_status(request: Request, project_id: int, target_id: int, db: Session = Depends(get_db), _admin: User = Depends(admin_user)):
    project, resp = _project_or_redirect(project_id, db, request)
    if resp: return JSONResponse({"ok": False, "error": "Project not found"}, status_code=404)
    t = db.get(SeoReportRankingTarget, target_id)
    if not t or t.project_id != project.id:
        return JSONResponse({"ok": False, "error": "Target not found"}, status_code=404)
    form = await request.form()
    status = (form.get("status") or "").strip().lower()
    if status in {"not_worked","not_optimized"}: status = "not_ranking"
    if status not in {"not_ranking", "optimized", "ranked"}:
        return JSONResponse({"ok": False, "error": "Invalid status"}, status_code=400)
    status_date_raw = (form.get("status_updated") or "").strip()
    try:
        status_date = date.fromisoformat(status_date_raw) if status_date_raw else None
    except Exception:
        status_date = None
    if status_date and status_date > date.today():
        return JSONResponse({"ok": False, "error": "Future date not allowed"}, status_code=400)
    lu = db.execute(select(SeoReportRankingUpdate).where(SeoReportRankingUpdate.target_id==t.id).order_by(SeoReportRankingUpdate.checked_date.desc(), SeoReportRankingUpdate.id.desc())).scalars().first()
    if lu:
        lu.status = status
        if status_date is not None:
            lu.status_date = status_date
        db.flush()
        updated_at = lu.status_date or lu.checked_date
    else:
        nr = SeoReportRankingUpdate(target_id=t.id, checked_date=date.today(), position=0, serp_page=0, status=status, note=None, status_date=status_date)
        db.add(nr)
        db.flush()
        updated_at = nr.status_date or nr.checked_date
    db.commit()
    return JSONResponse({"ok": True, "status": status, "updated_at": updated_at.strftime('%d/%m/%Y') if updated_at else ""})



# ---------------------------------------------------------------------------
# Weekly Reports
# ---------------------------------------------------------------------------

def _weekly_default_overview() -> list[dict[str, str]]:
    return weekly_report_service.default_overview_items()


def _weekly_default_offpage() -> list[dict[str, str]]:
    return weekly_report_service.default_offpage_items()


def _weekly_report_to_dict(r: SeoReportWeeklyReport) -> dict:
    return {
        "project_name": r.project_name_snapshot or (r.project.name if r.project else ""),
        "project_start_date": weekly_report_service.format_date(r.project_start_date),
        "report_date": weekly_report_service.format_date(r.report_date),
        "status": r.status or "Draft",
        "client_greeting": r.client_greeting or "Dear Client,",
        "intro_text": r.intro_text or "",
        "overview_items": r.overview_items or [],
        "onpage_title": r.onpage_title or "ON-PAGE :",
        "onpage_items": r.onpage_items or [],
        "offpage_title": r.offpage_title or "OFF PAGE:",
        "offpage_items": r.offpage_items or [],
        "closing_text": r.closing_text or "Best regards,\nFreshora Digital Technologies",
    }


def _weekly_form_defaults(project: SeoReportProject | None = None, report_date: date | None = None) -> dict:
    name = project.name if project else ""
    start = project.start_date if project else None
    rd = report_date or date.today()
    intro = f"Here is the current status update for the {name} for this week." if name else "Here is the current status update for this week."
    return {
        "project_name_snapshot": name,
        "project_start_date": start.isoformat() if start else "",
        "report_date": rd.isoformat(),
        "status": "Draft",
        "client_greeting": "Dear Client,",
        "intro_text": intro,
        "overview_items": _weekly_default_overview(),
        "onpage_title": "ON-PAGE :",
        "onpage_items": [],
        "offpage_title": "OFF PAGE:",
        "offpage_items": _weekly_default_offpage(),
        "closing_text": "Best regards,\nFreshora Digital Technologies",
    }


def _parse_kv_items(labels: list[str], values: list[str]) -> list[dict[str, str]]:
    items = []
    for l, v in zip(labels, values):
        label = (l or "").strip()
        value = (v or "").strip()
        if label or value:
            items.append({"label": label, "value": value})
    return items


def _parse_bullet_items(values: list[str]) -> list[str]:
    out = []
    for v in values:
        s = (v or "").strip()
        if s:
            out.append(s)
    return out


async def _weekly_payload_from_form(request: Request) -> dict:
    form = await request.form()
    def getlist(key):
        # Starlette FormData.getlist
        try:
            return list(form.getlist(key))
        except Exception:
            v = form.get(key)
            return [v] if v is not None else []
    report_date = _parse_date(form.get("report_date"))
    project_start_date = _parse_date(form.get("project_start_date"))
    overview = _parse_kv_items(getlist("overview_label"), getlist("overview_value"))
    onpage = _parse_bullet_items(getlist("onpage_item"))
    offpage = _parse_kv_items(getlist("offpage_label"), getlist("offpage_value"))
    return {
        "project_id": int(form.get("project_id") or 0),
        "project_name_snapshot": (form.get("project_name_snapshot") or "").strip(),
        "project_start_date": project_start_date,
        "report_date": report_date,
        "status": "Saved",
        "client_greeting": (form.get("client_greeting") or "Dear Client,").strip() or "Dear Client,",
        "intro_text": (form.get("intro_text") or "").strip(),
        "overview_items": overview,
        "onpage_title": (form.get("onpage_title") or "ON-PAGE :").strip() or "ON-PAGE :",
        "onpage_items": onpage,
        "offpage_title": (form.get("offpage_title") or "OFF PAGE:").strip() or "OFF PAGE:",
        "offpage_items": offpage,
        "closing_text": (form.get("closing_text") or "").strip() or "Best regards,\nFreshora Digital Technologies",
    }


@router.get("/seo-reports/weekly-reports")
def seo_report_weekly_reports(request: Request, project_id: str = "", q: str = "", date: str = "", db: Session = Depends(get_db), _admin: User = Depends(admin_user)):
    projects = list(db.execute(select(SeoReportProject).order_by(SeoReportProject.name.asc())).scalars().all())
    stmt = select(SeoReportWeeklyReport).order_by(SeoReportWeeklyReport.report_date.desc(), SeoReportWeeklyReport.id.desc())
    pid = int(project_id) if str(project_id).strip().isdigit() else None
    if pid:
        stmt = stmt.where(SeoReportWeeklyReport.project_id == pid)
    rd = _parse_date(date)
    if rd:
        stmt = stmt.where(SeoReportWeeklyReport.report_date == rd)
    reports = list(db.execute(stmt).scalars().all())
    project_map = {p.id: p for p in projects}
    needle = (q or "").strip().lower()
    rows = []
    for r in reports:
        p = project_map.get(r.project_id)
        pname = (p.name if p else r.project_name_snapshot) or ""
        if needle and needle not in pname.lower() and needle not in (r.client_greeting or "").lower() and needle not in (r.status or "").lower():
            continue
        rows.append({"r": r, "project": p})
    return render(request, "seo_reports/weekly_reports.html", {
        "page_title": "Weekly Reports",
        "projects": projects,
        "rows": rows,
        "selected_project_id": pid,
        "q": q or "",
        "filter_date": rd.isoformat() if rd else "",
    })


_weekly_sync_jobs: dict[int, dict] = {}
_weekly_sync_lock = threading.Lock()

def _run_weekly_sitemap_sync(project_id: int) -> None:
    try:
        with SessionLocal() as db:
            project = db.get(SeoReportProject, project_id)
            if not project:
                return
        result = asyncio.run(_sync_seo_report_pages(project))
        with _weekly_sync_lock:
            job = _weekly_sync_jobs.get(project_id, {})
            job.update({"running": False, "ok": bool(result.get("ok")), "error": result.get("error"), "finished_at": datetime.now(timezone.utc).isoformat()})
            _weekly_sync_jobs[project_id] = job
    except Exception as e:
        with _weekly_sync_lock:
            job = _weekly_sync_jobs.get(project_id, {})
            job.update({"running": False, "ok": False, "error": str(e), "finished_at": datetime.now(timezone.utc).isoformat()})
            _weekly_sync_jobs[project_id] = job

@router.get("/seo-reports/weekly-reports/prefill")
def seo_report_weekly_reports_prefill(request: Request, project_id: int, report_date: str = "", sync: int = 0, db: Session = Depends(get_db), _admin: User = Depends(admin_user)):
    project = db.get(SeoReportProject, project_id)
    if not project:
        return JSONResponse({"ok": False, "error": "Project not found"}, status_code=404)
    rd = _parse_date(report_date) or date.today()

    with _weekly_sync_lock:
        job = _weekly_sync_jobs.get(project_id, {})
        syncing = bool(job.get("running"))

    if sync == 1 and project.website_url and not syncing:
        with _weekly_sync_lock:
            _weekly_sync_jobs[project_id] = {"running": True, "started_at": datetime.now(timezone.utc).isoformat(), "ok": None, "error": None}
        t = threading.Thread(target=_run_weekly_sitemap_sync, args=(project_id,), daemon=True)
        t.start()
        syncing = True

    pages = list(db.execute(select(SeoReportPage).where(SeoReportPage.project_id == project_id)).scalars().all())
    total = len(pages)
    group_counts: dict[str, int] = {}
    for pg in pages:
        label = (pg.source or pg.page_type or "Other").strip() or "Other"
        group_counts[label] = group_counts.get(label, 0) + 1
    groups = sorted([{"label": k, "count": v} for k, v in group_counts.items()], key=lambda g: (-g["count"], g["label"].lower()))
    overview = [{"label": "Total Pages", "value": str(total)}]
    for g in groups:
        overview.append({"label": g["label"], "value": str(g["count"])})

    dabl = db.execute(select(SeoReportDabl).where(SeoReportDabl.project_id == project_id, SeoReportDabl.date <= rd).order_by(SeoReportDabl.date.desc())).scalars().first()
    offpage = _weekly_default_offpage()
    if dabl:
        offpage = [
            {"label": "Total Backlinks", "value": dabl.backlinks or dabl.backlinks_nowww or ""},
            {"label": "Total Referring Domains", "value": dabl.referring_domains or dabl.referring_domains_nowww or ""},
            {"label": "Domain Authority", "value": str(dabl.domain_authority) if dabl.domain_authority is not None else (str(dabl.domain_authority_nowww) if dabl.domain_authority_nowww is not None else "")},
        ]
    intro = f"Here is the current status update for the {project.name} for this week."
    with _weekly_sync_lock:
        job = _weekly_sync_jobs.get(project_id, {})
    return JSONResponse({"ok": True, "overview_items": overview, "offpage_items": offpage, "project_name": project.name, "project_start_date": project.start_date.isoformat() if project.start_date else "", "intro_text": intro, "syncing": syncing, "sync_error": job.get("error"), "synced": bool(job.get("finished_at")) and not syncing})


@router.get("/seo-reports/weekly-reports/new")
def seo_report_weekly_reports_new(request: Request, project_id: int | None = None, report_date: str = "", db: Session = Depends(get_db), _admin: User = Depends(admin_user)):
    projects = list(db.execute(select(SeoReportProject).order_by(SeoReportProject.name.asc())).scalars().all())
    project = db.get(SeoReportProject, project_id) if project_id else (projects[0] if projects else None)
    rd = _parse_date(report_date) or date.today()
    defaults = _weekly_form_defaults(project, rd)
    return render(request, "seo_reports/weekly_report_form.html", {
        "page_title": "New Weekly Report",
        "projects": projects,
        "selected_project": project,
        "form_data": defaults,
        "is_edit": False,
        "report_id": None,
        "whatsapp_text": weekly_report_service.build_whatsapp_text({
            "project_name": defaults["project_name_snapshot"],
            "project_start_date": defaults["project_start_date"],
            "report_date": defaults["report_date"],
            "status": defaults["status"],
            "client_greeting": defaults["client_greeting"],
            "intro_text": defaults["intro_text"],
            "overview_items": defaults["overview_items"],
            "onpage_title": defaults["onpage_title"],
            "onpage_items": defaults["onpage_items"],
            "offpage_title": defaults["offpage_title"],
            "offpage_items": defaults["offpage_items"],
            "closing_text": defaults["closing_text"],
        }),
    })


@router.post("/seo-reports/weekly-reports/new")
async def seo_report_weekly_reports_create(request: Request, db: Session = Depends(get_db), _admin: User = Depends(admin_user)):
    payload = await _weekly_payload_from_form(request)
    project = db.get(SeoReportProject, payload["project_id"])
    if not project:
        flash_error(request, "Project not found.")
        return RedirectResponse("/seo-reports/weekly-reports/new", status_code=303)
    if not payload["report_date"]:
        flash_error(request, "Weekly update date is required.")
        return RedirectResponse(f"/seo-reports/weekly-reports/new?project_id={project.id}", status_code=303)
    name = payload["project_name_snapshot"] or project.name
    intro = payload["intro_text"] or f"Here is the current status update for the {name} for this week."
    r = SeoReportWeeklyReport(
        project_id=project.id,
        project_name_snapshot=name,
        project_start_date=payload["project_start_date"],
        report_date=payload["report_date"],
        status="Saved",
        client_greeting=payload["client_greeting"],
        intro_text=intro,
        overview_items=payload["overview_items"],
        onpage_title=payload["onpage_title"],
        onpage_items=payload["onpage_items"],
        offpage_title=payload["offpage_title"],
        offpage_items=payload["offpage_items"],
        closing_text=payload["closing_text"],
    )
    db.add(r)
    db.commit()
    flash_success(request, "Weekly report saved.")
    return RedirectResponse(f"/seo-reports/weekly-reports/{r.id}/edit", status_code=303)


@router.get("/seo-reports/weekly-reports/{report_id}/edit")
def seo_report_weekly_reports_edit(request: Request, report_id: int, db: Session = Depends(get_db), _admin: User = Depends(admin_user)):
    r = db.get(SeoReportWeeklyReport, report_id)
    if not r:
        flash_error(request, "Weekly report not found.")
        return RedirectResponse("/seo-reports/weekly-reports", status_code=303)
    projects = list(db.execute(select(SeoReportProject).order_by(SeoReportProject.name.asc())).scalars().all())
    project = db.get(SeoReportProject, r.project_id)
    form_data = {
        "project_id": r.project_id,
        "project_name_snapshot": r.project_name_snapshot or (project.name if project else ""),
        "project_start_date": r.project_start_date.isoformat() if r.project_start_date else "",
        "report_date": r.report_date.isoformat() if r.report_date else "",
        "status": r.status or "Draft",
        "client_greeting": r.client_greeting or "Dear Client,",
        "intro_text": r.intro_text or "",
        "overview_items": r.overview_items or _weekly_default_overview(),
        "onpage_title": r.onpage_title or "ON-PAGE :",
        "onpage_items": r.onpage_items or [],
        "offpage_title": r.offpage_title or "OFF PAGE:",
        "offpage_items": r.offpage_items or _weekly_default_offpage(),
        "closing_text": r.closing_text or "Best regards,\nFreshora Digital Technologies",
    }
    wa = weekly_report_service.build_whatsapp_text(_weekly_report_to_dict(r))
    return render(request, "seo_reports/weekly_report_form.html", {
        "page_title": "Edit Weekly Report",
        "projects": projects,
        "selected_project": project,
        "form_data": form_data,
        "is_edit": True,
        "report_id": r.id,
        "whatsapp_text": wa,
    })


@router.post("/seo-reports/weekly-reports/{report_id}/edit")
async def seo_report_weekly_reports_update(request: Request, report_id: int, db: Session = Depends(get_db), _admin: User = Depends(admin_user)):
    r = db.get(SeoReportWeeklyReport, report_id)
    if not r:
        flash_error(request, "Weekly report not found.")
        return RedirectResponse("/seo-reports/weekly-reports", status_code=303)
    payload = await _weekly_payload_from_form(request)
    project = db.get(SeoReportProject, payload["project_id"])
    if not project:
        flash_error(request, "Project not found.")
        return RedirectResponse(f"/seo-reports/weekly-reports/{report_id}/edit", status_code=303)
    if not payload["report_date"]:
        flash_error(request, "Weekly update date is required.")
        return RedirectResponse(f"/seo-reports/weekly-reports/{report_id}/edit", status_code=303)
    name = payload["project_name_snapshot"] or project.name
    r.project_id = project.id
    r.project_name_snapshot = name
    r.project_start_date = payload["project_start_date"]
    r.report_date = payload["report_date"]
    r.status = "Saved"
    r.client_greeting = payload["client_greeting"]
    r.intro_text = payload["intro_text"] or f"Here is the current status update for the {name} for this week."
    r.overview_items = payload["overview_items"]
    r.onpage_title = payload["onpage_title"]
    r.onpage_items = payload["onpage_items"]
    r.offpage_title = payload["offpage_title"]
    r.offpage_items = payload["offpage_items"]
    r.closing_text = payload["closing_text"]
    db.commit()
    flash_success(request, "Weekly report updated.")
    return RedirectResponse(f"/seo-reports/weekly-reports/{report_id}/edit", status_code=303)


@router.post("/seo-reports/weekly-reports/{report_id}/delete")
def seo_report_weekly_reports_delete(request: Request, report_id: int, db: Session = Depends(get_db), _admin: User = Depends(admin_user)):
    r = db.get(SeoReportWeeklyReport, report_id)
    if not r:
        flash_error(request, "Weekly report not found.")
        return RedirectResponse("/seo-reports/weekly-reports", status_code=303)
    db.delete(r)
    db.commit()
    flash_success(request, "Weekly report deleted.")
    return RedirectResponse("/seo-reports/weekly-reports", status_code=303)


@router.get("/seo-reports/weekly-reports/{report_id}/export.docx")
def seo_report_weekly_reports_export_docx(report_id: int, db: Session = Depends(get_db), _admin: User = Depends(admin_user)):
    r = db.get(SeoReportWeeklyReport, report_id)
    if not r:
        raise HTTPException(status_code=404, detail="Weekly report not found")
    payload = build_docx_payload(r)
    data = weekly_report_service.build_docx(payload)
    name = (r.project_name_snapshot or "weekly-report").strip().replace("/", "-").replace("\\", "-")
    date_str = r.report_date.isoformat() if r.report_date else "report"
    filename = f"{name} - Weekly Report - {date_str}.docx"
    return StreamingResponse(io.BytesIO(data), media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document", headers={"Content-Disposition": f'attachment; filename="{filename}"'})


def build_docx_payload(r: SeoReportWeeklyReport) -> dict:
    return {
        "project_name": r.project_name_snapshot or (r.project.name if r.project else ""),
        "project_start_date": weekly_report_service.format_date(r.project_start_date),
        "report_date": weekly_report_service.format_date(r.report_date),
        "status": r.status or "Draft",
        "client_greeting": r.client_greeting or "Dear Client,",
        "intro_text": r.intro_text or "",
        "overview_items": r.overview_items or [],
        "onpage_title": r.onpage_title or "ON-PAGE :",
        "onpage_items": r.onpage_items or [],
        "offpage_title": r.offpage_title or "OFF PAGE:",
        "offpage_items": r.offpage_items or [],
        "closing_text": r.closing_text or "Best regards,\nFreshora Digital Technologies",
    }


@router.get("/seo-reports/weekly-reports/{report_id}/whatsapp")
def seo_report_weekly_reports_whatsapp(report_id: int, db: Session = Depends(get_db), _admin: User = Depends(admin_user)):
    r = db.get(SeoReportWeeklyReport, report_id)
    if not r:
        return JSONResponse({"ok": False, "error": "Not found"}, status_code=404)
    return JSONResponse({"ok": True, "text": weekly_report_service.build_whatsapp_text(build_docx_payload(r))})


@router.post("/seo-reports/weekly-reports/autosave")
async def seo_report_weekly_reports_autosave(request: Request, db: Session = Depends(get_db), _admin: User = Depends(admin_user)):
    payload = await _weekly_payload_from_form(request)
    form = await request.form()
    report_id_raw = (form.get("report_id") or "").strip()
    report_id = int(report_id_raw) if report_id_raw.isdigit() else None
    project = db.get(SeoReportProject, payload["project_id"]) if payload["project_id"] else None
    if not project:
        return JSONResponse({"ok": False, "error": "Project required"}, status_code=400)
    if not payload["report_date"]:
        payload["report_date"] = date.today()
    name = payload["project_name_snapshot"] or project.name
    intro = payload["intro_text"] or f"Here is the current status update for the {name} for this week."
    status = "Draft"
    r = db.get(SeoReportWeeklyReport, report_id) if report_id else None
    if r is None:
        r = SeoReportWeeklyReport(
            project_id=project.id,
            project_name_snapshot=name,
            project_start_date=payload["project_start_date"],
            report_date=payload["report_date"],
            status="Draft",
            client_greeting=payload["client_greeting"],
            intro_text=intro,
            overview_items=payload["overview_items"],
            onpage_title=payload["onpage_title"],
            onpage_items=payload["onpage_items"],
            offpage_title=payload["offpage_title"],
            offpage_items=payload["offpage_items"],
            closing_text=payload["closing_text"],
        )
        db.add(r)
        db.commit()
        db.refresh(r)
        return JSONResponse({"ok": True, "id": r.id, "status": r.status})
    r.project_id = project.id
    r.project_name_snapshot = name
    r.project_start_date = payload["project_start_date"]
    r.report_date = payload["report_date"]
    # avoid race where stale autosave overwrites a just-saved report
    recently_saved = False
    try:
        if (r.status or "").lower() == "saved" and r.updated_at:
            ua = r.updated_at
            if ua.tzinfo is None:
                ua = ua.replace(tzinfo=timezone.utc)
            recently_saved = (datetime.now(timezone.utc) - ua).total_seconds() < 8
    except Exception:
        recently_saved = False
    if not recently_saved:
        r.status = "Draft"
    r.client_greeting = payload["client_greeting"]
    r.intro_text = intro
    r.overview_items = payload["overview_items"]
    r.onpage_title = payload["onpage_title"]
    r.onpage_items = payload["onpage_items"]
    r.offpage_title = payload["offpage_title"]
    r.offpage_items = payload["offpage_items"]
    r.closing_text = payload["closing_text"]
    db.commit()
    return JSONResponse({"ok": True, "id": r.id, "status": r.status})
