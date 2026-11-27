"""JSON polling API tests."""

from __future__ import annotations

from app.models import CrawlRun, HttpCheckRun


def test_api_requires_login(client):
    response = client.get("/api/summary", follow_redirects=False)
    assert response.status_code in {303, 401, 403}


def test_run_status_payload(auth_client, db):
    run = HttpCheckRun(status="running", total_urls=10, checked_count=4, success_count=3, redirect_count=1)
    db.add(run)
    db.commit()
    db.refresh(run)

    response = auth_client.get(f"/api/runs/http/{run.id}")
    assert response.status_code == 200
    payload = response.json()
    assert payload["kind"] == "http"
    assert payload["status"] == "running"
    assert payload["progress"] == 40

    missing = auth_client.get("/api/runs/http/99999")
    assert missing.status_code == 404

    unknown = auth_client.get("/api/runs/unknown/1")
    assert unknown.status_code == 404


def test_summary_endpoint(auth_client):
    response = auth_client.get("/api/summary")
    assert response.status_code == 200
    payload = response.json()
    assert "summary" in payload
    assert "recent_runs" in payload


def test_crawl_payload_reports_a_finalising_phase(auth_client, db):
    run = CrawlRun(
        start_url="https://example.com/",
        status="running",
        max_pages=250,
        crawled_count=250,
        total_pages=250,
    )
    db.add(run)
    db.commit()
    db.refresh(run)

    payload = auth_client.get(f"/api/runs/crawl/{run.id}").json()
    assert payload["phase"] == "finalising"
    assert payload["progress"] == 100
    assert payload["max_pages"] == 250

    run.crawled_count = 120
    run.total_pages = 400
    db.commit()
    payload = auth_client.get(f"/api/runs/crawl/{run.id}").json()
    assert "phase" not in payload
    assert payload["progress"] == 30
