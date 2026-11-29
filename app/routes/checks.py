"""HTTP status checker pages, broken-link and redirect views."""

from __future__ import annotations

import io
from pathlib import Path
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import RedirectResponse, StreamingResponse
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from ..constants import (
    ACCESS_RESTRICTED_CODES,
    is_confirmed_broken,
)
from ..dashboard import latest_http_results
from ..database import get_db
from ..exporter import build_report, csv_bytes, safe_filename, xlsx_bytes
from ..http_checker import (
    UrlItem,
    parse_pasted_urls,
    urls_from_project,
    validate_url_list,
)
from ..jobs import cancel_run, launch_http_run
from ..models import HttpCheckResult, HttpCheckRun, Project
from ..search import text_clause
from ..templating import render
from ._helpers import (
    active_projects,
    extract_urls_from_file,
    flash_error,
    flash_success,
    get_project,
    page_arg,
    paginate,
    per_page_arg,
    project_arg,
    run_duration,
    save_upload,
)

router = APIRouter()


def _run_status_filter(stmt, status_filter: str):
    if status_filter == "success":
        return stmt.where(HttpCheckResult.http_status >= 200, HttpCheckResult.http_status < 300)
    if status_filter == "redirect":
        return stmt.where(HttpCheckResult.redirect_hops > 0)
    if status_filter == "client_error":
        return stmt.where(
            HttpCheckResult.http_status >= 400,
            HttpCheckResult.http_status < 500,
            HttpCheckResult.http_status.notin_(ACCESS_RESTRICTED_CODES),
        )
    if status_filter == "server_error":
        return stmt.where(HttpCheckResult.http_status >= 500)
    if status_filter == "restricted":
        return stmt.where(HttpCheckResult.http_status.in_(ACCESS_RESTRICTED_CODES))
    if status_filter == "error":
        return stmt.where(
            or_(
                HttpCheckResult.http_status.is_(None),
                HttpCheckResult.error_category.is_not(None),
            )
        )
    return stmt


@router.get("/http-checker")
def http_checker_page(
    request: Request,
    db: Session = Depends(get_db),
):
    selected = project_arg(request)
    runs = db.execute(
        select(HttpCheckRun)
        .where(HttpCheckRun.deleted_at.is_(None))
        .order_by(HttpCheckRun.created_at.desc())
        .limit(20)
    ).scalars().all()
    return render(
        request,
        "http_checker.html",
        {
            "page_title": "HTTP Status Checker",
            "active_project": db.get(Project, selected) if selected else None,
            "projects": active_projects(db),
            "runs": runs,
            "selected_project_id": selected,
        },
    )


@router.post("/http-checker/start")
async def http_checker_start(
    request: Request,
    db: Session = Depends(get_db),
    mode: str = Form("paste"),
    project_id: int | None = Form(None),
    urls_text: str = Form(""),
    upload: UploadFile | None = File(None),
    retry_count: int = Form(0),
    label: str = Form(""),
):
    project = get_project(db, project_id) if project_id else None
    urls: list[str] = []
    if mode == "project":
        if project is None:
            flash_error(request, "Select a project to check its target URLs.")
            return RedirectResponse("/http-checker", status_code=303)
        urls = [item.url for item in urls_from_project(db, project.id)]
    elif mode == "file":
        if upload is None or not upload.filename:
            flash_error(request, "Choose an XLSX or CSV file.")
            return RedirectResponse("/http-checker", status_code=303)
        path = await save_upload(
            upload,
            directory=Path("data/uploads/http"),
            max_bytes=20 * 1024 * 1024,
            allowed_extensions={".xlsx", ".csv"},
        )
        try:
            urls = extract_urls_from_file(path)
        finally:
            path.unlink(missing_ok=True)
    else:
        urls = parse_pasted_urls(urls_text)

    if not urls:
        flash_error(request, "No URLs were provided.")
        return RedirectResponse("/http-checker", status_code=303)
    valid, errors = validate_url_list(urls)
    if not valid:
        flash_error(
            request,
            "None of the supplied values were valid HTTP(S) URLs. "
            + (errors[0]["error"] if errors else ""),
        )
        return RedirectResponse("/http-checker", status_code=303)
    run = HttpCheckRun(
        project_id=project.id if project else None,
        run_type="manual",
        status="pending",
        label=label.strip() or f"HTTP check ({len(valid)} URLs)",
        total_urls=len(valid),
        triggered_by="team",
    )
    db.add(run)
    db.commit()
    launch_http_run(run.id, [UrlItem(url=u) for u in valid])
    if errors:
        flash_error(request, f"{len(errors)} invalid URL(s) were skipped.")
    flash_success(request, f"HTTP check started for {len(valid)} URL(s).")
    return RedirectResponse(f"/http-checker/runs/{run.id}", status_code=303)


