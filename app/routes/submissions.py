"""User submissions, upload previews and the admin review queue."""

from urllib.parse import urlencode

import csv
import io
from pathlib import Path

import openpyxl
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import RedirectResponse, StreamingResponse
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..database import get_db
from ..dependencies import admin_user, current_user
from ..exporter import safe_filename, sanitize_cell
from ..metrics import placement_metrics, referring_domains
from ..models import AuditEvent, BacklinkPlacement, PayoutAdjustment, Project, Submission, User
from ..permissions import require_permission
from ..previews import clear as clear_preview
from ..previews import discard_file, load as load_preview, store as store_preview
from ..search import text_clause
from ..submissions import (
    SUBMISSION_STATUS_LABELS,
    SUBMISSION_TEMPLATE_HEADERS,
    TEMPLATE_HEADERS,
    USER_STATUS_LABELS,
    approve_submission,
    authorise_submission_edit,
    can_edit_submission,
    correct_placement,
    create_submission,
    current_period,
    fill_submission_row,
    import_submission_template,
    preview_submission_file,
    remove_submission_row,
    return_submission,
    revoke_submission_edit,
    submission_edit_state,
    submission_template_rows,
    submit_draft,
)
from ..templating import render
from ..trash import soft_delete_submission
from ._helpers import (
    active_projects,
    date_range,
    deadline_status,
    flash_error,
    flash_success,
    get_project,
    page_arg,
    paginate,
    parse_local_datetime,
    per_page_arg,
    project_arg,
    project_context,
    record_audit,
    save_upload,
)

router = APIRouter()


def _visible_submission(db: Session, submission_id: int, user: User) -> Submission:
    submission = db.get(Submission, submission_id)
    if (
        submission is None
        or submission.deleted_at is not None
        or (user.role != "admin" and submission.user_id != user.id)
    ):
        raise HTTPException(status_code=404, detail="Submission not found")
    return submission


def _submission_placements(submission: Submission) -> list[BacklinkPlacement]:
    return sorted(
        [
            placement
            for placement in submission.placements
            if placement.deleted_at is None
        ],
        key=lambda item: (item.placement_index or 0, item.id),
    )


@router.get("/submissions")
def submissions_list(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
    status: str = "",
    q: str = "",
    sort: str = "submitted",
    order: str = "desc",
):
    context = project_context(request, db, user)
    dates = date_range(request)
    sort_map = {
        "id": Submission.id,
        "project": Project.name,
        "publisher": User.username,
        "period": Submission.period_label,
        "status": Submission.status,
        "deadline": Submission.due_at,
        "rows": Submission.declared_count,
        "verified": Submission.verified_count,
        "approved": Submission.approved_count,
        "submitted": Submission.created_at,
    }
    sort_key = sort if sort in sort_map else "submitted"
    sort_column = sort_map[sort_key]
    ascending = order == "asc"
    base_qs = urlencode(
        {k: v for k, v in request.query_params.items() if k not in {"sort", "order", "page"}}
    )
    stmt = (
        select(Submission)
        .outerjoin(Project, Project.id == Submission.project_id)
        .outerjoin(User, User.id == Submission.user_id)
        .where(Submission.deleted_at.is_(None))
    )
    if ascending:
        stmt = stmt.order_by(sort_column.asc())
    else:
        stmt = stmt.order_by(sort_column.desc())
    if user.role != "admin":
        stmt = stmt.where(Submission.user_id == user.id)
    project_ids = [p.id for p in context["projects"]]
    if context["active_project"] is not None:
        stmt = stmt.where(Submission.project_id == context["active_project"].id)
    elif project_ids:
        stmt = stmt.where(Submission.project_id.in_(project_ids))
    else:
        stmt = stmt.where(Submission.id == -1)
    if status:
        stmt = stmt.where(Submission.status == status)
    if dates["start"] is not None:
        stmt = stmt.where(Submission.created_at >= dates["start"])
    if dates["end"] is not None:
        stmt = stmt.where(Submission.created_at <= dates["end"])
    if q.strip():
        header_clause = text_clause(
            db,
            q,
            (
                Project.name,
                Project.website_url,
                Submission.period_label,
                Submission.file_name,
                Submission.status,
                User.username,
                User.display_name,
            ),
        )
        placement_match = select(BacklinkPlacement.submission_id).where(
            text_clause(
                db,
                q,
                (
                    BacklinkPlacement.source_page_url,
                    BacklinkPlacement.target_url,
                    BacklinkPlacement.actual_anchor_text,
                    BacklinkPlacement.expected_anchor_text,
                    BacklinkPlacement.keyword,
                    BacklinkPlacement.notes,
                ),
            )
        )
        conditions = []
        if header_clause is not None:
            conditions.append(header_clause)
        conditions.append(Submission.id.in_(placement_match))
        stmt = stmt.where(or_(*conditions))
    page = paginate(db, stmt, page_arg(request), per_page_arg(request, 100))
    projects = {p.id: p for p in active_projects(db, include_archived=True, user=user)}
    return render(
        request,
        "submissions.html",
        {
            "page_title": "Submissions",
            "page": page,
            "projects": projects,
            **context,
            **dates,
            "status": status,
            "q": q,
            "sort": sort_key,
            "order": "asc" if ascending else "desc",
            "base_qs": base_qs,
            "status_labels": SUBMISSION_STATUS_LABELS,
            "deadline_status": deadline_status,
        },
    )


