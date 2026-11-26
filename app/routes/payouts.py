"""Payouts per submission, with adjustments and project/date filters."""

from __future__ import annotations

import csv
import io

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse, StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..database import get_db
from ..dependencies import admin_user, current_user
from ..exporter import safe_filename, sanitize_cell
from ..models import Payout, PayoutAdjustment, Project, Submission, User
from ..permissions import require_permission
from ..search import text_clause
from ..submissions import (
    accept_payout,
    dispute_payout,
    mark_payout_paid,
    undo_payout_mark,
    user_balance,
)
from ..templating import render
from ._helpers import (
    date_range,
    flash_error,
    flash_success,
    page_arg,
    paginate,
    per_page_arg,
    project_context,
    scoped_project_ids,
)

router = APIRouter()


def _totals(rows: list[Payout]) -> dict[str, float]:
    due = sum(float(row.amount or 0) for row in rows if row.status == "due")
    awaiting = sum(float(row.amount or 0) for row in rows if row.status == "awaiting_acceptance")
    paid = sum(float(row.amount or 0) for row in rows if row.status in {"paid", "accepted"})
    adjustments = sum(float(row.adjustment_total or 0) for row in rows)
    return {
        "due": round(due, 2),
        "awaiting": round(awaiting, 2),
        "paid": round(paid, 2),
        "total": round(due + awaiting + paid, 2),
        "adjustments": round(adjustments, 2),
        "count": sum(int(row.link_count or 0) for row in rows),
        "payouts": len(rows),
    }


def _filtered_rows(
    db: Session,
    *,
    project_ids: list[int],
    user_id: int | None,
    status: str,
    submission_id: int | None,
    dates,
    q: str = "",
) -> list[Payout]:
    stmt = select(Payout).outerjoin(Project, Project.id == Payout.project_id).outerjoin(
        User, User.id == Payout.user_id
    ).where(
        Payout.deleted_at.is_(None),
        Payout.project_id.in_(project_ids or [-1]),
    )
    if user_id is not None:
        stmt = stmt.where(Payout.user_id == user_id)
    if status in {"due", "paid", "awaiting_acceptance", "accepted", "disputed"}:
        stmt = stmt.where(Payout.status == status)
    if submission_id:
        stmt = stmt.where(Payout.submission_id == submission_id)
    if dates["start"] is not None:
        stmt = stmt.where(Payout.created_at >= dates["start"])
    if dates["end"] is not None:
        stmt = stmt.where(Payout.created_at <= dates["end"])
    search = text_clause(
        db,
        q,
        (
            Payout.id,
            Payout.submission_id,
            Payout.period_label,
            Payout.status,
            Payout.amount,
            Payout.rate,
            Project.name,
            Project.website_url,
            User.username,
            User.display_name,
        ),
    )
    if search is not None:
        stmt = stmt.where(search)
    return list(
        db.execute(stmt.order_by(Payout.created_at.desc(), Payout.id.desc()))
        .scalars()
        .all()
    )


@router.get("/payouts")
def payouts_page(
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
    status: str = "",
    user_id: int | None = None,
    submission_id: int | None = None,
    q: str = "",
):
    context = project_context(request, db, admin)
    dates = date_range(request)
    project_ids = scoped_project_ids(context)
    rows = _filtered_rows(
        db,
        project_ids=project_ids,
        user_id=user_id,
        status=status,
        submission_id=submission_id,
        dates=dates,
        q=q,
    )
    page = paginate(
        db,
        select(Payout)
        .where(Payout.id.in_([row.id for row in rows] or [-1]))
        .order_by(Payout.created_at.desc(), Payout.id.desc()),
        page_arg(request),
        per_page_arg(request, 100),
    )
    users = {
        u.id: u
        for u in db.execute(select(User).where(User.role == "user").order_by(User.username))
        .scalars()
        .all()
    }
    submission_stmt = (
        select(Submission)
        .where(
            Submission.deleted_at.is_(None),
            Submission.project_id.in_(project_ids or [-1]),
        )
        .order_by(Submission.created_at.desc())
        .limit(200)
    )
    if user_id:
        submission_stmt = submission_stmt.where(Submission.user_id == user_id)
    submissions = list(db.execute(submission_stmt).scalars().all())
    adjustments = list(
        db.execute(
            select(PayoutAdjustment)
            .where(
                PayoutAdjustment.status == "pending",
                PayoutAdjustment.project_id.in_(project_ids or [-1]),
            )
            .order_by(PayoutAdjustment.created_at.desc())
            .limit(20)
        )
        .scalars()
        .all()
    )
    return render(
        request,
        "payouts.html",
        {
            "page_title": "Payments",
            "page": page,
            "totals": _totals(rows),
            "users": users,
            "submissions": submissions,
            "adjustments": adjustments,
            "status": status,
            "q": q,
            "selected_user": user_id,
            "selected_submission": submission_id,
            **context,
            **dates,
        },
    )


@router.post("/payouts/{payout_id}/pay")
def payout_pay(
    request: Request,
    payout_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
    note: str = Form(""),
):
    payout = db.get(Payout, payout_id)
    if payout is None or payout.deleted_at is not None:
        raise HTTPException(status_code=404, detail="Payment not found")
    if payout.status in {"paid", "accepted", "awaiting_acceptance"}:
        flash_error(request, "This payment is already marked paid.")
        return RedirectResponse("/payouts", status_code=303)
    mark_payout_paid(db, payout, admin, note)
    flash_success(
        request,
        f"Payment #{payout.id} marked as paid. Awaiting publisher acceptance.",
    )
    return RedirectResponse("/payouts", status_code=303)


