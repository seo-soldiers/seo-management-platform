"""Website page inventory and page-based submission drafts."""

from urllib.parse import urlencode

import io
from pathlib import Path

import openpyxl
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, RedirectResponse, StreamingResponse
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..database import get_db, utcnow
from ..dependencies import admin_user
from ..importer import file_sha256
from ..models import BacklinkPlacement, ImportBatch, Project, TargetPage, User
from ..permissions import require_permission
from ..recrawl import launch_page_recrawls
from ..search import text_clause
from ..pages import PAGE_HEADERS, commit_pages_import, parse_pages_file
from ..previews import clear as clear_preview
from ..previews import discard_file, load as load_preview, store as store_preview
from ..submissions import create_pages_submission, current_period
from ..templating import render
from ..trash import soft_delete_page
from ._helpers import (
    assigned_page_ids,
    flash_error,
    flash_success,
    get_project,
    page_arg,
    paginate,
    parse_local_datetime,
    per_page_arg,
    project_context,
    record_audit,
    save_upload,
    scoped_project_ids,
)

router = APIRouter()

MAX_PAGES_PER_SUBMISSION = 2000


def _empty_page(per_page: int = 50) -> dict:
    """A pagination-shaped empty result for the project-scope prompt."""

    return {
        "items": [],
        "total": 0,
        "page": 1,
        "per_page": per_page,
        "pages": 1,
        "has_prev": False,
        "has_next": False,
        "start": 0,
        "end": 0,
    }


def _active_placement_count_for_pages(
    db: Session, page_ids: list[int], page_urls: list[str]
) -> int:
    if not page_ids and not page_urls:
        return 0
    return int(
        db.execute(
            select(func.count())
            .select_from(BacklinkPlacement)
            .where(
                BacklinkPlacement.deleted_at.is_(None),
                or_(
                    BacklinkPlacement.target_page_id.in_(page_ids or [-1]),
                    BacklinkPlacement.target_url.in_(page_urls or [""]),
                ),
            )
        ).scalar_one()
        or 0
    )


def _preview_totals(rows: list[dict]) -> dict[str, int]:
    """Recount a page-import preview after rows are removed."""

    totals = {"rows": len(rows), "new": 0, "duplicates": 0, "invalid": 0, "in_file": 0}
    for row in rows:
        status = row.get("status") or "new"
        totals[status] = totals.get(status, 0) + 1
    return totals


def _page_import_summary(
    project: Project,
    file_name: str,
    file_size: int,
    totals: dict[str, int],
    result: dict[str, int],
) -> dict:
    """Shape a page import like a backlinks batch so the shared detail page works."""

    duplicate_count = totals.get("duplicates", 0) + totals.get("in_file", 0)
    return {
        "kind": "pages",
        "totals": {
            "rows": totals.get("rows", 0),
            "valid_rows": result["created"],
            "invalid_rows": totals.get("invalid", 0),
            "unique_urls": result["created"],
            "duplicate_rows": duplicate_count,
            "projects": 1,
            "file_size": file_size,
            "projected_target_pages": result["created"],
            "projected_placements": 0,
        },
        "commit": {
            "imported_rows": result["created"],
            "skipped_rows": result["skipped"],
            "duplicate_rows": duplicate_count,
            "target_pages_created": result["created"],
            "placements_created": 0,
        },
        "sheets": [
            {
                "name": Path(file_name).stem,
                "kind": "data",
                "header_row": None,
                "total_rows": totals.get("rows", 0),
                "mapping": {},
                "note": "Website page inventory import",
            }
        ],
        "projects": [
            {
                "name": project.name,
                "rows": totals.get("rows", 0),
                "valid_rows": result["created"],
                "unique_urls": result["created"],
                "duplicate_rows": duplicate_count,
                "existing_rows": totals.get("duplicates", 0),
                "new_project": False,
            }
        ],
    }


def _publisher_options(db: Session) -> list[User]:
    return list(
        db.execute(
            select(User)
            .where(User.role == "user", User.is_active.is_(True))
            .order_by(User.username)
        )
        .scalars()
        .all()
    )


