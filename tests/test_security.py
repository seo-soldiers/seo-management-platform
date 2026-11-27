"""SSRF protection, URL normalization, matching and cross-origin checks."""

from __future__ import annotations

import asyncio

import pytest

from app.config import get_settings
from app.security import SSRFBlockedError, resolve_and_validate, safe_fetch
from app.url_utils import (
    URLValidationError,
    anchor_match,
    destination_match,
    normalize_url,
)
from tests.conftest import extract_csrf

SETTINGS = get_settings()


def test_localhost_and_private_targets_are_blocked():
    for url in [
        "http://localhost/",
        "http://127.0.0.1:8000/admin",
        "http://[::1]/",
        "http://169.254.169.254/latest/meta-data/",
        "http://metadata.google.internal/",
    ]:
        with pytest.raises(SSRFBlockedError):
            asyncio.run(resolve_and_validate(url, SETTINGS))


def test_private_networks_can_be_allowed_explicitly():
    _normalized, addresses = asyncio.run(
        resolve_and_validate("http://127.0.0.1:8000/", SETTINGS, allow_private=True)
    )
    assert "127.0.0.1" in addresses


def test_safe_fetch_reports_ssrf_without_status():
    result = asyncio.run(safe_fetch("http://127.0.0.1:9/", settings=SETTINGS))
    assert result.status_code is None
    assert result.error_category == "ssrf_blocked"


def test_query_strings_are_preserved_and_fragments_dropped():
    normalized = normalize_url("HTTPS://Example.COM:443/Page/?a=1&b=two%20words#section")
    assert normalized == "https://example.com/Page/?a=1&b=two%20words"


def test_invalid_schemes_and_embedded_credentials_are_rejected():
    with pytest.raises(URLValidationError):
        normalize_url("ftp://example.com/file")
    with pytest.raises(URLValidationError):
        normalize_url("javascript:alert(1)")
    with pytest.raises(URLValidationError):
        normalize_url("https://user:pass@example.com/path")


def test_destination_match_rejects_query_mismatch():
    exact = destination_match(
        "https://example.com/page?a=1", "https://example.com/page?a=1"
    )
    assert exact.matched is True

    query_diff = destination_match(
        "https://example.com/page?a=2", "https://example.com/page?a=1"
    )
    assert query_diff.matched is False
    assert query_diff.method == "query_mismatch"

    www = destination_match(
        "https://www.example.com/page/", "https://example.com/page"
    )
    assert www.matched is True
    assert "www_variant" in www.method


def test_anchor_matching_modes():
    assert anchor_match("Example Keyword", "example keyword", "relaxed")[0] is True
    assert anchor_match("Example Keyword", "example keyword", "strict")[0] is False
    assert anchor_match("", None, "strict")[0] is True


def test_anchor_contains_mode_matches_keyword_inside_anchor():
    matched, method = anchor_match("Best Example Keyword Guide", "example keyword", "contains")
    assert matched is True
    assert method == "keyword_in_anchor"
    # Case-insensitive, whitespace-normalised substring match.
    assert anchor_match("  BEST   example KEYWORD  guide ", "example keyword", "contains")[0] is True
    # A keyword that is not present must not match.
    assert anchor_match("Unrelated anchor text", "example keyword", "contains")[0] is False
    # Contains mode does not override a blank actual anchor.
    assert anchor_match("", "example keyword", "contains")[0] is False
    # Strict and relaxed modes remain exact-match only.
    assert anchor_match("Best Example Keyword Guide", "example keyword", "relaxed")[0] is False


def test_cross_origin_state_change_is_blocked(auth_client):
    token = extract_csrf(auth_client.get("/dashboard").text)
    response = auth_client.post(
        "/schedules/run-due",
        data={"csrf_token": token},
        headers={"Origin": "https://evil.example"},
        follow_redirects=False,
    )
    assert response.status_code == 403


def test_missing_csrf_token_blocks_form_post(auth_client):
    response = auth_client.post(
        "/settings/cleanup-login-attempts",
        data={"days": "30"},
        follow_redirects=False,
    )
    assert response.status_code == 403


def test_search_suggestions_do_not_leak_trash_to_publishers(publisher_client, db):
    from app.database import utcnow
    from app.models import Project

    project = Project(
        name="Secret Trash Project",
        slug="secret-trash-project",
        website_url="https://secret.example",
    )
    project.deleted_at = utcnow()
    db.add(project)
    db.commit()

    response = publisher_client.get("/search/suggestions?scope=/trash&q=secret")
    assert response.status_code == 200
    assert response.json()["items"] == []


def test_search_suggestions_do_not_leak_crawl_data_to_publishers(publisher_client, db):
    from app.models import CrawlPage, CrawlRun

    run = CrawlRun(start_url="https://secret.example/", status="completed")
    db.add(run)
    db.commit()
    db.refresh(run)
    db.add(CrawlPage(run_id=run.id, url="https://secret.example/private-page"))
    db.commit()

    response = publisher_client.get("/search/suggestions?scope=/crawler&q=secret")
    assert response.status_code == 200
    assert response.json()["items"] == []
