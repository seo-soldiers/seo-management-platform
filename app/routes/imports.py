"""XLSX/CSV import wizard."""

from __future__ import annotations

import io
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import RedirectResponse, StreamingResponse
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..database import get_db, utcnow
from ..importer import (
    ImportOptions,
    build_error_report,
    build_normalized_template,
    build_simple_backlinks_template,
    commit_import,
    preview_import,
)
from ..models import (
    BacklinkPlacement,
    ImportBatch,
    ImportErrorRecord,
    Project,
    TargetPage,
    User,
)
from ..search import text_clause
from ..templating import render
from ..recrawl import launch_page_recrawls
from ._helpers import (
    active_projects,
    flash_error,
    flash_success,
    page_arg,
    paginate,
    per_page_arg,
    save_upload,
    truthy,
)

router = APIRouter()


def _uploads_dir() -> Path:
    path = Path(get_settings().upload_dir) / "imports"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _is_managed_upload(path_value: str | None) -> bool:
    """Only files written by the upload handler may be deleted."""
    if not path_value:
        return False
    try:
        candidate = Path(path_value).resolve()
        root = _uploads_dir().resolve()
    except (OSError, ValueError):
        return False
    return candidate == root or root in candidate.parents


def _batch_data(db: Session, batch: ImportBatch) -> tuple[list[TargetPage], list[BacklinkPlacement]]:
    pages = (
        db.execute(
            select(TargetPage).where(
                TargetPage.import_batch_id == batch.id,
                TargetPage.deleted_at.is_(None),
            )
        )
        .scalars()
        .all()
    )
    placements = (
        db.execute(
            select(BacklinkPlacement).where(
                BacklinkPlacement.import_batch_id == batch.id,
                BacklinkPlacement.deleted_at.is_(None),
            )
        )
        .scalars()
        .all()
    )
    return list(pages), list(placements)


def _batch_delete_blockers(
    db: Session, batch: ImportBatch, pages: list[TargetPage], placements: list[BacklinkPlacement]
) -> list[str]:
    """Reasons a batch must not disappear from active data.

    Imported rows may already be verified, submitted or paid. Deleting those
    silently would change payment totals and leave review screens pointing at
    missing evidence, so the batch is protected until the links are resolved.
    """

    blockers: list[str] = []
    protected = [
        placement
        for placement in placements
        if placement.review_status == "approved"
        or placement.first_verified_at is not None
        or placement.submission_id is not None
        or placement.paid_at is not None
        or placement.payout_id is not None
    ]
    if protected:
        blockers.append(f"{len(protected)} verified, submitted or paid link(s)")

    page_ids = [page.id for page in pages]
    if page_ids:
        other_links = int(
            db.execute(
                select(func.count())
                .select_from(BacklinkPlacement)
                .where(
                    BacklinkPlacement.deleted_at.is_(None),
                    BacklinkPlacement.target_page_id.in_(page_ids),
                    or_(
                        BacklinkPlacement.import_batch_id.is_(None),
                        BacklinkPlacement.import_batch_id != batch.id,
                    ),
                )
            ).scalar_one()
            or 0
        )
        if other_links:
            blockers.append(f"{other_links} link(s) from another import or submission")
    return blockers


def _delete_batches(db: Session, batch_ids: list[int]) -> tuple[int, list[str]]:
    """Move import batches and the data they created to Trash.

    The whole selection is validated before anything changes. If one batch is
    protected, nothing is deleted, so a bulk action can never leave a partial
    result. Restoring the batch from Trash also restores its pages and links.
    """

    batches = (
        db.execute(
            select(ImportBatch).where(
                ImportBatch.id.in_(batch_ids),
                ImportBatch.deleted_at.is_(None),
            )
        )
        .scalars()
        .all()
    )
    prepared: list[tuple[ImportBatch, list[TargetPage], list[BacklinkPlacement]]] = []
    blocked: list[str] = []
    for batch in batches:
        pages, placements = _batch_data(db, batch)
        blockers = _batch_delete_blockers(db, batch, pages, placements)
        if blockers:
            blocked.append(f"{batch.file_name}: {', '.join(blockers)}")
        else:
            prepared.append((batch, pages, placements))
    if blocked:
        return 0, blocked

    stamp = utcnow()
    for batch, pages, placements in prepared:
        batch.deleted_at = stamp
        for page in pages:
            page.deleted_at = stamp
        for placement in placements:
            placement.deleted_at = stamp
            placement.is_active = False
    return len(prepared), []