def _pages_stmt(db: Session, project_ids: list[int], q: str, keyword: str, sort: str = "project", order: str = "asc"):
    """The one page query shared by the list and select-all endpoint."""

    sort_map = {
        "id": TargetPage.id,
        "url": TargetPage.url,
        "label": TargetPage.page_label,
        "keyword": TargetPage.primary_keyword,
        "project": Project.name,
        "created": TargetPage.created_at,
    }
    sort_key = sort if sort in sort_map else "project"
    sort_column = sort_map[sort_key]
    ascending = order == "asc"

    stmt = (
        select(TargetPage)
        .join(Project, Project.id == TargetPage.project_id)
        .where(
            TargetPage.deleted_at.is_(None),
            TargetPage.project_id.in_(project_ids or [-1]),
        )
    )
    if ascending:
        stmt = stmt.order_by(sort_column.asc())
    else:
        stmt = stmt.order_by(sort_column.desc())
    clause = text_clause(
        db,
        q,
        (
            TargetPage.url,
            TargetPage.page_label,
            TargetPage.primary_keyword,
            TargetPage.notes,
            Project.name,
            Project.website_url,
        ),
    )
    if clause is not None:
        stmt = stmt.where(clause)
    keyword_clause = text_clause(
        db, keyword, (TargetPage.primary_keyword, TargetPage.page_label)
    )
    if keyword_clause is not None:
        stmt = stmt.where(keyword_clause)
    return stmt


@router.get("/pages")
def pages_list(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission("pages")),
    q: str = "",
    keyword: str = "",
    sort: str = "project",
    order: str = "asc",
):
    context = project_context(request, db, user)
    project_ids = scoped_project_ids(context)
    per_page = per_page_arg(request, 100)
    if context["active_project"] is None:
        # Pages are per project. Showing the whole inventory in the aggregate
        # view made the Project column do the job of the project switcher.
        page = _empty_page(per_page)
    else:
        stmt = _pages_stmt(db, project_ids, q, keyword, sort, order)
        if user.role != "admin":
            stmt = stmt.where(TargetPage.id.in_(assigned_page_ids(user)))
        page = paginate(db, stmt, page_arg(request), per_page)
    counts_stmt = (
        select(TargetPage.project_id, func.count())
        .where(
            TargetPage.deleted_at.is_(None),
            TargetPage.project_id.in_(project_ids or [-1]),
        )
        .group_by(TargetPage.project_id)
    )
    if user.role != "admin":
        counts_stmt = counts_stmt.where(TargetPage.id.in_(assigned_page_ids(user)))
    counts = {
        int(project_id): int(total or 0)
        for project_id, total in db.execute(counts_stmt).all()
    }
    page_imports = (
        db.execute(
            select(ImportBatch)
            .where(
                ImportBatch.kind == "pages",
                ImportBatch.project_id.in_(project_ids or [-1]),
                ImportBatch.deleted_at.is_(None),
            )
            .order_by(ImportBatch.created_at.desc())
            .limit(5)
        )
        .scalars()
        .all()
        if user.role == "admin"
        else []
    )
    return render(
        request,
        "pages.html",
        {
            "page_title": "Website pages",
            "page": page,
            "q": q,
            "keyword": keyword,
            "sort": sort if sort in {"id","url","label","keyword","project","created"} else "project",
            "order": "asc" if order == "asc" else "desc",
            "base_qs": urlencode({k: v for k, v in request.query_params.items() if k not in {"sort", "order", "page"}}),
            "return_to": request.url.path + (f"?{request.url.query}" if request.url.query else ""),
            "project_counts": counts,
            "publishers": _publisher_options(db),
            "page_imports": page_imports,
            **context,
        },
    )


@router.get("/pages/ids")
def pages_ids(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission("pages")),
    q: str = "",
    keyword: str = "",
):
    """Return every page id matching the current filters.

    The bulk form still posts normal ``page_ids`` fields, so no new write path
    or permission rule is introduced. This endpoint only resolves the
    "select all matching results" action across pagination.
    """

    context = project_context(request, db, user)
    if context["active_project"] is None:
        return JSONResponse(
            {"ids": [], "total": 0},
            headers={"Cache-Control": "no-store"},
        )
    project_ids = scoped_project_ids(context)
    stmt = _pages_stmt(db, project_ids, q, keyword).with_only_columns(TargetPage.id)
    if user.role != "admin":
        stmt = stmt.where(TargetPage.id.in_(assigned_page_ids(user)))
    ids = [int(value) for value in db.execute(stmt).scalars().all()]
    return JSONResponse(
        {"ids": ids, "total": len(ids)},
        headers={"Cache-Control": "no-store"},
    )


