"""Coverage per target page and gained/lost trends."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from ..coverage import coverage_data, trend_data
from ..database import get_db
from ..models import User
from ..permissions import require_permission
from ..templating import render
from ._helpers import date_range, page_arg, per_page_arg, project_context

router = APIRouter()


# Filtering is handled in coverage_data via SQL.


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
    data = coverage_data(
        db,
        user,
        selected.id if selected else None,
        q=q,
        page=page_arg(request),
        per_page=per_page_arg(request, 100),
    )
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