@router.get("/imports")
def imports_page(
    request: Request,
    db: Session = Depends(get_db),
    q: str = "",
    status: str = "",
    kind: str = "",
):
    stmt = (
        select(ImportBatch)
        .outerjoin(Project, Project.id == ImportBatch.project_id)
        .where(ImportBatch.deleted_at.is_(None))
        .order_by(ImportBatch.created_at.desc())
    )
    if status:
        stmt = stmt.where(ImportBatch.status == status)
    if kind in {"backlinks", "pages"}:
        stmt = stmt.where(ImportBatch.kind == kind)
    search = text_clause(
        db,
        q,
        (
            ImportBatch.file_name,
            ImportBatch.file_type,
            ImportBatch.status,
            Project.name,
            Project.website_url,
        ),
    )
    if search is not None:
        stmt = stmt.where(search)
    page = paginate(db, stmt, page_arg(request), per_page_arg(request, 100))
    names = {p.id: p.name for p in db.execute(select(Project)).scalars().all()}
    return render(
        request,
        "imports.html",
        {
            "page_title": "Import",
            "page": page,
            "projects": active_projects(db),
            "names": names,
            "q": q,
            "status": status,
            "kind": kind,
        },
    )


@router.post("/imports/preview")
async def import_preview(
    request: Request,
    db: Session = Depends(get_db),
    upload: UploadFile = File(...),
    default_project_id: str = Form(""),
    placements_per_target: int = Form(3),
    generate_placements: str | None = Form("on"),
    duplicate_mode: str = Form("flag"),
    use_keyword_as_anchor: str | None = Form("on"),
    create_projects: str | None = Form("on"),
    allow_reimport: str | None = Form(None),
):
    settings = get_settings()
    project_id = int(default_project_id) if default_project_id.strip().isdigit() else None
    path = await save_upload(
        upload,
        directory=_uploads_dir(),
        max_bytes=settings.max_upload_bytes,
        allowed_extensions={".xlsx", ".csv"},
    )
    options = ImportOptions(
        default_project_id=project_id,
        create_projects=truthy(create_projects),
        placements_per_target=max(0, min(100, int(placements_per_target))),
        generate_placements=truthy(generate_placements),
        duplicate_mode=duplicate_mode if duplicate_mode in {"flag", "skip", "update"} else "flag",
        use_keyword_as_anchor=truthy(use_keyword_as_anchor),
        allow_reimport=truthy(allow_reimport),
    )
    try:
        batch, summary, errors = preview_import(
            db,
            path,
            file_name=Path(upload.filename or path.name).name,
            options=options,
            max_bytes=settings.max_upload_bytes,
        )
    except Exception as exc:  # noqa: BLE001
        path.unlink(missing_ok=True)
        flash_error(request, f"Import preview failed: {type(exc).__name__}: {exc}")
        return RedirectResponse("/imports", status_code=303)
    if error_only := [e for e in errors if e["severity"] == "error"]:
        flash_error(
            request,
            f"{len(error_only)} row(s) have errors and will be skipped unless fixed.",
        )
    flash_success(
        request,
        f"Preview created: {summary['totals']['valid_rows']} valid row(s), "
        f"{summary['totals']['duplicate_rows']} duplicate(s), "
        f"{summary['totals']['unique_urls']} unique URL(s).",
    )
    return RedirectResponse(f"/imports/{batch.id}", status_code=303)


@router.get("/imports/template.xlsx")
def import_template():
    buffer = io.BytesIO()
    tmp = _uploads_dir() / "template-build.xlsx"
    build_normalized_template(tmp)
    buffer.write(tmp.read_bytes())
    tmp.unlink(missing_ok=True)
    buffer.seek(0)
    return StreamingResponse(
        buffer,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="backlinks-template.xlsx"'},
    )


@router.get("/imports/simple-template.xlsx")
def import_simple_template():
    buffer = io.BytesIO()
    tmp = _uploads_dir() / "simple-template-build.xlsx"
    build_simple_backlinks_template(tmp)
    buffer.write(tmp.read_bytes())
    tmp.unlink(missing_ok=True)
    buffer.seek(0)
    return StreamingResponse(
        buffer,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": 'attachment; filename="backlinks-simple-template.xlsx"'
        },
    )


