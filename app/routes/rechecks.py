"""Recrawl review queue: lost/gained links and pay adjustments."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from ..database import get_db, utcnow
from ..dependencies import admin_user
from ..jobs import launch_backlink_run
from ..metrics import domain_for_url
from ..models import (
    BacklinkCheckRun,
    BacklinkPlacement,
    PayoutAdjustment,
    Project,
    RecheckIssue,
    User,
)
from ..permissions import require_permission
from ..search import text_clause
from ..templating import render
from ..url_utils import URLValidationError, normalize_url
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

ISSUE_STATUS_LABELS = {
    "open": "Needs review",
    "sent": "Sent to publisher",
    "replacement": "Replacement submitted",
    "deducted": "Deducted",
    "waived": "Waived",
    "resolved": "Resolved",
}
ISSUE_TYPE_LABELS = {
    "lost": "Link lost",
    "gained": "Link gained",
    "anchor_changed": "Anchor changed",
    "rel_changed": "Link attribute changed",
    "status_changed": "Status changed",
}


def _visible_issue(db: Session, issue_id: int, user: User) -> RecheckIssue:
    issue = db.get(RecheckIssue, issue_id)
    if issue is None:
        raise HTTPException(status_code=404, detail="Recheck issue not found")
    if user.role != "admin":
        submission = issue.placement.submission if issue.placement else None
        owner_id = (
            submission.user_id
            if submission is not None
            else issue.placement.submitted_by_id
        )
        if owner_id != user.id or issue.status not in {"sent", "replacement"}:
            raise HTTPException(status_code=404, detail="Recheck issue not found")
    return issue


def _issue_amount(issue: RecheckIssue) -> float:
    placement = issue.placement
    if placement is None:
        return 0.0
    if placement.payout is not None and placement.payout.rate:
        return round(float(placement.payout.rate), 2)
    if placement.project is not None:
        return round(float(placement.project.payout_rate or 0), 2)
    return 0.0


def _issue_user_id(issue: RecheckIssue) -> int | None:
    placement = issue.placement
    if placement is None:
        return None
    if placement.submission is not None:
        return placement.submission.user_id
    return placement.submitted_by_id


@router.get("/rechecks")
def rechecks_list(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission("rechecks")),
    status: str = "",
    issue_type: str = "",
    q: str = "",
):
    context = project_context(request, db, user)
    dates = date_range(request)
    project_ids = scoped_project_ids(context)
    stmt = (
        select(RecheckIssue)
        .join(BacklinkPlacement, BacklinkPlacement.id == RecheckIssue.placement_id)
        .outerjoin(Project, Project.id == RecheckIssue.project_id)
        .where(BacklinkPlacement.deleted_at.is_(None))
        .order_by(RecheckIssue.detected_at.desc())
    )
    if project_ids:
        stmt = stmt.where(RecheckIssue.project_id.in_(project_ids))
    else:
        stmt = stmt.where(RecheckIssue.id == -1)
    if status:
        stmt = stmt.where(RecheckIssue.status == status)
    if issue_type:
        stmt = stmt.where(RecheckIssue.issue_type == issue_type)
    search = text_clause(
        db,
        q,
        (
            Project.name,
            Project.website_url,
            RecheckIssue.status,
            RecheckIssue.issue_type,
            RecheckIssue.previous_status,
            RecheckIssue.current_status,
            RecheckIssue.admin_note,
            RecheckIssue.publisher_note,
            RecheckIssue.resolution,
            BacklinkPlacement.source_page_url,
            BacklinkPlacement.target_url,
            BacklinkPlacement.actual_anchor_text,
            BacklinkPlacement.expected_anchor_text,
            BacklinkPlacement.keyword,
        ),
    )
    if search is not None:
        stmt = stmt.where(search)
    if dates["start"] is not None:
        stmt = stmt.where(RecheckIssue.detected_at >= dates["start"])
    if dates["end"] is not None:
        stmt = stmt.where(RecheckIssue.detected_at <= dates["end"])
    if user.role != "admin":
        stmt = stmt.where(
            RecheckIssue.status.in_(["sent", "replacement"]),
            or_(
                RecheckIssue.placement.has(
                    BacklinkPlacement.submitted_by_id == user.id
                ),
                RecheckIssue.placement.has(
                    BacklinkPlacement.submission.has(user_id=user.id)
                ),
            ),
        )
    page = paginate(db, stmt, page_arg(request), per_page_arg(request, 100))
    counts = {key: 0 for key in ISSUE_STATUS_LABELS}
    count_stmt = select(RecheckIssue.status)
    if project_ids:
        count_stmt = count_stmt.where(RecheckIssue.project_id.in_(project_ids))
    for value in db.execute(count_stmt).scalars().all():
        if value in counts:
            counts[value] += 1
    return render(
        request,
        "rechecks.html",
        {
            "page_title": "Recrawl review",
            "page": page,
            "status": status,
            "issue_type": issue_type,
            "q": q,
            "status_labels": ISSUE_STATUS_LABELS,
            "type_labels": ISSUE_TYPE_LABELS,
            "counts": counts,
            "issue_amount": _issue_amount,
            **context,
            **dates,
        },
    )


@router.post("/rechecks/{issue_id}/send")
def recheck_send(
    request: Request,
    issue_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
    message: str = Form(""),
):
    issue = _visible_issue(db, issue_id, admin)
    if issue.status not in {"open"}:
        flash_error(request, "This issue has already been actioned.")
        return RedirectResponse("/rechecks", status_code=303)
    issue.status = "sent"
    issue.sent_at = utcnow()
    issue.admin_note = message.strip() or None
    db.commit()
    flash_success(request, "Issue sent to the publisher in their portal.")
    return RedirectResponse("/rechecks", status_code=303)


@router.post("/rechecks/{issue_id}/deduct")
def recheck_deduct(
    request: Request,
    issue_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
    amount: str = Form(""),
    reason: str = Form(""),
):
    issue = _visible_issue(db, issue_id, admin)
    if issue.status in {"deducted", "waived", "resolved"}:
        flash_error(request, "This issue has already been closed.")
        return RedirectResponse("/rechecks", status_code=303)
    try:
        value = abs(float(str(amount).strip() or _issue_amount(issue)))
    except ValueError:
        value = _issue_amount(issue)
    user_id = _issue_user_id(issue)
    if user_id is None:
        flash_error(request, "This link has no publisher, so it cannot be deducted.")
        return RedirectResponse("/rechecks", status_code=303)
    adjustment = PayoutAdjustment(
        project_id=issue.project_id,
        user_id=user_id,
        submission_id=issue.placement.submission_id if issue.placement else None,
        placement_id=issue.placement_id,
        recheck_issue_id=issue.id,
        amount=-round(value, 2),
        reason=reason.strip() or "Lost backlink deduction",
        status="pending",
        created_by_id=admin.id,
    )
    db.add(adjustment)
    issue.status = "deducted"
    issue.resolution = "deducted"
    issue.resolved_at = utcnow()
    issue.resolved_by_id = admin.id
    issue.admin_note = reason.strip() or issue.admin_note
    if issue.placement is not None:
        issue.placement.lost_at = issue.placement.lost_at or utcnow()
    db.commit()
    flash_success(
        request,
        f"Deduction of {value:,.2f} queued. It is applied to the next payout.",
    )
    return RedirectResponse("/rechecks", status_code=303)


@router.post("/rechecks/{issue_id}/waive")
def recheck_waive(
    request: Request,
    issue_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
    reason: str = Form(""),
):
    issue = _visible_issue(db, issue_id, admin)
    if issue.status in {"deducted", "waived", "resolved"}:
        flash_error(request, "This issue has already been closed.")
        return RedirectResponse("/rechecks", status_code=303)
    issue.status = "waived"
    issue.resolution = "waived"
    issue.resolved_at = utcnow()
    issue.resolved_by_id = admin.id
    issue.admin_note = reason.strip() or issue.admin_note
    db.commit()
    flash_success(request, "Issue waived. No deduction was applied.")
    return RedirectResponse("/rechecks", status_code=303)


@router.post("/rechecks/{issue_id}/resolve")
def recheck_resolve(
    request: Request,
    issue_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
):
    issue = _visible_issue(db, issue_id, admin)
    issue.status = "resolved"
    issue.resolution = "resolved"
    issue.resolved_at = utcnow()
    issue.resolved_by_id = admin.id
    db.commit()
    flash_success(request, "Issue marked resolved.")
    return RedirectResponse("/rechecks", status_code=303)


@router.post("/rechecks/{issue_id}/replacement")
def recheck_replacement(
    request: Request,
    issue_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission("rechecks")),
    source_page_url: str = Form(""),
    anchor_text: str = Form(""),
):
    issue = _visible_issue(db, issue_id, user)
    if issue.status not in {"sent", "replacement"}:
        flash_error(request, "This issue is not open for a replacement.")
        return RedirectResponse("/rechecks", status_code=303)
    placement = issue.placement
    if placement is None or placement.deleted_at is not None:
        raise HTTPException(status_code=404, detail="Link not found")
    try:
        source = normalize_url(source_page_url)
    except URLValidationError as exc:
        flash_error(request, f"Invalid source URL: {exc}")
        return RedirectResponse("/rechecks", status_code=303)
    anchor = anchor_text.strip()
    keyword = placement.keyword or ""
    if keyword and anchor and keyword.casefold() not in anchor.casefold():
        flash_error(request, f"Anchor text must contain the keyword {keyword!r}.")
        return RedirectResponse("/rechecks", status_code=303)
    placement.source_page_url = source
    placement.source_page_url_original = source_page_url.strip()
    placement.source_domain = domain_for_url(source)
    placement.expected_anchor_text = anchor or keyword
    placement.flag_reason = None
    placement.error_details = None
    issue.status = "replacement"
    issue.publisher_note = (
        f"Replacement source: {source}\nAnchor: {anchor or keyword}"
    )
    db.flush()

    run = BacklinkCheckRun(
        project_id=placement.project_id,
        run_type="recheck",
        status="pending",
        label=f"Replacement #{issue.id} · backlink #{placement.id}",
        scope="submission",
        anchor_match_mode="contains",
        total_placements=1,
        triggered_by=user.username,
    )
    db.add(run)
    db.flush()
    issue.run_id = run.id
    db.commit()
    launch_backlink_run(run.id, [placement.id], anchor_mode="contains", check_target=True)
    flash_success(
        request,
        "Replacement received. The link is being checked and will return to the admin queue.",
    )
    return RedirectResponse("/rechecks", status_code=303)


@router.post("/rechecks/{issue_id}/note")
def recheck_note(
    request: Request,
    issue_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission("rechecks")),
    message: str = Form(""),
):
    issue = _visible_issue(db, issue_id, user)
    if not message.strip():
        flash_error(request, "Write a message first.")
        return RedirectResponse("/rechecks", status_code=303)
    issue.publisher_note = message.strip()[:2000]
    db.commit()
    flash_success(request, "Message added to the issue.")
    return RedirectResponse("/rechecks", status_code=303)
