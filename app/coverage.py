"""Per-target backlink coverage and simple gained/lost trends."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from .constants import CHANGE_NEWLY_MISSING
from .metrics import placement_metrics
from .models import (
    BacklinkCheckResult,
    BacklinkPlacement,
    Payout,
    Submission,
    TargetPage,
    User,
)
from .routes._helpers import active_projects, assigned_page_ids


def _month_key(value: datetime | None) -> str:
    if value is None:
        return ""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.strftime("%Y-%m")


def _last_months(count: int = 6) -> list[str]:
    now = datetime.now(timezone.utc)
    months: list[str] = []
    year, month = now.year, now.month
    for _ in range(count):
        months.append(f"{year:04d}-{month:02d}")
        month -= 1
        if month == 0:
            month = 12
            year -= 1
    return list(reversed(months))


def coverage_data(
    db: Session, user: User, project_id: int | None = None
) -> dict:
    projects = active_projects(db, user=user)
    if project_id is not None:
        projects = [p for p in projects if p.id == project_id]
    project_ids = [p.id for p in projects]

    targets = (
        db.execute(
            select(TargetPage).where(
                TargetPage.project_id.in_(project_ids or [0]),
                TargetPage.is_duplicate.is_(False),
                TargetPage.deleted_at.is_(None),
                *(
                    []
                    if user.role == "admin"
                    else [TargetPage.id.in_(assigned_page_ids(user))]
                ),
            )
        ).scalars().all()
        if project_ids
        else []
    )

    placements = (
        db.execute(
            select(BacklinkPlacement).where(
                BacklinkPlacement.project_id.in_(project_ids or [0]),
                BacklinkPlacement.deleted_at.is_(None),
                BacklinkPlacement.is_active.is_(True),
                *([] if user.role == "admin" else [BacklinkPlacement.submission.has(Submission.user_id == user.id)]),
            )
        ).scalars().all()
        if project_ids
        else []
    )

    by_target: dict[int, list[BacklinkPlacement]] = defaultdict(list)
    for placement in placements:
        if placement.target_page_id:
            by_target[placement.target_page_id].append(placement)

    zero_targets = []
    rows = []
    totals = {
        "targets": len(targets),
        "with_links": 0,
        "without_links": 0,
        "approved": 0,
        "pending": 0,
        "returned": 0,
        "planned": 0,
        "referring_domains": 0,
    }
    for target in targets:
        links = by_target.get(target.id, [])
        approved = [p for p in links if p.review_status == "approved"]
        pending = [p for p in links if p.review_status == "pending"]
        returned = [p for p in links if p.review_status == "returned"]
        planned = [p for p in links if p.review_status == "planned"]
        counts = {
            "approved": len(approved),
            "pending": len(pending),
            "returned": len(returned),
            "planned": len(planned),
        }
        totals["approved"] += counts["approved"]
        totals["pending"] += counts["pending"]
        totals["returned"] += counts["returned"]
        totals["planned"] += counts["planned"]
        if counts["approved"]:
            totals["with_links"] += 1
        else:
            totals["without_links"] += 1
            zero_targets.append(target)
        rows.append({"target": target, "counts": counts, "total_links": len(links)})

    project_rows = []
    for project in projects:
        p_targets = [t for t in targets if t.project_id == project.id]
        p_links = [p for p in placements if p.project_id == project.id]
        p_approved = [p for p in p_links if p.review_status == "approved"]
        project_rows.append(
            {
                "project": project,
                "targets": len(p_targets),
                "approved": len(p_approved),
                "pending": sum(1 for p in p_links if p.review_status == "pending"),
                "returned": sum(1 for p in p_links if p.review_status == "returned"),
                "planned": sum(1 for p in p_links if p.review_status == "planned"),
                "referring_domains": placement_metrics(p_approved)["referring_domains"],
                "needs_links": sum(
                    1
                    for t in p_targets
                    if not any(
                        p.target_page_id == t.id and p.review_status == "approved"
                        for p in p_links
                    )
                ),
            }
        )

    domain_counts: dict[str, int] = defaultdict(int)
    for placement in placements:
        domain = (placement.source_domain or "").strip()
        if domain:
            domain_counts[domain] += 1
    referring_domain_rows = sorted(
        ({"domain": domain, "count": count} for domain, count in domain_counts.items()),
        key=lambda row: (-row["count"], row["domain"]),
    )

    return {
        "projects": projects,
        "project_rows": project_rows,
        "rows": rows,
        "zero_targets": zero_targets,
        "totals": totals,
        "metrics": placement_metrics(placements),
        "referring_domain_rows": referring_domain_rows,
    }


def trend_data(
    db: Session, user: User, project_id: int | None = None, months: int = 6
) -> dict:
    projects = active_projects(db, user=user)
    if project_id is not None:
        projects = [p for p in projects if p.id == project_id]
    project_ids = [p.id for p in projects]

    keys = _last_months(months)
    gained: dict[str, int] = {key: 0 for key in keys}
    lost: dict[str, int] = {key: 0 for key in keys}

    if project_ids:
        payouts = db.execute(
            select(Payout).where(
                Payout.project_id.in_(project_ids),
                Payout.deleted_at.is_(None),
                *([] if user.role == "admin" else [Payout.user_id == user.id]),
            )
        ).scalars().all()
        for payout in payouts:
            key = _month_key(payout.created_at or payout.paid_at)
            if key in gained:
                gained[key] += int(payout.link_count or 0)

        results = db.execute(
            select(BacklinkCheckResult, BacklinkPlacement)
            .join(
                BacklinkPlacement,
                BacklinkPlacement.id == BacklinkCheckResult.placement_id,
            )
            .where(
                BacklinkCheckResult.project_id.in_(project_ids),
                BacklinkCheckResult.change_type == CHANGE_NEWLY_MISSING,
                BacklinkPlacement.review_status == "approved",
                *(
                    []
                    if user.role == "admin"
                    else [
                        BacklinkPlacement.submission.has(
                            Submission.user_id == user.id
                        )
                    ]
                ),
            )
        ).all()
        for result, _placement in results:
            key = _month_key(result.checked_at)
            if key in lost:
                lost[key] += 1

    series = []
    for key in keys:
        series.append(
            {
                "month": key,
                "gained": gained[key],
                "lost": lost[key],
                "net": gained[key] - lost[key],
            }
        )
    return {
        "series": series,
        "labels": [item["month"] for item in series],
        "gained": [item["gained"] for item in series],
        "lost": [item["lost"] for item in series],
    }


def submission_counts(db: Session, user: User) -> dict[str, int]:
    stmt = select(Submission.status)
    if user.role != "admin":
        stmt = stmt.where(Submission.user_id == user.id)
    statuses = list(db.execute(stmt).scalars().all())
    counts = {"review": 0, "checking": 0, "returned": 0, "approved": 0, "total": len(statuses)}
    for status in statuses:
        if status in counts:
            counts[status] += 1
    return counts