@router.get("/pages/template.xlsx")
def pages_template(admin: User = Depends(admin_user)):
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "Website pages"
    sheet.append(PAGE_HEADERS)
    sheet.append(
        [
            "Homepage",
            "https://example.com/page-to-rank",
            "primary keyword",
        ]
    )
    help_sheet = workbook.create_sheet("Instructions")
    for line in (
        ("One row = one page that can receive a backlink.",),
        ("Page Name is the readable name for the page in reports and the inventory.",),
        ("URL is required and must be a public http(s) URL.",),
        ("Primary Keywords are used as the default anchor contract.",),
        ("Existing pages are detected and skipped automatically.",),
        ("Only new pages are written when you confirm the import.",),
    ):
        help_sheet.append(line)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return StreamingResponse(
        io.BytesIO(buffer.getvalue()),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": 'attachment; filename="website-pages-template.xlsx"'
        },
    )


@router.post("/pages/export.xlsx")
def pages_export(
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
    project_id: int = Form(...),
    page_ids: list[int] = Form(default=[]),
):
    """Download the selected pages as a sheet the importer can read back."""

    project = get_project(db, project_id, admin)
    if not page_ids:
        flash_error(request, "Select at least one page to export.")
        return RedirectResponse(f"/pages?project_id={project.id}", status_code=303)
    pages = (
        db.execute(
            select(TargetPage)
            .where(
                TargetPage.id.in_(page_ids),
                TargetPage.project_id == project.id,
                TargetPage.deleted_at.is_(None),
            )
            .order_by(TargetPage.id)
        )
        .scalars()
        .all()
    )
    if not pages:
        flash_error(request, "Those pages are no longer available.")
        return RedirectResponse(f"/pages?project_id={project.id}", status_code=303)
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "Website pages"
    sheet.append(PAGE_HEADERS)
    for page in pages:
        sheet.append(
            [
                page.page_label or "",
                page.url,
                page.primary_keyword or "",
            ]
        )
    buffer = io.BytesIO()
    workbook.save(buffer)
    return StreamingResponse(
        io.BytesIO(buffer.getvalue()),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": f'attachment; filename="{project.slug}-pages.xlsx"'
        },
    )


@router.post("/pages/import")
async def pages_import_preview(
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
    project_id: int = Form(...),
    upload: UploadFile = File(...),
):
    project = get_project(db, project_id, admin)
    if not (upload.filename or "").lower().endswith((".xlsx", ".csv")):
        flash_error(request, "Upload an .xlsx or .csv file.")
        return RedirectResponse(f"/pages?project_id={project.id}", status_code=303)
    settings = get_settings()
    directory = Path(settings.upload_dir) / "pages"
    try:
        path = await save_upload(
            upload,
            directory=directory,
            max_bytes=settings.max_upload_bytes,
            allowed_extensions={".xlsx", ".csv"},
        )
    except HTTPException as exc:
        flash_error(request, str(exc.detail))
        return RedirectResponse(f"/pages?project_id={project.id}", status_code=303)
    try:
        preview = parse_pages_file(db, project, path)
    except (OSError, ValueError) as exc:
        discard_file(str(path))
        flash_error(request, f"Could not read that sheet: {exc}")
        return RedirectResponse(f"/pages?project_id={project.id}", status_code=303)
    preview["path"] = str(path)
    preview["file_name"] = Path(upload.filename or "pages").name
    store_preview(request, "pages_import", preview)
    return RedirectResponse("/pages/import/preview", status_code=303)


@router.get("/pages/import/preview")
def pages_import_page(
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
):
    preview = load_preview(request, "pages_import")
    if not preview:
        flash_error(request, "That preview has expired. Upload the sheet again.")
        return RedirectResponse("/pages", status_code=303)
    project = get_project(db, int(preview["project_id"]), admin)
    return render(
        request,
        "pages_import_preview.html",
        {
            "page_title": "Preview page import",
            "preview": preview,
            "project": project,
            "active_project": project,
        },
    )


