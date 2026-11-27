"""Separate SEO Report module - independent from Backlink projects."""

from __future__ import annotations

import asyncio
import io
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import JSONResponse, RedirectResponse, StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..crawler import _safe_xml_entries, load_robots
from ..security import safe_fetch
from ..url_utils import host_in_scope
from ..database import SessionLocal, get_db
from ..dependencies import admin_user
from ..exporter import ReportData, csv_bytes, safe_filename, xlsx_bytes
from ..models import SeoReportImpression, SeoReportPage, SeoReportProject, SeoReportRankingTarget, SeoReportRankingUpdate, SeoReportTeamMember, SeoReportTeamMemberLeave, User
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
    name: str = Form(...),
    website_url: str = Form(""),
    status: str = Form("active"),
    team_member_id: int | None = Form(None),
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

    member = db.get(SeoReportTeamMember, team_member_id) if team_member_id else None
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
    flash_success(request, f"Project “{project.name}” created.")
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
    name: str = Form(...),
    website_url: str = Form(""),
    status: str = Form("active"),
    team_member_id: int | None = Form(None),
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

    member = db.get(SeoReportTeamMember, team_member_id) if team_member_id else None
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


def _team_member_rows(db: Session):
    members = list(db.execute(select(SeoReportTeamMember).order_by(SeoReportTeamMember.name)).scalars().all())
    counts = dict(
        db.execute(
            select(SeoReportProject.team_member_id, func.count(SeoReportProject.id))
            .where(SeoReportProject.team_member_id.is_not(None))
            .group_by(SeoReportProject.team_member_id)
        ).all()
    )
    leave_counts = dict(
        db.execute(
            select(SeoReportTeamMemberLeave.team_member_id, func.count(SeoReportTeamMemberLeave.id))
            .group_by(SeoReportTeamMemberLeave.team_member_id)
        ).all()
    )
    return [{"member": m, "project_count": int(counts.get(m.id, 0)), "leave_count": int(leave_counts.get(m.id, 0))} for m in members]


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


