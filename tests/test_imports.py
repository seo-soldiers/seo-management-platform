"""Workbook import preview, duplicate flagging and transactional commit."""

from __future__ import annotations

from pathlib import Path

import openpyxl
import pytest
from sqlalchemy import select

from app.config import get_settings
from app.importer import (
    ImportOptions,
    build_normalized_template,
    commit_import,
    preview_import,
)
from app.models import BacklinkPlacement, ImportBatch, Project, TargetPage
from tests.conftest import extract_csrf


HEADERS = ["S.NO.", "Pages", "URL", "Primary Keywords", "Source URL", "Anchor Text"]


def build_workbook(path):
    wb = openpyxl.Workbook()
    alpha = wb.active
    alpha.title = "Alpha Project"
    alpha.append(HEADERS)
    alpha.append(
        [
            1,
            "Home",
            "https://alpha.example/?utm_source=newsletter",
            "alpha keyword",
            "https://publisher.example/article-one",
            "Alpha Anchor",
        ]
    )
    alpha.append([2, "About", "https://alpha.example/about", "about keyword", None, None])
    alpha.append(
        [
            3,
            "Home duplicate",
            "https://alpha.example/?utm_source=newsletter",
            "alpha keyword duplicate",
            "https://publisher.example/article-two",
            "Duplicate Anchor",
        ]
    )

    beta = wb.create_sheet("Beta Project")
    beta.append(HEADERS)
    beta.append(
        [1, "Landing", "https://beta.example/landing?ref=test", "beta keyword", None, None]
    )

    total = wb.create_sheet("Total")
    total.append(["Summary"])
    total.append(["Total rows", 4])

    other = wb.create_sheet("Error Links")
    other.append(["URL", "Error"])
    other.append(["https://broken.example/404", "404"])

    wb.save(path)
    return path


@pytest.fixture
def workbook(tmp_path):
    return build_workbook(tmp_path / "october-like.xlsx")


def test_preview_reports_counts_and_duplicates(db, workbook):
    options = ImportOptions(placements_per_target=2, generate_placements=True)
    batch, summary, errors = preview_import(
        db,
        workbook,
        file_name=workbook.name,
        options=options,
        max_bytes=5 * 1024 * 1024,
    )

    totals = summary["totals"]
    assert totals["rows"] == 4
    assert totals["unique_urls"] == 3
    assert totals["duplicate_rows"] == 1
    assert totals["projects"] == 2
    assert batch.status in {"preview", "preview_failed"}
    assert batch.file_sha256
    assert "Alpha Project" in (batch.sheet_names or [])

    kinds = {sheet["name"]: sheet["kind"] for sheet in summary["sheets"]}
    assert kinds["Alpha Project"] == "data"
    assert kinds["Beta Project"] == "data"
    assert kinds["Total"] == "summary"

    # No writes before commit.
    assert db.execute(select(Project)).scalars().all() == []
    assert db.execute(select(TargetPage)).scalars().all() == []


def test_commit_preserves_rows_queries_and_blank_sources(db, workbook):
    options = ImportOptions(placements_per_target=2, generate_placements=True)
    batch, _summary, _errors = preview_import(
        db,
        workbook,
        file_name=workbook.name,
        options=options,
        max_bytes=5 * 1024 * 1024,
    )
    result = commit_import(db, batch, options=options)

    assert result["imported_rows"] == 4
    assert result["target_pages_created"] == 4
    # Rows with a source URL create one verified placement; rows without a source
    # generate N blank "Needs Source URL" slots.
    assert result["placements_created"] == 6
    assert result["duplicate_rows"] == 1

    projects = {p.name: p for p in db.execute(select(Project)).scalars().all()}
    assert set(projects) == {"Alpha Project", "Beta Project"}

    alpha_targets = (
        db.execute(
            select(TargetPage).where(TargetPage.project_id == projects["Alpha Project"].id)
        )
        .scalars()
        .all()
    )
    assert len(alpha_targets) == 3  # every row preserved; duplicate flagged not deleted
    assert sum(1 for t in alpha_targets if t.is_duplicate) == 1
    assert any(
        t.url == "https://alpha.example/?utm_source=newsletter" for t in alpha_targets
    )

    placements = db.execute(select(BacklinkPlacement)).scalars().all()
    assert len(placements) == 6
    assert sum(1 for p in placements if p.verification_status == "Needs Source URL") == 4
    assert {p.source_page_url for p in placements if p.source_page_url} == {
        "https://publisher.example/article-one",
        "https://publisher.example/article-two",
    }

    refreshed = db.get(ImportBatch, batch.id)
    assert refreshed.status == "completed"
    assert refreshed.imported_rows == 4
    assert refreshed.placements_created == 6


