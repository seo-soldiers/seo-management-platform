"""Trash: restore soft-deleted records or remove them permanently."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..database import get_db
from ..dependencies import admin_user
from ..models import (
    BacklinkCheckRun,
    BacklinkPlacement,
    CrawlRun,
    HttpCheckRun,
    ImportBatch,
    Payout,
    Project,
    Submission,
    TargetPage,
    User,
)
from ..search import matches
from ..templating import render
from ..trash import TRASH_KINDS, restore, trash_items
from ._helpers import flash_error, flash_success

router = APIRouter()

ENTITY_MODELS = {
    "project": Project,
    "batch": ImportBatch,
    "page": TargetPage,
    "submission": Submission,
    "placement": BacklinkPlacement,
    "payout": Payout,
    "http_run": HttpCheckRun,
    "backlink_run": BacklinkCheckRun,
    "crawl_run": CrawlRun,
}


def _remove_stored_upload(stored_path: str | None) -> None:
    """Only delete files written by the import upload handler."""

    if not stored_path:
        return
    try:
        candidate = Path(stored_path).resolve()
        root = (Path(get_settings().upload_dir) / "imports").resolve()
    except (OSError, ValueError):
        return
    if candidate == root or root in candidate.parents:
        candidate.unlink(missing_ok=True)


def _purge_batch_children(db: Session, batch: ImportBatch) -> None:
    """Permanently remove the trashed rows that belong to this batch.

    Only rows still in Trash are removed. A page or link that was restored
    individually may have gained history since, so it is left untouched and
    only loses its batch reference.
    """

    for placement in db.execute(
        select(BacklinkPlacement).where(
            BacklinkPlacement.import_batch_id == batch.id,
            BacklinkPlacement.deleted_at.is_not(None),
        )
    ).scalars():
        db.delete(placement)
    for page in db.execute(
        select(TargetPage).where(
            TargetPage.import_batch_id == batch.id,
            TargetPage.deleted_at.is_not(None),
        )
    ).scalars():
        db.delete(page)


def _purge_page_children(db: Session, page: TargetPage) -> None:
    """Permanently remove backlinks that were trashed with a page."""

    for placement in db.execute(
        select(BacklinkPlacement).where(
            BacklinkPlacement.target_page_id == page.id,
            BacklinkPlacement.deleted_at.is_not(None),
        )
    ).scalars():
        db.delete(placement)


@router.get("/trash")
def trash_page(
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
    kind: str = "",
    q: str = "",
):
    items = trash_items(db)
    if kind in items:
        items = {kind: items[kind]}
    if q.strip():
        items = {
            key: [
                row
                for row in rows
                if matches(
                    q,
                    row.get("label"),
                    row.get("detail"),
                    row.get("project"),
                    TRASH_KINDS.get(key, key),
                )
            ]
            for key, rows in items.items()
        }
    total = sum(len(rows) for rows in items.values())
    return render(
        request,
        "trash.html",
        {
            "page_title": "Trash",
            "items": items,
            "kinds": TRASH_KINDS,
            "kind": kind,
            "q": q,
            "total": total,
        },
    )


@router.post("/trash/{kind}/{entity_id}/restore")
def trash_restore(
    request: Request,
    kind: str,
    entity_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
):
    if kind not in TRASH_KINDS:
        flash_error(request, "Unknown item type.")
        return RedirectResponse("/trash", status_code=303)
    label = restore(db, kind, entity_id)
    if label is None:
        flash_error(request, "That item is no longer in Trash.")
    else:
        flash_success(request, f"Restored {label}.")
    return RedirectResponse("/trash", status_code=303)


@router.post("/trash/{kind}/{entity_id}/purge")
def trash_purge(
    request: Request,
    kind: str,
    entity_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
    confirm: str = Form(""),
):
    model = ENTITY_MODELS.get(kind)
    if model is None:
        flash_error(request, "Unknown item type.")
        return RedirectResponse("/trash", status_code=303)
    entity = db.get(model, entity_id)
    if entity is None or getattr(entity, "deleted_at", None) is None:
        flash_error(request, "That item is no longer in Trash.")
        return RedirectResponse("/trash", status_code=303)
    if confirm.strip().upper() != "DELETE":
        flash_error(request, "Type DELETE to permanently remove this item.")
        return RedirectResponse("/trash", status_code=303)
    if kind == "batch":
        _remove_stored_upload(entity.stored_path)
        _purge_batch_children(db, entity)
    if kind == "page":
        _purge_page_children(db, entity)
    db.delete(entity)
    db.commit()
    flash_success(request, "Item permanently deleted.")
    return RedirectResponse("/trash", status_code=303)
