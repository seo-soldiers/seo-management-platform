"""Deployment-readiness checks: health, limits, archive guards, config."""

from __future__ import annotations

import types
import zipfile

import pytest

from app.config import Settings
from app.importer import check_xlsx_archive
from app.ratelimit import RateLimiter, _bucket_for
from app.scheduler import _acquire_tick_lock
from app.search import candidate_terms


def test_healthz_does_not_disclose_environment_or_version(client):
    response = client.get("/healthz")
    assert response.status_code == 200
    payload = response.json()
    assert payload == {"status": "ok"}


def test_rate_limiter_blocks_after_limit():
    limiter = RateLimiter()
    settings = types.SimpleNamespace(rate_limit_window_seconds=60, redis_url="")

    for _ in range(3):
        allowed, retry = limiter.hit(settings, "203.0.113.5", "search", 3)
        assert allowed is True
        assert retry == 0

    allowed, retry = limiter.hit(settings, "203.0.113.5", "search", 3)
    assert allowed is False
    assert retry >= 1

    # A different client has its own bucket.
    allowed, _ = limiter.hit(settings, "198.51.100.9", "search", 3)
    assert allowed is True

    limiter.reset()
    allowed, _ = limiter.hit(settings, "203.0.113.5", "search", 3)
    assert allowed is True


def test_rate_limit_buckets():
    assert _bucket_for("/search/suggestions", "GET") == "search"
    assert _bucket_for("/crawler/runs/1/export/docx", "GET") == "exports"
    assert _bucket_for("/reports/download", "GET") == "exports"
    assert _bucket_for("/payments/export.csv", "GET") == "exports"
    assert _bucket_for("/pages/export.xlsx", "POST") == "exports"
    assert _bucket_for("/crawler", "POST") == "start"
    assert _bucket_for("/crawler/start", "POST") == "start"
    assert _bucket_for("/http-checker/start", "POST") == "start"
    assert _bucket_for("/projects/1/scan", "POST") == "start"
    assert _bucket_for("/dashboard", "GET") == "general"


def _bomb_like_workbook(path, size_bytes):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("xl/workbook.xml", "<workbook/>")
        zf.writestr("xl/worksheets/sheet1.xml", b"0" * size_bytes)


def test_xlsx_zip_bomb_is_rejected(tmp_path):
    path = tmp_path / "bomb.xlsx"
    _bomb_like_workbook(path, 2 * 1024 * 1024)

    problem = check_xlsx_archive(path, max_uncompressed=1024 * 1024, max_ratio=1000)
    assert problem is not None
    assert "expands to more than" in problem


def test_suspicious_xlsx_compression_ratio_is_rejected(tmp_path):
    path = tmp_path / "ratio.xlsx"
    _bomb_like_workbook(path, 6 * 1024 * 1024)

    problem = check_xlsx_archive(path, max_uncompressed=50 * 1024 * 1024, max_ratio=5)
    assert problem is not None
    assert "compression ratio" in problem


def test_normal_xlsx_is_accepted(tmp_path):
    path = tmp_path / "normal.xlsx"
    _bomb_like_workbook(path, 1024)

    assert check_xlsx_archive(path) is None


def test_scheduler_lock_is_noop_outside_rq():
    settings = types.SimpleNamespace(job_mode="inline", redis_url="")
    assert _acquire_tick_lock(settings) is True


def test_candidate_terms_expand_plurals_and_synonyms():
    terms = candidate_terms("backlinks")
    assert "backlinks" in terms
    assert "backlink" in terms
    assert len(terms) == len(set(terms))


def test_production_rejects_wildcard_hosts_and_http_base_url():
    with pytest.raises(ValueError) as excinfo:
        Settings(
            app_env="production",
            secret_key="x" * 48,
            app_login_username="team",
            app_login_password_hash="$argon2id$v=19$m=1,t=1,p=1$c2FsdA$aGFzaA",
            cookie_secure=True,
            database_url="postgresql+psycopg://user:pass@db:5432/app",
            redis_url="redis://redis:6379/0",
            job_mode="rq",
            allowed_hosts="*",
            app_base_url="https://app.example.com",
        )
    message = str(excinfo.value)
    assert "ALLOWED_HOSTS" in message
    assert "APP_BASE_URL" not in message


def test_production_rejects_http_base_url():
    with pytest.raises(ValueError) as excinfo:
        Settings(
            app_env="production",
            secret_key="x" * 48,
            app_login_username="team",
            app_login_password_hash="$argon2id$v=19$m=1,t=1,p=1$c2FsdA$aGFzaA",
            cookie_secure=True,
            database_url="postgresql+psycopg://user:pass@db:5432/app",
            redis_url="redis://redis:6379/0",
            job_mode="rq",
            allowed_hosts="app.example.com",
            app_base_url="http://app.example.com",
        )
    assert "APP_BASE_URL must be an https" in str(excinfo.value)