@router.post("/pages/import/confirm")
def pages_import_confirm(
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
):
    preview = load_preview(request, "pages_import")
    if not preview:
        flash_error(request, "That preview has expired. Upload the sheet again.")
        return RedirectResponse("/pages", status_code=303)
    project = get_project(db, int(preview["project_id"]), admin)
    rows = preview.get("rows") or []
    totals = preview.get("totals") or _preview_totals(rows)
    file_name = preview.get("file_name") or "website-pages.xlsx"
    path_value = preview.get("path")
    path = Path(path_value) if path_value else None
    file_size = path.stat().st_size if path and path.exists() else 0
    sha256 = file_sha256(path) if path and path.exists() else None
    file_type = (Path(file_name).suffix.lstrip(".") or "xlsx").lower()

    batch = ImportBatch(
        project_id=project.id,
        kind="pages",
        file_name=file_name,
        stored_path=None,
        file_type=file_type,
        file_sha256=sha256,
        status="completed",
        sheet_names=[Path(file_name).stem],
        mapping={"kind": "pages"},
        total_rows=totals.get("rows", len(rows)),
        error_rows=totals.get("invalid", 0),
        duplicate_rows=totals.get("duplicates", 0) + totals.get("in_file", 0),
        completed_at=utcnow(),
    )
    db.add(batch)
    db.flush()
    result = commit_pages_import(
        db,
        project,
        rows,
        admin=admin,
        import_batch_id=batch.id,
        source_sheet=Path(file_name).stem,
    )
    batch.imported_rows = result["created"]
    batch.skipped_rows = result["skipped"]
    batch.target_pages_created = result["created"]
    batch.summary = _page_import_summary(
        project, file_name, file_size, totals, result
    )
    db.commit()
    discard_file(preview.get("path"))
    clear_preview(request, "pages_import")
    flash_success(
        request,
        f"{result['created']} page(s) imported. "
        f"{result['skipped']} duplicate or invalid row(s) skipped.",
    )
    return RedirectResponse(f"/pages?project_id={project.id}", status_code=303)


@router.post("/pages/import/cancel")
def pages_import_cancel(request: Request):
    preview = load_preview(request, "pages_import")
    if preview:
        discard_file(preview.get("path"))
    clear_preview(request, "pages_import")
    flash_success(request, "Import discarded. Nothing was written.")
    return RedirectResponse("/pages", status_code=303)


@router.post("/pages/import/remove")
def pages_import_remove(
    request: Request,
    row_numbers: list[int] = Form(default=[]),
):
    """Remove selected rows from the preview before anything is written."""

    preview = load_preview(request, "pages_import")
    if not preview:
        flash_error(request, "That preview has expired. Upload the sheet again.")
        return RedirectResponse("/pages", status_code=303)
    if not row_numbers:
        flash_error(request, "Select at least one row to remove.")
        return RedirectResponse("/pages/import/preview", status_code=303)
    selected = set(row_numbers)
    rows = preview.get("rows") or []
    kept = [row for row in rows if int(row.get("row") or 0) not in selected]
    removed = len(rows) - len(kept)
    if not removed:
        flash_error(request, "Those rows are no longer in this preview.")
        return RedirectResponse("/pages/import/preview", status_code=303)
    preview["rows"] = kept
    preview["totals"] = _preview_totals(kept)
    preview["removed_rows"] = int(preview.get("removed_rows") or 0) + removed
    store_preview(request, "pages_import", preview)
    flash_success(
        request,
        f"{removed} row(s) removed from this preview. Nothing has been written yet.",
    )
    return RedirectResponse("/pages/import/preview", status_code=303)


