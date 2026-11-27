"""Cycle B regression coverage: submission edit workflow, templates, permissions."""

from __future__ import annotations

import io
from datetime import datetime, timedelta, timezone
from pathlib import Path

import openpyxl
from fastapi import status as http_status
from sqlalchemy import select

from app.constants import PENDING_VERIFICATION
from app.coverage import coverage_data
from app.database import utcnow
from app.models import (
    AuditEvent,
    BacklinkPlacement,
    Project,
    RolePermission,
    Submission,
    TargetPage,
    User,
)
from app.permissions import PERMISSION_CATALOG, permissions_for_user
from app.security import FetchResult
from app.submissions import (
    EDITABLE_STATUSES,
    LOCKED_STATUSES,
    authorise_submission_edit,
    can_edit_submission,
    create_pages_submission,
    create_submission,
    return_submission,
    submission_edit_state,
    submit_draft,
)
from tests.conftest import extract_csrf


def _fake_fetcher(monkeypatch, present: bool, target_url: str, anchor: str):
    async def fake_safe_fetch(url, **_kwargs):
        if url.startswith("https://source.example"):
            body = (
                f'<p>Read <a href="{target_url}">{anchor}</a> now.</p>'
                if present
                else "<p>The article is live but the link is gone.</p>"
            )
            return FetchResult(
                url=url,
                final_url=url,
                status_code=200,
                method="GET",
                content_type="text/html",
                headers={"content-type": "text/html"},
                body=body.encode("utf-8"),
                content_length=len(body),
            )
        return FetchResult(
            url=url,
            final_url=url,
            status_code=200,
            method="GET",
            content_type="text/html",
            headers={"content-type": "text/html"},
        )

    monkeypatch.setattr("app.backlink_verifier.safe_fetch", fake_safe_fetch)


def _assign(db, project: Project, user_id: int, rate: float = 250.0) -> None:
    project.owner_id = user_id
    project.payout_rate = rate
    db.commit()


def _submission_file(
    tmp_path: Path,
    target_url: str,
    source_url: str,
    keyword: str = "example keyword",
    anchor: str = "Best example keyword guide",
    notes: str = "first run",
) -> Path:
    path = tmp_path / "submission.csv"
    path.write_text(
        "Target URL,Keyword,Source URL,Anchor Text,Notes\n"
        f"{target_url},{keyword},{source_url},{anchor},{notes}\n",
        encoding="utf-8",
    )
    return path


def _draft_submission(db, project: Project, target: TargetPage, user_id: int) -> Submission:
    """A draft submission with one planned placement (publisher must fill it)."""

    submission = create_pages_submission(
        db,
        project=project,
        user=db.get(User, user_id),
        pages=[target],
        period_label="2026-11",
        created_by=db.get(User, user_id),
    )
    db.expire_all()
    return db.get(Submission, submission.id)


def _waiting_submission(
    monkeypatch, db, project: Project, target: TargetPage, user_id: int, tmp_path: Path
) -> Submission:
    """A submission whose single row verified successfully -> status 'review'."""

    _fake_fetcher(monkeypatch, True, target.url, "Best example keyword guide")
    submission = create_submission(
        db,
        project=project,
        user=db.get(User, user_id),
        path=_submission_file(tmp_path, target.url, "https://source.example/waiting-page"),
        file_name="submission.csv",
        period_label="2026-11",
    )
    db.expire_all()
    return db.get(Submission, submission.id)


def _audit_actions(db, submission_id: int) -> list[str]:
    rows = (
        db.execute(
            select(AuditEvent).where(
                AuditEvent.entity_type == "submission",
                AuditEvent.entity_id == submission_id,
            )
        )
        .scalars()
        .all()
    )
    return [row.action for row in rows]


# --------------------------------------------------------------------------- #
# Batch 3: per-draft template download + import that maps onto existing rows
# --------------------------------------------------------------------------- #


