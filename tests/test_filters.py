"""Universal list filtering, fragments, search and scoped select-all."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.models import (
    BacklinkPlacement,
    HttpCheckResult,
    HttpCheckRun,
    ImportBatch,
    Project,
    Submission,
    TargetPage,
)
from app.routes._helpers import paginate, per_page_arg
from app.trash import soft_delete_page

FRAGMENT_HEADERS = {"X-Filter-Fragment": "1"}


def _query_request(query: str):
    from starlette.requests import Request

    return Request({"type": "http", "query_string": query.encode(), "headers": []})


def test_per_page_arg_supports_a_second_table_parameter():
    assert per_page_arg(_query_request("per_page=30"), 100) == 30
    assert (
        per_page_arg(_query_request("per_page=30&link_per_page=250"), 100, param="link_per_page")
        == 250
    )
    assert (
        per_page_arg(_query_request("link_per_page=all"), 100, param="link_per_page")
        == 100000
    )
    assert per_page_arg(_query_request(""), 30) == 30

LIST_PATHS = [
    "/pages",
    "/submissions",
    "/coverage",
    "/rechecks",
    "/payments",
    "/payouts",
    "/imports",
    "/projects",
    "/users",
    "/trash",
    "/history",
    "/reports",
]


def _page(
    db,
    project,
    url: str,
    *,
    keyword: str | None = None,
    label: str | None = None,
    notes: str | None = None,
) -> TargetPage:
    item = TargetPage(
        project_id=project.id,
        url=url,
        original_url=url,
        primary_keyword=keyword,
        page_label=label,
        notes=notes,
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    return item


@pytest.mark.parametrize("path", LIST_PATHS)
def test_list_screens_return_only_the_results_fragment(auth_client, path):
    response = auth_client.get(path, headers=FRAGMENT_HEADERS)

    assert response.status_code == 200, response.text[:400]
    assert response.headers.get("x-filter-fragment") == "hit"
    assert "data-filter-results" in response.text
    assert "<html" not in response.text.lower()
    assert "filter:fragment" not in response.text


def test_pages_search_expands_synonyms_and_tolerates_typos(auth_client, db, project):
    seo_page = _page(
        db,
        project,
        "https://example.com/search-engine-optimization",
        keyword="search engine optimization",
    )
    keyword_page = _page(
        db,
        project,
        "https://example.com/keyword-page",
        keyword="example keyword",
    )
    other_page = _page(
        db,
        project,
        "https://example.com/gardening",
        keyword="gardening tips",
    )

    synonym = auth_client.get("/pages", params={"q": "seo", "project_id": project.id})
    assert synonym.status_code == 200
    assert seo_page.url in synonym.text
    assert other_page.url not in synonym.text

    typo = auth_client.get("/pages", params={"q": "keywrod", "project_id": project.id})
    assert typo.status_code == 200
    assert keyword_page.url in typo.text
    assert other_page.url not in typo.text

    prefix = auth_client.get("/pages", params={"q": "garden", "project_id": project.id})
    assert prefix.status_code == 200
    assert other_page.url in prefix.text
    assert seo_page.url not in prefix.text


def test_typo_tolerance_does_not_match_a_shorter_different_word(auth_client, db, project):
    carpet = _page(db, project, "https://example.com/carpet-cleaning")
    care = _page(db, project, "https://example.com/aged-care")

    response = auth_client.get("/pages", params={"q": "carpet", "project_id": project.id})

    assert response.status_code == 200
    assert carpet.url in response.text
    assert care.url not in response.text


def test_pages_select_all_ids_match_the_current_filters(auth_client, db, project):
    matching = [
        _page(db, project, f"https://example.com/alpha-{index}")
        for index in range(1, 4)
    ]
    _page(db, project, "https://example.com/beta-1")

    payload = auth_client.get(
        "/pages/ids", params={"q": "alpha", "project_id": project.id}
    ).json()

    assert payload["total"] == 3
    assert sorted(payload["ids"]) == sorted(page.id for page in matching)


def test_pages_pagination_keeps_the_search_and_page_state(auth_client, db, project):
    for index in range(1, 13):
        _page(db, project, f"https://example.com/alpha-page-{index}")

    response = auth_client.get(
        "/pages",
        params={
            "q": "alpha",
            "per_page": "10",
            "page": "2",
            "project_id": project.id,
        },
    )

    assert response.status_code == 200
    assert "alpha-page-11" in response.text
    assert "alpha-page-12" in response.text
    assert "alpha-page-1<" not in response.text
    assert "q=alpha" in response.text
    assert 'data-filter-page="1"' in response.text


def test_paginate_all_returns_every_row_on_one_page(db, project):
    for index in range(1, 13):
        _page(db, project, f"https://example.com/all-page-{index}")

    result = paginate(
        db,
        select(TargetPage).where(TargetPage.project_id == project.id),
        per_page=100000,
    )

    assert result["per_page"] == 100000  # keeps the "All" selector selected
    assert result["pages"] == 1
    assert result["has_next"] is False
    assert len(result["items"]) == 12
    assert result["end"] == 12


def test_publishers_only_see_pages_from_assigned_projects(
    auth_client, publisher_client, db, project, accounts
):
    project.owner_id = accounts["publisher"]
    db.commit()
    other = Project(
        name="Unassigned Project",
        slug="unassigned-project",
        website_url="https://unassigned.example",
    )
    db.add(other)
    db.commit()

    assigned = _page(db, project, "https://example.com/assigned-page")
    _page(db, other, "https://unassigned.example/private-page")
    submission = Submission(
        project_id=project.id,
        user_id=accounts["publisher"],
        period_label="2026-11",
        status="review",
        kind="upload",
    )
    db.add(submission)
    db.flush()
    db.add(
        BacklinkPlacement(
            project_id=project.id,
            submission_id=submission.id,
            target_page_id=assigned.id,
            target_url=assigned.url,
            source_page_url="https://source.example/post",
        )
    )
    db.commit()

    publisher_view = publisher_client.get("/pages")
    assert publisher_view.status_code == 200
    assert "assigned-page" in publisher_view.text
    assert "private-page" not in publisher_view.text

    # Admin pages are deliberately hidden until a project is selected.
    admin_view = auth_client.get("/pages")
    assert admin_view.status_code == 200
    assert "Select a project to view pages" in admin_view.text
    assert "assigned-page" not in admin_view.text
    assert "private-page" not in admin_view.text

    assigned_view = auth_client.get("/pages", params={"project_id": project.id})
    assert "assigned-page" in assigned_view.text
    assert "private-page" not in assigned_view.text

    other_view = auth_client.get("/pages", params={"project_id": other.id})
    assert "private-page" in other_view.text
    assert "assigned-page" not in other_view.text


def test_submissions_search_covers_period_and_project(auth_client, db, project, accounts):
    db.add_all(
        [
            Submission(
                project_id=project.id,
                user_id=accounts["publisher"],
                period_label="october-2026",
                status="review",
                kind="upload",
            ),
            Submission(
                project_id=project.id,
                user_id=accounts["publisher"],
                period_label="gardening-2026",
                status="review",
                kind="upload",
            ),
        ]
    )
    db.commit()

    response = auth_client.get("/submissions", params={"q": "october"})

    assert response.status_code == 200
    assert "october-2026" in response.text
    assert "gardening-2026" not in response.text


def test_imports_search_and_status_filter(auth_client, db, project):
    db.add_all(
        [
            ImportBatch(
                project_id=project.id,
                file_name="october-links.xlsx",
                file_type="xlsx",
                status="completed",
            ),
            ImportBatch(
                project_id=project.id,
                file_name="garden-links.csv",
                file_type="csv",
                status="failed",
            ),
        ]
    )
    db.commit()

    search = auth_client.get("/imports", params={"q": "october"})
    assert search.status_code == 200
    assert "october-links.xlsx" in search.text
    assert "garden-links.csv" not in search.text

    status = auth_client.get("/imports", params={"status": "failed"})
    assert status.status_code == 200
    assert "garden-links.csv" in status.text
    assert "october-links.xlsx" not in status.text


def test_scan_history_search_matches_run_label_and_project(auth_client, db, project):
    db.add_all(
        [
            HttpCheckRun(
                project_id=project.id,
                label="Weekly SEO audit",
                status="completed",
                total_urls=4,
            ),
            HttpCheckRun(
                project_id=project.id,
                label="Garden crawl",
                status="completed",
                total_urls=2,
            ),
        ]
    )
    db.commit()

    response = auth_client.get("/history", params={"q": "weekly"})

    assert response.status_code == 200
    assert "Weekly SEO audit" in response.text
    assert "Garden crawl" not in response.text


def test_reports_search_narrows_the_report_cards(auth_client):
    response = auth_client.get("/reports", params={"q": "redirect"})

    assert response.status_code == 200
    assert "Redirects" in response.text
    assert "SEO overview" not in response.text


@pytest.mark.parametrize("path", ["/history", "/reports", "/changes"])
def test_all_projects_scope_is_accepted(auth_client, path):
    response = auth_client.get(path, params={"project_id": "all"})

    assert response.status_code == 200, response.text[:400]


def test_coverage_search_narrows_target_pages(auth_client, db, project):
    _page(
        db,
        project,
        "https://example.com/coverage-alpha",
        keyword="alpha keyword",
    )
    _page(
        db,
        project,
        "https://example.com/coverage-beta",
        keyword="beta keyword",
    )

    response = auth_client.get("/coverage", params={"q": "alpha"})

    assert response.status_code == 200
    assert "coverage-alpha" in response.text
    assert "coverage-beta" not in response.text


def test_trash_search_matches_deleted_items(auth_client, db, project):
    alpha = _page(db, project, "https://example.com/deleted-alpha")
    beta = _page(db, project, "https://example.com/deleted-beta")
    soft_delete_page(db, alpha)
    soft_delete_page(db, beta)

    response = auth_client.get("/trash", params={"q": "alpha"})

    assert response.status_code == 200
    assert "deleted-alpha" in response.text
    assert "deleted-beta" not in response.text

def test_suggestions_for_project_screen_stay_inside_that_project(auth_client, db, project):
    from app.models import Project

    other = Project(name="Other Project", slug="other-project", website_url="https://other.example")
    db.add(other)
    db.commit()
    db.refresh(other)
    _page(db, project, "https://example.com/alpha-page", keyword="alpha keyword")
    _page(db, project, "https://example.com/zeta-page", keyword="zeta keyword")
    _page(db, other, "https://other.example/alpha-other", keyword="alpha other")

    response = auth_client.get(
        "/search/suggestions",
        params={"scope": f"/projects/{project.id}/edit", "q": "alpha"},
    )

    assert response.status_code == 200
    items = response.json()["items"]
    values = [item["value"] for item in items]
    assert "https://example.com/alpha-page" in values
    assert "alpha keyword" in values
    assert all("other.example" not in value for value in values)
    assert all("zeta" not in value.lower() for value in values)
    assert all(item["kind"] == "page" for item in items)


def test_suggestions_on_project_list_return_project_names(auth_client, project):
    response = auth_client.get("/search/suggestions", params={"scope": "/projects", "q": "Example"})

    assert response.status_code == 200
    items = response.json()["items"]
    assert [item["kind"] for item in items] == ["project"]
    assert items[0]["value"] == "Example Project"

def test_inline_edit_preserves_fields_it_did_not_touch(auth_client, db, target):
    from tests.conftest import extract_csrf

    target.page_label = "Keep this label"
    target.notes = "Keep this note"
    db.commit()
    original_url = target.original_url
    token = extract_csrf(auth_client.get("/pages").text)

    response = auth_client.post(
        f"/projects/{target.project_id}/targets/{target.id}/inline",
        data={"url": target.url, "primary_keyword": "new inline keyword"},
        headers={"X-Inline-Edit": "1", "X-CSRF-Token": token},
    )

    assert response.status_code == 200, response.text[:400]
    assert response.json()["ok"] is True
    db.refresh(target)
    assert target.primary_keyword == "new inline keyword"
    assert target.page_label == "Keep this label"
    assert target.notes == "Keep this note"
    assert target.original_url == original_url

def test_edit_link_keeps_the_filtered_view_for_the_return_trip(auth_client, db, project, target):
    import html
    import re
    from urllib.parse import unquote

    from tests.conftest import extract_csrf

    _page(db, project, "https://example.com/alpha-page", keyword="alpha keyword")
    listing = auth_client.get(f"/projects/{project.id}/edit", params={"q": "alpha"})

    match = re.search(r'href="([^"]*/targets/\d+/edit\?next=[^"]+)"', listing.text)
    assert match, "Edit link not found"
    edit_url = html.unescape(match.group(1))
    assert "q%3Dalpha" in edit_url or "q=alpha" in edit_url

    editor = auth_client.get(edit_url)
    assert editor.status_code == 200
    assert f'value="/projects/{project.id}/edit?q=alpha"' in editor.text
    token = extract_csrf(editor.text)
    response = auth_client.post(
        f"/projects/{target.project_id}/targets/{target.id}/edit",
        data={
            "csrf_token": token,
            "next": f"/projects/{project.id}/edit?q=alpha",
            "url": target.url,
            "primary_keyword": target.primary_keyword or "",
            "page_label": "",
            "notes": "",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert unquote(response.headers["location"]) == f"/projects/{project.id}/edit?q=alpha"

def test_export_selected_pages_writes_exactly_those_rows(auth_client, db, project):
    import io

    import openpyxl

    from tests.conftest import extract_csrf

    first = _page(db, project, "https://example.com/export-one", keyword="one")
    second = _page(db, project, "https://example.com/export-two", keyword="two")
    _page(db, project, "https://example.com/export-three", keyword="three")
    token = extract_csrf(auth_client.get(f"/pages?project_id={project.id}").text)

    response = auth_client.post(
        "/pages/export.xlsx",
        data={
            "csrf_token": token,
            "project_id": str(project.id),
            "page_ids": [str(first.id), str(second.id)],
        },
    )

    assert response.status_code == 200
    workbook = openpyxl.load_workbook(io.BytesIO(response.content))
    rows = list(workbook.active.iter_rows(values_only=True))
    assert rows[0] == ("Page URL", "Primary Keyword", "Page Label", "Notes")
    assert [row[0] for row in rows[1:]] == [first.url, second.url]


def test_page_import_batch_ids_and_draft_selection(auth_client, db, project, accounts):
    from tests.conftest import extract_csrf

    batch = ImportBatch(
        project_id=project.id,
        kind="pages",
        file_name="batch-pages.xlsx",
        file_type="xlsx",
        status="completed",
    )
    db.add(batch)
    db.flush()
    first = _page(db, project, "https://example.com/batch-one", keyword="one")
    second = _page(db, project, "https://example.com/batch-two", keyword="two")
    other = _page(db, project, "https://example.com/not-in-batch", keyword="other")
    first.import_batch_id = batch.id
    second.import_batch_id = batch.id
    db.commit()

    ids = auth_client.get(f"/pages/imports/{batch.id}/ids")
    assert ids.status_code == 200
    assert ids.json()["ids"] == [first.id, second.id]
    assert other.id not in ids.json()["ids"]

    token = extract_csrf(auth_client.get(f"/imports/{batch.id}").text)
    preview = auth_client.post(
        "/pages/submission/preview",
        data={
            "csrf_token": token,
            "project_id": str(project.id),
            "publisher_id": str(accounts["publisher"]),
            "page_ids": [str(first.id)],
            "period_label": "2026-11",
            "placements_per_target": "1",
        },
    )
    assert preview.status_code == 200
    assert "batch-one" in preview.text
    assert "batch-two" not in preview.text

    confirm_token = extract_csrf(preview.text)
    confirm = auth_client.post(
        "/pages/submission/confirm",
        data={"csrf_token": confirm_token},
        follow_redirects=False,
    )
    assert confirm.status_code == 303
    submission = db.query(Submission).order_by(Submission.id.desc()).first()
    assert submission is not None
    pages = [
        db.get(TargetPage, placement.target_page_id)
        for placement in submission.placements
    ]
    assert [page.id for page in pages if page is not None] == [first.id]


def test_http_run_results_filter_by_search_method_and_change(auth_client, db, project):
    run = HttpCheckRun(
        project_id=project.id,
        label="Filterable run",
        status="completed",
        total_urls=3,
    )
    db.add(run)
    db.flush()
    db.add_all(
        [
            HttpCheckResult(
                run_id=run.id,
                url="https://example.com/alpha",
                http_status=200,
                method="GET",
                status_changed=False,
            ),
            HttpCheckResult(
                run_id=run.id,
                url="https://example.com/beta",
                http_status=301,
                method="HEAD",
                status_changed=True,
                change_type="status_changed",
            ),
            HttpCheckResult(
                run_id=run.id,
                url="https://example.com/gamma",
                http_status=404,
                method="GET",
                status_changed=False,
                error_message="Not found",
            ),
        ]
    )
    db.commit()

    search = auth_client.get(f"/http-checker/runs/{run.id}", params={"q": "alpha"})
    assert search.status_code == 200
    assert "https://example.com/alpha" in search.text
    assert "https://example.com/beta" not in search.text

    method = auth_client.get(f"/http-checker/runs/{run.id}", params={"method": "HEAD"})
    assert method.status_code == 200
    assert "https://example.com/beta" in method.text
    assert "https://example.com/alpha" not in method.text

    changed = auth_client.get(f"/http-checker/runs/{run.id}", params={"change": "changed"})
    assert changed.status_code == 200
    assert "https://example.com/beta" in changed.text
    assert "https://example.com/alpha" not in changed.text

    combined = auth_client.get(
        f"/http-checker/runs/{run.id}",
        params={"q": "beta", "method": "GET"},
    )
    assert combined.status_code == 200
    assert "https://example.com/beta" not in combined.text

    fragment = auth_client.get(
        f"/http-checker/runs/{run.id}",
        params={"q": "alpha"},
        headers=FRAGMENT_HEADERS,
    )
    assert fragment.status_code == 200
    assert fragment.headers.get("x-filter-fragment") == "hit"
    assert "data-filter-results" in fragment.text
    assert "<html" not in fragment.text.lower()