@router.get("/http-checker/runs/{run_id}")
def http_run_detail(
    request: Request,
    run_id: int,
    db: Session = Depends(get_db),
    status_filter: str = "",
    q: str = "",
    method: str = "",
    change: str = "",
):
    run = db.get(HttpCheckRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="HTTP run not found")
    stmt = (
        select(HttpCheckResult)
        .where(HttpCheckResult.run_id == run.id)
        .order_by(HttpCheckResult.id)
    )
    stmt = _run_status_filter(stmt, status_filter)
    clause = text_clause(
        db,
        q,
        (
            HttpCheckResult.url,
            HttpCheckResult.final_url,
            HttpCheckResult.error_message,
            HttpCheckResult.method,
        ),
    )
    if clause is not None:
        stmt = stmt.where(clause)
    if method.strip():
        stmt = stmt.where(func.upper(HttpCheckResult.method) == method.strip().upper())
    if change == "changed":
        stmt = stmt.where(HttpCheckResult.status_changed.is_(True))
    elif change == "unchanged":
        stmt = stmt.where(HttpCheckResult.status_changed.is_(False))
    page = paginate(db, stmt, page_arg(request), per_page_arg(request, 100))
    project = db.get(Project, run.project_id) if run.project_id else None
    filter_qs = urlencode(
        {key: value for key, value in (("q", q), ("method", method), ("change", change)) if value}
    )
    return render(
        request,
        "http_run_detail.html",
        {
            "page_title": f"HTTP run #{run.id}",
            "active_project": project,
            "run": run,
            "project": project,
            "page": page,
            "status_filter": status_filter,
            "q": q,
            "method": method,
            "change": change,
            "filter_qs": filter_qs,
            "duration": run_duration(run.started_at, run.completed_at),
            "progress": int(100 * run.checked_count / max(1, run.total_urls)),
        },
    )


@router.post("/http-checker/runs/{run_id}/cancel")
def http_run_cancel(request: Request, run_id: int, db: Session = Depends(get_db)):
    run = db.get(HttpCheckRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="HTTP run not found")
    if cancel_run("http", run.id):
        flash_success(request, "Cancellation requested. The worker will stop at the next checkpoint.")
    else:
        flash_error(request, "This run cannot be cancelled.")
    return RedirectResponse(f"/http-checker/runs/{run.id}", status_code=303)


@router.post("/http-checker/runs/{run_id}/delete")
def http_run_delete(request: Request, run_id: int, db: Session = Depends(get_db), next: str = Form("/http-checker")):
    run = db.get(HttpCheckRun, run_id)
    if run is None or run.deleted_at is not None:
        raise HTTPException(status_code=404, detail="HTTP run not found")
    if run.status in {"pending", "running"}:
        cancel_run("http", run.id)
    from ..trash import soft_delete_http_run

    soft_delete_http_run(db, run)
    flash_success(request, f"HTTP run #{run_id} moved to Trash.")
    target = "/history" if str(next or "").startswith("/history") else "/http-checker"
    return RedirectResponse(target, status_code=303)


@router.get("/http-checker/runs/{run_id}/export/{fmt}")
def http_run_export(run_id: int, fmt: str, db: Session = Depends(get_db)):
    report = build_report(db, "scan-run", run_type="http", run_id=run_id)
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


def _paginate_list(items, page: int, per_page: int) -> dict:
    total = len(items)
    pages = max(1, (total + per_page - 1) // per_page)
    page = min(max(1, page), pages)
    start = (page - 1) * per_page
    return {
        "items": items[start : start + per_page],
        "total": total,
        "page": page,
        "per_page": per_page,
        "pages": pages,
        "has_prev": page > 1,
        "has_next": page < pages,
        "start": start + 1 if total else 0,
        "end": min(start + per_page, total),
    }


@router.get("/broken-links")
def broken_links(
    request: Request,
    db: Session = Depends(get_db),
):
    selected = project_arg(request)
    results = latest_http_results(db, project_id=selected)
    broken = [
        result
        for result in results
        if is_confirmed_broken(result.http_status, result.error_category)
        or (
            result.http_status is None
            and result.error_category
            and result.error_category not in {"ssrf_blocked"}
        )
    ]
    page = _paginate_list(broken, page_arg(request), per_page_arg(request, 100))
    return render(
        request,
        "broken_links.html",
        {
            "page_title": "Broken Links",
            "active_project": db.get(Project, selected) if selected else None,
            "projects": active_projects(db),
            "page": page,
            "selected_project_id": selected,
        },
    )


@router.get("/redirects")
def redirects(
    request: Request,
    db: Session = Depends(get_db),
):
    selected = project_arg(request)
    results = latest_http_results(db, project_id=selected)
    redirected = [result for result in results if result.redirect_hops > 0]
    page = _paginate_list(redirected, page_arg(request), per_page_arg(request, 100))
    return render(
        request,
        "redirects.html",
        {
            "page_title": "Redirects",
            "active_project": db.get(Project, selected) if selected else None,
            "projects": active_projects(db),
            "page": page,
            "selected_project_id": selected,
        },
    )


@router.get("/exports/{report_type}.{fmt}")
def quick_export(
    report_type: str,
    fmt: str,
    request: Request,
    db: Session = Depends(get_db),
    start_date: str | None = None,
    end_date: str | None = None,
):
    allowed = {"http-errors", "redirects", "missing-backlinks", "overview", "placements"}
    if report_type not in allowed:
        raise HTTPException(status_code=404, detail="Unknown report")
    report = build_report(
        db,
        report_type,
        project_id=project_arg(request),
        start_date=start_date,
        end_date=end_date,
    )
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
