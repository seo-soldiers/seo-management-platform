"""Downloadable reports."""

from __future__ import annotations

import io

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..database import get_db
from ..exporter import build_report, csv_bytes, safe_filename, xlsx_bytes
from ..models import BacklinkCheckRun, CrawlRun, HttpCheckRun, Project
from ..search import matches
from ..templating import render
from ._helpers import active_projects, project_arg

router = APIRouter()

REPORT_CARDS = [
    ("overview", "SEO overview", "Projects, targets, placements and latest HTTP health in one workbook."),
    ("project", "Project report", "Full project summary including target pages and placement status."),
    ("placements", "Backlink placements", "Every placement with anchors, destinations, rel attributes and evidence."),
    ("missing-backlinks", "Missing backlinks", "Only placements confirmed as missing or problem statuses."),
    ("http-errors", "HTTP errors", "Confirmed 4xx/5xx and transport failures from the latest checks."),
    ("redirects", "Redirects", "URLs that redirect, including the full redirect chain."),
]
REPORT_TYPES = {key: label for key, label, _description in REPORT_CARDS}


@router.get("/reports")
def reports_page(
    request: Request,
    db: Session = Depends(get_db),
    q: str = "",
):
    selected = project_arg(request)
    recent_runs = {
        "http": db.execute(
            select(HttpCheckRun)
            .where(HttpCheckRun.deleted_at.is_(None))
            .order_by(HttpCheckRun.created_at.desc())
            .limit(10)
        ).scalars().all(),
        "backlink": db.execute(
            select(BacklinkCheckRun)
            .where(BacklinkCheckRun.deleted_at.is_(None))
            .order_by(BacklinkCheckRun.created_at.desc())
            .limit(10)
        ).scalars().all(),
        "crawl": db.execute(
            select(CrawlRun)
            .where(CrawlRun.deleted_at.is_(None))
            .order_by(CrawlRun.created_at.desc())
            .limit(10)
        ).scalars().all(),
    }
    report_cards = REPORT_CARDS
    if q.strip():
        report_cards = [
            card for card in REPORT_CARDS if matches(q, *card)
        ]
        recent_runs = {
            kind: [
                run
                for run in runs
                if matches(
                    q,
                    kind,
                    run.status,
                    getattr(run, "label", ""),
                    getattr(run, "start_url", ""),
                    getattr(run, "error_message", ""),
                )
            ]
            for kind, runs in recent_runs.items()
        }
    return render(
        request,
        "reports.html",
        {
            "page_title": "Reports",
            "active_project": db.get(Project, selected) if selected else None,
            "projects": active_projects(db),
            "selected_project_id": selected,
            "report_cards": report_cards,
            "report_types": REPORT_TYPES,
            "recent_runs": recent_runs,
            "q": q,
        },
    )


@router.get("/reports/download")
def report_download(
    request: Request,
    db: Session = Depends(get_db),
    report_type: str = "overview",
    fmt: str = "xlsx",
    run_type: str | None = None,
    run_id: int | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
):
    if report_type not in REPORT_TYPES and report_type != "scan-run":
        raise HTTPException(status_code=404, detail="Unknown report type")
    try:
        report = build_report(
            db,
            report_type,
            project_id=project_arg(request),
            run_type=run_type,
            run_id=run_id,
            start_date=start_date,
            end_date=end_date,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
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