@router.post("/payouts/{payout_id}/undo-pay")
def payout_undo_pay(
    request: Request,
    payout_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
):
    payout = db.get(Payout, payout_id)
    if payout is None or payout.deleted_at is not None:
        raise HTTPException(status_code=404, detail="Payment not found")
    if payout.status == "due":
        flash_error(request, "This payment is not marked paid.")
        return RedirectResponse("/payouts", status_code=303)
    undo_payout_mark(db, payout, admin)
    flash_success(request, f"Payment #{payout.id} reverted to due.")
    return RedirectResponse("/payouts", status_code=303)


@router.post("/payouts/{payout_id}/delete")
def payout_delete(
    request: Request,
    payout_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
):
    payout = db.get(Payout, payout_id)
    if payout is None or payout.deleted_at is not None:
        raise HTTPException(status_code=404, detail="Payment not found")
    if payout.status in {"paid", "accepted", "awaiting_acceptance", "disputed"}:
        flash_error(request, "Paid records cannot be deleted. Void it with a note instead.")
        return RedirectResponse("/payouts", status_code=303)
    from ..trash import soft_delete_payout

    soft_delete_payout(db, payout)
    flash_success(request, f"Payment #{payout.id} moved to Trash.")
    return RedirectResponse("/payouts", status_code=303)


@router.post("/payments/{payout_id}/accept")
def payment_accept(
    request: Request,
    payout_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    payout = db.get(Payout, payout_id)
    if payout is None or payout.deleted_at is not None or payout.user_id != user.id:
        raise HTTPException(status_code=404, detail="Payment not found")
    if payout.status != "awaiting_acceptance":
        flash_error(request, "This payment is not awaiting your acceptance.")
        return RedirectResponse("/payments", status_code=303)
    accept_payout(db, payout, user)
    flash_success(request, f"Payment #{payout.id} accepted. Thank you.")
    return RedirectResponse("/payments", status_code=303)


@router.post("/payments/{payout_id}/feedback")
def payment_feedback(
    request: Request,
    payout_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
    message: str = Form(""),
):
    payout = db.get(Payout, payout_id)
    if payout is None or payout.deleted_at is not None or payout.user_id != user.id:
        raise HTTPException(status_code=404, detail="Payment not found")
    if payout.status not in {"awaiting_acceptance", "disputed"}:
        flash_error(request, "This payment cannot receive feedback right now.")
        return RedirectResponse("/payments", status_code=303)
    dispute_payout(db, payout, user, message)
    flash_success(
        request, f"Feedback sent to the admin for payment #{payout.id}."
    )
    return RedirectResponse("/payments", status_code=303)


@router.get("/payments")
def payments_page(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission("payments")),
    status: str = "",
    q: str = "",
):
    if user.role == "admin":
        return RedirectResponse("/payouts", status_code=303)
    context = project_context(request, db, user)
    dates = date_range(request)
    project_ids = scoped_project_ids(context)
    rows = _filtered_rows(
        db,
        project_ids=project_ids,
        user_id=user.id,
        status=status,
        submission_id=None,
        dates=dates,
        q=q,
    )
    adjustments = list(
        db.execute(
            select(PayoutAdjustment)
            .where(
                PayoutAdjustment.user_id == user.id,
                PayoutAdjustment.project_id.in_(project_ids or [-1]),
                PayoutAdjustment.status == "pending",
            )
            .order_by(PayoutAdjustment.created_at.desc())
        )
        .scalars()
        .all()
    )
    return render(
        request,
        "payments.html",
        {
            "page_title": "My payments",
            "payouts": rows,
            "balance": user_balance(db, user.id),
            "totals": _totals(rows),
            "adjustments": adjustments,
            "status": status,
            "q": q,
            **context,
            **dates,
        },
    )


@router.get("/payments/export.csv")
def payments_export(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission("payments")),
):
    context = project_context(request, db, user)
    project_ids = scoped_project_ids(context)
    dates = date_range(request)
    rows = _filtered_rows(
        db,
        project_ids=project_ids,
        user_id=None if user.role == "admin" else user.id,
        status="",
        submission_id=None,
        dates=dates,
    )
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(
        [
            "Payment",
            "Submission",
            "Period",
            "Project",
            "Publisher",
            "Approved links",
            "Rate",
            "Adjustment",
            "Amount",
            "Status",
            "Paid at",
        ]
    )
    for payout in rows:
        writer.writerow(
            [
                payout.id,
                payout.submission_id or "",
                sanitize_cell(payout.period_label),
                sanitize_cell(payout.project.name if payout.project else ""),
                sanitize_cell(
                    (payout.user.display_name or payout.user.username)
                    if payout.user
                    else ""
                ),
                payout.link_count,
                f"{payout.rate:.2f}",
                f"{payout.adjustment_total or 0:.2f}",
                f"{payout.amount:.2f}",
                sanitize_cell(payout.status),
                payout.paid_at.strftime("%Y-%m-%d") if payout.paid_at else "",
            ]
        )
    data = io.BytesIO(buffer.getvalue().encode("utf-8-sig"))
    return StreamingResponse(
        data,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{safe_filename("payments")}.csv"'
        },
    )
