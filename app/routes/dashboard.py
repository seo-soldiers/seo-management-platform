"""Role-aware overview dashboard with project scoping and date filters."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload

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
    stmt = (
        select(Submission.status, func.count())
        .where(Submission.deleted_at.is_(None))
        .group_by(Submission.status)
    )
    if user.role != "admin":
        stmt = stmt.where(Submission.user_id == user.id)
    stmt = stmt.where(Submission.project_id.in_(project_ids or [-1]))
    if dates["start"] is not None:
        stmt = stmt.where(Submission.created_at >= dates["start"])
    if dates["end"] is not None:
        stmt = stmt.where(Submission.created_at <= dates["end"])
    counts = {key: 0 for key in SUBMISSION_STATUS_LABELS}
    counts["total"] = 0
    for status, count in db.execute(stmt).all():
        count = int(count or 0)
        if status in counts:
            counts[status] += count
        counts["total"] += count
    return counts


def _payout_totals(db: Session, user: User, project_ids: list[int], dates) -> dict[str, float]:
    stmt = (
        select(
            Payout.status,
            func.count(),
            func.coalesce(func.sum(Payout.amount), 0),
            func.coalesce(func.sum(Payout.link_count), 0),
        )
        .where(Payout.deleted_at.is_(None))
        .group_by(Payout.status)
    )
    if user.role != "admin":
        stmt = stmt.where(Payout.user_id == user.id)
    stmt = stmt.where(Payout.project_id.in_(project_ids or [-1]))
    if dates["start"] is not None:
        stmt = stmt.where(Payout.created_at >= dates["start"])
    if dates["end"] is not None:
        stmt = stmt.where(Payout.created_at <= dates["end"])
    due = paid = links = 0.0
    due_count = count = 0
    for status, row_count, amount, link_count in db.execute(stmt).all():
        row_count = int(row_count or 0)
        amount = float(amount or 0)
        count += row_count
        links += float(link_count or 0)
        if status == "due":
            due += amount
            due_count += row_count
        elif status == "paid":
            paid += amount
    return {
        "due": round(due, 2),
        "paid": round(paid, 2),
        "total": round(due + paid, 2),
        "links": int(links),
        "due_count": due_count,
        "count": count,
    }


def _placement_totals(
    db: Session,
    project_ids: list[int],
    dates,
    user: User | None = None,
) -> dict[str, Any]:
    filters = [
        BacklinkPlacement.deleted_at.is_(None),
        BacklinkPlacement.is_active.is_(True),
        BacklinkPlacement.project_id.in_(project_ids or [-1]),
    ]
    if user is not None and user.role != "admin":
        # Publishers only see links that reached them through their submissions.
        filters.append(
            BacklinkPlacement.submission.has(Submission.user_id == user.id)
        )
    review_counts: dict[str, int] = {}
    for status, count in db.execute(
        select(BacklinkPlacement.review_status, func.count())
        .where(*filters)
        .group_by(BacklinkPlacement.review_status)
    ).all():
        review_counts[str(status or "")] = int(count or 0)

    source_urls = list(
        db.execute(
            select(BacklinkPlacement.source_page_url)
            .where(*filters, BacklinkPlacement.source_page_url.is_not(None))
            .distinct()
        ).scalars().all()
    )
    target_urls = list(
        db.execute(
            select(BacklinkPlacement.target_url)
            .where(*filters, BacklinkPlacement.target_url.is_not(None))
            .distinct()
        ).scalars().all()
    )
    metrics = placement_metrics(
        [{"source_page_url": url} for url in source_urls]
        + [{"target_url": url} for url in target_urls]
    )

    approved_filters = [*filters, BacklinkPlacement.review_status == "approved"]
    approved_sources = list(
        db.execute(
            select(BacklinkPlacement.source_page_url)
            .where(*approved_filters, BacklinkPlacement.source_page_url.is_not(None))
            .distinct()
        ).scalars().all()
    )
    approved_targets = list(
        db.execute(
            select(BacklinkPlacement.target_url)
            .where(*approved_filters, BacklinkPlacement.target_url.is_not(None))
            .distinct()
        ).scalars().all()
    )
    approved_metrics = placement_metrics(
        [{"source_page_url": url} for url in approved_sources]
        + [{"target_url": url} for url in approved_targets]
    )

    gained_stmt = (
        select(func.count())
        .select_from(BacklinkPlacement)
        .where(*filters, BacklinkPlacement.first_verified_at.is_not(None))
    )
    lost_stmt = (
        select(func.count())
        .select_from(BacklinkPlacement)
        .where(*filters, BacklinkPlacement.lost_at.is_not(None))
    )
    if dates["start"] is not None:
        gained_stmt = gained_stmt.where(
            BacklinkPlacement.first_verified_at >= dates["start"]
        )
        lost_stmt = lost_stmt.where(BacklinkPlacement.lost_at >= dates["start"])
    if dates["end"] is not None:
        gained_stmt = gained_stmt.where(
            BacklinkPlacement.first_verified_at <= dates["end"]
        )
        lost_stmt = lost_stmt.where(BacklinkPlacement.lost_at <= dates["end"])
    gained = int(db.execute(gained_stmt).scalar_one() or 0)
    lost = int(db.execute(lost_stmt).scalar_one() or 0)

    return {
        "approved": review_counts.get("approved", 0),
        "pending": review_counts.get("pending", 0),
        "returned": review_counts.get("returned", 0),
        "planned": review_counts.get("planned", 0),
        "gained": gained,
        "lost": lost,
        "net": gained - lost,
        "approved_metrics": approved_metrics,
        "referring_domains": metrics["referring_domains"],
        "top_domains": referring_domains(
            [{"source_page_url": url} for url in approved_sources]
        )[:8],
    }


def _scope_counts(
    db: Session, project_ids: list[int], dates, user: User | None = None
) -> dict[str, int]:
    stmt = (
        select(func.count())
        .select_from(TargetPage)
        .where(
            TargetPage.deleted_at.is_(None),
            TargetPage.project_id.in_(project_ids or [-1]),
        )
    )
    if user is not None and user.role != "admin":
        stmt = stmt.where(TargetPage.id.in_(assigned_page_ids(user)))
    targets = int(db.execute(stmt).scalar_one() or 0)
    return {"targets": targets, "projects": len(project_ids)}


def _project_breakdown(
    db: Session, projects: list[Project], user: User, dates
) -> list[dict[str, Any]]:
    project_ids = [project.id for project in projects]
    placement_filters = [
        BacklinkPlacement.project_id.in_(project_ids or [-1]),
        BacklinkPlacement.deleted_at.is_(None),
        BacklinkPlacement.is_active.is_(True),
    ]
    if user.role != "admin":
        placement_filters.append(
            BacklinkPlacement.submission.has(Submission.user_id == user.id)
        )

    status_counts: dict[int, dict[str, int]] = defaultdict(dict)
    for project_id, status, count in db.execute(
        select(
            BacklinkPlacement.project_id,
            BacklinkPlacement.review_status,
            func.count(),
        )
        .where(*placement_filters)
        .group_by(BacklinkPlacement.project_id, BacklinkPlacement.review_status)
    ).all():
        status_counts[project_id][str(status or "")] = int(count or 0)

    approved_sources: dict[int, list[str]] = defaultdict(list)
    for project_id, url in db.execute(
        select(BacklinkPlacement.project_id, BacklinkPlacement.source_page_url)
        .where(
            *placement_filters,
            BacklinkPlacement.review_status == "approved",
            BacklinkPlacement.source_page_url.is_not(None),
        )
        .distinct()
    ).all():
        approved_sources[project_id].append(url)

    submission_counts: dict[int, dict[str, int]] = defaultdict(dict)
    submissions_stmt = (
        select(Submission.project_id, Submission.status, func.count())
        .where(
            Submission.project_id.in_(project_ids or [-1]),
            Submission.deleted_at.is_(None),
        )
        .group_by(Submission.project_id, Submission.status)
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
    for project_id, status, count in db.execute(submissions_stmt).all():
        submission_counts[project_id][str(status or "")] = int(count or 0)

    target_counts: dict[int, int] = {}
    targets_stmt = (
        select(TargetPage.project_id, func.count())
        .where(
            TargetPage.project_id.in_(project_ids or [-1]),
            TargetPage.deleted_at.is_(None),
        )
        .group_by(TargetPage.project_id)
    )
    if user.role != "admin":
        targets_stmt = targets_stmt.where(TargetPage.id.in_(assigned_page_ids(user)))
    for project_id, count in db.execute(targets_stmt).all():
        target_counts[project_id] = int(count or 0)

    rows: list[dict[str, Any]] = []
    for project in projects:
        statuses = status_counts.get(project.id, {})
        submissions = submission_counts.get(project.id, {})
        rows.append(
            {
                "project": project,
                "targets": target_counts.get(project.id, 0),
                "approved": statuses.get("approved", 0),
                "pending": statuses.get("pending", 0),
                "returned": statuses.get("returned", 0),
                "referring_domains": placement_metrics(
                    [{"source_page_url": url} for url in approved_sources.get(project.id, [])]
                )["referring_domains"],
                "submissions": sum(submissions.values()),
                "awaiting": submissions.get("review", 0),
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

    submission_stmt = select(Submission).options(
        joinedload(Submission.project)
    ).where(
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
        import_stmt = select(ImportBatch).options(
            joinedload(ImportBatch.project)
        ).where(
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

    payout_stmt = select(Payout).options(joinedload(Payout.project)).where(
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

    placement_base = select(BacklinkPlacement).options(
        joinedload(BacklinkPlacement.project)
    ).where(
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
    if getattr(user, "role", None) == "admin":
        return RedirectResponse("/seo-reports/overview", status_code=303)
    context = project_context(request, db, user)
    dates = date_range(request)
    project_ids = scoped_project_ids(context)

    submission_stmt = (
        select(Submission)
        .options(joinedload(Submission.project))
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
        .options(joinedload(Payout.project))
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
        .options(joinedload(Submission.project))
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
