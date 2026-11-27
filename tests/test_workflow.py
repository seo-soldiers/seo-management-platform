"""Two-role workflow: upload, verification, review, payment and isolation."""

from __future__ import annotations

from pathlib import Path

from app.constants import LINK_FOUND, LINK_MISSING
from app.models import BacklinkPlacement, Payout, Project, Submission, User
from app.security import FetchResult
from app.submissions import correct_placement, create_submission
from tests.conftest import extract_csrf


def html_result(url: str, body: str, status: int = 200) -> FetchResult:
    return FetchResult(
        url=url,
        final_url=url,
        status_code=status,
        method="GET",
        content_type="text/html",
        headers={"content-type": "text/html; charset=utf-8"},
        body=body.encode("utf-8"),
        content_length=len(body),
    )


def write_submission(
    tmp_path: Path,
    target_url: str,
    source_url: str,
    keyword: str = "example keyword",
    anchor: str = "Best example keyword guide",
) -> Path:
    path = tmp_path / "submission.csv"
    path.write_text(
        "Target URL,Keyword,Source URL,Anchor Text,Notes\n"
        f"{target_url},{keyword},{source_url},{anchor},first run\n",
        encoding="utf-8",
    )
    return path


def fake_fetcher(monkeypatch, present: bool, target_url: str, anchor: str):
    async def fake_safe_fetch(url, **_kwargs):
        if url.startswith("https://source.example"):
            if present:
                body = f'<p>Read <a href="{target_url}">{anchor}</a> now.</p>'
            else:
                body = "<p>The article is live but the link is gone.</p>"
            return html_result(url, body)
        return FetchResult(
            url=url,
            final_url=url,
            status_code=200,
            method="GET",
            content_type="text/html",
            headers={"content-type": "text/html"},
        )

    monkeypatch.setattr("app.backlink_verifier.safe_fetch", fake_safe_fetch)


def assign_project(db, project: Project, user_id: int, rate: float = 250.0) -> None:
    project.owner_id = user_id
    project.payout_rate = rate
    db.commit()


def test_publisher_is_scoped_to_assigned_projects(
    publisher_client, db, project, accounts
):
    # Unassigned project is invisible.
    listing = publisher_client.get("/projects")
    assert listing.status_code == 200
    assert project.name not in listing.text

    detail = publisher_client.get(f"/projects/{project.id}", follow_redirects=False)
    assert detail.status_code == 404

    assign_project(db, project, accounts["publisher"])
    listing = publisher_client.get("/projects")
    assert project.name in listing.text
    assert publisher_client.get(f"/projects/{project.id}").status_code == 200

    # Admin-only pages are forbidden.
    assert publisher_client.get("/users", follow_redirects=False).status_code == 403
    assert publisher_client.get("/payouts", follow_redirects=False).status_code == 403
    assert publisher_client.get("/api/summary", follow_redirects=False).status_code == 403


def test_admin_sees_every_project(auth_client, db, project, accounts):
    response = auth_client.get("/projects")
    assert response.status_code == 200
    assert project.name in response.text
    assert auth_client.get("/users").status_code == 200