@router.post("/pages/import/reset")
def pages_import_reset(
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
):
    """Re-read the uploaded file and restore every row to the preview."""

    preview = load_preview(request, "pages_import")
    if not preview:
        flash_error(request, "That preview has expired. Upload the sheet again.")
        return RedirectResponse("/pages", status_code=303)
    path_value = preview.get("path")
    path = Path(path_value) if path_value else None
    if path is None or not path.exists():
        flash_error(request, "The uploaded file is no longer available. Upload it again.")
        return RedirectResponse("/pages", status_code=303)
    project = get_project(db, int(preview["project_id"]), admin)
    try:
        fresh = parse_pages_file(db, project, path)
    except (OSError, ValueError) as exc:
        flash_error(request, f"Could not read that sheet again: {exc}")
        return RedirectResponse("/pages/import/preview", status_code=303)
    fresh["path"] = str(path)
    fresh["file_name"] = preview.get("file_name")
    store_preview(request, "pages_import", fresh)
    flash_success(request, "Preview reset. Every row from the file is back.")
    return RedirectResponse("/pages/import/preview", status_code=303)


@router.post("/pages/imports/{batch_id}/undo")
def pages_import_undo(
    request: Request,
    batch_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
):
    """Undo a completed page import without touching backlinks or submissions."""

    batch = db.get(ImportBatch, batch_id)
    if batch is None or batch.kind != "pages" or batch.deleted_at is not None:
        raise HTTPException(status_code=404, detail="Page import not found")
    if batch.status != "completed":
        flash_error(request, "Only a completed page import can be undone.")
        return RedirectResponse(f"/imports/{batch.id}", status_code=303)
    pages = db.execute(
        select(TargetPage).where(
            TargetPage.import_batch_id == batch.id,
            TargetPage.deleted_at.is_(None),
        )
    ).scalars().all()
    if not pages:
        flash_error(request, "There are no active pages left from this import.")
        return RedirectResponse(f"/imports/{batch.id}", status_code=303)
    placement_count = _active_placement_count_for_pages(
        db, [page.id for page in pages], [page.url for page in pages]
    )
    if placement_count:
        flash_error(
            request,
            f"{len(pages)} page(s) from this import already have "
            f"{placement_count} backlink(s). Remove those links before undoing the import.",
        )
        return RedirectResponse(f"/imports/{batch.id}", status_code=303)
    stamp = utcnow()
    for page in pages:
        soft_delete_page(db, page, stamp=stamp)
    batch.deleted_at = stamp
    summary = dict(batch.summary or {})
    summary["undo"] = {"pages": len(pages), "at": utcnow().isoformat()}
    batch.summary = summary
    batch.status = "undone"
    record_audit(
        db,
        admin,
        "page_import.undone",
        "import_batch",
        batch.id,
        f"Moved batch #{batch.id} and {len(pages)} page(s) from {batch.file_name} to Trash.",
    )
    db.commit()
    flash_success(
        request,
        f"Undid page import: batch #{batch.id} and {len(pages)} page(s) moved to Trash. "
        "Restore the batch from Trash to bring them back.",
    )
    return RedirectResponse("/imports", status_code=303)


@router.get("/pages/imports/{batch_id}/ids")
def pages_import_ids(
    batch_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
):
    """Every active page still belonging to one page import batch."""

    batch = db.get(ImportBatch, batch_id)
    if batch is None or batch.kind != "pages" or batch.deleted_at is not None:
        raise HTTPException(status_code=404, detail="Page import not found")
    ids = [
        int(value)
        for value in db.execute(
            select(TargetPage.id)
            .where(
                TargetPage.import_batch_id == batch.id,
                TargetPage.deleted_at.is_(None),
            )
            .order_by(TargetPage.id)
        )
        .scalars()
        .all()
    ]
    return JSONResponse(
        {"ids": ids, "total": len(ids)},
        headers={"Cache-Control": "no-store"},
    )