@router.post("/seo-reports/team-members/leave")
def seo_report_team_member_leave(
    request: Request,
    db: Session = Depends(get_db),
    _admin: User = Depends(admin_user),
    member_id: int = Form(...),
    leave_date: str = Form(""),
    status_type: str = Form("leave"),
    custom_status: str = Form(""),
):
    member = db.get(SeoReportTeamMember, member_id)
    if member is None:
        flash_error(request, "Team member not found.")
        return RedirectResponse("/seo-reports/team-members", status_code=303)
    status_type = (status_type or "leave").strip().lower()
    if status_type == "custom":
        status = (custom_status or "").strip() or "leave"
    else:
        status = status_type
    if status not in {"active", "leave"}:
        status = status[:20]
    else:
        status = status.lower()
    ld = None
    if leave_date and leave_date.strip():
        try: ld = date.fromisoformat(leave_date.strip())
        except Exception: ld = None
    member.status = status
    member.leave_date = ld
    if ld is not None:
        existing = db.execute(select(SeoReportTeamMemberLeave).where(
            SeoReportTeamMemberLeave.team_member_id == member.id,
            SeoReportTeamMemberLeave.date == ld,
        )).scalar_one_or_none()
        if existing:
            existing.leave_type = status
        else:
            db.add(SeoReportTeamMemberLeave(team_member_id=member.id, date=ld, leave_type=status))
    db.commit()
    flash_success(request, f"Leave/status updated for {member.name}.")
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
        ],
        headers=["Name", "Status", "Leave Date", "Assigned Projects", "Created"],
        notes=["SEO Report module team members."],
    )
    for r in rows:
        m = r["member"]
        report.rows.append([
            m.name,
            (m.status or "active").title(),
            m.leave_date.isoformat() if m.leave_date else "",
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
    today = date.today()
    start = end = None
    if range == "all":
        start = end = None
    elif range == "today":
        start = end = today
    elif range == "tomorrow":
        start = end = today + timedelta(days=1)
    elif range == "7d":
        start = today - timedelta(days=6); end = today
    elif range == "this_month":
        start = today.replace(day=1)
        next_month = (start.replace(day=28) + timedelta(days=4)).replace(day=1)
        end = next_month - timedelta(days=1)
    elif range == "last_month":
        first_this = today.replace(day=1)
        end = first_this - timedelta(days=1)
        start = end.replace(day=1)
    elif range == "custom":
        try: start = date.fromisoformat(date_from) if date_from else None
        except Exception: start = None
        try: end = date.fromisoformat(date_to) if date_to else None
        except Exception: end = None
    mid = None
    try: mid = int(member_id) if str(member_id).strip() else None
    except Exception: mid = None
    q = select(SeoReportTeamMemberLeave, SeoReportTeamMember).join(
        SeoReportTeamMember, SeoReportTeamMemberLeave.team_member_id == SeoReportTeamMember.id
    )
    if mid:
        q = q.where(SeoReportTeamMemberLeave.team_member_id == mid)
    if start:
        q = q.where(SeoReportTeamMemberLeave.date >= start)
    if end:
        q = q.where(SeoReportTeamMemberLeave.date <= end)
    q = q.order_by(SeoReportTeamMemberLeave.date.desc(), SeoReportTeamMember.name.asc())
    rows = db.execute(q).all()
    leaves = [{"leave": lv, "member": m} for lv, m in rows]
    members = list(db.execute(select(SeoReportTeamMember).order_by(SeoReportTeamMember.name)).scalars().all())
    return render(request, "seo_reports/team_member_leaves_all.html", {
        "page_title": "Team Leaves",
        "members": members,
        "leaves": leaves,
        "range": range,
        "date_from": date_from,
        "date_to": date_to,
        "selected_member_id": mid,
        "leave_count": len(leaves),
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
    today = date.today()
    start = end = None
    if range == "today": start = end = today
    elif range == "tomorrow": start = end = today + timedelta(days=1)
    elif range == "7d": start = today - timedelta(days=6); end = today
    elif range == "this_month":
        start = today.replace(day=1); end = (start.replace(day=28)+timedelta(days=4)).replace(day=1)-timedelta(days=1)
    elif range == "last_month":
        first_this = today.replace(day=1); end = first_this - timedelta(days=1); start = end.replace(day=1)
    elif range == "custom":
        try: start = date.fromisoformat(date_from) if date_from else None
        except Exception: start = None
        try: end = date.fromisoformat(date_to) if date_to else None
        except Exception: end = None
    mid = None
    try: mid = int(member_id) if str(member_id).strip() else None
    except Exception: mid = None
    q = select(SeoReportTeamMemberLeave, SeoReportTeamMember).join(
        SeoReportTeamMember, SeoReportTeamMemberLeave.team_member_id == SeoReportTeamMember.id
    )
    if mid: q = q.where(SeoReportTeamMemberLeave.team_member_id == mid)
    if start: q = q.where(SeoReportTeamMemberLeave.date >= start)
    if end: q = q.where(SeoReportTeamMemberLeave.date <= end)
    q = q.order_by(SeoReportTeamMemberLeave.date.desc(), SeoReportTeamMember.name.asc())
    rows = db.execute(q).all()
    report = ReportData(
        report_type="seo-team-leaves",
        title="Team Member Leaves",
        generated_at=datetime.now(timezone.utc),
        filename="team-member-leaves",
        summary=[("Total leave records", str(len(rows)))],
        headers=["Team Member", "Date", "Type"],
        notes=["SEO Report module team member leaves export."],
    )
    for lv, m in rows:
        report.rows.append([m.name, lv.date.isoformat(), lv.leave_type])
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
    today = date.today()
    start = end = None
    if range == "all":
        start = end = None
    elif range == "today":
        start = end = today
    elif range == "tomorrow":
        start = end = today + timedelta(days=1)
    elif range == "7d":
        start = today - timedelta(days=6); end = today
    elif range == "this_month":
        start = today.replace(day=1)
        next_month = (start.replace(day=28) + timedelta(days=4)).replace(day=1)
        end = next_month - timedelta(days=1)
    elif range == "last_month":
        first_this = today.replace(day=1)
        end = first_this - timedelta(days=1)
        start = end.replace(day=1)
    elif range == "custom":
        try: start = date.fromisoformat(date_from) if date_from else None
        except Exception: start = None
        try: end = date.fromisoformat(date_to) if date_to else None
        except Exception: end = None
    q = select(SeoReportTeamMemberLeave).where(SeoReportTeamMemberLeave.team_member_id == member.id)
    if start:
        q = q.where(SeoReportTeamMemberLeave.date >= start)
    if end:
        q = q.where(SeoReportTeamMemberLeave.date <= end)
    q = q.order_by(SeoReportTeamMemberLeave.date.desc())
    leaves = list(db.execute(q).scalars().all())
    return render(request, "seo_reports/team_member_leaves.html", {
        "page_title": f"{member.name} - Leaves",
        "member": member,
        "leaves": leaves,
        "range": range,
        "date_from": date_from,
        "date_to": date_to,
        "leave_count": len(leaves),
    })


@router.post("/seo-reports/team-members/{member_id}/leaves/{leave_id}/edit")
def seo_report_team_member_leave_edit(
    request: Request,
    member_id: int,
    leave_id: int,
    db: Session = Depends(get_db),
    _admin: User = Depends(admin_user),
    leave_date: str = Form(""),
    status_type: str = Form("leave"),
    custom_status: str = Form(""),
):
    leave = db.get(SeoReportTeamMemberLeave, leave_id)
    if leave is None or leave.team_member_id != member_id:
        flash_error(request, "Leave record not found.")
        return RedirectResponse(f"/seo-reports/team-members/{member_id}/leaves", status_code=303)
    try:
        d = date.fromisoformat(leave_date.strip()) if leave_date and leave_date.strip() else None
    except Exception:
        d = None
    if d is None:
        flash_error(request, "Valid date is required.")
        return RedirectResponse(f"/seo-reports/team-members/{member_id}/leaves", status_code=303)
    status_type = (status_type or "leave").strip().lower()
    status = (custom_status or "").strip()[:20] if status_type == "custom" else status_type
    if not status: status = "leave"
    leave.date = d
    leave.leave_type = status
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
    db: Session = Depends(get_db),
    _admin: User = Depends(admin_user),
):
    project, resp = _project_or_redirect(project_id, db, request)
    if resp: return resp
    targets = list(db.execute(select(SeoReportRankingTarget).where(SeoReportRankingTarget.project_id == project.id).order_by(SeoReportRankingTarget.created_at.desc())).scalars().all())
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
    counts = {"all": 0, "not_ranking": 0, "not_updated": 0, "page1": 0, "page2": 0, "page3": 0, "page_above3": 0}
    ql = (q or "").strip().lower()
    for t in targets:
        lu = latest_by_target.get(t.id)
        pu = prev_by_target.get(t.id)
        not_ranking = _is_not_ranking(lu.position if lu else None, lu.serp_page if lu else None) if lu else True
        not_updated = (lu is None) or (lu.checked_date < week_ago)
        sp = lu.serp_page if lu and lu.serp_page is not None else None
        # change: lower position is better
        change = None
        if lu and pu and lu.position is not None and pu.position is not None:
            diff = pu.position - lu.position  # positive = improved
            change = {"diff": diff, "prev": pu.position, "now": lu.position}
        row = {"target": t, "latest": lu, "prev": pu, "change": change, "not_ranking": not_ranking, "not_updated": not_updated}
        all_rows.append(row)
        counts["all"] += 1
        if not_ranking: counts["not_ranking"] += 1
        if not_updated: counts["not_updated"] += 1
        if sp == 1: counts["page1"] += 1
        elif sp == 2: counts["page2"] += 1
        elif sp == 3: counts["page3"] += 1
        elif sp is not None and sp > 3: counts["page_above3"] += 1
        if ql and ql not in (t.url or "").lower() and ql not in (t.keyword or "").lower():
            continue
        if status == "not_updated" and not not_updated: continue
        if status == "not_ranking" and not not_ranking: continue
        if status == "page1" and sp != 1: continue
        if status == "page2" and sp != 2: continue
        if status == "page3" and sp != 3: continue
        if status == "page_above3" and not (sp is not None and sp > 3): continue
        rows.append(row)
    return render(request, "seo_reports/rankings.html", {
        "page_title": f"{project.name} - Ranking Tracking",
        "project": project,
        "rows": rows,
        "all_rows": all_rows,
        "status": status,
        "q": q,
        "counts": counts,
        "today": today.isoformat(),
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
    if upload and hasattr(upload, "read"):
        try:
            raw = await upload.read()
            if raw: csv_text = raw.decode("utf-8-sig", errors="ignore")
        except Exception:
            pass
    if not csv_text:
        flash_error(request, "Provide CSV text or upload a CSV file.")
        return RedirectResponse(f"/seo-reports/projects/{project.id}/rankings", status_code=303)
    import csv as _csv, io as _io
    reader = _csv.DictReader(_io.StringIO(csv_text))
    if not reader.fieldnames:
        flash_error(request, "CSV header missing. Required columns: url, keyword.")
        return RedirectResponse(f"/seo-reports/projects/{project.id}/rankings", status_code=303)
    field_map = {(f or "").strip().lower(): f for f in reader.fieldnames}
    url_key = field_map.get("url")
    kw_key = field_map.get("keyword") or field_map.get("primary_keyword") or field_map.get("primary keyword")
    if not url_key or not kw_key:
        flash_error(request, "CSV must include url and keyword columns.")
        return RedirectResponse(f"/seo-reports/projects/{project.id}/rankings", status_code=303)
    added = updated = skipped = 0
    seen_urls = set((r[0] for r in db.execute(select(SeoReportRankingTarget.url).where(SeoReportRankingTarget.project_id==project.id)).all()))
    seen_kws = set((r[0] for r in db.execute(select(SeoReportRankingTarget.keyword).where(SeoReportRankingTarget.project_id==project.id)).all()))
    for r in reader:
        url = (r.get(url_key) or "").strip(); kw = (r.get(kw_key) or "").strip()
        if not url or not kw: skipped += 1; continue
        try: url = normalize_url(url)
        except Exception: skipped += 1; continue
        if url in seen_urls or kw in seen_kws:
            skipped += 1
            continue
        db.add(SeoReportRankingTarget(project_id=project.id, url=url, keyword=kw[:500], is_active=True))
        seen_urls.add(url); seen_kws.add(kw); added += 1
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
    dup_combo = db.execute(select(SeoReportRankingTarget).where(SeoReportRankingTarget.project_id==project.id, SeoReportRankingTarget.url==url, SeoReportRankingTarget.keyword==keyword)).scalars().first()
    if dup_combo:
        flash_error(request, "Duplicate: this URL + keyword already exists for this project.")
        return RedirectResponse(f"/seo-reports/projects/{project.id}/rankings", status_code=303)
    dup_url = db.execute(select(SeoReportRankingTarget).where(SeoReportRankingTarget.project_id==project.id, SeoReportRankingTarget.url==url)).scalars().first()
    if dup_url:
        flash_error(request, "This URL is already added for this project.")
        return RedirectResponse(f"/seo-reports/projects/{project.id}/rankings", status_code=303)
    dup_kw = db.execute(select(SeoReportRankingTarget).where(SeoReportRankingTarget.project_id==project.id, SeoReportRankingTarget.keyword==keyword)).scalars().first()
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
    dup_combo = db.execute(select(SeoReportRankingTarget).where(SeoReportRankingTarget.project_id==project.id, SeoReportRankingTarget.url==url, SeoReportRankingTarget.keyword==keyword, SeoReportRankingTarget.id != t.id)).scalars().first()
    if dup_combo:
        flash_error(request, "Duplicate: this URL + keyword already exists for this project.")
        return RedirectResponse(f"/seo-reports/projects/{project.id}/rankings", status_code=303)
    dup_url = db.execute(select(SeoReportRankingTarget).where(SeoReportRankingTarget.project_id==project.id, SeoReportRankingTarget.url==url, SeoReportRankingTarget.id != t.id)).scalars().first()
    if dup_url:
        flash_error(request, "This URL is already added for this project.")
        return RedirectResponse(f"/seo-reports/projects/{project.id}/rankings", status_code=303)
    dup_kw = db.execute(select(SeoReportRankingTarget).where(SeoReportRankingTarget.project_id==project.id, SeoReportRankingTarget.keyword==keyword, SeoReportRankingTarget.id != t.id)).scalars().first()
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
        # validate 0-10
        if pos < 0 or pos > 10 or sp < 0 or sp > 10:
            flash_error(request, "Position and SERP Page must be between 0 and 10.")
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


@router.get("/seo-reports/projects/{project_id}/rankings/history")
def seo_report_project_rankings_history_all(request: Request, project_id: int, db: Session = Depends(get_db), _admin: User = Depends(admin_user)):
    project, resp = _project_or_redirect(project_id, db, request)
    if resp: return resp
    targets = list(db.execute(select(SeoReportRankingTarget).where(SeoReportRankingTarget.project_id==project.id).order_by(SeoReportRankingTarget.created_at.desc())).scalars().all())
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
    return render(request, "seo_reports/rankings_history.html", {
        "page_title": f"{project.name} - Ranking History",
        "project": project,
        "dates": dates,
        "rows": rows,
    })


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
        if prev and u.position is not None and prev.position is not None:
            diff = prev.position - u.position
        out.append({"date": u.checked_date.isoformat(), "position": u.position, "serp_page": u.serp_page, "diff": diff, "prev": prev.position if prev else None})
    return JSONResponse({"ok": True, "target": {"url": t.url, "keyword": t.keyword}, "updates": out})


@router.get("/seo-reports/projects/{project_id}/rankings/export")
def seo_report_project_rankings_export(request: Request, project_id: int, fmt: str = "csv", db: Session = Depends(get_db), _admin: User = Depends(admin_user)):
    project, resp = _project_or_redirect(project_id, db, request)
    if resp: return resp
    targets = list(db.execute(select(SeoReportRankingTarget).where(SeoReportRankingTarget.project_id==project.id).order_by(SeoReportRankingTarget.created_at.desc())).scalars().all())
    latest_by_target = {}
    if targets:
        ids = [t.id for t in targets]
        updates = list(db.execute(select(SeoReportRankingUpdate).where(SeoReportRankingUpdate.target_id.in_(ids)).order_by(SeoReportRankingUpdate.checked_date.desc(), SeoReportRankingUpdate.id.desc())).scalars().all())
        for u in updates:
            if u.target_id not in latest_by_target: latest_by_target[u.target_id] = u
    report = ReportData(report_type="seo-ranking-tracking", title=f"{project.name} - Ranking Tracking", generated_at=datetime.now(timezone.utc), filename=f"{project.name}-ranking-tracking", summary=[("Project", project.name), ("Total targets", str(len(targets)))], headers=["URL","Keyword","Last SERP Update","Position","SERP Page","Note"], notes=["SEO Report module ranking tracking export."])
    for t in targets:
        lu = latest_by_target.get(t.id)
        report.rows.append([t.url, t.keyword, lu.checked_date.isoformat() if lu else "", lu.position if lu and lu.position is not None else "", lu.serp_page if lu and lu.serp_page is not None else "", lu.note if lu and lu.note else ""])
    filename = safe_filename(report.filename)
    return StreamingResponse(io.BytesIO(csv_bytes(report)), media_type="text/csv; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="{filename}.csv"'})
