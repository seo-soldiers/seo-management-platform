"""Publisher visibility: only assigned projects, submissions and pages."""

from __future__ import annotations

from app.models import BacklinkPlacement, TargetPage, User


def _page(db, project, url: str, keyword: str = "keyword") -> TargetPage:
    item = TargetPage(
        project_id=project.id,
        url=url,
        original_url=url,
        primary_keyword=keyword,
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    return item


def _assign(db, project, publisher_id: int, page: TargetPage):
    from app.models import Submission

    submission = Submission(
        project_id=project.id,
        user_id=publisher_id,
        period_label="2026-11",
        status="review",
        kind="upload",
    )
    db.add(submission)
    db.commit()
    db.refresh(submission)
    placement = BacklinkPlacement(
        project_id=project.id,
        submission_id=submission.id,
        target_page_id=page.id,
        target_url=page.url,
        source_page_url="https://source.example/assigned-post",
    )
    db.add(placement)
    db.commit()
    return submission


def _owned_project(db, project, publisher_id: int):
    project.owner_id = publisher_id
    db.commit()
    db.refresh(project)
    return project


def test_publisher_pages_list_only_shows_assigned_pages(publisher_client, db, project, accounts):
    project = _owned_project(db, project, accounts["publisher"])
    assigned = _page(db, project, "https://example.com/assigned-page")
    unassigned = _page(db, project, "https://example.com/unassigned-page")
    _assign(db, project, accounts["publisher"], assigned)

    response = publisher_client.get("/pages", params={"project_id": project.id})

    assert response.status_code == 200
    assert "assigned-page" in response.text
    assert "unassigned-page" not in response.text

    ids = publisher_client.get("/pages/ids", params={"project_id": project.id})
    assert ids.status_code == 200
    assert ids.json()["ids"] == [assigned.id]
    assert unassigned.id not in ids.json()["ids"]


def test_project_detail_only_shows_assigned_pages(publisher_client, db, project, accounts):
    project = _owned_project(db, project, accounts["publisher"])
    assigned = _page(db, project, "https://example.com/detail-assigned")
    _page(db, project, "https://example.com/detail-unassigned")
    _assign(db, project, accounts["publisher"], assigned)

    response = publisher_client.get(f"/projects/{project.id}")

    assert response.status_code == 200
    assert "detail-assigned" in response.text
    assert "detail-unassigned" not in response.text


def test_project_detail_hides_other_publishers_submissions(
    publisher_client, db, project, accounts
):
    project = _owned_project(db, project, accounts["publisher"])
    page = _page(db, project, "https://example.com/owned-detail-page")
    mine = _assign(db, project, accounts["publisher"], page)

    from app.models import Submission

    other = Submission(
        project_id=project.id,
        user_id=None,
        period_label="someone-else",
        status="review",
        kind="upload",
    )
    db.add(other)
    db.commit()

    response = publisher_client.get(f"/projects/{project.id}")

    assert response.status_code == 200
    assert mine.period_label in response.text
    assert "someone-else" not in response.text


def test_publisher_suggestions_only_include_assigned_pages(
    publisher_client, db, project, accounts
):
    project = _owned_project(db, project, accounts["publisher"])
    assigned = _page(db, project, "https://example.com/suggest-assigned")
    _page(db, project, "https://example.com/suggest-unassigned")
    _assign(db, project, accounts["publisher"], assigned)

    response = publisher_client.get(
        "/search/suggestions",
        params={"scope": "/pages", "field": "q", "q": "suggest"},
    )

    assert response.status_code == 200
    values = [item["value"] for item in response.json()["items"]]
    assert "https://example.com/suggest-assigned" in values
    assert "https://example.com/suggest-unassigned" not in values


def test_publisher_bulk_actions_are_blocked(publisher_client, db, project, accounts):
    project = _owned_project(db, project, accounts["publisher"])
    assigned = _page(db, project, "https://example.com/owned-page")
    _assign(db, project, accounts["publisher"], assigned)

    response = publisher_client.post(
        "/pages/delete",
        data={"page_ids": [str(assigned.id)], "project_id": str(project.id)},
    )

    assert response.status_code in {403, 404}
    db.refresh(assigned)
    assert assigned.deleted_at is None


def test_publisher_navigation_hides_website_pages(publisher_client):
    response = publisher_client.get("/dashboard")

    assert response.status_code == 200
    assert "Website pages" not in response.text
    assert "My submissions" in response.text


def test_publisher_cannot_open_another_publishers_project(publisher_client, db, project, accounts):
    from app.auth import hash_password

    other = User(
        username="other-publisher",
        display_name="Other Publisher",
        role="user",
        password_hash=hash_password("another-password-123"),
        is_active=True,
    )
    db.add(other)
    db.commit()
    db.refresh(other)
    project.owner_id = other.id
    db.commit()

    response = publisher_client.get("/pages", params={"project_id": project.id})

    assert response.status_code == 200
    assert "assigned-page" not in response.text
    assert "unassigned-page" not in response.text
