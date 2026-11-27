"""HTTP status checker accounting, persistence and change detection."""

from __future__ import annotations

from sqlalchemy import select

from app.constants import HTTP_TIMEOUT
from app.http_checker import run_http_check
from app.models import HttpCheckResult, HttpCheckRun
from app.security import FetchResult


def make_run(db, project_id=None, label="test run"):
    run = HttpCheckRun(project_id=project_id, label=label, total_urls=0, status="pending")
    db.add(run)
    db.commit()
    db.refresh(run)
    return run


def result(url, status=None, *, error=None, hops=0, final=None):
    return FetchResult(
        url=url,
        final_url=final or url,
        status_code=status,
        method="GET",
        redirect_hops=hops,
        redirect_chain=(
            [{"url": url, "status": 301, "location": final}]
            if hops and final
            else []
        ),
        error_category=error,
        error_message="timed out" if error == HTTP_TIMEOUT else None,
    )


def test_status_categories_are_counted_correctly(monkeypatch, db):
    responses = {
        "https://example.com/ok": result("https://example.com/ok", 200),
        "https://example.com/moved": result(
            "https://example.com/moved",
            200,
            hops=1,
            final="https://example.com/new",
        ),
        "https://example.com/missing": result("https://example.com/missing", 404),
        "https://example.com/blocked": result("https://example.com/blocked", 403),
        "https://example.com/broken": result("https://example.com/broken", 500),
    }

    async def fake_safe_check(url, **_kwargs):
        return responses[url]

    monkeypatch.setattr("app.http_checker.safe_check", fake_safe_check)

    run = make_run(db)
    outcome = run_http_check(run.id, list(responses))

    db.expire_all()
    stored = db.get(HttpCheckRun, run.id)
    assert outcome["status"] == "completed"
    assert stored.checked_count == 5
    assert stored.success_count == 2  # 200 + followed redirect
    assert stored.redirect_count == 1
    assert stored.client_error_count == 1
    assert stored.access_restricted_count == 1
    assert stored.server_error_count == 1
    assert stored.timeout_count == 0
    assert stored.other_error_count == 0
    assert stored.status == "completed"

    rows = db.execute(select(HttpCheckResult).where(HttpCheckResult.run_id == run.id)).scalars().all()
    assert len(rows) == 5
    by_url = {row.url: row for row in rows}
    assert by_url["https://example.com/ok"].http_status == 200
    assert by_url["https://example.com/moved"].redirect_hops == 1
    assert by_url["https://example.com/blocked"].http_status == 403


def test_transport_failure_stores_null_status(monkeypatch, db):
    async def fake_safe_check(url, **_kwargs):
        return result(url, None, error=HTTP_TIMEOUT)

    monkeypatch.setattr("app.http_checker.safe_check", fake_safe_check)

    run = make_run(db)
    outcome = run_http_check(run.id, ["https://example.com/slow"])

    db.expire_all()
    stored = db.get(HttpCheckRun, run.id)
    row = db.execute(
        select(HttpCheckResult).where(HttpCheckResult.run_id == run.id)
    ).scalar_one()

    assert row.http_status is None
    assert row.error_category == HTTP_TIMEOUT
    assert stored.timeout_count == 1
    assert stored.other_error_count == 0
    assert stored.status == "completed_with_errors"
    assert outcome["timeouts"] == 1


def test_trailing_redirect_is_not_an_error(monkeypatch, db):
    async def fake_safe_check(url, **_kwargs):
        return result(url, 301, final=url)

    monkeypatch.setattr("app.http_checker.safe_check", fake_safe_check)

    run = make_run(db)
    run_http_check(run.id, ["https://example.com/redirect"])

    db.expire_all()
    stored = db.get(HttpCheckRun, run.id)
    assert stored.redirect_count == 0  # no hops were followed
    assert stored.other_error_count == 0
    assert stored.client_error_count == 0
    assert stored.status == "completed"


def test_second_run_records_status_change(monkeypatch, db, project):
    state = {"status": 200}

    async def fake_safe_check(url, **_kwargs):
        return result(url, state["status"])

    monkeypatch.setattr("app.http_checker.safe_check", fake_safe_check)

    first = make_run(db, project.id, "first")
    run_http_check(first.id, ["https://example.com/page"])

    state["status"] = 404
    second = make_run(db, project.id, "second")
    run_http_check(second.id, ["https://example.com/page"])

    row = db.execute(
        select(HttpCheckResult).where(HttpCheckResult.run_id == second.id)
    ).scalar_one()
    db.expire_all()
    stored = db.get(HttpCheckRun, second.id)
    assert row.previous_status == 200
    assert row.http_status == 404
    assert row.status_changed is True
    assert row.change_type == "status_changed"
    assert stored.changed_count == 1


def test_cancellation_flag_marks_run_cancelled(monkeypatch, db):
    async def fake_safe_check(url, **_kwargs):
        return result(url, 200)

    monkeypatch.setattr("app.http_checker.safe_check", fake_safe_check)

    run = make_run(db)
    run.cancel_requested = True
    db.commit()

    outcome = run_http_check(run.id, ["https://example.com/page"])
    db.expire_all()
    stored = db.get(HttpCheckRun, run.id)
    assert outcome["status"] == "cancelled"
    assert stored.status == "cancelled"