@router.post("/pages/imports/{batch_id}/remove-pages")
def pages_import_remove_pages(
    request: Request,
    batch_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
    page_ids: list[int] = Form(default=[]),
):
    """Move selected pages from one completed page import to Trash."""

    batch = db.get(ImportBatch, batch_id)
    if batch is None or batch.kind != "pages" or batch.deleted_at is not None:
        raise HTTPException(status_code=404, detail="Page import not found")
    if not page_ids:
        flash_error(request, "Select at least one page to remove.")
        return RedirectResponse(f"/imports/{batch.id}", status_code=303)
    pages = (
        db.execute(
            select(TargetPage).where(
                TargetPage.import_batch_id == batch.id,
                TargetPage.id.in_(page_ids),
                TargetPage.deleted_at.is_(None),
            )
        )
        .scalars()
        .all()
    )
    if not pages:
        flash_error(request, "Those pages are no longer in this import.")
        return RedirectResponse(f"/imports/{batch.id}", status_code=303)
    placement_count = _active_placement_count_for_pages(
        db, [page.id for page in pages], [page.url for page in pages]
    )
    if placement_count:
        flash_error(
            request,
            f"{len(pages)} selected page(s) already have {placement_count} backlink(s). "
            "Remove those links before deleting the pages.",
        )
        return RedirectResponse(f"/imports/{batch.id}", status_code=303)
    for page in pages:
        soft_delete_page(db, page)
    summary = dict(batch.summary or {})
    removed = int(summary.get("removed_pages") or 0) + len(pages)
    summary["removed_pages"] = removed
    batch.summary = summary
    record_audit(
        db,
        admin,
        "page_import.pages_removed",
        "import_batch",
        batch.id,
        f"Soft-deleted {len(pages)} page(s) from {batch.file_name}.",
    )
    db.commit()
    flash_success(
        request,
        f"Moved {len(pages)} page(s) from this import to Trash. "
        "You can restore them from Trash.",
    )
    return RedirectResponse(f"/imports/{batch.id}", status_code=303)


@router.post("/pages/delete")
def pages_delete(
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
    page_ids: list[int] = Form(default=[]),
):
    if not page_ids:
        flash_error(request, "Select at least one page.")
        return RedirectResponse("/pages", status_code=303)
    pages = db.execute(
        select(TargetPage).where(
            TargetPage.id.in_(page_ids), TargetPage.deleted_at.is_(None)
        )
    ).scalars().all()
    for page in pages:
        soft_delete_page(db, page)
    record_audit(
        db,
        admin,
        "pages.deleted",
        "target_page",
        None,
        f"Soft-deleted {len(pages)} page(s): " + ", ".join(str(p.id) for p in pages),
    )
    db.commit()
    flash_success(
        request,
        f"{len(pages)} page(s) moved to Trash. Planned links moved with them; "
        "verified, submitted or paid links keep their history.",
    )
    return RedirectResponse("/pages", status_code=303)


@router.post("/pages/recrawl")
def pages_recrawl(
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
    page_ids: list[int] = Form(default=[]),
):
    """Recrawl the selected website pages (status, title, meta, canonical)."""
    if not page_ids:
        flash_error(request, "Select at least one page to recrawl.")
        return RedirectResponse("/pages", status_code=303)
    pages = db.execute(
        select(TargetPage).where(
            TargetPage.id.in_(page_ids), TargetPage.deleted_at.is_(None)
        )
    ).scalars().all()
    if not pages:
        flash_error(request, "No live pages matched that selection.")
        return RedirectResponse("/pages", status_code=303)
    try:
        run_ids = launch_page_recrawls(db, list(pages))
    except Exception as exc:  # noqa: BLE001 - surface queue/config errors
        flash_error(request, f"Could not start the recrawl: {type(exc).__name__}: {exc}")
        return RedirectResponse("/pages", status_code=303)
    if not run_ids:
        flash_error(request, "Nothing to recrawl for that selection.")
        return RedirectResponse("/pages", status_code=303)
    if len(run_ids) == 1:
        flash_success(request, f"Recrawl started for {len(pages)} page(s).")
        return RedirectResponse(f"/crawler/runs/{run_ids[0]}", status_code=303)
    flash_success(
        request,
        f"{len(pages)} page(s) across {len(run_ids)} projects queued for recrawl.",
    )
    return RedirectResponse("/crawler", status_code=303)


