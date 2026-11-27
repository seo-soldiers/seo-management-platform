"""On-demand recrawls: project crawl, selected pages, import batches, schedules."""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select

import app.jobs
import app.scheduler

from app.database import utcnow
from app.models import (
    BacklinkCheckRun,
    CrawlRun,
    HttpCheckRun,
    ImportBatch,
    ScanSchedule,
    TargetPage,
)
from tests.conftest import extract_csrf


def _crawl_launcher(monkeypatch, module) -> list[tuple[int, object]]:
    calls: list[tuple[int, object]] = []

    def fake_launch(run_id: int, options):
        calls.append((run_id, options))
        return "test-job"

    monkeypatch.setattr(module, "launch_crawl_run", fake_launch)
    return calls


def _pages(db, project, urls: list[str]) -> list[TargetPage]:
    rows = [
        TargetPage(
            project_id=project.id,
            url=url,
            original_url=url,
            page_label=url.rsplit("/", 1)[-1],
        )
        for url in urls
    ]
    db.add_all(rows)
    db.commit()
    return rows


def test_selected_pages_recrawl_uses_their_urls_only(
    auth_client, db, project, monkeypatch
):
    calls = _crawl_launcher(monkeypatch, app.jobs)
    pages = _pages(
        db,
        project,
        ["https://example.com/one", "https://example.com/two", "https://example.com/gone"],
    )
    pages[2].deleted_at = utcnow()
    db.commit()
    live = pages[:2]

    token = extract_csrf(auth_client.get("/pages").text)
    response = auth_client.post(
        "/pages/recrawl",
        data={"csrf_token": token, "page_ids": [str(p.id) for p in pages]},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert response.headers["location"].startswith("/crawler/runs/")
    run_id = int(response.headers["location"].rstrip("/").rsplit("/", 1)[-1])
    db.expire_all()
    run = db.get(CrawlRun, run_id)
    assert run is not None
    assert run.project_id == project.id
    assert sorted(run.seed_urls) == sorted(p.url for p in live)
    assert run.max_depth == 0
    assert run.use_sitemap is False
    assert "page(s)" in run.label

    assert len(calls) == 1
    queued_run_id, options = calls[0]
    assert queued_run_id == run_id
    assert sorted(options.seed_urls) == sorted(p.url for p in live)
    assert options.max_depth == 0
    assert options.use_sitemap is False
    assert "example.com" in options.allowed_hosts


def test_selected_pages_recrawl_requires_a_selection(auth_client, db, project):
    token = extract_csrf(auth_client.get("/pages").text)
    response = auth_client.post(
        "/pages/recrawl",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/pages"
    db.expire_all()
    assert db.execute(select(CrawlRun)).scalars().all() == []


def test_import_batch_recrawl_targets_its_pages(auth_client, db, project, monkeypatch):
    calls = _crawl_launcher(monkeypatch, app.jobs)
    pages = _pages(db, project, ["https://example.com/a", "https://example.com/b"])
    batch = ImportBatch(
        project_id=project.id,
        kind="pages",
        file_name="pages.csv",
        file_type="csv",
        status="completed",
        total_rows=2,
        imported_rows=2,
    )
    db.add(batch)
    db.commit()
    for page in pages:
        page.import_batch_id = batch.id
    db.commit()

    token = extract_csrf(auth_client.get("/imports").text)
    response = auth_client.post(
        "/imports/recrawl",
        data={"csrf_token": token, "batch_ids": [str(batch.id)]},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert response.headers["location"].startswith("/crawler/runs/")
    run_id = int(response.headers["location"].rstrip("/").rsplit("/", 1)[-1])
    db.expire_all()
    run = db.get(CrawlRun, run_id)
    assert sorted(run.seed_urls) == ["https://example.com/a", "https://example.com/b"]
    assert "Batch recrawl" in run.label
    assert len(calls) == 1


def test_import_batch_recrawl_without_pages_is_rejected(
    auth_client, db, project, monkeypatch
):
    calls = _crawl_launcher(monkeypatch, app.jobs)
    batch = ImportBatch(
        project_id=project.id,
        kind="backlinks",
        file_name="backlinks.csv",
        file_type="csv",
        status="completed",
        total_rows=1,
    )
    db.add(batch)
    db.commit()

    token = extract_csrf(auth_client.get("/imports").text)
    response = auth_client.post(
        "/imports/recrawl",
        data={"csrf_token": token, "batch_ids": [str(batch.id)]},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/imports"
    db.expire_all()
    assert db.execute(select(CrawlRun)).scalars().all() == []
    assert calls == []


def test_project_crawl_button_starts_a_site_crawl(
    auth_client, db, project, monkeypatch
):
    calls = _crawl_launcher(monkeypatch, app.jobs)
    token = extract_csrf(auth_client.get(f"/projects/{project.id}").text)
    response = auth_client.post(
        f"/projects/{project.id}/crawl",
        data={"csrf_token": token},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert response.headers["location"].startswith("/crawler/runs/")
    run_id = int(response.headers["location"].rstrip("/").rsplit("/", 1)[-1])
    db.expire_all()
    run = db.get(CrawlRun, run_id)
    assert run.project_id == project.id
    assert run.start_url == project.website_url
    assert run.seed_urls is None
    assert run.triggered_by == "team"
    assert len(calls) == 1

    # A second crawl is refused while the first is still pending.
    token = extract_csrf(auth_client.get(f"/projects/{project.id}").text)
    blocked = auth_client.post(
        f"/projects/{project.id}/crawl",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert blocked.status_code == 303
    assert blocked.headers["location"] == f"/projects/{project.id}"
    db.expire_all()
    assert len(db.execute(select(CrawlRun)).scalars().all()) == 1


def test_project_crawl_requires_a_website(auth_client, db, project, monkeypatch):
    calls = _crawl_launcher(monkeypatch, app.jobs)
    project.website_url = None
    db.commit()

    token = extract_csrf(auth_client.get(f"/projects/{project.id}").text)
    response = auth_client.post(
        f"/projects/{project.id}/crawl",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == f"/projects/{project.id}"
    db.expire_all()
    assert db.execute(select(CrawlRun)).scalars().all() == []
    assert calls == []


def test_schedule_run_now_starts_the_scan(auth_client, db, project, monkeypatch):
    calls = _crawl_launcher(monkeypatch, app.scheduler)
    schedule = ScanSchedule(
        project_id=project.id,
        name="Manual crawl",
        scan_type="crawl",
        frequency="manual",
        time_of_day="02:00",
        weekday=1,
        day_of_month=1,
        timezone="Asia/Kolkata",
        is_enabled=True,
    )
    db.add(schedule)
    db.commit()

    token = extract_csrf(auth_client.get("/schedules").text)
    response = auth_client.post(
        f"/schedules/{schedule.id}/run",
        data={"csrf_token": token},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert response.headers["location"].startswith("/crawler/runs/")
    run_id = int(response.headers["location"].rstrip("/").rsplit("/", 1)[-1])
    db.expire_all()
    run = db.get(CrawlRun, run_id)
    assert run.project_id == project.id
    assert run.start_url == project.website_url
    refreshed = db.get(ScanSchedule, schedule.id)
    assert refreshed.last_run_at is not None
    # Manual schedules do not get a next run time.
    assert refreshed.next_run_at is None
    assert len(calls) == 1

    # While that run is still pending, "Run now" must not launch another one.
    token = extract_csrf(auth_client.get("/schedules").text)
    blocked = auth_client.post(
        f"/schedules/{schedule.id}/run",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert blocked.status_code == 303
    assert blocked.headers["location"] == "/schedules"
    db.expire_all()
    assert len(db.execute(select(CrawlRun)).scalars().all()) == 1
    assert len(calls) == 1

    # Completing the run makes the button usable again, and a weekly schedule
    # gets its next run time recomputed.
    run = db.get(CrawlRun, run_id)
    run.status = "completed"
    refreshed.frequency = "weekly"
    refreshed.next_run_at = utcnow() - timedelta(days=1)
    db.commit()
    token = extract_csrf(auth_client.get("/schedules").text)
    again = auth_client.post(
        f"/schedules/{schedule.id}/run",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert again.status_code == 303
    assert again.headers["location"].startswith("/crawler/runs/")
    db.expire_all()
    assert len(db.execute(select(CrawlRun)).scalars().all()) == 2
    refreshed = db.get(ScanSchedule, schedule.id)
    assert refreshed.next_run_at is not None
    assert refreshed.next_run_at.replace(tzinfo=None) > utcnow().replace(tzinfo=None)


def test_schedule_run_now_covers_http_and_backlink_scans(
    auth_client, db, project, target, monkeypatch
):
    http_calls: list[int] = []
    backlink_calls: list[int] = []

    monkeypatch.setattr(
        app.scheduler, "launch_http_run", lambda run_id, items: http_calls.append(run_id) or "job"
    )
    monkeypatch.setattr(
        app.scheduler,
        "launch_backlink_run",
        lambda run_id, ids=None, **kwargs: backlink_calls.append(run_id) or "job",
    )

    http_schedule = ScanSchedule(
        project_id=project.id,
        name="Manual HTTP",
        scan_type="http",
        frequency="manual",
        is_enabled=True,
    )
    backlink_schedule = ScanSchedule(
        project_id=project.id,
        name="Manual backlinks",
        scan_type="backlink",
        frequency="manual",
        is_enabled=True,
    )
    db.add_all([http_schedule, backlink_schedule])
    db.commit()

    token = extract_csrf(auth_client.get("/schedules").text)
    http_response = auth_client.post(
        f"/schedules/{http_schedule.id}/run",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert http_response.status_code == 303
    assert http_response.headers["location"].startswith("/http-checker/runs/")
    http_run_id = int(http_response.headers["location"].rstrip("/").rsplit("/", 1)[-1])
    db.expire_all()
    http_run = db.get(HttpCheckRun, http_run_id)
    assert http_run.project_id == project.id
    assert http_run.total_urls == 1
    assert http_calls == [http_run_id]

    token = extract_csrf(auth_client.get("/schedules").text)
    backlink_response = auth_client.post(
        f"/schedules/{backlink_schedule.id}/run",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert backlink_response.status_code == 303
    assert backlink_response.headers["location"].startswith("/backlink-checker/runs/")
    backlink_run_id = int(
        backlink_response.headers["location"].rstrip("/").rsplit("/", 1)[-1]
    )
    db.expire_all()
    backlink_run = db.get(BacklinkCheckRun, backlink_run_id)
    assert backlink_run.project_id == project.id
    assert backlink_calls == [backlink_run_id]


