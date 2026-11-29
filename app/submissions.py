"""Backlink submissions, auto-verification results and admin review.

A submission is the user's claim for one project and one period. Every row
carries a target URL and a keyword; the keyword is the anchor contract. Rows
are verified against the source page HTML and then an admin approves or returns
the submission. Only approved links are payable.
"""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import openpyxl
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .constants import (
    ANCHOR_TEXT_MISMATCH,
    LINK_FOUND,
    LINK_MISSING,
    NEEDS_SOURCE_URL,
    NOFOLLOW,
    PENDING_VERIFICATION,
    SOURCE_PAGE_404,
    SOURCE_PAGE_410,
    SOURCE_PAGE_REDIRECT,
    SOURCE_PAGE_SERVER_ERROR,
    SPONSORED,
    TARGET_PAGE_ERROR,
    UGC,
    WRONG_DESTINATION,
    WRONG_DESTINATION_UNRELATED,
)
from .database import SessionLocal, utcnow
from .metrics import domain_for_url, placement_metrics
from .models import (
    AuditEvent,
    BacklinkCheckRun,
    BacklinkPlacement,
    Payout,
    PayoutAdjustment,
    Project,
    RecheckIssue,
    Submission,
    TargetPage,
    User,
)
from .url_utils import URLValidationError, comparison_key, normalize_url

TEMPLATE_HEADERS = [
    "Target URL",
    "Keyword",
    "Source URL",
    "Anchor Text",
    "Published Date",
    "Notes",
]

COLUMN_ALIASES: dict[str, set[str]] = {
    "target_url": {
        "target url",
        "target",
        "page url",
        "website url",
        "money page",
        "destination url",
        "url",
    },
    "keyword": {
        "keyword",
        "primary keyword",
        "keywords",
        "anchor keyword",
        "focus keyword",
    },
    "source_url": {
        "source url",
        "source",
        "backlink url",
        "live url",
        "publisher url",
        "post url",
    },
    "anchor_text": {"anchor text", "anchor", "link text"},
    "published_date": {"published date", "date", "publish date", "posted date"},
    "notes": {"notes", "note", "comments", "remark"},
}

SUBMISSION_STATUS_LABELS = {
    "draft": "Draft",
    "checking": "Checking",
    "review": "Under review",
    "returned": "Needs correction",
    "approved": "Approved",
}

# What the user is allowed to see. Admin flag detail is never derived from this.
USER_STATUS_LABELS = {
    "pending": "Pending review",
    "approved": "Approved",
    "returned": "Needs correction",
}

# The publisher-facing template for an existing draft/submission. Page Label is
# included as a reference but rows are matched by Target URL + Keyword.
SUBMISSION_TEMPLATE_HEADERS = [
    "Target URL",
    "Keyword",
    "Page Label",
    "Source URL",
    "Anchor Text",
    "Notes",
]

EDITABLE_STATUSES = {"draft", "returned"}
LOCKED_STATUSES = {"checking", "review", "approved"}


def submission_edit_state(submission: Submission) -> dict[str, str]:
    """Describe whether a submission is editable, authorised or locked."""

    if submission.status in EDITABLE_STATUSES:
        return {
            "key": "editable",
            "label": "Editable",
            "badge": "badge-success",
            "hint": "The publisher can edit rows and submit this draft for review.",
        }
    if submission.status == "approved":
        return {
            "key": "locked",
            "label": "Locked",
            "badge": "badge-neutral",
            "hint": "Approved submissions are final. Use the recrawl review flow for later changes.",
        }
    if submission.edit_authorised_at is not None:
        return {
            "key": "authorised",
            "label": "Edit authorised",
            "badge": "badge-attention",
            "hint": "An administrator opened this submission for editing. It locks again when submitted.",
        }
    return {
        "key": "locked",
        "label": "Locked",
        "badge": "badge-neutral",
        "hint": "Submitted rows are locked. Ask an administrator to allow editing.",
    }


def can_edit_submission(submission: Submission, user: User) -> bool:
    """Whether this user may change rows on the submission right now.

    Locked submissions stay locked for everyone, including administrators; they
    must explicitly allow editing (which is audited) before rows can change.
    """

    if submission.status == "approved":
        return False
    if user.role != "admin" and submission.user_id != user.id:
        return False
    if submission.status in EDITABLE_STATUSES:
        return True
    return submission.edit_authorised_at is not None


@dataclass
class ParsedRow:
    row_number: int
    target_url: str = ""
    keyword: str = ""
    source_url: str = ""
    anchor_text: str = ""
    published_date: str = ""
    notes: str = ""
    error: str | None = None
    duplicate: bool = False
    target_duplicate: bool = False


@dataclass
class ParseResult:
    rows: list[ParsedRow] = field(default_factory=list)
    errors: list[dict[str, Any]] = field(default_factory=list)
    sheet_name: str | None = None