def test_import_detail_page_renders_missing_summary_keys(auth_client, db, workbook):
    """The detail template must tolerate optional summary dict keys."""
    options = ImportOptions(placements_per_target=2, generate_placements=True)
    batch, _summary, _errors = preview_import(
        db,
        workbook,
        file_name=workbook.name,
        options=options,
        max_bytes=5 * 1024 * 1024,
    )

    response = auth_client.get(f"/imports/{batch.id}")

    assert response.status_code == 200
    assert "Sheets and column mapping" in response.text
    assert "Alpha Project" in response.text
    assert "Sample:" in response.text


def test_identical_file_cannot_be_committed_twice_without_force(db, workbook):
    options = ImportOptions(placements_per_target=1, generate_placements=True)
    first, _summary, _errors = preview_import(
        db, workbook, file_name=workbook.name, options=options, max_bytes=5 * 1024 * 1024
    )
    commit_import(db, first, options=options)

    second, _summary2, _errors2 = preview_import(
        db, workbook, file_name=workbook.name, options=options, max_bytes=5 * 1024 * 1024
    )
    with pytest.raises(ValueError, match="already imported"):
        commit_import(db, second, options=options)

    db.rollback()
    forced = commit_import(
        db,
        db.get(ImportBatch, second.id),
        options=options,
        force_reimport=True,
    )
    assert forced["target_pages_created"] == 4


def test_discard_does_not_delete_files_outside_upload_dir(auth_client, db, tmp_path):
    """A CLI preview points at the user's workbook; discard must not unlink it."""
    outside = tmp_path / "original-workbook.xlsx"
    outside.write_bytes(b"keep me")
    batch = ImportBatch(
        file_name="October Backlinks.xlsx",
        file_type="xlsx",
        file_sha256="a" * 64,
        status="preview",
        stored_path=str(outside),
    )
    db.add(batch)
    db.commit()
    batch_id = batch.id

    token = extract_csrf(auth_client.get("/imports").text)
    response = auth_client.post(
        f"/imports/{batch_id}/discard",
        data={"csrf_token": token},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert outside.exists(), "discard deleted a file outside the upload directory"
    db.expire_all()
    assert db.get(ImportBatch, batch_id) is None


def test_discard_removes_managed_upload(auth_client, db):
    upload_dir = Path(get_settings().upload_dir) / "imports"
    upload_dir.mkdir(parents=True, exist_ok=True)
    managed = upload_dir / "uploaded-workbook.xlsx"
    managed.write_bytes(b"temporary")
    batch = ImportBatch(
        file_name="uploaded-workbook.xlsx",
        file_type="xlsx",
        file_sha256="b" * 64,
        status="preview",
        stored_path=str(managed),
    )
    db.add(batch)
    db.commit()
    batch_id = batch.id

    token = extract_csrf(auth_client.get("/imports").text)
    response = auth_client.post(
        f"/imports/{batch_id}/discard",
        data={"csrf_token": token},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert not managed.exists()
    db.expire_all()
    assert db.get(ImportBatch, batch_id) is None


def test_template_workbook_is_readable(tmp_path):
    path = tmp_path / "template.xlsx"
    build_normalized_template(path)
    wb = openpyxl.load_workbook(path)
    assert "Backlinks" in wb.sheetnames
    assert "Instructions" in wb.sheetnames
    assert wb["Backlinks"].max_row >= 2