def test_submission_template_download_is_pre_filled(
    publisher_client, db, project, target, accounts
):
    _assign(db, project, accounts["publisher"])
    submission = _draft_submission(db, project, target, accounts["publisher"])
    db.expire_all()
    submission = db.get(Submission, submission.id)
    assert submission.status == "draft"
    assert len(submission.placements) == 1

    download = publisher_client.get(f"/submissions/{submission.id}/template.xlsx")
    assert download.status_code == 200
    assert "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" in (
        download.headers["content-type"]
    )
    assert 'filename="submission-template.xlsx"' in download.headers["content-disposition"]

    workbook = openpyxl.load_workbook(io.BytesIO(download.content), data_only=True)
    try:
        sheet = workbook["Backlinks"]
        rows = [list(row) for row in sheet.iter_rows(values_only=True)]
    finally:
        workbook.close()
    assert rows[0] == [
        "Target URL",
        "Keyword",
        "Page Label",
        "Source URL",
        "Anchor Text",
        "Notes",
    ]
    assert rows[1][0] == target.url
    assert rows[1][1] == "example keyword"
    assert rows[1][2] == "Target page"

    detail = publisher_client.get(f"/submissions/{submission.id}")
    assert detail.status_code == 200
    assert f"/submissions/{submission.id}/template.xlsx" in detail.text
    assert f'action="/submissions/{submission.id}/template"' in detail.text


def test_submission_template_maps_filled_rows_to_existing_draft(
    monkeypatch, auth_client, publisher_client, db, project, target, accounts, tmp_path
):
    _assign(db, project, accounts["publisher"])
    submission = _draft_submission(db, project, target, accounts["publisher"])
    submission_id = submission.id

    template = (
        "Target URL,Keyword,Page Label,Source URL,Anchor Text,Notes\n"
        f"{target.url},example keyword,Target page,"
        f"https://source.example/from-template,Best example keyword guide,"
        f"edited via template\n"
    )
    token = extract_csrf(publisher_client.get(f"/submissions/{submission_id}").text)
    response = publisher_client.post(
        f"/submissions/{submission_id}/template",
        data={"csrf_token": token},
        files={"upload": ("submission-template.csv", template.encode(), "text/csv")},
        follow_redirects=False,
    )
    assert response.status_code == http_status.HTTP_303_SEE_OTHER

    db.expire_all()
    submission = db.get(Submission, submission_id)
    assert len(submission.placements) == 1
    placement = submission.placements[0]
    assert placement.source_page_url == "https://source.example/from-template"
    assert placement.source_domain == "source.example"
    assert placement.notes == "edited via template"
    assert placement.verification_status == PENDING_VERIFICATION
    assert placement.review_status == "pending"


def test_submission_template_import_reports_unmatched_rows(
    monkeypatch, auth_client, publisher_client, db, project, target, accounts, tmp_path
):
    _assign(db, project, accounts["publisher"])
    submission = _draft_submission(db, project, target, accounts["publisher"])
    submission_id = submission.id

    template = (
        "Target URL,Keyword,Source URL,Anchor Text,Notes\n"
        "https://example.com/not-in-this-project,no-such-keyword,"
        "https://source.example/nothing,Anchor text,unexpected\n"
    )
    token = extract_csrf(publisher_client.get(f"/submissions/{submission_id}").text)
    response = publisher_client.post(
        f"/submissions/{submission_id}/template",
        data={"csrf_token": token},
        files={"upload": ("submission-template.csv", template.encode(), "text/csv")},
        follow_redirects=False,
    )
    assert response.status_code == http_status.HTTP_303_SEE_OTHER

    db.expire_all()
    submission = db.get(Submission, submission_id)
    assert len(submission.placements) == 1
    assert submission.placements[0].source_page_url is None


