"""Soft delete, Trash listing and restore.

Deletes are reversible for 30 days (the UI shows the age). Nothing is purged
automatically; an administrator can still delete permanently from the Trash
page after a second confirmation.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import not_, or_, select
from sqlalchemy.orm import Session

from .database import utcnow
from .models import (
    BacklinkCheckRun,
    BacklinkPlacement,
    CrawlRun,
    HttpCheckRun,
    ImportBatch,
    Payout,
    Project,
    Submission,
    TargetPage,
)

TRASH_KINDS = {
    "project": "Project",
    "batch": "Import batch",
    "page": "Website page",
    "submission": "Submission",
    "placement": "Backlink",
    "payout": "Payment",
    "http_run": "HTTP check run",
    "backlink_run": "Backlink check run",
    "crawl_run": "Site crawl run",
}


def soft_delete_project(db: Session, project: Project) -> None:
    project.deleted_at = utcnow()
    db.commit()


def soft_delete_page(
    db: Session,
    page: TargetPage,
    *,
    stamp: datetime | None = None,
    trash_planned_links: bool = True,
) -> None:
    """Soft-delete a website page.

    Planned (not yet verified, submitted or paid) backlinks that point at the
    page are trashed together with the page, so they stop being orphaned. Links
    that are already approved, submitted, verified or paid keep their stored
    target URL and verification history: they are paid evidence, not inventory
    entries, and must not disappear when the page is cleaned up.
    """

    stamp = stamp or utcnow()
    page.deleted_at = stamp
    if trash_planned_links:
        protected = or_(
            BacklinkPlacement.review_status == "approved",
            BacklinkPlacement.first_verified_at.is_not(None),
            BacklinkPlacement.submission_id.is_not(None),
            BacklinkPlacement.paid_at.is_not(None),
            BacklinkPlacement.payout_id.is_not(None),
        )
        for placement in (
            db.execute(
                select(BacklinkPlacement).where(
                    BacklinkPlacement.target_page_id == page.id,
                    BacklinkPlacement.deleted_at.is_(None),
                    not_(protected),
                )
            ).scalars()
        ):
            placement.deleted_at = stamp
            placement.is_active = False
    db.commit()


def soft_delete_submission(db: Session, submission: Submission) -> None:
    stamp = utcnow()
    submission.deleted_at = stamp
    for placement in submission.placements:
        if placement.deleted_at is None:
            placement.deleted_at = stamp
            placement.is_active = False
    db.commit()


def soft_delete_placement(db: Session, placement: BacklinkPlacement) -> None:
    placement.deleted_at = utcnow()
    placement.is_active = False
    db.commit()


def soft_delete_payout(db: Session, payout: Payout) -> None:
    payout.deleted_at = utcnow()
    db.commit()


def soft_delete_http_run(db: Session, run: HttpCheckRun) -> None:
    run.deleted_at = utcnow()
    db.commit()


def soft_delete_backlink_run(db: Session, run: BacklinkCheckRun) -> None:
    run.deleted_at = utcnow()
    db.commit()


def soft_delete_crawl_run(db: Session, run: CrawlRun) -> None:
    if run.status in {"pending", "running"}:
        try:
            from .jobs import cancel_run

            cancel_run("crawl", run.id)
            db.refresh(run)
        except Exception:
            run.cancel_requested = True
            run.status = "cancelled"
            run.completed_at = utcnow()
    run.deleted_at = utcnow()
    db.commit()


def _restore_project(db: Session, entity_id: int) -> str | None:
    project = db.get(Project, entity_id)
    if project is None or project.deleted_at is None:
        return None
    project.deleted_at = None
    db.commit()
    return project.name


def _restore_page(db: Session, entity_id: int) -> str | None:
    page = db.get(TargetPage, entity_id)
    if page is None or page.deleted_at is None:
        return None
    stamp = page.deleted_at
    page.deleted_at = None
    for placement in (
        db.execute(
            select(BacklinkPlacement).where(
                BacklinkPlacement.target_page_id == page.id,
                BacklinkPlacement.deleted_at == stamp,
            )
        ).scalars()
    ):
        placement.deleted_at = None
        placement.is_active = True
    db.commit()
    return page.url


def _restore_submission(db: Session, entity_id: int) -> str | None:
    submission = db.get(Submission, entity_id)
    if submission is None or submission.deleted_at is None:
        return None
    stamp = submission.deleted_at
    submission.deleted_at = None
    for placement in submission.placements:
        if placement.deleted_at == stamp:
            placement.deleted_at = None
            placement.is_active = True
    db.commit()
    return f"Submission #{submission.id}"


def _restore_placement(db: Session, entity_id: int) -> str | None:
    placement = db.get(BacklinkPlacement, entity_id)
    if placement is None or placement.deleted_at is None:
        return None
    placement.deleted_at = None
    placement.is_active = True
    db.commit()
    return f"Backlink #{placement.id}"


def _restore_payout(db: Session, entity_id: int) -> str | None:
    payout = db.get(Payout, entity_id)
    if payout is None or payout.deleted_at is None:
        return None
    payout.deleted_at = None
    db.commit()
    return f"Payment #{payout.id}"


def _restore_http_run(db: Session, entity_id: int) -> str | None:
    run = db.get(HttpCheckRun, entity_id)
    if run is None or run.deleted_at is None:
        return None
    run.deleted_at = None
    db.commit()
    return run.label or f"HTTP run #{run.id}"


def _restore_backlink_run(db: Session, entity_id: int) -> str | None:
    run = db.get(BacklinkCheckRun, entity_id)
    if run is None or run.deleted_at is None:
        return None
    run.deleted_at = None
    db.commit()
    return run.label or f"Backlink run #{run.id}"


def _restore_crawl_run(db: Session, entity_id: int) -> str | None:
    run = db.get(CrawlRun, entity_id)
    if run is None or run.deleted_at is None:
        return None
    run.deleted_at = None
    db.commit()
    return run.label or f"Crawl run #{run.id}"


def _restore_batch(db: Session, entity_id: int) -> str | None:
    batch = db.get(ImportBatch, entity_id)
    if batch is None or batch.deleted_at is None:
        return None
    stamp = batch.deleted_at
    batch.deleted_at = None
    if batch.status == "undone":
        # An undone batch becomes the completed import again once restored.
        batch.status = "completed"
    for page in db.execute(
        select(TargetPage).where(
            TargetPage.import_batch_id == batch.id,
            TargetPage.deleted_at == stamp,
        )
    ).scalars():
        page.deleted_at = None
    for placement in db.execute(
        select(BacklinkPlacement).where(
            BacklinkPlacement.import_batch_id == batch.id,
            BacklinkPlacement.deleted_at == stamp,
        )
    ).scalars():
        placement.deleted_at = None
        placement.is_active = True
    db.commit()
    return f"Import batch #{batch.id} ({batch.file_name})"


RESTORERS = {
    "project": _restore_project,
    "batch": _restore_batch,
    "page": _restore_page,
    "submission": _restore_submission,
    "placement": _restore_placement,
    "payout": _restore_payout,
    "http_run": _restore_http_run,
    "backlink_run": _restore_backlink_run,
    "crawl_run": _restore_crawl_run,
}


def restore(db: Session, kind: str, entity_id: int) -> str | None:
    handler = RESTORERS.get(kind)
    return handler(db, entity_id) if handler else None


def trash_items(db: Session) -> dict[str, list[dict]]:
    now = utcnow()
    items: dict[str, list[dict]] = {kind: [] for kind in TRASH_KINDS}

    def age(value: datetime | None) -> int:
        if value is None:
            return 0
        if value.tzinfo is None:
            value = value.replace(tzinfo=now.tzinfo)
        return max(0, (now - value).days)

    for project in db.execute(
        select(Project).where(Project.deleted_at.is_not(None)).order_by(Project.deleted_at.desc())
    ).scalars():
        items["project"].append(
            {
                "kind": "project",
                "id": project.id,
                "label": project.name,
                "detail": project.website_url or "",
                "project": project.name,
                "deleted_at": project.deleted_at,
                "age": age(project.deleted_at),
            }
        )
    for batch in db.execute(
        select(ImportBatch)
        .where(ImportBatch.deleted_at.is_not(None))
        .order_by(ImportBatch.deleted_at.desc())
    ).scalars():
        items["batch"].append(
            {
                "kind": "batch",
                "id": batch.id,
                "label": batch.file_name,
                "detail": (
                    f"{batch.kind.title()} import · "
                    f"{batch.status.replace('_', ' ')} · "
                    f"{batch.target_pages_created} page(s), "
                    f"{batch.placements_created} link row(s)"
                ),
                "project": batch.project.name if batch.project else "",
                "deleted_at": batch.deleted_at,
                "age": age(batch.deleted_at),
            }
        )
    for page in db.execute(
        select(TargetPage).where(TargetPage.deleted_at.is_not(None)).order_by(TargetPage.deleted_at.desc())
    ).scalars():
        items["page"].append(
            {
                "kind": "page",
                "id": page.id,
                "label": page.url,
                "detail": page.primary_keyword or "",
                "project": page.project.name if page.project else "",
                "deleted_at": page.deleted_at,
                "age": age(page.deleted_at),
            }
        )
    for submission in db.execute(
        select(Submission).where(Submission.deleted_at.is_not(None)).order_by(Submission.deleted_at.desc())
    ).scalars():
        items["submission"].append(
            {
                "kind": "submission",
                "id": submission.id,
                "label": f"Submission #{submission.id}",
                "detail": f"{submission.period_label} · {submission.declared_count} row(s)",
                "project": submission.project.name if submission.project else "",
                "deleted_at": submission.deleted_at,
                "age": age(submission.deleted_at),
            }
        )
    for placement in db.execute(
        select(BacklinkPlacement)
        .where(BacklinkPlacement.deleted_at.is_not(None))
        .order_by(BacklinkPlacement.deleted_at.desc())
    ).scalars():
        items["placement"].append(
            {
                "kind": "placement",
                "id": placement.id,
                "label": placement.source_page_url or placement.target_url,
                "detail": placement.target_url,
                "project": placement.project.name if placement.project else "",
                "deleted_at": placement.deleted_at,
                "age": age(placement.deleted_at),
            }
        )
    for payout in db.execute(
        select(Payout).where(Payout.deleted_at.is_not(None)).order_by(Payout.deleted_at.desc())
    ).scalars():
        items["payout"].append(
            {
                "kind": "payout",
                "id": payout.id,
                "label": f"Payment #{payout.id}",
                "detail": f"{payout.link_count} link(s) · {payout.amount:,.2f}",
                "project": payout.project.name if payout.project else "",
                "deleted_at": payout.deleted_at,
                "age": age(payout.deleted_at),
            }
        )
    for run in db.execute(
        select(HttpCheckRun)
        .where(HttpCheckRun.deleted_at.is_not(None))
        .order_by(HttpCheckRun.deleted_at.desc())
    ).scalars():
        items["http_run"].append(
            {
                "kind": "http_run",
                "id": run.id,
                "label": run.label or f"HTTP run #{run.id}",
                "detail": f"{run.run_type} · {run.total_urls} URL(s)",
                "project": run.project.name if getattr(run, "project", None) else "",
                "deleted_at": run.deleted_at,
                "age": age(run.deleted_at),
            }
        )
    for run in db.execute(
        select(BacklinkCheckRun)
        .where(BacklinkCheckRun.deleted_at.is_not(None))
        .order_by(BacklinkCheckRun.deleted_at.desc())
    ).scalars():
        items["backlink_run"].append(
            {
                "kind": "backlink_run",
                "id": run.id,
                "label": run.label or f"Backlink run #{run.id}",
                "detail": f"{run.total_placements} placement(s)",
                "project": run.project.name if getattr(run, "project", None) else "",
                "deleted_at": run.deleted_at,
                "age": age(run.deleted_at),
            }
        )
    for run in db.execute(
        select(CrawlRun)
        .where(CrawlRun.deleted_at.is_not(None))
        .order_by(CrawlRun.deleted_at.desc())
    ).scalars():
        items["crawl_run"].append(
            {
                "kind": "crawl_run",
                "id": run.id,
                "label": run.label or f"Crawl run #{run.id}",
                "detail": run.start_url,
                "project": run.project.name if getattr(run, "project", None) else "",
                "deleted_at": run.deleted_at,
                "age": age(run.deleted_at),
            }
        )
    return items