@router.post("/imports/delete")
def import_batches_delete(
    request: Request,
    db: Session = Depends(get_db),
    batch_ids: list[int] = Form(default=[]),
):
    if not batch_ids:
        flash_error(request, "Select at least one import batch.")
        return RedirectResponse("/imports", status_code=303)
    removed, blocked = _delete_batches(db, batch_ids)
    if blocked:
        db.rollback()
        flash_error(
            request,
            "Nothing was deleted. These batches contain approved, submitted or "
            "paid links, or pages with links from elsewhere: " + " | ".join(blocked),
        )
        return RedirectResponse("/imports", status_code=303)
    db.commit()
    if removed:
        flash_success(
            request,
            f"Moved {removed} import batch(es) and their imported pages/links to Trash. "
            "Use Trash to restore them.",
        )
    else:
        flash_error(request, "Those import batches no longer exist.")
    return RedirectResponse("/imports", status_code=303)


@router.post("/imports/recrawl")
def import_batches_recrawl(
    request: Request,
    db: Session = Depends(get_db),
    batch_ids: list[int] = Form(default=[]),
):
    """Recrawl every live page that came from the selected import batches."""
    if not batch_ids:
        flash_error(request, "Select at least one import batch to recrawl.")
        return RedirectResponse("/imports", status_code=303)
    batches = db.execute(
        select(ImportBatch).where(ImportBatch.id.in_(batch_ids))
    ).scalars().all()
    pages = db.execute(
        select(TargetPage).where(
            TargetPage.import_batch_id.in_(batch_ids),
            TargetPage.deleted_at.is_(None),
        )
    ).scalars().all()
    if not pages:
        flash_error(
            request,
            "The selected batch(es) have no live pages to recrawl. "
            "Only page imports (not backlink imports) contain website pages.",
        )
        return RedirectResponse("/imports", status_code=303)
    try:
        run_ids = launch_page_recrawls(
            db,
            list(pages),
            label_prefix=f"Batch recrawl ({len(batches)} batch(es))",
        )
    except Exception as exc:  # noqa: BLE001 - surface queue/config errors
        flash_error(request, f"Could not start the recrawl: {type(exc).__name__}: {exc}")
        return RedirectResponse("/imports", status_code=303)
    if not run_ids:
        flash_error(request, "Nothing to recrawl for that selection.")
        return RedirectResponse("/imports", status_code=303)
    if len(run_ids) == 1:
        flash_success(
            request,
            f"Recrawl started for {len(pages)} page(s) from {len(batches)} batch(es).",
        )
        return RedirectResponse(f"/crawler/runs/{run_ids[0]}", status_code=303)
    flash_success(
        request,
        f"{len(pages)} page(s) across {len(run_ids)} projects queued for recrawl.",
    )
    return RedirectResponse("/crawler", status_code=303)


@router.get("/imports/{batch_id}")
def import_detail(
    request: Request,
    batch_id: int,
    db: Session = Depends(get_db),
):
    batch = db.get(ImportBatch, batch_id)
    if batch is None or batch.deleted_at is not None:
        raise HTTPException(status_code=404, detail="Import batch not found")
    errors = db.execute(
        select(ImportErrorRecord)
        .where(ImportErrorRecord.batch_id == batch.id)
        .order_by(ImportErrorRecord.severity.desc(), ImportErrorRecord.id)
        .limit(500)
    ).scalars().all()
    error_count = sum(1 for e in errors if e.severity == "error")
    warning_count = sum(1 for e in errors if e.severity == "warning")
    project = db.get(Project, batch.project_id) if batch.project_id else None
    batch_pages = []
    batch_page_total = 0
    if batch.kind == "pages":
        batch_page_total = int(
            db.execute(
                select(func.count())
                .select_from(TargetPage)
                .where(
                    TargetPage.import_batch_id == batch.id,
                    TargetPage.deleted_at.is_(None),
                )
            ).scalar_one()
            or 0
        )
        batch_pages = (
            db.execute(
                select(TargetPage)
                .where(
                    TargetPage.import_batch_id == batch.id,
                    TargetPage.deleted_at.is_(None),
                )
                .order_by(TargetPage.id)
                .limit(500)
            )
            .scalars()
            .all()
        )
    publishers = (
        db.execute(
            select(User)
            .where(User.role == "user", User.is_active.is_(True))
            .order_by(User.username)
        )
        .scalars()
        .all()
    )
    return render(
        request,
        "import_detail.html",
        {
            "page_title": f"Import preview #{batch.id}",
            "active_project": project,
            "batch": batch,
            "summary": batch.summary or {},
            "errors": errors,
            "error_count": error_count,
            "warning_count": warning_count,
            "options": ImportOptions.from_dict((batch.mapping or {}).get("options")),
            "batch_pages": batch_pages,
            "batch_page_total": batch_page_total,
            "publishers": publishers,
        },
    )


