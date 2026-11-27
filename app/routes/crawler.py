"""Crawler pages and run management."""

from __future__ import annotations

import io
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse, StreamingResponse
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from ..crawler import CrawlOptions
from ..database import get_db
from ..exporter import build_report, csv_bytes, docx_bytes, safe_filename, xlsx_bytes
from ..jobs import cancel_run, launch_crawl_run
from ..models import CrawlPage, CrawlRun, DiscoveredLink, Project
from ..templating import render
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
    truthy,
)

router = APIRouter()


@router.get("/crawler")
def crawler_page(
    request: Request,
    db: Session = Depends(get_db),
):
    selected = project_arg(request)
    runs = db.execute(
        select(CrawlRun)
        .where(CrawlRun.deleted_at.is_(None))
        .order_by(CrawlRun.created_at.desc())
        .limit(20)
    ).scalars().all()
    project = db.get(Project, selected) if selected else None
    return render(
        request,
        "crawler.html",
        {
            "page_title": "Site Crawler",
            "active_project": project,
            "projects": active_projects(db),
            "runs": runs,
            "selected_project_id": selected,
            "default_start_url": project.website_url if project else "",
        },
    )


@router.post("/crawler/start")
def crawler_start(
    request: Request,
    db: Session = Depends(get_db),
    project_id: int | None = Form(None),
    label: str = Form(""),
    start_url: str = Form(""),
    max_depth: int = Form(4),
    max_pages: int = Form(250),
    concurrency: int = Form(3),
    per_host_delay: float = Form(1.0),
    include_patterns: str = Form(""),
    exclude_patterns: str = Form(""),
    include_subdomains: str | None = Form(None),
    respect_robots: str | None = Form("on"),
    use_sitemap: str | None = Form("on"),
    external_check_limit: int = Form(100),
):
    project = get_project(db, project_id) if project_id else None
    raw = (start_url or "").strip() or (project.website_url if project else "")
    if not raw:
        flash_error(request, "Enter a start URL or set a project website URL.")
        return RedirectResponse("/crawler", status_code=303)
    try:
        normalized = normalize_url(raw)
    except URLValidationError as exc:
        flash_error(request, f"Invalid start URL: {exc}")
        return RedirectResponse("/crawler", status_code=303)

    host = urlsplit(normalized).hostname or ""
    options = CrawlOptions(
        start_url=normalized,
        allowed_hosts=[host] if host else [],
        max_depth=max(0, min(20, int(max_depth))),
        max_pages=max(1, min(5000, int(max_pages))),
        concurrency=max(1, min(10, int(concurrency))),
        per_host_delay=max(0.0, min(60.0, float(per_host_delay))),
        include_patterns=include_patterns.strip(),
        exclude_patterns=exclude_patterns.strip(),
        include_subdomains=truthy(include_subdomains),
        respect_robots=truthy(respect_robots),
        use_sitemap=truthy(use_sitemap),
        external_check_limit=max(0, min(1000, int(external_check_limit))),
    )

    active = db.execute(
        select(CrawlRun.id).where(
            CrawlRun.project_id == (project.id if project else None),
            CrawlRun.status.in_(["pending", "running"]),
        )
    ).first()
    if active:
        flash_error(request, "A crawl is already running for this project.")
        return RedirectResponse("/crawler", status_code=303)

    run = CrawlRun(
        project_id=project.id if project else None,
        label=label.strip()[:300] or None,
        start_url=options.start_url,
        allowed_hosts=options.allowed_hosts,
        status="pending",
        max_depth=options.max_depth,
        max_pages=options.max_pages,
        concurrency=options.concurrency,
        per_host_delay=options.per_host_delay,
        include_patterns=options.include_patterns or None,
        exclude_patterns=options.exclude_patterns or None,
        include_subdomains=options.include_subdomains,
        respect_robots=options.respect_robots,
        use_sitemap=options.use_sitemap,
        triggered_by="team",
    )
    db.add(run)
    db.commit()
    launch_crawl_run(run.id, options)
    flash_success(request, f"Crawl started for {options.start_url}.")
    return RedirectResponse(f"/crawler/runs/{run.id}", status_code=303)


