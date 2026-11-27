"""Coverage per target page and gained/lost trends."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from ..coverage import coverage_data, trend_data
from ..database import get_db
from ..models import User
from ..permissions import require_permission
from ..search import matches
from ..templating import render
from ._helpers import date_range, project_context

router = APIRouter()


def _filter_data(data: dict, query: str) -> dict:
    """Narrow coverage rows to the search query and recompute its totals."""

    rows = [
        row
        for row in data["rows"]
        if matches(
            query,
            row["target"].url,
            row["target"].primary_keyword,
            row["target"].project.name if row["target"].project else "",
        )
    ]
    project_rows = [
        row
        for row in data["project_rows"]
        if matches(
            query,
            row["project"].name,
            row["project"].website_url,
        )
    ]
    zero_targets = [
        target
        for target in data["zero_targets"]
        if matches(
            query,
            target.url,
            target.primary_keyword,
            target.project.name if target.project else "",
        )
    ]
    referring_domain_rows = [
        row
        for row in data.get("referring_domain_rows", [])
        if matches(query, row["domain"])
    ]
    totals = {
        "targets": len(rows),
        "with_links": sum(1 for row in rows if row["counts"]["approved"]),
        "without_links": sum(1 for row in rows if not row["counts"]["approved"]),
        "approved": sum(row["counts"]["approved"] for row in rows),
        "pending": sum(row["counts"]["pending"] for row in rows),
        "returned": sum(row["counts"]["returned"] for row in rows),
        "planned": sum(row["counts"]["planned"] for row in rows),
        "referring_domains": data["totals"]["referring_domains"],
    }
    return {
        **data,
        "rows": rows,
        "project_rows": project_rows,
        "zero_targets": zero_targets,
        "referring_domain_rows": referring_domain_rows,
        "totals": totals,
    }


@router.get("/coverage")
def coverage_page(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission("coverage")),
    q: str = "",
):
    context = project_context(request, db, user)
    dates = date_range(request)
    selected = context["active_project"]
    data = coverage_data(db, user, selected.id if selected else None)
    if q.strip():
        data = _filter_data(data, q)
    trends = trend_data(db, user, selected.id if selected else None)
    return render(
        request,
        "coverage.html",
        {
            **data,
            **context,
            **dates,
            "trends": trends,
            "selected_project": selected,
            "q": q,
            "page_title": "Coverage",
        },
    )