@router.get("/submissions/new")
def submission_new(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    context = project_context(request, db, user, allow_all=False)
    projects = context["projects"]
    selected = context["active_project"]
    requested = project_arg(request)
    if requested is not None:
        selected = get_project(db, requested, user)
    return render(
        request,
        "submission_new.html",
        {
            "page_title": "New submission",
            "projects": projects,
            "selected_project": selected,
            "default_period": current_period(),
            "headers": TEMPLATE_HEADERS,
            **context,
            "active_project": selected,
        },
    )


@router.post("/submissions/new")
async def submission_preview(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
    project_id: int = Form(...),
    period_label: str = Form(""),
    placements_per_target: str = Form(""),
    due_at: str = Form(""),
    upload: UploadFile = File(...),
):
    project = get_project(db, project_id, user)
    if not (upload.filename or "").lower().endswith((".xlsx", ".csv")):
        flash_error(request, "Upload an .xlsx or .csv file.")
        return RedirectResponse(f"/submissions/new?project_id={project.id}", status_code=303)

    settings = get_settings()
    directory = Path(settings.upload_dir) / "submissions"
    try:
        path = await save_upload(
            upload,
            directory=directory,
            max_bytes=settings.max_upload_bytes,
            allowed_extensions={".xlsx", ".csv"},
        )
    except HTTPException as exc:
        flash_error(request, str(exc.detail))
        return RedirectResponse(f"/submissions/new?project_id={project.id}", status_code=303)

    preview = preview_submission_file(db, project, path)
    preview.update(
        {
            "path": str(path),
            "file_name": Path(upload.filename or "submission").name,
            "period_label": (period_label or "").strip()[:40] or current_period(),
            "anchor_mode": "contains",
            # Placement counts are an administrator-only planning tool now; a
            # publisher always gets one planned row per selected target.
            "placements_per_target": int(placements_per_target)
            if user.role == "admin"
            and str(placements_per_target).strip().isdigit()
            else None,
            "due_at": due_at,
        }
    )
    store_preview(request, "submission", preview)
    return RedirectResponse("/submissions/new/preview", status_code=303)


@router.get("/submissions/new/preview")
def submission_preview_page(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    preview = load_preview(request, "submission")
    if not preview:
        flash_error(request, "That preview has expired. Upload the sheet again.")
        return RedirectResponse("/submissions/new", status_code=303)
    project = get_project(db, int(preview["project_id"]), user)
    return render(
        request,
        "submission_preview.html",
        {
            "page_title": "Preview submission",
            "preview": preview,
            "project": project,
            "active_project": project,
            "headers": TEMPLATE_HEADERS,
        },
    )


@router.post("/submissions/new/confirm")
def submission_confirm(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    preview = load_preview(request, "submission")
    if not preview:
        flash_error(request, "That preview has expired. Upload the sheet again.")
        return RedirectResponse("/submissions/new", status_code=303)
    project = get_project(db, int(preview["project_id"]), user)
    path = Path(preview["path"])
    if not path.exists():
        clear_preview(request, "submission")
        flash_error(request, "The uploaded file is no longer available. Upload it again.")
        return RedirectResponse(f"/submissions/new?project_id={project.id}", status_code=303)
    try:
        submission = create_submission(
            db,
            project=project,
            user=user,
            path=path,
            file_name=preview.get("file_name") or "submission",
            period_label=preview.get("period_label") or current_period(),
            anchor_mode=preview.get("anchor_mode") or "contains",
            placements_per_target=preview.get("placements_per_target"),
            due_at=parse_local_datetime(preview.get("due_at")),
        )
    except (HTTPException, ValueError) as exc:
        detail = exc.detail if isinstance(exc, HTTPException) else str(exc)
        flash_error(request, str(detail))
        return RedirectResponse("/submissions/new/preview", status_code=303)
    finally:
        discard_file(preview.get("path"))
    clear_preview(request, "submission")

    if submission.error_count and not submission.valid_count:
        flash_error(
            request,
            f"{submission.error_count} row(s) could not be used. "
            "Open the submission to see what to fix.",
        )
    else:
        flash_success(
            request,
            f"Submission #{submission.id} received. Links are being checked, "
            "then an admin will review them.",
        )
    return RedirectResponse(f"/submissions/{submission.id}", status_code=303)


@router.post("/submissions/new/cancel")
def submission_preview_cancel(request: Request):
    preview = load_preview(request, "submission")
    if preview:
        discard_file(preview.get("path"))
    clear_preview(request, "submission")
    flash_success(request, "Upload discarded. Nothing was saved.")
    return RedirectResponse("/submissions/new", status_code=303)


@router.get("/submissions/template.xlsx")
def submission_template(
    user: User = Depends(require_permission("exports")),
):
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "Backlinks"
    sheet.append(TEMPLATE_HEADERS)
    sheet.append(
        [
            "https://example.com/page-to-rank",
            "primary keyword",
            "https://publisher.example/article",
            "anchor text with primary keyword",
            "2026-10-01",
            "optional note",
        ]
    )
    help_sheet = workbook.create_sheet("Instructions")
    for line in (
        ("One row = one backlink.",),
        ("Target URL must already exist in the project.",),
        ("Keyword is required; the anchor must contain it.",),
        ("Source URL is the live page that should contain the link.",),
        ("Rows are checked automatically, then reviewed by an admin.",),
        ("Only approved links are counted for payment.",),
    ):
        help_sheet.append(line)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return StreamingResponse(
        io.BytesIO(buffer.getvalue()),
        media_type=(
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        ),
        headers={
            "Content-Disposition": 'attachment; filename="backlink-submission-template.xlsx"'
        },
    )


@router.get("/submissions/{submission_id}/template.xlsx")
def submission_template_download(
    submission_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission("exports")),
):
    """Pre-filled template for an existing draft/submission."""
    submission = _visible_submission(db, submission_id, user)
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "Backlinks"
    sheet.append(SUBMISSION_TEMPLATE_HEADERS)
    for row in submission_template_rows(submission):
        sheet.append(row)
    help_sheet = workbook.create_sheet("Instructions")
    help_sheet.append(["One row = one backlink from this submission."])
    help_sheet.append(["Target URL must already exist in the project."])
    help_sheet.append(["Keyword is required; the anchor must contain it."])
    help_sheet.append(["Source URL is the live page that should contain the link."])
    help_sheet.append(["Anchor Text is optional and must contain the keyword."])
    help_sheet.append(["Notes are optional and are saved on the row."])
    help_sheet.append(["Save this file and edit it; changes map back by Target URL + Keyword."])
    buffer = io.BytesIO()
    workbook.save(buffer)
    return StreamingResponse(
        io.BytesIO(buffer.getvalue()),
        media_type=(
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        ),
        headers={
            "Content-Disposition": 'attachment; filename="submission-template.xlsx"'
        },
    )


@router.post("/submissions/{submission_id}/template")
async def submission_template_upload(
    request: Request,
    submission_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission("exports")),
    upload: UploadFile = File(...),
):
    """Upload a filled template; map it onto the existing submission rows."""

    submission = _visible_submission(db, submission_id, user)
    if not can_edit_submission(submission, user):
        flash_error(request, "This submission is locked. Ask an administrator to allow editing.")
        return RedirectResponse(f"/submissions/{submission_id}", status_code=303)
    settings = get_settings()
    directory = Path(settings.upload_dir) / "submissions"
    try:
        path = await save_upload(
            upload,
            directory=directory,
            max_bytes=settings.max_upload_bytes,
            allowed_extensions={".xlsx", ".csv"},
        )
    except HTTPException as exc:
        flash_error(request, str(exc.detail))
        return RedirectResponse(f"/submissions/{submission_id}", status_code=303)
    try:
        result = import_submission_template(db, submission, path, user)
    except (HTTPException, ValueError) as exc:
        detail = exc.detail if isinstance(exc, HTTPException) else str(exc)
        flash_error(request, str(detail))
        return RedirectResponse(f"/submissions/{submission_id}", status_code=303)
    finally:
        discard_file(str(path))
    if result.get("errors"):
        first = result["errors"][0]
        flash_error(
            request,
            f"Template imported with {result.get('updated') or 0} row(s) updated. "
            f"Check row {first.get('row')}: {first.get('message')}",
        )
    else:
        flash_success(
            request,
            f"Template imported: {result.get('updated') or 0} row(s) updated.",
        )
    return RedirectResponse(f"/submissions/{submission_id}", status_code=303)


@router.get("/submissions/{submission_id}")
def submission_detail(
    request: Request,
    submission_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    submission = _visible_submission(db, submission_id, user)
    placements = _submission_placements(submission)
    summary = submission.summary or {}
    metrics = placement_metrics(placements)
    adjustments = db.execute(
        select(PayoutAdjustment).where(PayoutAdjustment.submission_id == submission.id)
    ).scalars().all()
    edit_state = submission_edit_state(submission)
    audit_events = (
        db.execute(
            select(AuditEvent)
            .where(
                AuditEvent.entity_type == "submission",
                AuditEvent.entity_id == submission.id,
            )
            .order_by(AuditEvent.created_at.desc())
            .limit(20)
        )
        .scalars()
        .all()
    )
    can_edit = can_edit_submission(submission, user)
    filled_count = sum(1 for p in placements if (p.source_page_url or "").strip())
    missing_count = sum(
        1 for p in placements if not (p.source_page_url or "").strip()
    )
    return render(
        request,
        "submission_detail.html",
        {
            "page_title": f"Submission #{submission.id}",
            "submission": submission,
            "placements": placements,
            "summary": summary,
            "metrics": metrics,
            "domains": referring_domains(placements)[:20],
            "adjustments": adjustments,
            "status_label": SUBMISSION_STATUS_LABELS.get(
                submission.status, submission.status
            ),
            "user_status_labels": USER_STATUS_LABELS,
            "is_owner": submission.user_id == user.id,
            "errors": summary.get("errors", []),
            "deadline": deadline_status(submission.due_at),
            "active_project": submission.project,
            "is_admin": user.role == "admin",
            "can_edit": can_edit,
            "is_locked": not can_edit,
            "edit_state": edit_state,
            "filled_count": filled_count,
            "missing_count": missing_count,
            "edit_authorised_by": submission.edit_authorised_by,
            "edit_authorised_reason": submission.edit_authorised_reason,
            "audit_events": audit_events,
        },
    )


@router.post("/submissions/{submission_id}/deadline")
def submission_deadline(
    request: Request,
    submission_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
    due_at: str = Form(""),
):
    submission = _visible_submission(db, submission_id, admin)
    submission.due_at = parse_local_datetime(due_at)
    db.commit()
    flash_success(
        request,
        "Deadline updated." if submission.due_at else "Deadline removed.",
    )
    return RedirectResponse(f"/submissions/{submission.id}", status_code=303)


@router.post("/submissions/{submission_id}/rows/{placement_id}")
def submission_row_fill(
    request: Request,
    submission_id: int,
    placement_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
    source_page_url: str = Form(""),
    anchor_text: str = Form(""),
    notes: str = Form(""),
):
    submission = _visible_submission(db, submission_id, user)
    placement = db.get(BacklinkPlacement, placement_id)
    if placement is None or placement.submission_id != submission.id:
        raise HTTPException(status_code=404, detail="Link not found")
    if not can_edit_submission(submission, user):
        flash_error(request, "This submission is locked. Ask an administrator to allow editing.")
        return RedirectResponse(f"/submissions/{submission.id}", status_code=303)
    try:
        fill_submission_row(
            db,
            placement,
            source_url=source_page_url,
            anchor_text=anchor_text,
            user=user,
            notes=notes,
        )
    except ValueError as exc:
        flash_error(request, str(exc))
        return RedirectResponse(f"/submissions/{submission.id}", status_code=303)
    flash_success(request, "Row saved.")
    return RedirectResponse(f"/submissions/{submission.id}", status_code=303)


@router.post("/submissions/{submission_id}/rows/{placement_id}/remove")
def submission_row_remove(
    request: Request,
    submission_id: int,
    placement_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    submission = _visible_submission(db, submission_id, user)
    placement = db.get(BacklinkPlacement, placement_id)
    if placement is None or placement.submission_id != submission.id:
        raise HTTPException(status_code=404, detail="Link not found")
    if not can_edit_submission(submission, user):
        flash_error(request, "This submission is locked. Ask an administrator to allow editing.")
        return RedirectResponse(f"/submissions/{submission.id}", status_code=303)
    try:
        remove_submission_row(db, submission, placement, user)
    except ValueError as exc:
        flash_error(request, str(exc))
        return RedirectResponse(f"/submissions/{submission.id}", status_code=303)
    flash_success(request, "Row removed from this submission.")
    return RedirectResponse(f"/submissions/{submission.id}", status_code=303)


@router.post("/submissions/{submission_id}/rows/{placement_id}/review")
def submission_row_review(
    request: Request,
    submission_id: int,
    placement_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
    action: str = Form(...),
    note: str = Form(""),
):
    """Admin approves or rejects an individual link row in a submission."""

    submission = _visible_submission(db, submission_id, admin)
    placement = db.get(BacklinkPlacement, placement_id)
    if placement is None or placement.submission_id != submission.id:
        raise HTTPException(status_code=404, detail="Link not found")
    if submission.status == "approved":
        flash_error(request, "Approved submissions are final.")
        return RedirectResponse(f"/submissions/{submission.id}", status_code=303)
    if action == "approve":
        placement.review_status = "approved"
        placement.flag_reason = None
        flash_success(request, f"Link #{placement.id} approved.")
    elif action == "reject":
        placement.review_status = "returned"
        placement.flag_reason = note.strip() or "Rejected by administrator."
        flash_success(request, f"Link #{placement.id} rejected.")
    else:
        flash_error(request, "Unknown review action.")
        return RedirectResponse(f"/submissions/{submission.id}", status_code=303)
    record_audit(
        db,
        admin,
        "submission.row_reviewed",
        "backlink_placement",
        placement.id,
        f"{action} link #{placement.id} in submission #{submission.id}.",
    )
    db.commit()
    return RedirectResponse(f"/submissions/{submission.id}", status_code=303)


@router.post("/submissions/{submission_id}/delete")
def submission_delete(
    request: Request,
    submission_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    submission = _visible_submission(db, submission_id, user)
    if user.role != "admin" and submission.status == "approved":
        flash_error(request, "Approved submissions cannot be deleted by publishers.")
        return RedirectResponse(f"/submissions/{submission.id}", status_code=303)
    soft_delete_submission(db, submission)
    flash_success(
        request,
        f"Submission #{submission.id} moved to Trash. An admin can restore it.",
    )
    return RedirectResponse("/submissions", status_code=303)


@router.post("/submissions/{submission_id}/approve")
def submission_approve(
    request: Request,
    submission_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
):
    submission = _visible_submission(db, submission_id, admin)
    if submission.status not in {"review", "returned", "checking"}:
        flash_error(request, "This submission has already been approved.")
        return RedirectResponse(f"/submissions/{submission.id}", status_code=303)
    if submission.status == "checking":
        flash_error(request, "Verification is still running. Try again shortly.")
        return RedirectResponse(f"/submissions/{submission.id}", status_code=303)
    payout = approve_submission(db, submission, admin)
    if payout:
        flash_success(
            request,
            f"Approved {payout.link_count} link(s) for {payout.amount:,.2f}. "
            f"Payment #{payout.id} is now due.",
        )
    else:
        flash_success(request, "Submission approved with no payable links.")
    return RedirectResponse(f"/submissions/{submission.id}", status_code=303)


@router.post("/submissions/{submission_id}/return")
def submission_return(
    request: Request,
    submission_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
    message: str = Form(""),
):
    submission = _visible_submission(db, submission_id, admin)
    if submission.status == "approved":
        flash_error(request, "Approved submissions cannot be returned.")
        return RedirectResponse(f"/submissions/{submission.id}", status_code=303)
    return_submission(db, submission, admin, message)
    flash_success(request, "Submission returned to the user for correction.")
    return RedirectResponse(f"/submissions/{submission.id}", status_code=303)


@router.post("/submissions/{submission_id}/allow-edit")
def submission_allow_edit(
    request: Request,
    submission_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
    reason: str = Form(""),
):
    submission = _visible_submission(db, submission_id, admin)
    if submission.status == "approved":
        flash_error(request, "Approved submissions are final. Use the recrawl review flow instead.")
        return RedirectResponse(f"/submissions/{submission.id}", status_code=303)
    if submission.status in {"draft", "returned"}:
        flash_error(request, "This submission is already editable.")
        return RedirectResponse(f"/submissions/{submission.id}", status_code=303)
    try:
        authorise_submission_edit(db, submission, admin, reason)
    except ValueError as exc:
        flash_error(request, str(exc))
        return RedirectResponse(f"/submissions/{submission.id}", status_code=303)
    flash_success(request, "Editing allowed. The publisher can update rows now.")
    return RedirectResponse(f"/submissions/{submission.id}", status_code=303)


@router.post("/submissions/{submission_id}/end-edit")
def submission_end_edit(
    request: Request,
    submission_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
):
    submission = _visible_submission(db, submission_id, admin)
    ended = revoke_submission_edit(db, submission, admin)
    flash_success(
        request,
        "Edit permission ended. The submission locked again until an admin allows "
        "editing." if ended else "No edit permission was active on this submission.",
    )
    return RedirectResponse(f"/submissions/{submission.id}", status_code=303)


@router.post("/submissions/{submission_id}/resubmit")
def submission_resubmit(
    request: Request,
    submission_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    submission = _visible_submission(db, submission_id, user)
    editable = submission.status == "draft" or submission.status == "returned"
    authorised_retry = (
        submission.status == "review"
        and submission.edit_authorised_at is not None
    )
    if not editable and not authorised_retry:
        flash_error(request, "Only drafts or returned submissions can be resubmitted.")
        return RedirectResponse(f"/submissions/{submission.id}", status_code=303)
    if submission.status == "review" and not authorised_retry:
        flash_error(request, "This submission is locked for editing.")
        return RedirectResponse(f"/submissions/{submission.id}", status_code=303)
    pending = sum(
        1
        for p in _submission_placements(submission)
        if p.verification_status == "Pending Verification"
        and p.review_status != "approved"
    )
    if pending and submission.status != "draft":
        flash_error(
            request,
            f"{pending} corrected row(s) are still being checked. Try again shortly.",
        )
        return RedirectResponse(f"/submissions/{submission.id}", status_code=303)
    if submission.status == "draft":
        try:
            submit_draft(db, submission, user)
        except ValueError as exc:
            flash_error(request, str(exc))
            return RedirectResponse(f"/submissions/{submission.id}", status_code=303)
        flash_success(request, "Draft submitted. Links are being checked now.")
        return RedirectResponse(f"/submissions/{submission.id}", status_code=303)
    if authorised_retry:
        try:
            submit_draft(db, submission, user)
        except ValueError as exc:
            flash_error(request, str(exc))
            return RedirectResponse(f"/submissions/{submission.id}", status_code=303)
        flash_success(request, "Changes submitted for admin review.")
        return RedirectResponse(f"/submissions/{submission.id}", status_code=303)
    submission.status = "review"
    submission.admin_message = None
    submission.edit_authorised_at = None
    submission.edit_authorised_by_id = None
    submission.edit_authorised_reason = None
    db.commit()
    flash_success(request, "Submission resubmitted for admin review.")
    return RedirectResponse(f"/submissions/{submission.id}", status_code=303)


@router.post("/placements/{placement_id}/correct")
def placement_correct(
    request: Request,
    placement_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
    source_page_url: str = Form(""),
    anchor_text: str = Form(""),
    notes: str = Form(""),
):
    placement = db.get(BacklinkPlacement, placement_id)
    if placement is None or placement.submission is None:
        raise HTTPException(status_code=404, detail="Link not found")
    submission = placement.submission
    if user.role != "admin" and submission.user_id != user.id:
        raise HTTPException(status_code=404, detail="Link not found")
    if submission.status != "returned":
        flash_error(
            request,
            "This submission is not open for corrections. Upload a new submission "
            "for additional links.",
        )
        return RedirectResponse(f"/submissions/{submission.id}", status_code=303)
    try:
        correct_placement(
            db,
            placement,
            source_url=source_page_url,
            anchor_text=anchor_text,
            user=user,
            notes=notes,
        )
    except ValueError as exc:
        flash_error(request, str(exc))
        return RedirectResponse(f"/submissions/{submission.id}", status_code=303)
    flash_success(request, "Correction sent for re-checking.")
    return RedirectResponse(f"/submissions/{submission.id}", status_code=303)


def _csv_response(rows: list[list[object]], filename: str) -> StreamingResponse:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    for row in rows:
        writer.writerow([sanitize_cell(value) for value in row])
    data = io.BytesIO(buffer.getvalue().encode("utf-8-sig"))
    return StreamingResponse(
        data,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{safe_filename(filename)}"'},
    )


@router.get("/submissions/{submission_id}/export.csv")
def submission_export(
    submission_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission("exports")),
):
    submission = _visible_submission(db, submission_id, user)
    admin = user.role == "admin"
    headers = [
        "Target URL",
        "Keyword",
        "Source URL",
        "Referring domain",
        "Anchor",
        "Automatic result" if admin else "Status",
        "Counted",
    ]
    if admin:
        headers.append("Admin flag")
    rows: list[list[object]] = [headers]
    for placement in sorted(submission.placements, key=lambda p: p.id):
        status = (
            placement.verification_status
            if admin
            else USER_STATUS_LABELS.get(placement.review_status, placement.review_status)
        )
        counted = "yes" if placement.review_status == "approved" else "no"
        row: list[object] = [
            placement.target_url,
            placement.keyword or "",
            placement.source_page_url or "",
            (placement.source_domain or ""),
            placement.expected_anchor_text or "",
            status,
            counted,
        ]
        if admin:
            row.append(placement.flag_reason or "")
        rows.append(row)
    return _csv_response(rows, f"submission-{submission.id}.csv")
