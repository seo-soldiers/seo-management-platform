"""Per-target backlink coverage and simple gained/lost trends."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone

from sqlalchemy import case, func, or_, select
from sqlalchemy.orm import Session, aliased

from .constants import CHANGE_NEWLY_MISSING
from .metrics import placement_metrics, registrable_domain
from .models import (
    BacklinkCheckResult,
    BacklinkPlacement,
    Payout,
    Project,
    Submission,
    TargetPage,
    User,
)
from .routes._helpers import active_projects, assigned_page_ids
from .search import text_clause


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
    db: Session,
    user: User,
    project_id: int | None = None,
    *,
    q: str = "",
    page: int = 1,
    per_page: int = 100,
) -> dict:
    projects = active_projects(db, user=user)
    if project_id is not None:
        projects = [p for p in projects if p.id == project_id]
    project_ids = [p.id for p in projects]
    allowed_page_ids = None if user.role == "admin" else set(assigned_page_ids(user))

    if not project_ids:
        return {
            "projects": projects,
            "project_rows": [],
            "rows": [],
            "zero_targets": [],
            "totals": {
                "targets": 0, "with_links": 0, "without_links": 0,
                "approved": 0, "pending": 0, "returned": 0, "planned": 0,
                "referring_domains": 0,
            },
            "metrics": {"referring_domains": 0, "source_pages": 0, "target_pages": 0},
            "referring_domain_rows": [],
            "page": {"items": [], "total": 0, "page": 1, "per_page": per_page, "pages": 1, "has_prev": False, "has_next": False, "start": 0, "end": 0},
        }

    placement_filters = [
        BacklinkPlacement.project_id.in_(project_ids),
        BacklinkPlacement.deleted_at.is_(None),
        BacklinkPlacement.is_active.is_(True),
    ]
    if user.role != "admin":
        placement_filters.append(
            BacklinkPlacement.submission.has(Submission.user_id == user.id)
        )

    target_search = text_clause(db, q, [TargetPage.url, TargetPage.primary_keyword, Project.name])

    # --- Aggregates per target page (single grouped query) ---
    agg = (
        select(
            BacklinkPlacement.target_page_id.label("target_page_id"),
            func.count().label("total_links"),
            func.sum(case((BacklinkPlacement.review_status == "approved", 1), else_=0)).label("approved"),
            func.sum(case((BacklinkPlacement.review_status == "pending", 1), else_=0)).label("pending"),
            func.sum(case((BacklinkPlacement.review_status == "returned", 1), else_=0)).label("returned"),
            func.sum(case((BacklinkPlacement.review_status == "planned", 1), else_=0)).label("planned"),
        )
        .where(*placement_filters, BacklinkPlacement.target_page_id.is_not(None))
        .group_by(BacklinkPlacement.target_page_id)
        .subquery()
    )

    target_filters = [
        TargetPage.project_id.in_(project_ids),
        TargetPage.is_duplicate.is_(False),
        TargetPage.deleted_at.is_(None),
    ]
    if allowed_page_ids is not None:
        target_filters.append(TargetPage.id.in_(allowed_page_ids or [-1]))
    if target_search is not None:
        target_filters.append(target_search)

    base_query = (
        select(
            TargetPage.id,
            TargetPage.url,
            TargetPage.primary_keyword,
            TargetPage.project_id,
            func.coalesce(agg.c.total_links, 0).label("total_links"),
            func.coalesce(agg.c.approved, 0).label("approved"),
            func.coalesce(agg.c.pending, 0).label("pending"),
            func.coalesce(agg.c.returned, 0).label("returned"),
            func.coalesce(agg.c.planned, 0).label("planned"),
        )
        .select_from(TargetPage)
        .join(Project, Project.id == TargetPage.project_id)
        .outerjoin(agg, agg.c.target_page_id == TargetPage.id)
        .where(*target_filters)
    )

    totals_row = db.execute(
        select(
            func.count().label("targets"),
            func.sum(case((func.coalesce(agg.c.approved, 0) > 0, 1), else_=0)).label("with_links"),
            func.sum(case((func.coalesce(agg.c.approved, 0) == 0, 1), else_=0)).label("without_links"),
            func.coalesce(func.sum(func.coalesce(agg.c.approved, 0)), 0).label("approved"),
            func.coalesce(func.sum(func.coalesce(agg.c.pending, 0)), 0).label("pending"),
            func.coalesce(func.sum(func.coalesce(agg.c.returned, 0)), 0).label("returned"),
            func.coalesce(func.sum(func.coalesce(agg.c.planned, 0)), 0).label("planned"),
        )
        .select_from(TargetPage)
        .join(Project, Project.id == TargetPage.project_id)
        .outerjoin(agg, agg.c.target_page_id == TargetPage.id)
        .where(*target_filters)
    ).one()

    totals = {
        "targets": int(totals_row.targets or 0),
        "with_links": int(totals_row.with_links or 0),
        "without_links": int(totals_row.without_links or 0),
        "approved": int(totals_row.approved or 0),
        "pending": int(totals_row.pending or 0),
        "returned": int(totals_row.returned or 0),
        "planned": int(totals_row.planned or 0),
        "referring_domains": 0,
    }

    per_page = max(10, min(int(per_page or 100), 200))
    page = max(1, int(page or 1))
    pages = max(1, (totals["targets"] + per_page - 1) // per_page)
    page = min(page, pages)
    start = (page - 1) * per_page

    project_name_by_id = {p.id: p.name for p in projects}
    rows_raw = db.execute(
        base_query.order_by(
            case((func.coalesce(agg.c.approved, 0) == 0, 0), else_=1),
            TargetPage.url.asc(),
        )
        .offset(start)
        .limit(per_page)
    ).all()
    rows = []
    for r in rows_raw:
        rows.append(
            {
                "target_url": r.url,
                "project_name": project_name_by_id.get(r.project_id, "—"),
                "counts": {
                    "approved": int(r.approved or 0),
                    "pending": int(r.pending or 0),
                    "returned": int(r.returned or 0),
                    "planned": int(r.planned or 0),
                },
                "total_links": int(r.total_links or 0),
            }
        )

    # Zero targets: limited, SQL filtered
    zero_rows = db.execute(
        select(TargetPage.url, TargetPage.primary_keyword, TargetPage.project_id)
        .select_from(TargetPage)
        .join(Project, Project.id == TargetPage.project_id)
        .outerjoin(agg, agg.c.target_page_id == TargetPage.id)
        .where(*target_filters, func.coalesce(agg.c.approved, 0) == 0)
        .order_by(TargetPage.url.asc())
        .limit(100)
    ).all()
    zero_targets = [
        {"url": r.url, "primary_keyword": r.primary_keyword, "project_name": project_name_by_id.get(r.project_id, "—")}
        for r in zero_rows
    ]

    # Project breakdown via SQL
    proj_agg = (
        select(
            BacklinkPlacement.project_id.label("project_id"),
            func.sum(case((BacklinkPlacement.review_status == "approved", 1), else_=0)).label("approved"),
            func.sum(case((BacklinkPlacement.review_status == "pending", 1), else_=0)).label("pending"),
            func.sum(case((BacklinkPlacement.review_status == "returned", 1), else_=0)).label("returned"),
            func.sum(case((BacklinkPlacement.review_status == "planned", 1), else_=0)).label("planned"),
        )
        .where(*placement_filters)
        .group_by(BacklinkPlacement.project_id)
        .subquery()
    )
    target_counts = dict(
        db.execute(
            select(TargetPage.project_id, func.count())
            .where(
                TargetPage.project_id.in_(project_ids),
                TargetPage.is_duplicate.is_(False),
                TargetPage.deleted_at.is_(None),
                *([TargetPage.id.in_(allowed_page_ids or [-1])] if allowed_page_ids is not None else []),
            )
            .group_by(TargetPage.project_id)
        ).all()
    )
    needs_links_counts = dict(
        db.execute(
            select(TargetPage.project_id, func.count())
            .select_from(TargetPage)
            .outerjoin(agg, agg.c.target_page_id == TargetPage.id)
            .where(
                TargetPage.project_id.in_(project_ids),
                TargetPage.is_duplicate.is_(False),
                TargetPage.deleted_at.is_(None),
                func.coalesce(agg.c.approved, 0) == 0,
                *([TargetPage.id.in_(allowed_page_ids or [-1])] if allowed_page_ids is not None else []),
            )
            .group_by(TargetPage.project_id)
        ).all()
    )
    proj_agg_rows = {
        r.project_id: r
        for r in db.execute(select(proj_agg)).all()
    }
    # Referring domains per project (approved only) - compute in python from distinct source urls per project, but bounded
    approved_source_rows = db.execute(
        select(BacklinkPlacement.project_id, BacklinkPlacement.source_page_url)
        .where(*placement_filters, BacklinkPlacement.review_status == "approved", BacklinkPlacement.source_page_url.is_not(None))
        .distinct()
    ).all()
    domains_by_project: dict[int, set[str]] = defaultdict(set)
    for pid, url in approved_source_rows:
        d = registrable_domain(url)
        if d:
            domains_by_project[pid].add(d)

    project_rows = []
    for project in projects:
        pa = proj_agg_rows.get(project.id)
        project_rows.append(
            {
                "project": project,
                "targets": int(target_counts.get(project.id, 0) or 0),
                "approved": int(getattr(pa, "approved", 0) or 0),
                "pending": int(getattr(pa, "pending", 0) or 0),
                "returned": int(getattr(pa, "returned", 0) or 0),
                "planned": int(getattr(pa, "planned", 0) or 0),
                "referring_domains": len(domains_by_project.get(project.id, set())),
                "needs_links": int(needs_links_counts.get(project.id, 0) or 0),
            }
        )

    # Overall metrics / referring domains
    all_source_urls = db.execute(
        select(BacklinkPlacement.source_page_url)
        .where(*placement_filters, BacklinkPlacement.source_page_url.is_not(None))
        .distinct()
    ).scalars().all()
    all_target_urls = db.execute(
        select(BacklinkPlacement.target_url)
        .where(*placement_filters, BacklinkPlacement.target_url.is_not(None))
        .distinct()
    ).scalars().all()
    metrics = placement_metrics(
        [{"source_page_url": u} for u in all_source_urls] + [{"target_url": u} for u in all_target_urls]
    )
    totals["referring_domains"] = metrics["referring_domains"]

    domain_counts: dict[str, int] = defaultdict(int)
    for url in all_source_urls:
        d = registrable_domain(url)
        if d:
            domain_counts[d] += 1
    referring_domain_rows = sorted(
        ({"domain": d, "count": c} for d, c in domain_counts.items()),
        key=lambda r: (-r["count"], r["domain"]),
    )[:500]

    page_obj = {
        "items": rows,
        "total": totals["targets"],
        "page": page,
        "per_page": per_page,
        "pages": pages,
        "has_prev": page > 1,
        "has_next": page < pages,
        "start": start + 1 if totals["targets"] else 0,
        "end": min(start + per_page, totals["targets"]),
    }

    return {
        "projects": projects,
        "project_rows": project_rows,
        "rows": rows,
        "zero_targets": zero_targets,
        "totals": totals,
        "metrics": metrics,
        "referring_domain_rows": referring_domain_rows,
        "page": page_obj,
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
    # The chart only shows a handful of months, so don't load the full history.
    cutoff = datetime.now(timezone.utc) - timedelta(days=months * 31 + 31)

    if project_ids:
        payouts = db.execute(
            select(Payout.created_at, Payout.paid_at, Payout.link_count).where(
                Payout.project_id.in_(project_ids),
                Payout.deleted_at.is_(None),
                or_(Payout.created_at >= cutoff, Payout.paid_at >= cutoff),
                *([] if user.role == "admin" else [Payout.user_id == user.id]),
            )
        ).all()
        for payout in payouts:
            key = _month_key(payout.created_at or payout.paid_at)
            if key in gained:
                gained[key] += int(payout.link_count or 0)

        results = db.execute(
            select(BacklinkCheckResult.checked_at)
            .join(
                BacklinkPlacement,
                BacklinkPlacement.id == BacklinkCheckResult.placement_id,
            )
            .where(
                BacklinkCheckResult.project_id.in_(project_ids),
                BacklinkCheckResult.change_type == CHANGE_NEWLY_MISSING,
                BacklinkCheckResult.checked_at >= cutoff,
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
        for (checked_at,) in results:
            key = _month_key(checked_at)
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
        "net": [item["net"] for item in series],
    }
