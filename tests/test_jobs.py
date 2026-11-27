"""Job dispatch, scheduled scans and run persistence."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.http_checker import UrlItem
from app.jobs import launch_full_scan, launch_http_run
from app.models import HttpCheckResult, HttpCheckRun, ScanSchedule
from app.scheduler import compute_next_run, run_scheduler_once
from app.security import FetchResult


def fake_http(monkeypatch, status=200):
    async def fake_safe_check(url, **_kwargs):
        return FetchResult(
            url=url,
            final_url=url,
            status_code=status,
            method="GET",
            content_type="text/html",
        )

    monkeypatch.setattr("app.http_checker.safe_check", fake_safe_check)


def make_http_run(db, project_id=None, status="pending"):
    run = HttpCheckRun(project_id=project_id, status=status, total_urls=0)
    db.add(run)
    db.commit()
    db.refresh(run)
    return run


def test_sync_job_dispatch_completes_run(monkeypatch, db, project):
    fake_http(monkeypatch, 200)
    run = make_http_run(db, project.id)

    job_id = launch_http_run(
        run.id, [UrlItem(url="https://example.com/page", original_url="https://example.com/page")]
    )

    db.expire_all()
    stored = db.get(HttpCheckRun, run.id)
    assert job_id
    assert stored.job_id == job_id
    assert stored.status == "completed"
    assert stored.checked_count == 1
    assert stored.success_count == 1


def test_full_scan_creates_both_runs(monkeypatch, db, project, target):
    fake_http(monkeypatch, 200)

    result = launch_full_scan(project.id, label="test full scan")

    db.expire_all()
    http_run = db.get(HttpCheckRun, result["http_run_id"])
    assert http_run is not None
    assert http_run.label == "test full scan"
    assert http_run.status == "completed"
    assert http_run.total_urls == 1
    rows = db.execute(
        select(HttpCheckResult).where(HttpCheckResult.run_id == http_run.id)
    ).scalars().all()
    assert len(rows) == 1
    assert rows[0].url == target.url


def test_compute_next_run_daily_and_weekly():
    base = datetime(2026, 10, 27, 12, 0, tzinfo=timezone.utc)  # Tuesday
    daily = ScanSchedule(
        project_id=1,
        name="daily",
        scan_type="http",
        frequency="daily",
        time_of_day="02:00",
        timezone="UTC",
    )
    nxt = compute_next_run(daily, base)
    assert nxt == datetime(2026, 10, 28, 2, 0, tzinfo=timezone.utc)

    weekly = ScanSchedule(
        project_id=1,
        name="weekly",
        scan_type="http",
        frequency="weekly",
        time_of_day="02:00",
        timezone="UTC",
        weekday=0,  # Monday
    )
    nxt = compute_next_run(weekly, base)
    assert nxt == datetime(2026, 11, 2, 2, 0, tzinfo=timezone.utc)


def test_scheduler_launches_due_http_schedule(monkeypatch, db, project, target):
    fake_http(monkeypatch, 200)
    now = datetime.now(timezone.utc)
    schedule = ScanSchedule(
        project_id=project.id,
        name="Due HTTP",
        scan_type="http",
        frequency="daily",
        time_of_day="00:00",
        timezone="UTC",
        is_enabled=True,
        next_run_at=now - timedelta(minutes=5),
    )
    db.add(schedule)
    db.commit()

    results = run_scheduler_once(now)

    assert results and results[0]["status"] == "launched"
    db.expire_all()
    run = db.get(HttpCheckRun, results[0]["http_run_id"])
    assert run.status == "completed"
    assert run.run_type == "scheduled"
    refreshed = db.get(ScanSchedule, schedule.id)
    assert refreshed.last_run_at is not None
    assert refreshed.next_run_at is not None
    next_run = refreshed.next_run_at
    if next_run.tzinfo is None:
        next_run = next_run.replace(tzinfo=timezone.utc)
    assert next_run > now


def test_scheduler_skips_future_schedule(monkeypatch, db, project):
    fake_http(monkeypatch, 200)
    now = datetime.now(timezone.utc)
    schedule = ScanSchedule(
        project_id=project.id,
        name="Future",
        scan_type="http",
        frequency="daily",
        time_of_day="00:00",
        timezone="UTC",
        is_enabled=True,
        next_run_at=now + timedelta(days=1),
    )
    db.add(schedule)
    db.commit()

    results = run_scheduler_once(now)
    assert results == []
    db.expire_all()
    assert db.execute(select(HttpCheckRun)).scalars().all() == []