@router.post("/imports/{batch_id}/commit")
def import_commit(
    request: Request,
    batch_id: int,
    db: Session = Depends(get_db),
    force_reimport: str | None = Form(None),
    duplicate_mode: str = Form("flag"),
    placements_per_target: int = Form(3),
    generate_placements: str | None = Form(None),
    create_projects: str | None = Form(None),
):
    batch = db.get(ImportBatch, batch_id)
    if batch is None or batch.deleted_at is not None:
        raise HTTPException(status_code=404, detail="Import batch not found")
    base = ImportOptions.from_dict((batch.mapping or {}).get("options"))
    options = ImportOptions(
        default_project_id=base.default_project_id,
        create_projects=truthy(create_projects),
        placements_per_target=max(0, min(100, int(placements_per_target))),
        generate_placements=truthy(generate_placements),
        duplicate_mode=duplicate_mode if duplicate_mode in {"flag", "skip", "update"} else "flag",
        use_keyword_as_anchor=base.use_keyword_as_anchor,
        allow_reimport=truthy(force_reimport),
        column_mapping=base.column_mapping,
    )
    try:
        result = commit_import(
            db, batch, options=options, force_reimport=truthy(force_reimport)
        )
    except ValueError as exc:
        flash_error(request, str(exc))
        return RedirectResponse(f"/imports/{batch.id}", status_code=303)
    except Exception as exc:  # noqa: BLE001
        flash_error(request, f"Import failed: {type(exc).__name__}: {exc}")
        return RedirectResponse(f"/imports/{batch.id}", status_code=303)
    flash_success(
        request,
        f"Import completed: {result['imported_rows']} row(s), "
        f"{result['target_pages_created']} target page(s), "
        f"{result['placements_created']} placement(s), "
        f"{result['duplicate_rows']} duplicate(s) flagged.",
    )
    return RedirectResponse("/imports", status_code=303)


@router.post("/imports/{batch_id}/discard")
def import_discard(
    request: Request,
    batch_id: int,
    db: Session = Depends(get_db),
):
    batch = db.get(ImportBatch, batch_id)
    if batch is None or batch.deleted_at is not None:
        raise HTTPException(status_code=404, detail="Import batch not found")
    if batch.status not in {"preview", "preview_failed"}:
        flash_error(request, "Only uncommitted previews can be discarded.")
        return RedirectResponse(f"/imports/{batch.id}", status_code=303)
    if _is_managed_upload(batch.stored_path):
        Path(batch.stored_path).unlink(missing_ok=True)
    db.delete(batch)
    db.commit()
    flash_success(request, "Import preview discarded.")
    return RedirectResponse("/imports", status_code=303)


@router.get("/imports/{batch_id}/errors.xlsx")
def import_errors_export(
    batch_id: int,
    db: Session = Depends(get_db),
):
    batch = db.get(ImportBatch, batch_id)
    if batch is None or batch.deleted_at is not None:
        raise HTTPException(status_code=404, detail="Import batch not found")
    errors = db.execute(
        select(ImportErrorRecord)
        .where(ImportErrorRecord.batch_id == batch.id)
        .order_by(ImportErrorRecord.id)
    ).scalars().all()
    tmp = _uploads_dir() / f"errors-{batch.id}.xlsx"
    build_error_report(tmp, errors)
    buffer = io.BytesIO(tmp.read_bytes())
    tmp.unlink(missing_ok=True)
    buffer.seek(0)
    return StreamingResponse(
        buffer,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": f'attachment; filename="import-{batch.id}-errors.xlsx"'
        },
    )
