"""Backlink HTML verification tests."""

from __future__ import annotations

from app.backlink_verifier import (
    choose_match,
    extract_links,
    run_backlink_check,
)
from app.constants import (
    ACCESS_BLOCKED,
    LINK_FOUND,
    LINK_MISSING,
    NEEDS_SOURCE_URL,
    NOFOLLOW,
    SOURCE_PAGE_404,
)
from app.models import BacklinkCheckRun, BacklinkPlacement
from app.security import FetchResult


def html_result(url, body: str, status: int = 200):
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


def make_placement(db, project, target, source_url=None, anchor="example keyword"):
    placement = BacklinkPlacement(
        project_id=project.id,
        target_page_id=target.id,
        target_url=target.url,
        source_page_url=source_url,
        expected_anchor_text=anchor,
        verification_status="Pending Verification",
    )
    db.add(placement)
    db.commit()
    db.refresh(placement)
    return placement


def make_run(db, project):
    run = BacklinkCheckRun(project_id=project.id, status="pending", total_placements=0)
    db.add(run)
    db.commit()
    db.refresh(run)
    return run


def test_extract_links_resolves_relative_and_ignores_javascript():
    html = """
    <html><body>
      <a href="/relative?x=1">Relative</a>
      <a href="javascript:void(0)">JS</a>
      <a href="https://target.example/page#frag">Absolute</a>
    </body></html>
    """
    links = extract_links(html, "https://source.example/blog/post")
    assert [link.url for link in links] == [
        "https://source.example/relative?x=1",
        "https://target.example/page",
    ]


def test_choose_match_finds_anchor_and_detects_nofollow():
    html = (
        '<a href="https://target.example/page" rel="nofollow sponsored">'
        "Example Keyword</a>"
    )
    links = extract_links(html, "https://source.example/")
    chosen, status, dest_ok, anchor_ok, method, found = choose_match(
        links, "https://target.example/page", "example keyword", "strict"
    )
    assert chosen is not None
    assert dest_ok is True
    assert anchor_ok is True
    assert found is True
    assert status == NOFOLLOW  # rel status takes precedence after a match


def test_blank_source_url_needs_source(db, project, target):
    placement = make_placement(db, project, target, source_url=None)
    run = make_run(db, project)

    outcome = run_backlink_check(run.id, [placement.id], check_target=False)

    db.expire_all()
    stored = db.get(BacklinkPlacement, placement.id)
    assert outcome["checked"] == 1
    assert stored.verification_status == NEEDS_SOURCE_URL
    assert stored.last_checked_at is not None


def test_source_404_is_not_reported_as_missing(monkeypatch, db, project, target):
    placement = make_placement(
        db, project, target, source_url="https://source.example/gone"
    )
    run = make_run(db, project)

    async def fake_safe_fetch(url, **_kwargs):
        return FetchResult(url=url, final_url=url, status_code=404, method="GET")

    monkeypatch.setattr("app.backlink_verifier.safe_fetch", fake_safe_fetch)
    run_backlink_check(run.id, [placement.id], check_target=False)

    db.expire_all()
    stored = db.get(BacklinkPlacement, placement.id)
    assert stored.verification_status == SOURCE_PAGE_404
    assert stored.verification_status != LINK_MISSING


def test_source_403_is_access_blocked(monkeypatch, db, project, target):
    placement = make_placement(
        db, project, target, source_url="https://source.example/private"
    )
    run = make_run(db, project)

    async def fake_safe_fetch(url, **_kwargs):
        return FetchResult(url=url, final_url=url, status_code=403, method="GET")

    monkeypatch.setattr("app.backlink_verifier.safe_fetch", fake_safe_fetch)
    run_backlink_check(run.id, [placement.id], check_target=False)

    db.expire_all()
    stored = db.get(BacklinkPlacement, placement.id)
    assert stored.verification_status == ACCESS_BLOCKED


def test_verified_link_is_recorded(monkeypatch, db, project, target):
    source = "https://source.example/article"
    placement = make_placement(db, project, target, source_url=source)
    run = make_run(db, project)

    async def fake_safe_fetch(url, **_kwargs):
        return html_result(
            url,
            '<p>Read more: <a href="https://example.com/target-page?utm_source=test">'
            "Example Keyword</a></p>",
        )

    monkeypatch.setattr("app.backlink_verifier.safe_fetch", fake_safe_fetch)
    run_backlink_check(run.id, [placement.id], check_target=False)

    db.expire_all()
    stored = db.get(BacklinkPlacement, placement.id)
    assert stored.verification_status == LINK_FOUND
    assert stored.actual_destination_url == "https://example.com/target-page?utm_source=test"
    assert stored.actual_anchor_text == "Example Keyword"
    assert stored.first_verified_at is not None
    assert stored.evidence_html


def test_js_only_link_is_missing(monkeypatch, db, project, target):
    source = "https://source.example/js"
    placement = make_placement(db, project, target, source_url=source)
    run = make_run(db, project)

    async def fake_safe_fetch(url, **_kwargs):
        return html_result(
            url,
            "<div id='root'></div><script>document.write('<a href=\""
            "https://example.com/target-page?utm_source=test\">Example Keyword</a>')"
            "</script>",
        )

    monkeypatch.setattr("app.backlink_verifier.safe_fetch", fake_safe_fetch)
    run_backlink_check(run.id, [placement.id], check_target=False)

    db.expire_all()
    stored = db.get(BacklinkPlacement, placement.id)
    assert stored.verification_status == LINK_MISSING
    assert "JavaScript" in (stored.error_details or "")


def test_second_verification_records_newly_missing(monkeypatch, db, project, target):
    source = "https://source.example/changing"
    placement = make_placement(db, project, target, source_url=source)
    state = {"present": True}

    async def fake_safe_fetch(url, **_kwargs):
        if state["present"]:
            body = (
                '<a href="https://example.com/target-page?utm_source=test">'
                "Example Keyword</a>"
            )
        else:
            body = "<p>The link was removed.</p>"
        return html_result(url, body)

    monkeypatch.setattr("app.backlink_verifier.safe_fetch", fake_safe_fetch)

    first = make_run(db, project)
    run_backlink_check(first.id, [placement.id], check_target=False)

    state["present"] = False
    second = make_run(db, project)
    run_backlink_check(second.id, [placement.id], check_target=False)

    db.expire_all()
    stored = db.get(BacklinkPlacement, placement.id)
    result = db.get(BacklinkCheckRun, second.id)
    assert stored.verification_status == LINK_MISSING
    assert stored.previous_verification_status == LINK_FOUND
    assert stored.change_type == "link_newly_missing"
    assert result.changed_count == 1
