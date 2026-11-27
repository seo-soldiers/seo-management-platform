"""Pages inventory, drafts, recrawl review, trash and project scope."""

from __future__ import annotations

from pathlib import Path

from app.constants import LINK_FOUND, LINK_MISSING, NEEDS_SOURCE_URL
from app.database import utcnow
from app.models import (
    AuditEvent,
    BacklinkPlacement,
    ImportBatch,
    Payout,
    Project,
    PayoutAdjustment,
    RecheckIssue,
    Submission,
    TargetPage,
    User,
)
from app.security import FetchResult
from app.submissions import approve_submission, create_submission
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
                headers={"content-type": "text/html; charset=utf-8"},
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
    return None


def _assign(db, project, user_id: int, rate: float = 250.0) -> None:
    project.owner_id = user_id
    project.payout_rate = rate
    db.commit()


def _import_pages(auth_client, project_id: int, csv_body: str, file_name: str = "pages.csv"):
    token = extract_csrf(auth_client.get("/pages").text)
    response = auth_client.post(
        "/pages/import",
        data={"project_id": str(project_id), "csrf_token": token},
        files={"upload": (file_name, csv_body.encode(), "text/csv")},
        follow_redirects=False,
    )
    assert response.status_code == 303
    preview = auth_client.get("/pages/import/preview")
    token = extract_csrf(preview.text)
    confirmed = auth_client.post(
        "/pages/import/confirm",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert confirmed.status_code == 303


def _submission_file(tmp_path: Path, target_url: str, source_url: str) -> Path:
    path = tmp_path / "submission.csv"
    path.write_text(
        "Target URL,Keyword,Source URL,Anchor Text,Notes\n"
        f"{target_url},example keyword,{source_url},"
        "Best example keyword guide,first run\n",
        encoding="utf-8",
    )
    return path


def test_pages_import_preview_confirm_and_cancel(auth_client, db, project):
    listing = auth_client.get("/pages")
    assert listing.status_code == 200
    token = extract_csrf(listing.text)
    csv_body = (
        "Page URL,Primary Keyword,Page Label,Notes\n"
        "https://example.com/new-page,new keyword,New page,first\n"
        "https://example.com/new-page,new keyword,Repeated row,duplicate\n"
        "not-a-url,broken keyword,Bad page,invalid\n"
    )
    preview = auth_client.post(
        "/pages/import",
        data={"project_id": str(project.id), "csrf_token": token},
        files={"upload": ("pages.csv", csv_body.encode(), "text/csv")},
        follow_redirects=False,
    )
    assert preview.status_code == 303
    assert preview.headers["location"] == "/pages/import/preview"
    assert db.query(TargetPage).count() == 0

    page = auth_client.get("/pages/import/preview")
    assert page.status_code == 200
    assert "Preview only" in page.text
    assert "New" in page.text and "Duplicate" in page.text and "Invalid" in page.text

    token = extract_csrf(page.text)
    confirmed = auth_client.post(
        "/pages/import/confirm",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert confirmed.status_code == 303
    db.expire_all()
    rows = db.query(TargetPage).all()
    assert len(rows) == 1
    assert rows[0].url == "https://example.com/new-page"
    assert rows[0].primary_keyword == "new keyword"
    assert rows[0].page_label == "New page"

    # Re-importing the same sheet is safe and writes nothing.
    token = extract_csrf(auth_client.get("/pages").text)
    auth_client.post(
        "/pages/import",
        data={"project_id": str(project.id), "csrf_token": token},
        files={"upload": ("pages.csv", csv_body.encode(), "text/csv")},
        follow_redirects=False,
    )
    page = auth_client.get("/pages/import/preview")
    token = extract_csrf(page.text)
    auth_client.post("/pages/import/confirm", data={"csrf_token": token})
    db.expire_all()
    assert db.query(TargetPage).count() == 1

    # Cancel discards the upload and leaves the database untouched.
    token = extract_csrf(auth_client.get("/pages").text)
    auth_client.post(
        "/pages/import",
        data={"project_id": str(project.id), "csrf_token": token},
        files={
            "upload": (
                "pages.csv",
                b"Page URL,Primary Keyword\nhttps://example.com/cancelled,keyword\n",
                "text/csv",
            )
        },
        follow_redirects=False,
    )
    page = auth_client.get("/pages/import/preview")
    token = extract_csrf(page.text)
    auth_client.post("/pages/import/cancel", data={"csrf_token": token})
    db.expire_all()
    assert db.query(TargetPage).count() == 1


def test_pages_import_preview_can_remove_rows_and_records_batch(
    auth_client, db, project
):
    csv_body = (
        "Page URL,Primary Keyword,Page Label,Notes\n"
        "https://example.com/keep,keep keyword,Keep,first\n"
        "https://example.com/remove,remove keyword,Remove,second\n"
    )
    token = extract_csrf(auth_client.get("/pages").text)
    auth_client.post(
        "/pages/import",
        data={"project_id": str(project.id), "csrf_token": token},
        files={"upload": ("pages.csv", csv_body.encode(), "text/csv")},
        follow_redirects=False,
    )
    preview = auth_client.get("/pages/import/preview")
    assert preview.status_code == 200
    assert "https://example.com/remove" in preview.text

    token = extract_csrf(preview.text)
    removed = auth_client.post(
        "/pages/import/remove",
        data={"csrf_token": token, "row_numbers": ["3"]},
        follow_redirects=False,
    )
    assert removed.status_code == 303

    preview = auth_client.get("/pages/import/preview")
    assert "https://example.com/keep" in preview.text
    assert "https://example.com/remove" not in preview.text

    # Reset re-reads the upload and restores the removed row.
    token = extract_csrf(preview.text)
    reset = auth_client.post(
        "/pages/import/reset",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert reset.status_code == 303
    preview = auth_client.get("/pages/import/preview")
    assert "https://example.com/remove" in preview.text

    token = extract_csrf(preview.text)
    auth_client.post(
        "/pages/import/remove",
        data={"csrf_token": token, "row_numbers": ["3"]},
        follow_redirects=False,
    )
    preview = auth_client.get("/pages/import/preview")
    token = extract_csrf(preview.text)
    auth_client.post(
        "/pages/import/confirm",
        data={"csrf_token": token},
        follow_redirects=False,
    )

    db.expire_all()
    pages = db.query(TargetPage).all()
    assert [page.url for page in pages] == ["https://example.com/keep"]
    batch = db.query(ImportBatch).one()
    assert batch.kind == "pages"
    assert batch.status == "completed"
    assert batch.imported_rows == 1
    assert batch.target_pages_created == 1
    assert pages[0].import_batch_id == batch.id


def test_pages_import_can_be_undone(auth_client, db, project):
    _import_pages(
        auth_client,
        project.id,
        "Page URL,Primary Keyword\n"
        "https://example.com/undo-one,one\n"
        "https://example.com/undo-two,two\n",
    )
    batch = db.query(ImportBatch).one()
    detail = auth_client.get(f"/imports/{batch.id}")
    assert detail.status_code == 200
    assert "Undo page import" in detail.text

    token = extract_csrf(detail.text)
    response = auth_client.post(
        f"/pages/imports/{batch.id}/undo",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert response.status_code == 303

    db.expire_all()
    batch = db.get(ImportBatch, batch.id)
    assert batch.status == "undone"
    assert batch.deleted_at is not None
    pages = db.query(TargetPage).all()
    assert len(pages) == 2
    assert all(page.deleted_at is not None for page in pages)
    audit = db.query(AuditEvent).filter_by(action="page_import.undone").one()
    assert audit.entity_type == "import_batch"
    assert audit.entity_id == batch.id

    # Undo moves the batch and its pages to Trash together.
    trash = auth_client.get("/trash")
    assert batch.file_name in trash.text
    token = extract_csrf(trash.text)
    restored = auth_client.post(
        f"/trash/batch/{batch.id}/restore",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert restored.status_code == 303

    db.expire_all()
    batch = db.get(ImportBatch, batch.id)
    assert batch.deleted_at is None
    assert batch.status == "completed"
    for page in db.query(TargetPage).all():
        assert page.deleted_at is None


def test_pages_import_undo_is_blocked_when_backlinks_exist(
    auth_client, db, project
):
    _import_pages(
        auth_client,
        project.id,
        "Page URL,Primary Keyword\nhttps://example.com/linked,linked\n",
    )
    batch = db.query(ImportBatch).one()
    page = db.query(TargetPage).one()
    db.add(
        BacklinkPlacement(
            project_id=project.id,
            target_page_id=page.id,
            target_url=page.url,
            source_page_url="https://source.example/post",
        )
    )
    db.commit()

    token = extract_csrf(auth_client.get(f"/imports/{batch.id}").text)
    response = auth_client.post(
        f"/pages/imports/{batch.id}/undo",
        data={"csrf_token": token},
    )
    assert response.status_code == 200
    assert "Remove those links" in response.text

    db.expire_all()
    page = db.query(TargetPage).one()
    assert page.deleted_at is None
    assert db.get(ImportBatch, batch.id).status == "completed"


def test_page_import_record_is_visible_in_import_history(
    auth_client, db, project
):
    _import_pages(
        auth_client,
        project.id,
        "Page URL,Primary Keyword\nhttps://example.com/history,history\n",
        file_name="history-pages.csv",
    )
    batch = db.query(ImportBatch).one()

    pages = auth_client.get("/pages")
    assert pages.status_code == 200
    assert "Recent page imports" in pages.text
    assert "history-pages.csv" in pages.text

    filtered = auth_client.get("/imports?kind=pages")
    assert filtered.status_code == 200
    assert "history-pages.csv" in filtered.text
    assert f"/imports/{batch.id}" in filtered.text

    other = auth_client.get("/imports?kind=backlinks")
    assert other.status_code == 200
    assert "history-pages.csv" not in other.text


def test_import_batch_delete_and_restore_are_consistent(
    auth_client, db, project
):
    _import_pages(
        auth_client,
        project.id,
        "Page URL,Primary Keyword\nhttps://example.com/keep-after-batch-delete,keep\n",
        file_name="keep-pages.csv",
    )
    page_batch = db.query(ImportBatch).one()
    page = db.query(TargetPage).one()
    second = ImportBatch(
        project_id=project.id,
        file_name="links.csv",
        file_type="csv",
        status="completed",
    )
    db.add(second)
    db.commit()
    second_id = second.id

    token = extract_csrf(auth_client.get("/imports").text)
    response = auth_client.post(
        "/imports/delete",
        data={
            "csrf_token": token,
            "batch_ids": [str(page_batch.id), str(second_id)],
        },
        follow_redirects=False,
    )
    assert response.status_code == 303

    db.expire_all()
    assert db.get(ImportBatch, page_batch.id).deleted_at is not None
    assert db.get(ImportBatch, second_id).deleted_at is not None
    assert db.get(TargetPage, page.id).deleted_at is not None
    imports = auth_client.get("/imports")
    assert "keep-pages.csv" not in imports.text
    assert "links.csv" not in imports.text

    trash = auth_client.get("/trash")
    assert "keep-pages.csv" in trash.text
    assert "links.csv" in trash.text
    token = extract_csrf(trash.text)
    restored = auth_client.post(
        f"/trash/batch/{page_batch.id}/restore",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert restored.status_code == 303

    db.expire_all()
    assert db.get(ImportBatch, page_batch.id).deleted_at is None
    assert db.get(TargetPage, page.id).deleted_at is None
    assert "keep-pages.csv" in auth_client.get("/imports").text


def test_page_delete_trashes_planned_links_and_keeps_protected_links(
    auth_client, db, project, target
):
    planned = BacklinkPlacement(
        project_id=project.id,
        target_page_id=target.id,
        target_url=target.url,
        source_page_url="https://source.example/planned-page",
        is_active=True,
    )
    protected = BacklinkPlacement(
        project_id=project.id,
        target_page_id=target.id,
        target_url=target.url,
        source_page_url="https://source.example/protected-page",
        is_active=True,
        review_status="approved",
    )
    db.add_all([planned, protected])
    db.commit()

    token = extract_csrf(
        auth_client.get(f"/projects/{project.id}/targets/{target.id}/edit").text
    )
    deleted = auth_client.post(
        f"/projects/{project.id}/targets/{target.id}/delete",
        data={"csrf_token": token, "from_edit": "1"},
        follow_redirects=False,
    )
    assert deleted.status_code == 303

    db.expire_all()
    page = db.get(TargetPage, target.id)
    planned_row = db.get(BacklinkPlacement, planned.id)
    protected_row = db.get(BacklinkPlacement, protected.id)
    assert page.deleted_at is not None
    assert planned_row.deleted_at is not None
    assert planned_row.is_active is False
    assert protected_row.deleted_at is None
    assert protected_row.is_active is True

    token = extract_csrf(auth_client.get("/trash").text)
    restored = auth_client.post(
        f"/trash/page/{target.id}/restore",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert restored.status_code == 303

    db.expire_all()
    page = db.get(TargetPage, target.id)
    planned_row = db.get(BacklinkPlacement, planned.id)
    protected_row = db.get(BacklinkPlacement, protected.id)
    assert page.deleted_at is None
    assert planned_row.deleted_at is None
    assert planned_row.is_active is True
    assert protected_row.deleted_at is None
    assert protected_row.is_active is True


def test_placements_scope_accepts_all_projects(auth_client, db, project, target):
    db.add(
        BacklinkPlacement(
            project_id=project.id,
            target_page_id=target.id,
            target_url=target.url,
            source_page_url="https://source.example/all-scope",
            is_active=True,
        )
    )
    db.commit()

    assert auth_client.get("/placements").status_code == 200
    assert auth_client.get("/placements?project_id=all").status_code == 200
    assert auth_client.get("/placements?project_id=all&category=pending").status_code == 200
    assert auth_client.get("/placements?project_id=all&status=Link+Found").status_code == 200
    assert auth_client.get("/backlink-checker?project_id=all").status_code == 200
    assert auth_client.get("/schedules?project_id=all").status_code == 200
    assert auth_client.get("/schedules/new?project_id=all").status_code == 200
    assert auth_client.get("/http-checker?project_id=all").status_code == 200
    assert auth_client.get("/broken-links?project_id=all").status_code == 200
    assert auth_client.get("/redirects?project_id=all").status_code == 200


def test_import_batch_with_approved_links_cannot_be_deleted(
    auth_client, db, project
):
    _import_pages(
        auth_client,
        project.id,
        "Page URL,Primary Keyword\nhttps://example.com/protected-batch,protected\n",
        file_name="protected-pages.csv",
    )
    batch = db.query(ImportBatch).one()
    target = db.query(TargetPage).one()
    db.add(
        BacklinkPlacement(
            project_id=project.id,
            target_page_id=target.id,
            target_url=target.url,
            review_status="approved",
            verification_status=LINK_FOUND,
            is_active=True,
        )
    )
    db.commit()

    token = extract_csrf(auth_client.get("/imports").text)
    response = auth_client.post(
        "/imports/delete",
        data={"csrf_token": token, "batch_ids": [str(batch.id)]},
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert "Nothing was deleted" in response.text
    db.expire_all()
    assert db.get(ImportBatch, batch.id).deleted_at is None
    assert db.get(TargetPage, target.id).deleted_at is None


def test_purging_a_batch_removes_its_trashed_pages(auth_client, db, project):
    _import_pages(
        auth_client,
        project.id,
        "Page URL,Primary Keyword\nhttps://example.com/purged-batch,purged\n",
        file_name="purged-pages.csv",
    )
    batch = db.query(ImportBatch).one()
    page = db.query(TargetPage).one()
    batch_id = batch.id
    page_id = page.id

    token = extract_csrf(auth_client.get("/imports").text)
    auth_client.post(
        "/imports/delete",
        data={"csrf_token": token, "batch_ids": [str(batch_id)]},
        follow_redirects=False,
    )
    db.expire_all()
    assert db.get(TargetPage, page_id).deleted_at is not None

    token = extract_csrf(auth_client.get("/trash").text)
    purged = auth_client.post(
        f"/trash/batch/{batch_id}/purge",
        data={"csrf_token": token, "confirm": "DELETE"},
        follow_redirects=False,
    )
    assert purged.status_code == 303
    db.expire_all()
    assert db.get(ImportBatch, batch_id) is None
    assert db.get(TargetPage, page_id) is None


def test_project_edit_manages_pages_and_bulk_deletes(auth_client, db, project):
    first = TargetPage(
        project_id=project.id,
        url="https://example.com/project-page-one",
        original_url="https://example.com/project-page-one",
        primary_keyword="first keyword",
    )
    second = TargetPage(
        project_id=project.id,
        url="https://example.com/project-page-two",
        original_url="https://example.com/project-page-two",
        primary_keyword="second keyword",
    )
    db.add_all([first, second])
    db.commit()

    edit_url = f"/projects/{project.id}/edit"
    page = auth_client.get(edit_url)
    assert page.status_code == 200
    assert "Website pages" in page.text
    assert "Delete selected pages" in page.text
    assert f"/projects/{project.id}/targets/{first.id}/edit" in page.text

    token = extract_csrf(page.text)
    saved = auth_client.post(
        f"/projects/{project.id}/targets/{first.id}/edit",
        data={
            "csrf_token": token,
            "url": first.url,
            "primary_keyword": "updated keyword",
            "page_label": "Updated label",
            "notes": "Updated note",
        },
        follow_redirects=False,
    )
    assert saved.status_code == 303
    db.expire_all()
    assert db.get(TargetPage, first.id).primary_keyword == "updated keyword"
    assert db.get(TargetPage, first.id).page_label == "Updated label"

    token = extract_csrf(auth_client.get(edit_url).text)
    replaced = auth_client.post(
        f"/projects/{project.id}/targets/{first.id}/edit",
        data={
            "csrf_token": token,
            "url": "https://example.com/replaced-page",
            "primary_keyword": "updated keyword",
            "page_label": "Updated label",
            "notes": "Updated note",
        },
        follow_redirects=False,
    )
    assert replaced.status_code == 303
    db.expire_all()
    assert db.get(TargetPage, first.id).url == "https://example.com/replaced-page"

    token = extract_csrf(auth_client.get(edit_url).text)
    deleted = auth_client.post(
        f"/projects/{project.id}/targets/bulk-delete",
        data={
            "csrf_token": token,
            "target_ids": [str(first.id), str(second.id)],
            "from_edit": "1",
        },
        follow_redirects=False,
    )
    assert deleted.status_code == 303
    db.expire_all()
    assert db.get(TargetPage, first.id).deleted_at is not None
    assert db.get(TargetPage, second.id).deleted_at is not None


def test_page_url_replacement_is_blocked_for_verified_links(
    auth_client, db, project, target
):
    db.add(
        BacklinkPlacement(
            project_id=project.id,
            target_page_id=target.id,
            target_url=target.url,
            review_status="approved",
            verification_status=LINK_FOUND,
            is_active=True,
        )
    )
    db.commit()

    token = extract_csrf(
        auth_client.get(f"/projects/{project.id}/targets/{target.id}/edit").text
    )
    response = auth_client.post(
        f"/projects/{project.id}/targets/{target.id}/edit",
        data={
            "csrf_token": token,
            "url": "https://example.com/replacement-not-allowed",
            "primary_keyword": target.primary_keyword,
            "page_label": target.page_label,
            "notes": "",
        },
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert "cannot be replaced" in response.text
    db.expire_all()
    assert db.get(TargetPage, target.id).url == target.url


def test_target_edit_is_scoped_to_its_project(auth_client, db, project, target):
    other = Project(name="Other Project", slug="other-project")
    db.add(other)
    db.commit()

    response = auth_client.get(
        f"/projects/{other.id}/targets/{target.id}/edit",
        follow_redirects=False,
    )
    assert response.status_code == 404


def test_page_import_detail_can_remove_selected_pages(auth_client, db, project):
    _import_pages(
        auth_client,
        project.id,
        "Page URL,Primary Keyword\n"
        "https://example.com/batch-remove,remove\n"
        "https://example.com/batch-keep,keep\n",
        file_name="edit-pages.csv",
    )
    batch = db.query(ImportBatch).one()
    first, second = db.query(TargetPage).order_by(TargetPage.id).all()

    detail = auth_client.get(f"/imports/{batch.id}")
    assert detail.status_code == 200
    assert "Edit imported pages" in detail.text
    assert "Remove selected pages" in detail.text

    token = extract_csrf(detail.text)
    response = auth_client.post(
        f"/pages/imports/{batch.id}/remove-pages",
        data={"csrf_token": token, "page_ids": [str(first.id)]},
        follow_redirects=False,
    )
    assert response.status_code == 303

    db.expire_all()
    assert db.get(TargetPage, first.id).deleted_at is not None
    assert db.get(TargetPage, second.id).deleted_at is None
    assert db.get(ImportBatch, batch.id).status == "completed"


def test_dashboard_has_all_projects_charts_and_timeline(
    auth_client, db, project, accounts
):
    db.add_all(
        [
            Submission(
                project_id=project.id,
                user_id=accounts["publisher"],
                period_label="2026-10",
                status="review",
                kind="upload",
            ),
            ImportBatch(
                project_id=project.id,
                file_name="october-pages.csv",
                file_type="csv",
                status="completed",
            ),
        ]
    )
    db.commit()

    response = auth_client.get("/dashboard", params={"project_id": "all"})

    assert response.status_code == 200
    assert "/static/js/app.js?v=" in response.text
    assert "All projects overview" in response.text
    assert 'id="chart-overview-status"' in response.text
    assert 'id="chart-overview-trend"' in response.text
    assert 'id="chart-overview-projects"' in response.text
    assert "Activity timeline" in response.text
    assert "october-pages.csv" in response.text


def test_pages_selected_can_be_removed_to_trash(auth_client, db, project):
    first = TargetPage(
        project_id=project.id,
        url="https://example.com/remove-me",
        original_url="https://example.com/remove-me",
    )
    second = TargetPage(
        project_id=project.id,
        url="https://example.com/keep-me",
        original_url="https://example.com/keep-me",
    )
    db.add_all([first, second])
    db.commit()

    token = extract_csrf(auth_client.get("/pages").text)
    response = auth_client.post(
        "/pages/delete",
        data={"csrf_token": token, "page_ids": [str(first.id)]},
        follow_redirects=False,
    )
    assert response.status_code == 303

    db.expire_all()
    assert db.get(TargetPage, first.id).deleted_at is not None
    assert db.get(TargetPage, second.id).deleted_at is None


def test_pages_draft_submission_is_filled_by_publisher(
    monkeypatch, auth_client, publisher_client, db, project, accounts, tmp_path
):
    page = TargetPage(
        project_id=project.id,
        url="https://example.com/draft-target",
        original_url="https://example.com/draft-target",
        page_label="Draft target",
        primary_keyword="example keyword",
    )
    db.add(page)
    db.commit()
    _assign(db, project, accounts["publisher"])

    token = extract_csrf(auth_client.get("/pages").text)
    preview = auth_client.post(
        "/pages/submission/preview",
        data={
            "project_id": str(project.id),
            "publisher_id": str(accounts["publisher"]),
            "page_ids": [str(page.id)],
            "period_label": "2026-10",
            "placements_per_target": "1",
            "due_at": "2026-11-05T17:00",
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    assert preview.status_code == 303
    assert db.query(Submission).count() == 0

    preview_page = auth_client.get("/pages/submission/preview")
    assert preview_page.status_code == 200
    assert "Preview only" in preview_page.text
    token = extract_csrf(preview_page.text)
    confirmed = auth_client.post(
        "/pages/submission/confirm", data={"csrf_token": token}, follow_redirects=False
    )
    assert confirmed.status_code == 303
    db.expire_all()
    submission = db.query(Submission).one()
    assert submission.kind == "pages"
    assert submission.status == "draft"
    assert submission.user_id == accounts["publisher"]
    assert submission.due_at is not None
    placement = submission.placements[0]
    assert placement.verification_status == NEEDS_SOURCE_URL
    assert placement.review_status == "planned"
    assert placement.target_url == page.url

    # The publisher can see the draft and fill the row.
    detail = publisher_client.get(f"/submissions/{submission.id}")
    assert detail.status_code == 200
    assert "Draft" in detail.text
    token = extract_csrf(detail.text)
    filled = publisher_client.post(
        f"/submissions/{submission.id}/rows/{placement.id}",
        data={
            "source_page_url": "https://source.example/draft-page",
            "anchor_text": "Best example keyword guide",
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    assert filled.status_code == 303
    db.expire_all()
    placement = db.get(BacklinkPlacement, placement.id)
    assert placement.source_page_url == "https://source.example/draft-page"
    assert placement.source_domain == "source.example"

    _fake_fetcher(monkeypatch, True, page.url, "Best example keyword guide")
    token = extract_csrf(publisher_client.get(f"/submissions/{submission.id}").text)
    submitted = publisher_client.post(
        f"/submissions/{submission.id}/resubmit",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert submitted.status_code == 303
    db.expire_all()
    submission = db.get(Submission, submission.id)
    assert submission.status == "review"
    assert submission.verified_count == 1

    token = extract_csrf(auth_client.get(f"/submissions/{submission.id}").text)
    approved = auth_client.post(
        f"/submissions/{submission.id}/approve",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert approved.status_code == 303
    db.expire_all()
    payout = db.query(Payout).one()
    assert payout.submission_id == submission.id
    assert payout.link_count == 1
    assert payout.amount == 250.0

    for path in ("/dashboard", "/coverage", "/payouts", "/projects/" + str(project.id)):
        page_response = auth_client.get(path)
        assert page_response.status_code == 200, path
    payments = publisher_client.get("/payments")
    assert payments.status_code == 200
    assert "250.00" in payments.text


def test_recrawl_replacement_is_verified_and_closed(
    monkeypatch, auth_client, publisher_client, db, project, target, accounts, tmp_path
):
    _assign(db, project, accounts["publisher"])
    publisher = db.get(User, accounts["publisher"])
    _fake_fetcher(monkeypatch, True, target.url, "Best example keyword guide")
    submission = create_submission(
        db,
        project=project,
        user=publisher,
        path=_submission_file(
            tmp_path, target.url, "https://source.example/original-page"
        ),
        file_name="submission.csv",
        period_label="2026-10",
    )
    approve_submission(db, submission, db.get(User, accounts["admin"]))
    placement = db.query(BacklinkPlacement).one()
    placement.verification_status = LINK_MISSING
    placement.lost_at = utcnow()
    issue = RecheckIssue(
        project_id=project.id,
        placement_id=placement.id,
        issue_type="lost",
        status="open",
        previous_status=LINK_FOUND,
        current_status=LINK_MISSING,
        detected_at=utcnow(),
    )
    db.add(issue)
    db.commit()
    issue_id = issue.id
    placement_id = placement.id

    token = extract_csrf(auth_client.get("/rechecks").text)
    sent = auth_client.post(
        f"/rechecks/{issue_id}/send",
        data={"message": "Please replace this link.", "csrf_token": token},
        follow_redirects=False,
    )
    assert sent.status_code == 303
    db.expire_all()
    assert db.get(RecheckIssue, issue_id).status == "sent"

    # Publisher sees the in-app request and submits a replacement.
    listing = publisher_client.get("/rechecks")
    assert listing.status_code == 200
    assert "Please replace this link." in listing.text
    token = extract_csrf(listing.text)
    _fake_fetcher(monkeypatch, True, target.url, "Fresh example keyword anchor")
    replaced = publisher_client.post(
        f"/rechecks/{issue_id}/replacement",
        data={
            "source_page_url": "https://source.example/replacement-page",
            "anchor_text": "Fresh example keyword anchor",
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    assert replaced.status_code == 303
    db.expire_all()
    issue = db.get(RecheckIssue, issue_id)
    placement = db.get(BacklinkPlacement, placement_id)
    assert placement.source_page_url == "https://source.example/replacement-page"
    assert placement.verification_status == LINK_FOUND
    assert placement.lost_at is None
    assert issue.status == "resolved"
    assert issue.resolution == "replacement"


def test_recrawl_deduction_is_carried_into_next_payout(
    monkeypatch, auth_client, db, project, target, accounts, tmp_path
):
    _assign(db, project, accounts["publisher"])
    publisher = db.get(User, accounts["publisher"])
    admin = db.get(User, accounts["admin"])
    _fake_fetcher(monkeypatch, True, target.url, "Best example keyword guide")
    submission = create_submission(
        db,
        project=project,
        user=publisher,
        path=_submission_file(
            tmp_path, target.url, "https://source.example/paid-page"
        ),
        file_name="submission.csv",
        period_label="2026-10",
    )
    approve_submission(db, submission, admin)
    placement = db.query(BacklinkPlacement).one()
    issue = RecheckIssue(
        project_id=project.id,
        placement_id=placement.id,
        issue_type="lost",
        status="open",
        previous_status=LINK_FOUND,
        current_status=LINK_MISSING,
        detected_at=utcnow(),
    )
    db.add(issue)
    db.commit()
    issue_id = issue.id

    token = extract_csrf(auth_client.get("/rechecks").text)
    deducted = auth_client.post(
        f"/rechecks/{issue_id}/deduct",
        data={"amount": "100", "reason": "Link removed", "csrf_token": token},
        follow_redirects=False,
    )
    assert deducted.status_code == 303
    db.expire_all()
    adjustment = db.query(PayoutAdjustment).one()
    assert adjustment.amount == -100.0
    assert adjustment.status == "pending"

    # The next approved payout for the same publisher and project absorbs it.
    second = create_submission(
        db,
        project=project,
        user=publisher,
        path=_submission_file(
            tmp_path, target.url, "https://source.example/second-paid-page"
        ),
        file_name="second.csv",
        period_label="2026-11",
    )
    second.placements[0].verification_status = LINK_FOUND
    db.commit()
    payout = approve_submission(db, second, admin)
    assert payout is not None
    assert payout.adjustment_total == -100.0
    assert payout.amount == 150.0
    db.refresh(adjustment)
    assert adjustment.status == "applied"
    assert adjustment.applied_payout_id == payout.id


def test_submission_trash_restore_and_project_scope(
    monkeypatch, auth_client, db, project, target, accounts, tmp_path
):
    publisher = db.get(User, accounts["publisher"])
    _fake_fetcher(monkeypatch, True, target.url, "Best example keyword guide")
    submission = create_submission(
        db,
        project=project,
        user=publisher,
        path=_submission_file(
            tmp_path, target.url, "https://source.example/trash-page"
        ),
        file_name="submission.csv",
        period_label="2026-10",
    )
    placement_id = submission.placements[0].id
    submission_id = submission.id

    token = extract_csrf(auth_client.get(f"/submissions/{submission_id}").text)
    deleted = auth_client.post(
        f"/submissions/{submission_id}/delete",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert deleted.status_code == 303
    db.expire_all()
    assert db.get(Submission, submission_id).deleted_at is not None
    assert db.get(BacklinkPlacement, placement_id).deleted_at is not None

    trash = auth_client.get("/trash")
    assert trash.status_code == 200
    assert f"Submission #{submission_id}" in trash.text
    token = extract_csrf(trash.text)
    restored = auth_client.post(
        f"/trash/submission/{submission_id}/restore",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert restored.status_code == 303
    db.expire_all()
    assert db.get(Submission, submission_id).deleted_at is None
    assert db.get(BacklinkPlacement, placement_id).deleted_at is None

    # The project scope persists into pages that do not take a project filter.
    scoped = auth_client.get(f"/dashboard?project_id={project.id}")
    assert scoped.status_code == 200
    assert f'<option value="{project.id}" selected>' in scoped.text
    for path in ("/help", "/trash", "/submissions", "/pages"):
        page = auth_client.get(path)
        assert page.status_code == 200
        assert f'<option value="{project.id}" selected>' in page.text, path
