"""Role-aware overview dashboard with project scoping and date filters."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..coverage import trend_data
from ..database import get_db
from ..dependencies import current_user
from ..metrics import placement_metrics, referring_domains
from ..models import (
    BacklinkPlacement,
    ImportBatch,
    Payout,
    Project,
    Submission,
    TargetPage,
    User,
)
from ..submissions import SUBMISSION_STATUS_LABELS, user_balance
from ..templating import render
from ._helpers import (
    assigned_page_ids,
    date_range,
    deadline_status,
    project_context,
    scoped_project_ids,
)

router = APIRouter()


@router.get("/")
def index():
    return RedirectResponse("/dashboard", status_code=303)


def _submission_counts(db: Session, user: User, project_ids: list[int], dates) -> dict[str, int]:
    stmt = select(Submission.status).where(Submission.deleted_at.is_(None))
    if user.role != "admin":
        stmt = stmt.where(Submission.user_id == user.id)
    stmt = stmt.where(Submission.project_id.in_(project_ids or [-1]))
    if dates["start"] is not None:
        stmt = stmt.where(Submission.created_at >= dates["start"])
    if dates["end"] is not None:
        stmt = stmt.where(Submission.created_at <= dates["end"])
    counts = {key: 0 for key in SUBMISSION_STATUS_LABELS}
    counts["total"] = 0
    for status in db.execute(stmt).scalars().all():
        if status in counts:
            counts[status] += 1
        counts["total"] += 1
    return counts


def _payout_totals(db: Session, user: User, project_ids: list[int], dates) -> dict[str, float]:
    stmt = select(Payout).where(Payout.deleted_at.is_(None))
    if user.role != "admin":
        stmt = stmt.where(Payout.user_id == user.id)
    stmt = stmt.where(Payout.project_id.in_(project_ids or [-1]))
    if dates["start"] is not None:
        stmt = stmt.where(Payout.created_at >= dates["start"])
    if dates["end"] is not None:
        stmt = stmt.where(Payout.created_at <= dates["end"])
    rows = db.execute(stmt).scalars().all()
    due = sum(float(row.amount or 0) for row in rows if row.status == "due")
    paid = sum(float(row.amount or 0) for row in rows if row.status == "paid")
    return {
        "due": round(due, 2),
        "paid": round(paid, 2),
        "total": round(due + paid, 2),
        "links": sum(int(row.link_count or 0) for row in rows),
        "due_count": sum(1 for row in rows if row.status == "due"),
        "count": len(rows),
    }


def _within(value: datetime | None, dates) -> bool:
    if value is None:
        return False
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    if dates["start"] is not None and value < dates["start"]:
        return False
    if dates["end"] is not None and value > dates["end"]:
        return False
    return True


def _placement_totals(
    db: Session,
    project_ids: list[int],
    dates,
    user: User | None = None,
) -> dict[str, Any]:
    stmt = select(BacklinkPlacement).where(
        BacklinkPlacement.deleted_at.is_(None),
        BacklinkPlacement.is_active.is_(True),
        BacklinkPlacement.project_id.in_(project_ids or [-1]),
    )
    if user is not None and user.role != "admin":
        # Publishers only see links that reached them through their submissions.
        stmt = stmt.where(
            BacklinkPlacement.submission.has(Submission.user_id == user.id)
        )
    placements = db.execute(stmt).scalars().all()
    approved = [item for item in placements if item.review_status == "approved"]
    pending = [item for item in placements if item.review_status == "pending"]
    returned = [item for item in placements if item.review_status == "returned"]
    planned = [item for item in placements if item.review_status == "planned"]
    gained = [
        item
        for item in placements
        if item.first_verified_at is not None and _within(item.first_verified_at, dates)
    ]
    lost = [
        item
        for item in placements
        if item.lost_at is not None and _within(item.lost_at, dates)
    ]
    metrics = placement_metrics(placements)
    return {
        "approved": len(approved),
        "pending": len(pending),
        "returned": len(returned),
        "planned": len(planned),
        "gained": len(gained),
        "lost": len(lost),
        "net": len(gained) - len(lost),
        "approved_metrics": placement_metrics(approved),
        "referring_domains": metrics["referring_domains"],
        "top_domains": referring_domains(approved)[:8],
    }


def _scope_counts(
    db: Session, project_ids: list[int], dates, user: User | None = None
) -> dict[str, int]:
    stmt = (
        select(TargetPage.id)
        .where(
            TargetPage.deleted_at.is_(None),
            TargetPage.project_id.in_(project_ids or [-1]),
        )
    )
    if user is not None and user.role != "admin":
        stmt = stmt.where(TargetPage.id.in_(assigned_page_ids(user)))
    targets = db.execute(stmt).scalars().all()
    return {"targets": len(targets), "projects": len(project_ids)}


def _project_breakdown(
    db: Session, projects: list[Project], user: User, dates
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for project in projects:
        placements = db.execute(
            select(BacklinkPlacement).where(
                BacklinkPlacement.project_id == project.id,
                BacklinkPlacement.deleted_at.is_(None),
                BacklinkPlacement.is_active.is_(True),
            )
        ).scalars().all()
        if user.role != "admin":
            placements = [
                item
                for item in placements
                if item.submission_id is not None
                and item.submission is not None
                and item.submission.user_id == user.id
            ]
        approved = [item for item in placements if item.review_status == "approved"]
        submissions_stmt = select(Submission).where(
            Submission.project_id == project.id,
            Submission.deleted_at.is_(None),
        )
        if user.role != "admin":
            submissions_stmt = submissions_stmt.where(Submission.user_id == user.id)
        if dates["start"] is not None:
            submissions_stmt = submissions_stmt.where(
                Submission.created_at >= dates["start"]
            )
        if dates["end"] is not None:
            submissions_stmt = submissions_stmt.where(
                Submission.created_at <= dates["end"]
            )
        submissions = db.execute(submissions_stmt).scalars().all()
        targets_stmt = select(TargetPage.id).where(
            TargetPage.project_id == project.id,
            TargetPage.deleted_at.is_(None),
        )
        if user.role != "admin":
            targets_stmt = targets_stmt.where(TargetPage.id.in_(assigned_page_ids(user)))
        targets = db.execute(targets_stmt).scalars().all()
        rows.append(
            {
                "project": project,
                "targets": len(targets),
                "approved": len(approved),
                "pending": sum(1 for item in placements if item.review_status == "pending"),
                "returned": sum(1 for item in placements if item.review_status == "returned"),
                "referring_domains": placement_metrics(approved)["referring_domains"],
                "submissions": len(submissions),
                "awaiting": sum(1 for item in submissions if item.status == "review"),
            }
        )
    return rows


def _scope_dates(stmt, column, dates):
    """Apply the shared date preset to a timeline query."""

    if dates["start"] is not None:
        stmt = stmt.where(column >= dates["start"])
    if dates["end"] is not None:
        stmt = stmt.where(column <= dates["end"])
    return stmt


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _activity_timeline(
    db: Session, user: User, project_ids: list[int], dates, limit: int = 14
) -> list[dict[str, Any]]:
    """Merge the project activity that matters into one date-sorted feed."""

    events: list[dict[str, Any]] = []

    def add(
        label: str,
        badge: str,
        title: str,
        at: datetime | None,
        url: str,
        project_name: str | None = None,
        detail: str | None = None,
    ) -> None:
        when = _as_utc(at)
        if when is None:
            return
        events.append(
            {
                "label": label,
                "badge": badge,
                "title": title,
                "at": when,
                "url": url,
                "project": project_name or "—",
                "detail": detail,
            }
        )

    submission_stmt = select(Submission).where(
        Submission.deleted_at.is_(None),
        Submission.project_id.in_(project_ids or [-1]),
    )
    if user.role != "admin":
        submission_stmt = submission_stmt.where(Submission.user_id == user.id)
    submission_stmt = _scope_dates(
        submission_stmt, Submission.created_at, dates
    ).order_by(Submission.created_at.desc()).limit(limit)
    for item in db.execute(submission_stmt).scalars().all():
        add(
            "Submission",
            "badge-pending",
            f"Submission #{item.id} · {item.period_label}",
            item.created_at,
            f"/submissions/{item.id}",
            item.project.name if item.project else None,
            SUBMISSION_STATUS_LABELS.get(item.status, item.status),
        )

    if user.role == "admin":
        import_stmt = select(ImportBatch).where(
            ImportBatch.project_id.in_(project_ids or [-1]),
            ImportBatch.deleted_at.is_(None),
        )
        import_stmt = _scope_dates(
            import_stmt, ImportBatch.created_at, dates
        ).order_by(ImportBatch.created_at.desc()).limit(limit)
        for batch in db.execute(import_stmt).scalars().all():
            add(
                "Import",
                "badge-info",
                batch.file_name,
                batch.created_at,
                f"/imports/{batch.id}",
                batch.project.name if batch.project else None,
                "Website page import" if batch.kind == "pages" else "Backlink import",
            )

    payout_stmt = select(Payout).where(
        Payout.deleted_at.is_(None),
        Payout.project_id.in_(project_ids or [-1]),
    )
    if user.role != "admin":
        payout_stmt = payout_stmt.where(Payout.user_id == user.id)
    payout_stmt = _scope_dates(
        payout_stmt, Payout.created_at, dates
    ).order_by(Payout.created_at.desc()).limit(limit)
    payment_url = "/payouts" if user.role == "admin" else "/payments"
    for payout in db.execute(payout_stmt).scalars().all():
        add(
            "Payment",
            "badge-success" if payout.status == "paid" else "badge-attention",
            f"Payment #{payout.id}",
            payout.created_at,
            payment_url,
            payout.project.name if payout.project else None,
            f"{payout.link_count} link(s) · {float(payout.amount or 0):,.2f}",
        )

    placement_base = select(BacklinkPlacement).where(
        BacklinkPlacement.project_id.in_(project_ids or [-1]),
        BacklinkPlacement.deleted_at.is_(None),
        BacklinkPlacement.is_active.is_(True),
        BacklinkPlacement.review_status == "approved",
    )
    if user.role != "admin":
        placement_base = placement_base.where(
            BacklinkPlacement.submission.has(Submission.user_id == user.id)
        )
    gained_stmt = _scope_dates(
        placement_base.where(BacklinkPlacement.first_verified_at.is_not(None)),
        BacklinkPlacement.first_verified_at,
        dates,
    ).order_by(BacklinkPlacement.first_verified_at.desc()).limit(limit)
    for item in db.execute(gained_stmt).scalars().all():
        add(
            "Link gained",
            "badge-success",
            item.target_url,
            item.first_verified_at,
            f"/coverage?project_id={item.project_id}",
            item.project.name if item.project else None,
            item.source_page_url or "Source URL pending",
        )

    lost_stmt = _scope_dates(
        placement_base.where(BacklinkPlacement.lost_at.is_not(None)),
        BacklinkPlacement.lost_at,
        dates,
    ).order_by(BacklinkPlacement.lost_at.desc()).limit(limit)
    for item in db.execute(lost_stmt).scalars().all():
        add(
            "Link lost",
            "badge-problem",
            item.target_url,
            item.lost_at,
            f"/coverage?project_id={item.project_id}",
            item.project.name if item.project else None,
            item.source_page_url or "Source URL pending",
        )

    events.sort(key=lambda event: event["at"].timestamp(), reverse=True)
    return events[:limit]


@router.get("/dashboard")
def dashboard(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    context = project_context(request, db, user)
    dates = date_range(request)
    project_ids = scoped_project_ids(context)

    submission_stmt = (
        select(Submission)
        .where(
            Submission.deleted_at.is_(None),
            Submission.project_id.in_(project_ids or [-1]),
        )
        .order_by(Submission.created_at.desc())
    )
    if user.role != "admin":
        submission_stmt = submission_stmt.where(Submission.user_id == user.id)
    if dates["start"] is not None:
        submission_stmt = submission_stmt.where(Submission.created_at >= dates["start"])
    if dates["end"] is not None:
        submission_stmt = submission_stmt.where(Submission.created_at <= dates["end"])

    payout_stmt = (
        select(Payout)
        .where(
            Payout.deleted_at.is_(None),
            Payout.project_id.in_(project_ids or [-1]),
        )
        .order_by(Payout.created_at.desc())
    )
    if user.role != "admin":
        payout_stmt = payout_stmt.where(Payout.user_id == user.id)
    if dates["start"] is not None:
        payout_stmt = payout_stmt.where(Payout.created_at >= dates["start"])
    if dates["end"] is not None:
        payout_stmt = payout_stmt.where(Payout.created_at <= dates["end"])

    deadline_stmt = (
        select(Submission)
        .where(
            Submission.deleted_at.is_(None),
            Submission.due_at.is_not(None),
            Submission.status.not_in(["approved"]),
            Submission.project_id.in_(project_ids or [-1]),
        )
        .order_by(Submission.due_at.asc())
        .limit(6)
    )
    if user.role != "admin":
        deadline_stmt = deadline_stmt.where(Submission.user_id == user.id)

    breakdown = (
        _project_breakdown(db, context["projects"], user, dates)
        if context["active_project"] is None
        else []
    )
    submission_counts = _submission_counts(db, user, project_ids, dates)
    placement_totals = _placement_totals(db, project_ids, dates, user)
    status_chart = []
    for key, label in SUBMISSION_STATUS_LABELS.items():
        count = submission_counts.get(key, 0)
        if count:
            status_chart.append({"status": label, "count": count})
    project_chart = {
        "labels": [row["project"].name for row in breakdown],
        "approved": [row["approved"] for row in breakdown],
        "pending": [row["pending"] for row in breakdown],
        "returned": [row["returned"] for row in breakdown],
    }
    active_project_id = context["active_project"].id if context["active_project"] else None
    trend = trend_data(db, user, active_project_id)

    data = {
        "submissions": list(db.execute(submission_stmt.limit(8)).scalars().all()),
        "payouts": list(db.execute(payout_stmt.limit(6)).scalars().all()),
        "deadlines": list(db.execute(deadline_stmt).scalars().all()),
        "submission_counts": submission_counts,
        "payout_totals": _payout_totals(db, user, project_ids, dates),
        "placement_totals": placement_totals,
        "scope_counts": _scope_counts(db, project_ids, dates, user),
        "balance": user_balance(db, user.id),
        "status_labels": SUBMISSION_STATUS_LABELS,
        "deadline_status": deadline_status,
        "project_breakdown": breakdown,
        "all_projects_mode": context["active_project"] is None,
        "overview_status_chart": status_chart,
        "overview_link_chart": {
            "approved": placement_totals["approved"],
            "pending": placement_totals["pending"],
            "returned": placement_totals["returned"],
            "planned": placement_totals["planned"],
        },
        "overview_project_chart": project_chart if breakdown else None,
        "overview_trend": trend,
        "activity_timeline": _activity_timeline(db, user, project_ids, dates),
        "page_title": "Overview",
        **context,
        **dates,
    }
    return render(request, "dashboard.html", data)