def _clean(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.date().isoformat()
    return str(value).strip()


def _read_csv(path: Path) -> list[list[str]]:
    raw = path.read_bytes()
    text = None
    for encoding in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            text = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise ValueError("Could not decode the CSV file")
    return [row for row in csv.reader(io.StringIO(text))]


def _read_xlsx(path: Path) -> tuple[list[list[str]], str]:
    workbook = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        sheet = workbook["Backlinks"] if "Backlinks" in workbook.sheetnames else workbook.worksheets[0]
        rows = [list(row) for row in sheet.iter_rows(values_only=True)]
        return rows, sheet.title
    finally:
        workbook.close()


def _header_map(row: list[str]) -> dict[str, int] | None:
    found: dict[str, int] = {}
    for index, cell in enumerate(row):
        label = _clean(cell).lower().rstrip(":*").strip()
        if not label:
            continue
        for key, aliases in COLUMN_ALIASES.items():
            if label in aliases and key not in found:
                found[key] = index
                break
    if "target_url" in found and "source_url" in found:
        return found
    return None


def parse_submission_file(path: Path) -> ParseResult:
    """Read the fixed submission template from XLSX or CSV."""
    result = ParseResult()
    if path.suffix.lower() == ".csv":
        raw_rows = _read_csv(path)
    else:
        raw_rows, result.sheet_name = _read_xlsx(path)

    if not raw_rows:
        result.errors.append({"row": 0, "message": "The file is empty."})
        return result

    header_index = None
    mapping: dict[str, int] | None = None
    for index, row in enumerate(raw_rows[:10]):
        candidate = _header_map([_clean(c) for c in row])
        if candidate:
            header_index = index
            mapping = candidate
            break
    if mapping is None or header_index is None:
        result.errors.append(
            {
                "row": 0,
                "message": (
                    "Could not find the required columns. The first row must contain "
                    "at least 'Target URL' and 'Source URL' (plus 'Keyword')."
                ),
            }
        )
        return result

    for offset, raw in enumerate(raw_rows[header_index + 1 :], start=header_index + 2):
        if not any(_clean(cell) for cell in raw):
            continue

        def value(key: str) -> str:
            index = mapping.get(key)
            if index is None or index >= len(raw):
                return ""
            return _clean(raw[index])

        parsed = ParsedRow(
            row_number=offset,
            target_url=value("target_url"),
            keyword=value("keyword"),
            source_url=value("source_url"),
            anchor_text=value("anchor_text"),
            published_date=value("published_date"),
            notes=value("notes"),
        )

        if not parsed.target_url:
            parsed.error = "Target URL is missing."
        elif not parsed.source_url:
            parsed.error = "Source URL is missing."
        elif not parsed.keyword:
            parsed.error = "Keyword is missing."
        else:
            try:
                parsed.target_url = normalize_url(parsed.target_url)
            except URLValidationError as exc:
                parsed.error = f"Invalid target URL: {exc}"
            if not parsed.error:
                try:
                    parsed.source_url = normalize_url(parsed.source_url)
                except URLValidationError as exc:
                    parsed.error = f"Invalid source URL: {exc}"
            if not parsed.error and parsed.anchor_text:
                if parsed.keyword.casefold() not in parsed.anchor_text.casefold():
                    parsed.error = (
                        f"Anchor text must contain the keyword "
                        f"{parsed.keyword!r}."
                    )

        if parsed.error:
            result.errors.append(
                {
                    "row": parsed.row_number,
                    "message": parsed.error,
                    "value": parsed.target_url or parsed.source_url,
                }
            )
        else:
            result.rows.append(parsed)

    # Duplicate rows inside the file (same source + target).
    seen: dict[str, int] = {}
    for parsed in result.rows:
        key = f"{comparison_key(parsed.source_url)}|{comparison_key(parsed.target_url)}"
        if key in seen:
            parsed.duplicate = True
            result.errors.append(
                {
                    "row": parsed.row_number,
                    "message": (
                        f"Duplicate of row {seen[key]}: the same source page and "
                        "target URL appear twice. It will be flagged, not paid twice."
                    ),
                }
            )
        else:
            seen[key] = parsed.row_number

    # Duplicate target URLs inside the file (same target, different source).
    # Flagged and excluded from the submission so a target is not submitted twice.
    seen_targets: dict[str, int] = {}
    for parsed in result.rows:
        try:
            key = comparison_key(parsed.target_url)
        except URLValidationError:
            continue
        if not key:
            continue
        if key in seen_targets:
            parsed.target_duplicate = True
            result.errors.append(
                {
                    "row": parsed.row_number,
                    "message": (
                        f"Duplicate target URL of row {seen_targets[key]}: this target "
                        "page already appears in this submission. It will be flagged "
                        "and removed."
                    ),
                }
            )
        else:
            seen_targets[key] = parsed.row_number
    return result


def current_period() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m")


def _target_map(db: Session, project_id: int) -> dict[str, TargetPage]:
    targets = db.execute(
        select(TargetPage).where(
            TargetPage.project_id == project_id,
            TargetPage.deleted_at.is_(None),
        )
    ).scalars().all()
    mapping: dict[str, TargetPage] = {}
    for target in targets:
        try:
            mapping[comparison_key(target.url)] = target
        except URLValidationError:
            continue
    return mapping


def _existing_pairs(db: Session, project_id: int) -> set[str]:
    rows = db.execute(
        select(
            BacklinkPlacement.source_page_url,
            BacklinkPlacement.target_url,
        ).where(
            BacklinkPlacement.project_id == project_id,
            BacklinkPlacement.source_page_url.is_not(None),
            BacklinkPlacement.deleted_at.is_(None),
        )
    ).all()
    pairs: set[str] = set()
    for source, target in rows:
        if not source or not target:
            continue
        try:
            pairs.add(f"{comparison_key(source)}|{comparison_key(target)}")
        except URLValidationError:
            continue
    return pairs


def create_submission(
    db: Session,
    *,
    project: Project,
    user: User,
    path: Path,
    file_name: str,
    period_label: str,
    anchor_mode: str = "contains",
    kind: str = "upload",
    placements_per_target: int | None = None,
    due_at: datetime | None = None,
) -> Submission:
    """Validate a file and turn it into a checking submission."""
    parsed = parse_submission_file(path)
    period_label = (period_label or "").strip()[:40] or current_period()

    submission = Submission(
        project_id=project.id,
        user_id=user.id,
        period_label=period_label,
        file_name=file_name,
        status="checking",
        kind=kind,
        placements_per_target=placements_per_target,
        due_at=due_at,
        declared_count=len(parsed.rows) + len(parsed.errors),
        valid_count=len(parsed.rows),
        error_count=len(parsed.errors),
        summary={
            "errors": parsed.errors[:200],
            "sheet": parsed.sheet_name,
            "anchor_mode": anchor_mode,
        },
    )
    db.add(submission)
    db.flush()

    targets = _target_map(db, project.id)
    existing = _existing_pairs(db, project.id)
    created: list[BacklinkPlacement] = []
    mismatch = 0
    duplicates = 0

    for index, row in enumerate(parsed.rows, start=1):
        target = targets.get(comparison_key(row.target_url))
        if target is None:
            mismatch += 1
            submission.error_count += 1
            submission.summary["errors"].append(
                {
                    "row": row.row_number,
                    "message": (
                        "Target URL is not part of this project. Ask an admin to add "
                        "the target page before submitting this link."
                    ),
                    "value": row.target_url,
                }
            )
            continue
        pair = f"{comparison_key(row.source_url)}|{comparison_key(row.target_url)}"
        if row.target_duplicate:
            duplicates += 1
            submission.summary.setdefault("errors", []).append(
                {
                    "row": row.row_number,
                    "message": "Duplicate target URL in this submission; skipped.",
                    "value": row.target_url,
                }
            )
            continue
        duplicate = row.duplicate or pair in existing
        if duplicate:
            duplicates += 1
        placement = BacklinkPlacement(
            project_id=project.id,
            target_page_id=target.id,
            target_url=target.url,
            source_page_url=row.source_url,
            source_page_url_original=row.source_url,
            source_domain=domain_for_url(row.source_url),
            keyword=row.keyword,
            expected_anchor_text=row.anchor_text or row.keyword,
            expected_destination_url=target.url,
            verification_status=PENDING_VERIFICATION,
            review_status="pending",
            submission_id=submission.id,
            submitted_by_id=user.id,
            placement_index=index,
            notes=row.notes or None,
            flag_reason=(
                "This source page and target URL were already submitted."
                if duplicate
                else None
            ),
        )
        db.add(placement)
        created.append(placement)
        existing.add(pair)

    submission.valid_count = len(created)
    submission.declared_count = len(created) + submission.error_count
    summary = dict(submission.summary or {})
    summary["errors"] = summary.get("errors", [])
    summary["duplicates"] = duplicates
    summary["target_mismatch"] = mismatch
    submission.summary = summary
    db.flush()

    if not created:
        submission.status = "returned"
        submission.reviewed_at = utcnow()
        db.commit()
        return submission

    run = BacklinkCheckRun(
        project_id=project.id,
        run_type="submission",
        status="pending",
        label=f"Submission #{submission.id} · {period_label}",
        scope="submission",
        anchor_match_mode=anchor_mode,
        total_placements=len(created),
        triggered_by=user.username,
    )
    db.add(run)
    db.flush()
    submission.run_id = run.id
    db.commit()

    # Imported lazily to avoid a cycle at module import time.
    from .jobs import launch_backlink_run

    launch_backlink_run(
        run.id,
        [p.id for p in created],
        anchor_mode=anchor_mode,
        check_target=True,
    )
    return submission


def preview_submission_file(
    db: Session, project: Project, path: Path, *, row_limit: int = 1000
) -> dict[str, Any]:
    """Build a complete, read-only preview of an upload."""
    parsed = parse_submission_file(path)
    targets = _target_map(db, project.id)
    existing = _existing_pairs(db, project.id)
    rows: list[dict[str, Any]] = []
    duplicates = 0
    mismatches = 0
    payable = 0
    for row in parsed.rows:
        try:
            target = targets.get(comparison_key(row.target_url))
        except URLValidationError:
            target = None
        try:
            pair = f"{comparison_key(row.source_url)}|{comparison_key(row.target_url)}"
        except URLValidationError:
            pair = ""
        duplicate = row.duplicate or row.target_duplicate or (bool(pair) and pair in existing)
        if duplicate:
            duplicates += 1
        problem = None
        if target is None:
            problem = "Target URL is not part of this project."
            mismatches += 1
        elif row.target_duplicate:
            problem = "Duplicate target URL in this submission."
        elif duplicate:
            problem = "This source page and target URL already exist."
        elif row.anchor_text and row.keyword.casefold() not in row.anchor_text.casefold():
            problem = "Anchor text must contain the keyword."
        if problem is None:
            payable += 1
        rows.append(
            {
                "row": row.row_number,
                "target_url": row.target_url,
                "keyword": row.keyword,
                "source_url": row.source_url,
                "source_domain": domain_for_url(row.source_url),
                "anchor_text": row.anchor_text,
                "notes": row.notes,
                "duplicate": duplicate,
                "target_duplicate": row.target_duplicate,
                "problem": problem,
            }
        )

    total_rows = len(parsed.rows) + len(parsed.errors)
    error_count = len(parsed.errors) + len(
        [
            row
            for row in rows
            if row["problem"] and not row["duplicate"]
        ]
    )
    rate = float(project.payout_rate or 0)
    return {
        "project_id": project.id,
        "project_name": project.name,
        "rows": rows[:row_limit],
        "row_count": len(rows),
        "shown_rows": min(row_limit, len(rows)),
        "errors": parsed.errors[:200],
        "sheet": parsed.sheet_name,
        "totals": {
            "rows": total_rows,
            "valid": len(parsed.rows),
            "errors": error_count,
            "duplicates": duplicates,
            "target_mismatch": mismatches,
            "payable": payable,
        },
        "estimated_amount": round(payable * rate, 2),
        "rate": rate,
        "metrics": placement_metrics(
            [
                {"source_page_url": row["source_url"], "target_url": row["target_url"]}
                for row in rows
            ]
        ),
    }


def create_pages_submission(
    db: Session,
    *,
    project: Project,
    user: User,
    pages: list[TargetPage],
    period_label: str,
    created_by: User,
    due_at: datetime | None = None,
    placements_per_target: int | None = None,
) -> Submission:
    """Create a draft submission from selected website pages.

    The publisher (or an admin) fills the source URL and anchor on each row, then
    submits the draft for checking. Nothing is paid until the links are verified
    and approved.
    """
    period_label = (period_label or "").strip()[:40] or current_period()
    submission = Submission(
        project_id=project.id,
        user_id=user.id,
        period_label=period_label,
        file_name=None,
        status="draft",
        kind="pages",
        placements_per_target=placements_per_target,
        due_at=due_at,
        declared_count=len(pages),
        valid_count=len(pages),
        summary={
            "pages": [page.id for page in pages],
            "created_by": created_by.username,
            "anchor_mode": "contains",
        },
    )
    db.add(submission)
    db.flush()
    per_target = max(1, int(placements_per_target or 1))
    index = 0
    for page in pages:
        for _ in range(per_target):
            index += 1
            db.add(
                BacklinkPlacement(
                    project_id=project.id,
                    target_page_id=page.id,
                    target_url=page.url,
                    keyword=page.primary_keyword,
                    expected_anchor_text=page.primary_keyword,
                    expected_destination_url=page.url,
                    verification_status=NEEDS_SOURCE_URL,
                    review_status="planned",
                    submission_id=submission.id,
                    submitted_by_id=user.id,
                    placement_index=index,
                )
            )
    db.add(
        AuditEvent(
            actor_id=created_by.id,
            actor_name=created_by.username,
            action="submission.draft_created",
            entity_type="submission",
            entity_id=submission.id,
            detail=f"pages={len(pages)} publisher={user.username}",
        )
    )
    db.commit()
    return submission


def recount_submission(submission: Submission) -> None:
    """Keep the declared/valid counts aligned after a row is removed."""

    active = [item for item in submission.placements if item.deleted_at is None]
    submission.declared_count = len(active)
    if submission.status == "draft":
        submission.valid_count = len(active)


def authorise_submission_edit(
    db: Session, submission: Submission, admin: User, reason: str
) -> None:
    """Open a locked submission for its publisher, with an audit trail."""

    if submission.status == "approved":
        raise ValueError(
            "Approved submissions are final. Use the recrawl review flow for later changes."
        )
    if submission.status in EDITABLE_STATUSES:
        raise ValueError("This submission is already editable.")
    submission.edit_authorised_at = utcnow()
    submission.edit_authorised_by_id = admin.id
    submission.edit_authorised_reason = (
        (reason or "").strip()[:2000] or "Administrator allowed editing."
    )
    db.add(
        AuditEvent(
            actor_id=admin.id,
            actor_name=admin.username,
            action="submission.edit_allowed",
            entity_type="submission",
            entity_id=submission.id,
            detail=submission.edit_authorised_reason,
        )
    )
    db.commit()


def revoke_submission_edit(
    db: Session, submission: Submission, admin: User, reason: str = ""
) -> bool:
    """End an edit authorisation early."""

    if submission.edit_authorised_at is None:
        return False
    submission.edit_authorised_at = None
    submission.edit_authorised_by_id = None
    submission.edit_authorised_reason = None
    db.add(
        AuditEvent(
            actor_id=admin.id,
            actor_name=admin.username,
            action="submission.edit_ended",
            entity_type="submission",
            entity_id=submission.id,
            detail=(reason or "").strip()[:2000] or "Administrator ended editing.",
        )
    )
    db.commit()
    return True


def remove_submission_row(
    db: Session, submission: Submission, placement: BacklinkPlacement, user: User
) -> None:
    """Remove a row from an editable submission.

    Publishers may only remove rows they have not filled in yet; an admin can
    remove any row that is not approved or attached to a payout.
    """

    if placement.deleted_at is not None:
        raise ValueError("That row has already been removed.")
    if placement.review_status == "approved" or placement.payout_id is not None:
        raise ValueError("Approved or paid rows cannot be removed.")
    if user.role != "admin" and (placement.source_page_url or "").strip():
        raise ValueError("Only rows without a source URL can be removed.")
    placement.deleted_at = utcnow()
    placement.is_active = False
    recount_submission(submission)
    db.add(
        AuditEvent(
            actor_id=user.id,
            actor_name=user.username,
            action="submission.row_removed",
            entity_type="submission",
            entity_id=submission.id,
            detail=f"placement={placement.id} target={placement.target_url}",
        )
    )
    db.commit()


def _template_header_map(row: list[str]) -> dict[str, int] | None:
    found: dict[str, int] = {}
    for index, cell in enumerate(row):
        label = _clean(cell).lower().rstrip(":*").strip()
        if not label:
            continue
        for key, aliases in COLUMN_ALIASES.items():
            if label in aliases and key not in found:
                found[key] = index
                break
    if "target_url" in found and "keyword" in found:
        return found
    return None


def parse_submission_template_file(path: Path) -> ParseResult:
    """Read a filled submission template without requiring every row to be used."""

    result = ParseResult()
    if path.suffix.lower() == ".csv":
        raw_rows = _read_csv(path)
    else:
        raw_rows, result.sheet_name = _read_xlsx(path)
    if not raw_rows:
        result.errors.append({"row": 0, "message": "The file is empty."})
        return result

    header_index = None
    mapping: dict[str, int] | None = None
    for index, row in enumerate(raw_rows[:10]):
        candidate = _template_header_map([_clean(cell) for cell in row])
        if candidate:
            header_index = index
            mapping = candidate
            break
    if mapping is None or header_index is None:
        result.errors.append(
            {
                "row": 0,
                "message": (
                    "Could not find the template columns. The first row must "
                    "contain at least 'Target URL' and 'Keyword'."
                ),
            }
        )
        return result

    seen: dict[tuple[str, str], int] = {}
    for offset, raw in enumerate(raw_rows[header_index + 1 :], start=header_index + 2):
        values = [_clean(cell) for cell in raw]
        if not any(values):
            continue

        def value(key: str) -> str:
            index = mapping.get(key)
            if index is None or index >= len(values):
                return ""
            return values[index]

        parsed = ParsedRow(
            row_number=offset,
            target_url=value("target_url"),
            keyword=value("keyword"),
            source_url=value("source_url"),
            anchor_text=value("anchor_text"),
            notes=value("notes"),
        )
        if not parsed.target_url:
            parsed.error = "Target URL is missing."
        elif not parsed.keyword:
            parsed.error = "Keyword is missing."
        else:
            try:
                parsed.target_url = normalize_url(parsed.target_url)
            except URLValidationError as exc:
                parsed.error = f"Invalid target URL: {exc}"
            if not parsed.error and parsed.source_url:
                try:
                    parsed.source_url = normalize_url(parsed.source_url)
                except URLValidationError as exc:
                    parsed.error = f"Invalid source URL: {exc}"
            if (
                not parsed.error
                and parsed.source_url
                and parsed.anchor_text
                and parsed.keyword.casefold() not in parsed.anchor_text.casefold()
            ):
                parsed.error = (
                    f"Anchor text must contain the keyword {parsed.keyword!r}."
                )
        key = (
            parsed.target_url.casefold().rstrip("/"),
            parsed.keyword.strip().casefold(),
        )
        if not parsed.error and key in seen:
            parsed.error = f"Duplicate of row {seen[key]} in this file."
        if not parsed.error:
            seen[key] = offset
            result.rows.append(parsed)
        else:
            result.errors.append(
                {
                    "row": parsed.row_number,
                    "message": parsed.error,
                    "value": parsed.target_url or parsed.source_url,
                }
            )
    return result


def submission_template_rows(submission: Submission) -> list[list[str]]:
    """Build the publisher-facing template rows for one draft/submission."""

    rows: list[list[str]] = []
    for placement in sorted(
        submission.placements, key=lambda item: (item.placement_index or 0, item.id)
    ):
        if placement.deleted_at is not None:
            continue
        target = placement.target_page
        rows.append(
            [
                placement.target_url or "",
                placement.keyword or "",
                target.page_label if target else "",
                placement.source_page_url or "",
                placement.expected_anchor_text or "",
                placement.notes or "",
            ]
        )
    return rows


def import_submission_template(
    db: Session, submission: Submission, path: Path, user: User
) -> dict[str, Any]:
    """Map filled template rows onto an existing submission.

    Matching is by normalized Target URL + Keyword. This function never creates
    a submission or a placement; it only updates rows that already exist.
    """

    if not can_edit_submission(submission, user):
        raise ValueError("This submission is locked. Ask an administrator to allow editing.")

    result = parse_submission_template_file(path)
    buckets: dict[tuple[str, str], list[BacklinkPlacement]] = {}
    locked_keys: set[tuple[str, str]] = set()
    for placement in sorted(
        submission.placements, key=lambda item: (item.placement_index or 0, item.id)
    ):
        if placement.deleted_at is not None:
            continue
        key = (
            (placement.target_url or "").casefold().rstrip("/"),
            (placement.keyword or "").strip().casefold(),
        )
        if placement.review_status == "approved" or placement.payout_id is not None:
            locked_keys.add(key)
            continue
        buckets.setdefault(key, []).append(placement)

    errors = list(result.errors)
    updated = 0
    matched_ids: set[int] = set()
    for parsed in result.rows:
        key = (
            parsed.target_url.casefold().rstrip("/"),
            parsed.keyword.strip().casefold(),
        )
        candidates = buckets.get(key) or []
        if not candidates:
            if key in locked_keys:
                message = (
                    "That row is already approved or paid and cannot be changed. "
                    "Only rows still awaiting review can be imported."
                )
            else:
                message = (
                    "No row in this submission matches that Target URL and "
                    "Keyword. Download a fresh template and keep those two "
                    "columns unchanged."
                )
            errors.append({"row": parsed.row_number, "message": message})
            continue
        placement = candidates.pop(0)
        has_source = bool(parsed.source_url.strip())
        has_notes = bool(parsed.notes.strip())
        if not has_source and not has_notes:
            # An untouched template row is not an error and must not clear a
            # source that was filled in the app.
            continue
        if has_source:
            placement.source_page_url = parsed.source_url
            placement.source_page_url_original = parsed.source_url
            placement.source_domain = domain_for_url(parsed.source_url)
            placement.expected_anchor_text = (
                parsed.anchor_text.strip() or placement.keyword or ""
            )
            placement.verification_status = PENDING_VERIFICATION
            placement.review_status = "pending"
            placement.flag_reason = None
            placement.error_details = None
            placement.submitted_by_id = user.id
        if has_notes:
            placement.notes = parsed.notes.strip()[:4000] or None
        matched_ids.add(placement.id)
        updated += 1

    if updated:
        submission.admin_message = None
        db.add(
            AuditEvent(
                actor_id=user.id,
                actor_name=user.username,
                action="submission.template_imported",
                entity_type="submission",
                entity_id=submission.id,
                detail=(
                    f"rows={updated} errors={len(errors)} "
                    f"file={path.name}"
                ),
            )
        )
        db.commit()
    return {
        "updated": updated,
        "errors": errors,
        "matched_ids": matched_ids,
        "parsed_rows": len(result.rows),
    }


def fill_submission_row(
    db: Session,
    placement: BacklinkPlacement,
    *,
    source_url: str,
    anchor_text: str,
    user: User,
    notes: str | None = None,
) -> None:
    """Save a publisher-supplied source URL/anchor on a draft or returned row."""
    if placement.review_status == "approved" or placement.payout_id is not None:
        raise ValueError("Approved or paid rows cannot be changed.")
    anchor = (anchor_text or "").strip()
    keyword = placement.keyword or ""
    if not source_url.strip():
        raise ValueError("Source URL is required.")
    if keyword and anchor and keyword.casefold() not in anchor.casefold():
        raise ValueError(f"Anchor text must contain the keyword {keyword!r}.")
    source = normalize_url(source_url)
    placement.source_page_url = source
    placement.source_page_url_original = source_url.strip()
    placement.source_domain = domain_for_url(source)
    placement.expected_anchor_text = anchor or keyword
    placement.verification_status = PENDING_VERIFICATION
    placement.review_status = "pending"
    placement.flag_reason = None
    placement.error_details = None
    placement.submitted_by_id = user.id
    if notes is not None:
        placement.notes = notes.strip()[:4000] or None
    if placement.submission is not None:
        placement.submission.admin_message = None
    db.commit()


def submit_draft(
    db: Session, submission: Submission, user: User
) -> BacklinkCheckRun | None:
    """Send an editable submission for checking.

    Approved rows are preserved (they are already payable); every other row is
    rechecked. Submitting always ends any temporary edit authorisation so the
    record locks again immediately.
    """

    placements = sorted(
        [
            item
            for item in submission.placements
            if item.deleted_at is None
        ],
        key=lambda item: (item.placement_index or 0, item.id),
    )
    if not placements:
        raise ValueError("This submission has no rows. Add a row before submitting.")
    missing = [
        item
        for item in placements
        if item.review_status != "approved"
        and not (item.source_page_url or "").strip()
    ]
    if missing:
        raise ValueError(
            f"{len(missing)} row(s) still need a source URL before this can be submitted."
        )
    to_check = [
        item for item in placements if item.review_status != "approved"
    ]
    for placement in to_check:
        placement.verification_status = PENDING_VERIFICATION
        placement.review_status = "pending"
        placement.flag_reason = None
    submission.status = "checking" if to_check else "review"
    submission.admin_message = None
    submission.edit_authorised_at = None
    submission.edit_authorised_by_id = None
    submission.edit_authorised_reason = None
    submission.valid_count = len(placements)
    submission.declared_count = len(placements)
    if not to_check:
        db.commit()
        return None
    run = BacklinkCheckRun(
        project_id=submission.project_id,
        run_type="submission",
        status="pending",
        label=f"Submission #{submission.id} · {submission.period_label}",
        scope="submission",
        anchor_match_mode="contains",
        total_placements=len(to_check),
        triggered_by=user.username,
    )
    db.add(run)
    db.flush()
    submission.run_id = run.id
    db.commit()

    from .jobs import launch_backlink_run

    launch_backlink_run(
        run.id, [item.id for item in to_check], anchor_mode="contains", check_target=True
    )
    return run


def _reason(outcome_status: str, duplicate: bool) -> str | None:
    if duplicate:
        return "Duplicate: this source page and target URL were already submitted."
    if outcome_status == LINK_FOUND:
        return None
    mapping = {
        LINK_MISSING: "Target URL was not found in the source page HTML.",
        WRONG_DESTINATION: "A matching anchor points to a different URL.",
        WRONG_DESTINATION_UNRELATED: "A matching anchor points to an unrelated URL.",
        ANCHOR_TEXT_MISMATCH: "Anchor text does not contain the keyword.",
        NOFOLLOW: "The link is rel=nofollow.",
        SPONSORED: "The link is rel=sponsored.",
        UGC: "The link is rel=ugc.",
        SOURCE_PAGE_404: "The source page returned 404.",
        SOURCE_PAGE_410: "The source page returned 410.",
        SOURCE_PAGE_REDIRECT: "The source page redirects.",
        SOURCE_PAGE_SERVER_ERROR: "The source page returned a server error.",
        TARGET_PAGE_ERROR: "The target page is not reachable.",
    }
    return mapping.get(
        outcome_status,
        f"Could not verify this link ({outcome_status}). Check the source page.",
    )


def finalize_run(run_id: int) -> None:
    """Attach verification outcomes to the submission after a check run."""
    with SessionLocal() as db:
        submission = db.execute(
            select(Submission).where(Submission.run_id == run_id)
        ).scalars().first()
        if submission is None:
            return
        placements = db.execute(
            select(BacklinkPlacement).where(
                BacklinkPlacement.submission_id == submission.id,
                BacklinkPlacement.deleted_at.is_(None),
            )
        ).scalars().all()
        others = db.execute(
            select(
                BacklinkPlacement.source_page_url,
                BacklinkPlacement.target_url,
                BacklinkPlacement.id,
            ).where(
                BacklinkPlacement.project_id == submission.project_id,
                BacklinkPlacement.id.not_in([p.id for p in placements] or [0]),
                BacklinkPlacement.source_page_url.is_not(None),
                BacklinkPlacement.deleted_at.is_(None),
            )
        ).all()
        existing: dict[str, int] = {}
        for source, target, other_id in others:
            try:
                existing[f"{comparison_key(source)}|{comparison_key(target)}"] = other_id
            except URLValidationError:
                continue

        verified = 0
        flagged = 0
        for placement in placements:
            if placement.review_status == "approved":
                verified += 1
                continue
            duplicate = False
            if placement.source_page_url and placement.target_url:
                try:
                    key = (
                        f"{comparison_key(placement.source_page_url)}|"
                        f"{comparison_key(placement.target_url)}"
                    )
                except URLValidationError:
                    key = ""
                if key and key in existing:
                    duplicate = True
                    placement.flag_reason = (
                        f"Duplicate: the same source page and target URL already "
                        f"exist as placement #{existing[key]}."
                    )
            if placement.flag_reason and "Duplicate" in placement.flag_reason:
                duplicate = True
            if placement.verification_status == LINK_FOUND and not duplicate:
                placement.flag_reason = None
                placement.lost_at = None
                verified += 1
                for issue in db.execute(
                    select(RecheckIssue).where(
                        RecheckIssue.placement_id == placement.id,
                        RecheckIssue.status.in_(["open", "sent", "replacement"]),
                    )
                ).scalars():
                    issue.status = "resolved"
                    issue.resolution = "replacement"
                    issue.resolved_at = utcnow()
            else:
                if not placement.flag_reason:
                    placement.flag_reason = _reason(
                        placement.verification_status, duplicate
                    )
                flagged += 1

        submission.verified_count = verified
        submission.flagged_count = flagged
        if submission.status == "checking":
            submission.status = "review" if verified else "returned"
            if submission.status == "returned":
                submission.reviewed_at = utcnow()
            submission.admin_message = (
                None
                if submission.status == "review"
                else "Automatic check found no payable links. Review the sheet and "
                "resubmit corrected rows."
            )
        db.commit()


def finalize_recheck_run(run_id: int) -> None:
    """Close or reopen a replacement issue after its verification run."""
    with SessionLocal() as db:
        issues = db.execute(
            select(RecheckIssue).where(
                RecheckIssue.run_id == run_id,
                RecheckIssue.status == "replacement",
            )
        ).scalars().all()
        for issue in issues:
            placement = issue.placement
            if placement is None or placement.deleted_at is not None:
                issue.status = "resolved"
                issue.resolution = "removed"
                issue.resolved_at = utcnow()
                continue
            verified = (
                placement.verification_status == LINK_FOUND
                and placement.lost_at is None
                and not (placement.flag_reason or "").startswith("Duplicate")
            )
            if verified:
                issue.status = "resolved"
                issue.resolution = "replacement"
                issue.resolved_at = utcnow()
                issue.admin_note = (
                    (issue.admin_note + "\n") if issue.admin_note else ""
                ) + "Replacement verified automatically: link found with the keyword."
            else:
                issue.status = "open"
                issue.publisher_note = (
                    (issue.publisher_note + "\n") if issue.publisher_note else ""
                ) + (
                    "Automatic check: the replacement link was not verified "
                    f"({placement.verification_status}). Please try another source page."
                )
        db.commit()


def _impact_blocked(placement: BacklinkPlacement) -> bool:
    """Gate 1: a live link that is not indexed earns no payout."""
    score = placement.impact_score
    if score is None:
        return False
    if score.payout_blocked:
        return True
    return score.indexed_status == "not_indexed"


def approve_submission(
    db: Session, submission: Submission, admin: User
) -> Payout | None:
    placements = [
        item for item in submission.placements if item.deleted_at is None
    ]
    eligible = [
        p
        for p in placements
        if p.verification_status == LINK_FOUND
        and p.review_status != "returned"
        and p.lost_at is None
        and not (p.flag_reason or "").startswith("Duplicate")
        and not _impact_blocked(p)
    ]
    for placement in placements:
        if placement in eligible:
            placement.review_status = "approved"
        elif placement.review_status != "approved":
            placement.review_status = "returned"
            if _impact_blocked(placement):
                placement.flag_reason = (
                    "Live but not indexed: payout withheld until the source page "
                    "is confirmed in Google (Gate 1)."
                )
            elif not placement.flag_reason:
                placement.flag_reason = _reason(placement.verification_status, False)

    submission.approved_count = len(eligible)
    submission.returned_count = len(placements) - len(eligible)
    submission.status = "approved"
    submission.reviewed_by_id = admin.id
    submission.reviewed_at = utcnow()
    submission.approved_at = utcnow()
    submission.edit_authorised_at = None
    submission.edit_authorised_by_id = None
    submission.edit_authorised_reason = None

    payout = None
    if eligible:
        rate = float(submission.project.payout_rate or 0)
        adjustments = db.execute(
            select(PayoutAdjustment).where(
                PayoutAdjustment.user_id == submission.user_id,
                PayoutAdjustment.project_id == submission.project_id,
                PayoutAdjustment.status == "pending",
            )
        ).scalars().all()
        adjustment_total = round(sum(float(item.amount or 0) for item in adjustments), 2)
        gross = round(len(eligible) * rate, 2)
        amount = max(0.0, round(gross + adjustment_total, 2))
        payout = Payout(
            project_id=submission.project_id,
            user_id=submission.user_id,
            submission_id=submission.id,
            period_label=submission.period_label,
            link_count=len(eligible),
            rate=rate,
            amount=amount,
            adjustment_total=adjustment_total,
            notes=(
                f"Adjustment carried from previous losses: {adjustment_total:,.2f}"
                if adjustment_total
                else None
            ),
            status="due",
            created_by_id=admin.id,
        )
        db.add(payout)
        db.flush()
        for placement in eligible:
            placement.payout_id = payout.id
        for adjustment in adjustments:
            adjustment.status = "applied"
            adjustment.applied_payout_id = payout.id

    db.add(
        AuditEvent(
            actor_id=admin.id,
            actor_name=admin.username,
            action="submission.approved",
            entity_type="submission",
            entity_id=submission.id,
            detail=(
                f"approved={len(eligible)} returned="
                f"{len(placements) - len(eligible)} payout={payout.id if payout else 'none'}"
            ),
        )
    )
    db.commit()
    return payout


def return_submission(
    db: Session, submission: Submission, admin: User, message: str
) -> None:
    reason = (message or "").strip()[:2000]
    for placement in submission.placements:
        if placement.review_status != "approved":
            placement.review_status = "returned"
            if not placement.flag_reason:
                placement.flag_reason = _reason(placement.verification_status, False)
    submission.status = "returned"
    submission.returned_count = sum(
        1 for p in submission.placements if p.review_status == "returned"
    )
    submission.reviewed_by_id = admin.id
    submission.reviewed_at = utcnow()
    submission.admin_message = reason or (
        "Some links need correction. Review the rows marked Needs correction and "
        "resubmit them."
    )
    submission.edit_authorised_at = None
    submission.edit_authorised_by_id = None
    submission.edit_authorised_reason = None
    db.add(
        AuditEvent(
            actor_id=admin.id,
            actor_name=admin.username,
            action="submission.returned",
            entity_type="submission",
            entity_id=submission.id,
            detail=(
                f"rows={submission.returned_count}"
                + (f" reason={reason[:500]}" if reason else "")
            ),
        )
    )
    db.commit()


def correct_placement(
    db: Session,
    placement: BacklinkPlacement,
    *,
    source_url: str,
    anchor_text: str,
    user: User,
    notes: str | None = None,
) -> BacklinkCheckRun:
    """User fixes a returned row and sends it back for review."""
    if placement.review_status == "approved" or placement.payout_id is not None:
        raise ValueError("Approved or paid rows cannot be corrected.")
    source = normalize_url(source_url)
    anchor = (anchor_text or "").strip()
    keyword = placement.keyword or ""
    if keyword and anchor and keyword.casefold() not in anchor.casefold():
        raise ValueError(f"Anchor text must contain the keyword {keyword!r}.")
    placement.source_page_url = source
    placement.source_page_url_original = source_url.strip()
    placement.source_domain = domain_for_url(source)
    placement.expected_anchor_text = anchor or keyword
    placement.verification_status = PENDING_VERIFICATION
    placement.review_status = "pending"
    placement.flag_reason = None
    placement.error_details = None
    placement.submitted_by_id = user.id
    if notes is not None:
        placement.notes = notes.strip()[:4000] or None
    submission = placement.submission
    assert submission is not None
    # Stay in "returned" so the user can fix every bad row, then resubmit once.
    submission.status = "returned"
    submission.admin_message = None

    run = BacklinkCheckRun(
        project_id=placement.project_id,
        run_type="correction",
        status="pending",
        label=f"Correction · placement #{placement.id}",
        scope="single",
        anchor_match_mode="contains",
        total_placements=1,
        triggered_by=user.username,
    )
    db.add(run)
    db.flush()
    submission.run_id = run.id
    db.commit()

    from .jobs import launch_backlink_run

    launch_backlink_run(
        run.id, [placement.id], anchor_mode="contains", check_target=True
    )
    return run


def mark_payout_paid(
    db: Session, payout: Payout, admin: User, note: str = ""
) -> None:
    payout.status = "awaiting_acceptance"
    payout.marked_paid_at = utcnow()
    payout.marked_paid_by_id = admin.id
    payout.note = (note or "").strip()[:2000] or payout.note
    db.add(
        AuditEvent(
            actor_id=admin.id,
            actor_name=admin.username,
            action="payout.marked_paid",
            entity_type="payout",
            entity_id=payout.id,
            detail=f"amount={payout.amount} count={payout.link_count} awaiting acceptance",
        )
    )
    db.commit()


def accept_payout(db: Session, payout: Payout, user: User) -> None:
    payout.status = "paid"
    payout.paid_at = utcnow()
    payout.accepted_at = payout.paid_at
    payout.accepted_by_id = user.id
    payout.dispute_message = None
    payout.disputed_at = None
    for placement in payout.placements:
        placement.paid_at = payout.paid_at
    db.add(
        AuditEvent(
            actor_id=user.id,
            actor_name=user.username,
            action="payout.accepted",
            entity_type="payout",
            entity_id=payout.id,
            detail=f"amount={payout.amount} count={payout.link_count}",
        )
    )
    db.commit()


def dispute_payout(db: Session, payout: Payout, user: User, message: str) -> None:
    payout.status = "disputed"
    payout.dispute_message = (message or "").strip()[:2000] or "Needs clarification."
    payout.disputed_at = utcnow()
    db.add(
        AuditEvent(
            actor_id=user.id,
            actor_name=user.username,
            action="payout.disputed",
            entity_type="payout",
            entity_id=payout.id,
            detail=payout.dispute_message,
        )
    )
    db.commit()


def undo_payout_mark(db: Session, payout: Payout, admin: User) -> None:
    payout.status = "due"
    payout.marked_paid_at = None
    payout.marked_paid_by_id = None
    payout.accepted_at = None
    payout.accepted_by_id = None
    payout.paid_at = None
    payout.dispute_message = None
    payout.disputed_at = None
    for placement in payout.placements:
        placement.paid_at = None
    db.add(
        AuditEvent(
            actor_id=admin.id,
            actor_name=admin.username,
            action="payout.undone",
            entity_type="payout",
            entity_id=payout.id,
            detail=f"amount={payout.amount} count={payout.link_count}",
        )
    )
    db.commit()


def user_balance(db: Session, user_id: int) -> dict[str, float]:
    rows = db.execute(
        select(Payout.status, func.coalesce(func.sum(Payout.amount), 0))
        .where(Payout.user_id == user_id, Payout.deleted_at.is_(None))
        .group_by(Payout.status)
    ).all()
    due = paid = 0.0
    for status, amount in rows:
        amount = float(amount or 0)
        if status == "due":
            due += amount
        elif status in {"paid", "accepted"}:
            paid += amount
    return {"due": round(due, 2), "paid": round(paid, 2), "total": round(due + paid, 2)}