def test_upload_verify_approve_and_pay(
    monkeypatch, tmp_path, db, project, target, accounts, auth_client, publisher_client
):
    assign_project(db, project, accounts["publisher"], rate=250.0)
    publisher = db.get(User, accounts["publisher"])
    source = "https://source.example/paid-post"
    path = write_submission(tmp_path, target.url, source)
    fake_fetcher(monkeypatch, True, target.url, "Best example keyword guide")

    submission = create_submission(
        db,
        project=project,
        user=publisher,
        path=path,
        file_name="submission.csv",
        period_label="2026-10",
    )
    sid = submission.id
    db.expire_all()
    submission = db.get(Submission, sid)
    assert submission.status == "review"
    assert submission.verified_count == 1
    placement = submission.placements[0]
    assert placement.verification_status == LINK_FOUND
    assert placement.keyword == "example keyword"
    assert placement.review_status == "pending"

    page = auth_client.get(f"/submissions/{sid}")
    assert page.status_code == 200
    token = extract_csrf(page.text)
    approved = auth_client.post(
        f"/submissions/{sid}/approve",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert approved.status_code == 303

    db.expire_all()
    submission = db.get(Submission, sid)
    payout = db.query(Payout).filter(Payout.submission_id == sid).one()
    assert submission.status == "approved"
    assert submission.approved_count == 1
    assert payout.link_count == 1
    assert payout.rate == 250.0
    assert payout.amount == 250.0
    assert payout.status == "due"
    assert db.get(BacklinkPlacement, placement.id).review_status == "approved"

    token = extract_csrf(auth_client.get("/payouts").text)
    paid = auth_client.post(
        f"/payouts/{payout.id}/pay",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert paid.status_code == 303

    db.expire_all()
    payout = db.get(Payout, payout.id)
    assert payout.status == "awaiting_acceptance"
    assert payout.marked_paid_at is not None

    # Publisher accepts the payment (simple confirmation).
    pub_token = extract_csrf(publisher_client.get("/payments").text)
    accepted = publisher_client.post(
        f"/payments/{payout.id}/accept",
        data={"csrf_token": pub_token},
        follow_redirects=False,
    )
    assert accepted.status_code == 303

    db.expire_all()
    payout = db.get(Payout, payout.id)
    assert payout.status == "paid"
    assert payout.paid_at is not None
    assert payout.accepted_at is not None


def test_missing_link_is_returned_and_can_be_corrected(
    monkeypatch, tmp_path, db, project, target, accounts, publisher_client
):
    assign_project(db, project, accounts["publisher"])
    publisher = db.get(User, accounts["publisher"])
    source = "https://source.example/missing"
    path = write_submission(tmp_path, target.url, source)
    fake_fetcher(monkeypatch, False, target.url, "Best example keyword guide")

    submission = create_submission(
        db,
        project=project,
        user=publisher,
        path=path,
        file_name="submission.csv",
        period_label="2026-10",
    )
    sid = submission.id
    db.expire_all()
    submission = db.get(Submission, sid)
    assert submission.status == "returned"
    placement = submission.placements[0]
    assert placement.verification_status == LINK_MISSING
    assert placement.review_status == "pending"
    assert placement.flag_reason

    fake_fetcher(monkeypatch, True, target.url, "Best example keyword guide")
    correct_placement(
        db,
        placement,
        source_url="https://source.example/fixed",
        anchor_text="Best example keyword guide",
        user=publisher,
    )
    db.expire_all()
    submission = db.get(Submission, sid)
    assert submission.status == "returned"
    placement = db.get(BacklinkPlacement, placement.id)
    assert placement.verification_status == LINK_FOUND
    assert placement.review_status == "pending"

    token = extract_csrf(publisher_client.get(f"/submissions/{sid}").text)
    resubmitted = publisher_client.post(
        f"/submissions/{sid}/resubmit",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert resubmitted.status_code == 303
    db.expire_all()
    assert db.get(Submission, sid).status == "review"


def test_upload_route_accepts_csv_and_starts_checking(
    monkeypatch, db, project, target, accounts, publisher_client
):
    assign_project(db, project, accounts["publisher"])
    fake_fetcher(monkeypatch, True, target.url, "Best example keyword guide")
    csv_body = (
        "Target URL,Keyword,Source URL,Anchor Text\n"
        f"{target.url},example keyword,https://source.example/uploaded,"
        "Best example keyword guide\n"
    )
    page = publisher_client.get("/submissions/new")
    token = extract_csrf(page.text)
    response = publisher_client.post(
        "/submissions/new",
        data={
            "project_id": str(project.id),
            "period_label": "2026-10",
            "csrf_token": token,
        },
        files={"upload": ("submission.csv", csv_body.encode(), "text/csv")},
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text[:1000]
    assert response.headers["location"] == "/submissions/new/preview"
    db.expire_all()
    assert db.query(Submission).count() == 0

    preview = publisher_client.get("/submissions/new/preview")
    assert preview.status_code == 200
    assert "Nothing has been saved yet" in preview.text
    token = extract_csrf(preview.text)
    confirmed = publisher_client.post(
        "/submissions/new/confirm",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert confirmed.status_code == 303, confirmed.text[:1000]
    db.expire_all()
    submission = db.query(Submission).order_by(Submission.id.desc()).first()
    assert submission is not None
    assert submission.user_id == accounts["publisher"]
    assert submission.status == "review"
    assert submission.verified_count == 1


def test_publisher_sees_coarse_status_not_admin_flags(
    monkeypatch, tmp_path, db, project, target, accounts, publisher_client
):
    assign_project(db, project, accounts["publisher"])
    publisher = db.get(User, accounts["publisher"])
    path = write_submission(
        tmp_path, target.url, "https://source.example/private-detail"
    )
    fake_fetcher(monkeypatch, False, target.url, "Best example keyword guide")
    submission = create_submission(
        db,
        project=project,
        user=publisher,
        path=path,
        file_name="submission.csv",
        period_label="2026-10",
    )
    sid = submission.id
    db.expire_all()
    submission = db.get(Submission, sid)
    submission.placements[0].flag_reason = "INTERNAL-ONLY-DETAIL"
    db.commit()

    page = publisher_client.get(f"/submissions/{sid}")
    assert page.status_code == 200
    assert "Needs correction" in page.text
    assert "INTERNAL-ONLY-DETAIL" not in page.text
    assert LINK_MISSING not in page.text
    assert "Automatic result" not in page.text