@router.post("/pages/submission/preview")
def pages_submission_preview(
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
    project_id: int = Form(...),
    publisher_id: int = Form(...),
    page_ids: list[int] = Form(default=[]),
    period_label: str = Form(""),
    due_at: str = Form(""),
    placements_per_target: str = Form(""),
):
    project = get_project(db, project_id, admin)
    publisher = db.get(User, publisher_id)
    if publisher is None or publisher.role != "user" or not publisher.is_active:
        flash_error(request, "Choose an active publisher account.")
        return RedirectResponse(f"/pages?project_id={project.id}", status_code=303)
    if not page_ids:
        flash_error(request, "Select at least one page for the submission.")
        return RedirectResponse(f"/pages?project_id={project.id}", status_code=303)
    if len(page_ids) > MAX_PAGES_PER_SUBMISSION:
        flash_error(
            request,
            f"Select at most {MAX_PAGES_PER_SUBMISSION} pages per submission.",
        )
        return RedirectResponse(f"/pages?project_id={project.id}", status_code=303)
    pages = db.execute(
        select(TargetPage).where(
            TargetPage.id.in_(page_ids),
            TargetPage.project_id == project.id,
            TargetPage.deleted_at.is_(None),
        )
    ).scalars().all()
    if not pages:
        flash_error(request, "Those pages are no longer available.")
        return RedirectResponse(f"/pages?project_id={project.id}", status_code=303)
    pages.sort(key=lambda item: item.id)
    per_target = (
        int(placements_per_target)
        if str(placements_per_target).strip().isdigit()
        else 1
    )
    preview = {
        "project_id": project.id,
        "project_name": project.name,
        "publisher_id": publisher.id,
        "publisher_name": publisher.display_name or publisher.username,
        "period_label": (period_label or "").strip()[:40] or current_period(),
        "due_at": due_at,
        "placements_per_target": per_target,
        "pages": [
            {
                "id": page.id,
                "url": page.url,
                "label": page.page_label,
                "keyword": page.primary_keyword,
            }
            for page in pages
        ],
        "totals": {
            "pages": len(pages),
            "with_keyword": sum(1 for page in pages if page.primary_keyword),
            "placements": len(pages) * max(0, per_target or 0),
        },
    }
    store_preview(request, "pages_submission", preview)
    return RedirectResponse("/pages/submission/preview", status_code=303)


@router.get("/pages/submission/preview")
def pages_submission_page(
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
):
    preview = load_preview(request, "pages_submission")
    if not preview:
        flash_error(request, "That preview has expired. Select the pages again.")
        return RedirectResponse("/pages", status_code=303)
    project = get_project(db, int(preview["project_id"]), admin)
    return render(
        request,
        "pages_submission_preview.html",
        {
            "page_title": "Preview page submission",
            "preview": preview,
            "project": project,
            "active_project": project,
        },
    )


@router.post("/pages/submission/confirm")
def pages_submission_confirm(
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
):
    preview = load_preview(request, "pages_submission")
    if not preview:
        flash_error(request, "That preview has expired. Select the pages again.")
        return RedirectResponse("/pages", status_code=303)
    project = get_project(db, int(preview["project_id"]), admin)
    publisher = db.get(User, int(preview["publisher_id"]))
    if publisher is None or not publisher.is_active:
        flash_error(request, "That publisher account is no longer active.")
        return RedirectResponse("/pages", status_code=303)
    page_ids = [int(item["id"]) for item in preview.get("pages") or []]
    pages = db.execute(
        select(TargetPage).where(
            TargetPage.id.in_(page_ids),
            TargetPage.project_id == project.id,
            TargetPage.deleted_at.is_(None),
        )
    ).scalars().all()
    if not pages:
        flash_error(request, "Those pages are no longer available.")
        clear_preview(request, "pages_submission")
        return RedirectResponse("/pages", status_code=303)
    submission = create_pages_submission(
        db,
        project=project,
        user=publisher,
        pages=list(pages),
        period_label=preview.get("period_label") or current_period(),
        created_by=admin,
        due_at=parse_local_datetime(preview.get("due_at")),
        placements_per_target=preview.get("placements_per_target"),
    )
    clear_preview(request, "pages_submission")
    flash_success(
        request,
        f"Draft submission #{submission.id} created for "
        f"{publisher.display_name or publisher.username}.",
    )
    return RedirectResponse(f"/submissions/{submission.id}", status_code=303)


@router.post("/pages/submission/cancel")
def pages_submission_cancel(request: Request):
    clear_preview(request, "pages_submission")
    flash_success(request, "Draft selection discarded. Nothing was created.")
    return RedirectResponse("/pages", status_code=303)