def test_submission_template_skips_untouched_rows(
    monkeypatch, auth_client, publisher_client, db, project, target, accounts, tmp_path
):
    _assign(db, project, accounts["publisher"])
    submission = _draft_submission(db, project, target, accounts["publisher"])
    submission_id = submission.id
    placement_id = submission.placements[0].id

    token = extract_csrf(publisher_client.get(f"/submissions/{submission_id}").text)
    filled = publisher_client.post(
        f"/submissions/{submission_id}/rows/{placement_id}",
        data={
            "source_page_url": "https://source.example/keep-me",
            "anchor_text": "Best example keyword guide",
            "notes": "keep me",
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    assert filled.status_code == http_status.HTTP_303_SEE_OTHER

    template = (
        "Target URL,Keyword,Source URL,Anchor Text,Notes\n"
        f"{target.url},example keyword,,,\n"
    )
    token = extract_csrf(publisher_client.get(f"/submissions/{submission_id}").text)
    response = publisher_client.post(
        f"/submissions/{submission_id}/template",
        data={"csrf_token": token},
        files={"upload": ("submission-template.csv", template.encode(), "text/csv")},
        follow_redirects=False,
    )
    assert response.status_code == http_status.HTTP_303_SEE_OTHER

    db.expire_all()
    placement = db.get(BacklinkPlacement, placement_id)
    assert placement.source_page_url == "https://source.example/keep-me"
    assert placement.notes == "keep me"


def test_submission_template_never_overwrites_approved_rows(
    publisher_client, db, project, target, accounts
):
    _assign(db, project, accounts["publisher"])
    submission = _draft_submission(db, project, target, accounts["publisher"])
    submission_id = submission.id
    placement = submission.placements[0]
    placement.review_status = "approved"
    db.commit()

    template = (
        "Target URL,Keyword,Source URL,Anchor Text,Notes\n"
        f"{target.url},example keyword,"
        "https://source.example/too-late,Best example keyword guide,late edit\n"
    )
    token = extract_csrf(publisher_client.get(f"/submissions/{submission_id}").text)
    response = publisher_client.post(
        f"/submissions/{submission_id}/template",
        data={"csrf_token": token},
        files={"upload": ("submission-template.csv", template.encode(), "text/csv")},
        follow_redirects=False,
    )
    assert response.status_code == http_status.HTTP_303_SEE_OTHER

    db.expire_all()
    placement = db.get(BacklinkPlacement, placement.id)
    assert placement.review_status == "approved"
    assert placement.source_page_url is None
    assert placement.notes is None


# --------------------------------------------------------------------------- #
# Batch 3: edit authorisation, locks, audits, submit/resubmit/approve/return
# --------------------------------------------------------------------------- #


def test_submission_edit_authorisation_lock_and_submit_flow(
    monkeypatch, auth_client, publisher_client, db, project, target, accounts, tmp_path
):
    _assign(db, project, accounts["publisher"])
    publisher = db.get(User, accounts["publisher"])
    admin = db.get(User, accounts["admin"])
    submission = _waiting_submission(
        monkeypatch, db, project, target, accounts["publisher"], tmp_path
    )
    submission_id = submission.id
    db.expire_all()
    submission = db.get(Submission, submission_id)
    assert submission.status in {"review", "returned"}
    assert submission_edit_state(submission)["key"] == "locked"
    assert can_edit_submission(submission, publisher) is False
    assert can_edit_submission(submission, admin) is False

    authorise_submission_edit(db, submission, admin, "Publisher source page was wrong.")
    db.expire_all()
    submission = db.get(Submission, submission_id)
    assert submission.edit_authorised_at is not None
    assert submission.edit_authorised_by_id == admin.id
    assert can_edit_submission(submission, publisher) is True
    assert submission_edit_state(submission)["key"] == "authorised"
    assert "submission.edit_allowed" in _audit_actions(db, submission_id)

    placement = submission.placements[0]
    token = extract_csrf(publisher_client.get(f"/submissions/{submission_id}").text)
    page = publisher_client.get(f"/submissions/{submission_id}")
    assert f'action="/submissions/{submission_id}/rows/{placement.id}"' in page.text
    assert f"/placements/{placement.id}/correct" not in page.text
    edited = publisher_client.post(
        f"/submissions/{submission_id}/rows/{placement.id}",
        data={
            "source_page_url": "https://source.example/fixed-page",
            "anchor_text": "Best example keyword guide",
            "notes": "fixed through the app",
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    assert edited.status_code == http_status.HTTP_303_SEE_OTHER

    db.expire_all()
    placement = db.get(BacklinkPlacement, placement.id)
    assert placement.source_page_url == "https://source.example/fixed-page"
    assert placement.notes == "fixed through the app"

    token = extract_csrf(auth_client.get(f"/submissions/{submission_id}").text)
    ended = auth_client.post(
        f"/submissions/{submission_id}/end-edit",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert ended.status_code == http_status.HTTP_303_SEE_OTHER
    db.expire_all()
    submission = db.get(Submission, submission_id)
    assert submission.edit_authorised_at is None
    assert can_edit_submission(submission, publisher) is False

    authorise_submission_edit(db, submission, admin, "Second pass.")
    db.expire_all()
    submission = db.get(Submission, submission_id)
    submit_draft(db, submission, publisher)
    db.expire_all()
    submission = db.get(Submission, submission_id)
    assert submission.edit_authorised_at is None
    assert submission.edit_authorised_by_id is None
    assert submission.edit_authorised_reason is None
    assert submission.status in {"checking", "review"}
    assert LOCKED_STATUSES == {"checking", "review", "approved"}
    assert EDITABLE_STATUSES == {"draft", "returned"}


def test_admin_approve_and_return_clear_edit_authorisation(
    monkeypatch, auth_client, db, project, target, accounts, tmp_path
):
    _assign(db, project, accounts["publisher"])
    admin = db.get(User, accounts["admin"])
    submission = _waiting_submission(
        monkeypatch, db, project, target, accounts["publisher"], tmp_path
    )
    submission_id = submission.id

    from app.submissions import approve_submission

    authorise_submission_edit(db, submission, admin, "Before final approval.")
    assert submission.status == "review"
    payout = approve_submission(db, submission, admin)
    db.expire_all()
    submission = db.get(Submission, submission_id)
    assert submission.status == "approved"
    assert submission.edit_authorised_at is None
    assert submission.edit_authorised_by_id is None
    assert submission.edit_authorised_reason is None
    assert payout is not None and payout.link_count == 1

    returned = _waiting_submission(
        monkeypatch, db, project, target, accounts["publisher"], tmp_path
    )
    returned_id = returned.id
    db.expire_all()
    returned = db.get(Submission, returned_id)
    returned.edit_authorised_at = utcnow()
    returned.edit_authorised_by_id = admin.id
    returned.edit_authorised_reason = "Temp open"
    db.commit()

    return_submission(db, returned, admin, "Please fix the anchor.")
    db.expire_all()
    returned = db.get(Submission, returned_id)
    assert returned.status == "returned"
    assert returned.edit_authorised_at is None
    assert returned.edit_authorised_reason is None


# --------------------------------------------------------------------------- #
# Batch 4: server-side permission enforcement and publisher scoping
# --------------------------------------------------------------------------- #


def test_publisher_permission_toggle_blocks_feature(
    auth_client, publisher_client, db, project, accounts
):
    db.add(
        RolePermission(
            role="user",
            permission="coverage",
            allowed=False,
            created_at=utcnow(),
            updated_at=utcnow(),
        )
    )
    db.commit()

    assert publisher_client.get("/coverage").status_code == http_status.HTTP_403_FORBIDDEN
    assert auth_client.get("/coverage").status_code == http_status.HTTP_200_OK

    assert publisher_client.get("/settings/permissions").status_code == (
        http_status.HTTP_403_FORBIDDEN
    )
    admin_settings = auth_client.get("/settings/permissions")
    assert admin_settings.status_code == http_status.HTTP_200_OK
    assert "Visibility" in admin_settings.text


def test_publisher_permission_toggle_blocks_exports(
    auth_client, publisher_client, db, project, target, accounts
):
    _assign(db, project, accounts["publisher"])
    submission = _draft_submission(db, project, target, accounts["publisher"])
    db.add(
        RolePermission(
            role="user",
            permission="exports",
            allowed=False,
            created_at=utcnow(),
            updated_at=utcnow(),
        )
    )
    db.commit()

    assert publisher_client.get(
        f"/submissions/{submission.id}/template.xlsx"
    ).status_code == (http_status.HTTP_403_FORBIDDEN)
    assert auth_client.get(
        f"/submissions/{submission.id}/template.xlsx"
    ).status_code == (http_status.HTTP_200_OK)


def test_permissions_catalog_defaults_are_consistent(db, project, accounts):
    permissions = permissions_for_user(db, db.get(User, accounts["publisher"]))
    for key, spec in PERMISSION_CATALOG.items():
        assert permissions[key] is spec["default"]


def test_admin_permission_form_can_disable_default_on_permissions(
    auth_client, publisher_client, db, project, accounts
):
    page = auth_client.get("/settings/permissions")
    assert page.status_code == http_status.HTTP_200_OK
    token = extract_csrf(page.text)

    saved = auth_client.post(
        "/settings/permissions",
        data={"csrf_token": token, "action": "save"},
        follow_redirects=False,
    )
    assert saved.status_code == http_status.HTTP_303_SEE_OTHER

    db.expire_all()
    rows = db.execute(select(RolePermission).where(RolePermission.role == "user")).scalars().all()
    assert rows
    assert all(row.allowed is False for row in rows)
    assert publisher_client.get("/coverage").status_code == http_status.HTTP_403_FORBIDDEN
    assert publisher_client.get("/payments").status_code == http_status.HTTP_403_FORBIDDEN
    assert publisher_client.get("/projects").status_code == http_status.HTTP_403_FORBIDDEN
    audit = db.execute(
        select(AuditEvent).where(AuditEvent.action == "permissions.updated")
    ).scalars().all()
    assert audit


def test_admin_permission_form_can_enable_default_off_permission(
    auth_client, publisher_client, db, project, accounts
):
    page = auth_client.get("/settings/permissions")
    token = extract_csrf(page.text)
    saved = auth_client.post(
        "/settings/permissions",
        data={
            "csrf_token": token,
            "action": "save",
            "pages": "true",
            "pages_nav": "true",
        },
        follow_redirects=False,
    )
    assert saved.status_code == http_status.HTTP_303_SEE_OTHER

    permissions = permissions_for_user(db, db.get(User, accounts["publisher"]))
    assert permissions["pages"] is True
    assert permissions["pages_nav"] is True
    assert permissions["coverage"] is False

    dashboard = publisher_client.get("/dashboard")
    assert dashboard.status_code == http_status.HTTP_200_OK
    assert "Website pages" in dashboard.text


# --------------------------------------------------------------------------- #
# Batch 4: publisher dashboard scoping (own projects only, own deadlines)
# --------------------------------------------------------------------------- #


def test_publisher_coverage_only_counts_assigned_pages(
    db, project, target, accounts
):
    _assign(db, project, accounts["publisher"])
    publisher = db.get(User, accounts["publisher"])
    other = TargetPage(
        project_id=project.id,
        url="https://example.com/unassigned-coverage-page",
        original_url="https://example.com/unassigned-coverage-page",
        primary_keyword="unassigned keyword",
    )
    db.add(other)
    db.commit()
    _draft_submission(db, project, target, accounts["publisher"])

    data = coverage_data(db, publisher, project.id)
    urls = {row["target"].url for row in data["rows"]}
    assert target.url in urls
    assert other.url not in urls


def test_publisher_dashboard_only_shows_own_deadlines_and_project(
    monkeypatch, auth_client, publisher_client, db, project, target, accounts, tmp_path
):
    _assign(db, project, accounts["publisher"])
    _fake_fetcher(monkeypatch, True, target.url, "Best example keyword guide")
    publisher = db.get(User, accounts["publisher"])
    submission = create_submission(
        db,
        project=project,
        user=publisher,
        path=_submission_file(tmp_path, target.url, "https://source.example/deadline-page"),
        file_name="submission.csv",
        period_label="2026-11",
        due_at=datetime.now(timezone.utc) + timedelta(days=5),
    )
    db.expire_all()

    response = publisher_client.get("/dashboard")
    assert response.status_code == http_status.HTTP_200_OK
    assert "All projects" not in response.text
    assert project.name in response.text
    assert f"/submissions/{submission.id}" in response.text

    admin_response = auth_client.get("/dashboard")
    assert admin_response.status_code == http_status.HTTP_200_OK
    assert "All projects" in admin_response.text