@router.get("/crawler/runs/{run_id}")
def crawl_detail(
    request: Request,
    run_id: int,
    db: Session = Depends(get_db),
    q: str = "",
    status_filter: str = "",
    page_type: str = "",
):
    run = db.get(CrawlRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Crawl run not found")
    stmt = select(CrawlPage).where(CrawlPage.run_id == run.id).order_by(CrawlPage.id)
    if q.strip():
        term = f"%{q.strip()}%"
        stmt = stmt.where(
            or_(CrawlPage.url.ilike(term), CrawlPage.title.ilike(term))
        )
    if status_filter == "errors":
        stmt = stmt.where(
            or_(CrawlPage.http_status.is_(None), CrawlPage.http_status >= 400)
        )
    elif status_filter == "redirects":
        stmt = stmt.where(CrawlPage.final_url.is_not(None), CrawlPage.final_url != CrawlPage.url)
    elif status_filter == "orphans":
        stmt = stmt.where(CrawlPage.is_orphan.is_(True))
    elif status_filter == "missing_meta":
        stmt = stmt.where(
            or_(CrawlPage.title.is_(None), CrawlPage.meta_description.is_(None))
        )
    elif status_filter == "canonical_issues":
        stmt = stmt.where(
            or_(
                and_(
                    CrawlPage.canonical_status.is_not(None),
                    CrawlPage.canonical_status >= 400,
                ),
                and_(
                    CrawlPage.canonical_url.is_not(None),
                    CrawlPage.canonical_url != CrawlPage.url,
                ),
            )
        )
    page = paginate(db, stmt, page_arg(request), per_page_arg(request, 30))

    link_stmt = select(DiscoveredLink).where(DiscoveredLink.run_id == run.id)
    if page_type == "broken":
        link_stmt = link_stmt.where(DiscoveredLink.is_broken.is_(True))
    elif page_type == "external":
        link_stmt = link_stmt.where(DiscoveredLink.is_external.is_(True))
    elif page_type == "internal":
        link_stmt = link_stmt.where(DiscoveredLink.is_internal.is_(True))
    link_page = paginate(
        db,
        link_stmt.order_by(DiscoveredLink.id),
        page_arg(request, param="link_page"),
        per_page_arg(request, 100, param="link_per_page"),
    )

    status_counts = db.execute(
        select(CrawlPage.http_status, func.count())
        .where(CrawlPage.run_id == run.id)
        .group_by(CrawlPage.http_status)
        .order_by(func.count().desc())
    ).all()
    canonical_count = db.execute(
        select(func.count(CrawlPage.id)).where(
            CrawlPage.run_id == run.id, CrawlPage.canonical_url.is_not(None)
        )
    ).scalar_one()
    orphan_count = db.execute(
        select(func.count(CrawlPage.id)).where(
            CrawlPage.run_id == run.id, CrawlPage.is_orphan.is_(True)
        )
    ).scalar_one()
    from collections import Counter
    from urllib.parse import urlparse

    outbound_rows = db.execute(
        select(DiscoveredLink.target_url).where(
            DiscoveredLink.run_id == run.id, DiscoveredLink.is_external.is_(True)
        )
    ).scalars().all()
    outbound_counts: dict[str, int] = Counter()
    for url in outbound_rows:
        try:
            host = (urlparse(url).netloc or "").lower()
            if host:
                outbound_counts[host] += 1
        except Exception:
            continue
    outbound_domains = sorted(
        ({"domain": d, "count": c} for d, c in outbound_counts.items()),
        key=lambda r: (-r["count"], r["domain"]),
    )
    project = db.get(Project, run.project_id) if run.project_id else None
    return render(
        request,
        "crawl_detail.html",
        {
            "page_title": f"Crawl run #{run.id}",
            "active_project": project,
            "project": project,
            "run": run,
            "page": page,
            "link_page": link_page,
            "q": q,
            "status_filter": status_filter,
            "page_type": page_type,
            "status_counts": status_counts,
            "canonical_count": canonical_count,
            "orphan_count": orphan_count,
            "outbound_domains": outbound_domains,
            "outbound_total": sum(d["count"] for d in outbound_domains),
            "duration": run_duration(run.started_at, run.completed_at),
            "progress": int(100 * run.crawled_count / max(1, run.total_pages))
            if run.total_pages
            else (100 if run.status not in {"pending", "running"} else 0),
        },
    )


@router.post("/crawler/runs/{run_id}/cancel")
def crawl_cancel(request: Request, run_id: int, db: Session = Depends(get_db)):
    run = db.get(CrawlRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Crawl run not found")
    if cancel_run("crawl", run.id):
        flash_success(request, "Cancellation requested.")
    else:
        flash_error(request, "This crawl cannot be cancelled.")
    return RedirectResponse(f"/crawler/runs/{run.id}", status_code=303)


@router.post("/crawler/runs/{run_id}/delete")
def crawl_delete(request: Request, run_id: int, db: Session = Depends(get_db)):
    run = db.get(CrawlRun, run_id)
    if run is None or run.deleted_at is not None:
        raise HTTPException(status_code=404, detail="Crawl run not found")
    if run.status in {"pending", "running"}:
        cancel_run("crawl", run.id)
    from ..trash import soft_delete_crawl_run

    soft_delete_crawl_run(db, run)
    flash_success(request, f"Crawl run #{run_id} moved to Trash.")
    return RedirectResponse("/crawler", status_code=303)


@router.get("/crawler/runs/{run_id}/export/{fmt}")
def crawl_export(run_id: int, fmt: str, db: Session = Depends(get_db)):
    report = build_report(db, "scan-run", run_type="crawl", run_id=run_id)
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
    if fmt == "docx":
        return StreamingResponse(
            io.BytesIO(docx_bytes(report)),
            media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            headers={"Content-Disposition": f'attachment; filename="{filename}.docx"'},
        )
    raise HTTPException(status_code=404, detail="Unsupported export format")
