"""Shared pytest fixtures.

The environment is configured before any application module is imported so the
cached Settings object and the global SQLAlchemy engine point at a throwaway
SQLite database.
"""

from __future__ import annotations

import os
import re
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_TMP = Path(tempfile.mkdtemp(prefix="blc-tests-"))
_DB_PATH = _TMP / "test.db"

os.environ.update(
    {
        "APP_ENV": "test",
        "APP_BASE_URL": "http://testserver",
        "SECRET_KEY": "test-secret-key-that-is-at-least-32-characters-long",
        "APP_LOGIN_USERNAME": "team",
        "DATABASE_URL": f"sqlite:///{_DB_PATH.as_posix()}",
        "JOB_MODE": "sync",
        "LOGIN_MAX_DELAY_SECONDS": "0",
        "LOGIN_MAX_ATTEMPTS": "50",
        "HTTP_PER_HOST_DELAY_SECONDS": "0",
        "HTTP_MAX_CONCURRENCY": "2",
        "HTTP_TIMEOUT_SECONDS": "5",
        "UPLOAD_DIR": str(_TMP / "uploads"),
        "EXPORT_DIR": str(_TMP / "exports"),
        "ALLOWED_HOSTS": "*",
        "COOKIE_SECURE": "false",
        "SSRF_ALLOW_PRIVATE_NETWORKS": "false",
        "LOG_LEVEL": "WARNING",
    }
)

# Argon2 with deliberately small parameters: these tests verify behaviour, not
# the production work factor.
from argon2 import PasswordHasher  # noqa: E402

TEST_PASSWORD = "correct-horse-battery-staple"
_TEST_HASHER = PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1)
os.environ["APP_LOGIN_PASSWORD_HASH"] = _TEST_HASHER.hash(TEST_PASSWORD)

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import select  # noqa: E402

from app.auth import create_user  # noqa: E402
from app.database import Base, SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Project, TargetPage  # noqa: E402


@pytest.fixture(autouse=True)
def clean_database():
    """Give every test a fresh schema."""
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    yield
    Base.metadata.drop_all(bind=engine)


@pytest.fixture(autouse=True)
def accounts(clean_database):
    """Seed one administrator and one publisher for every test."""
    with SessionLocal() as session:
        admin = create_user(
            session,
            username="team",
            password=TEST_PASSWORD,
            role="admin",
            display_name="Administrator",
        )
        publisher = create_user(
            session,
            username="publisher",
            password=TEST_PASSWORD,
            role="user",
            display_name="Publisher",
        )
        return {"admin": admin.id, "publisher": publisher.id}


@pytest.fixture
def client(accounts) -> TestClient:
    with TestClient(app) as test_client:
        yield test_client


def extract_csrf(html: str) -> str:
    match = re.search(r'name="csrf_token" value="([^"]+)"', html)
    assert match, "CSRF token not found in page"
    return match.group(1)


def login(client: TestClient, username: str = "team", password: str = TEST_PASSWORD):
    page = client.get("/login")
    assert page.status_code == 200
    token = extract_csrf(page.text)
    return client.post(
        "/login",
        data={
            "username": username,
            "password": password,
            "next": "/dashboard",
            "csrf_token": token,
        },
        follow_redirects=False,
    )


@pytest.fixture
def auth_client(client: TestClient) -> TestClient:
    response = login(client)
    assert response.status_code == 303, response.text[:500]
    return client


@pytest.fixture
def publisher_client(accounts) -> TestClient:
    with TestClient(app) as test_client:
        response = login(test_client, username="publisher")
        assert response.status_code == 303, response.text[:500]
        yield test_client


@pytest.fixture
def db():
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def project(db):
    item = Project(name="Example Project", slug="example-project", website_url="https://example.com")
    db.add(item)
    db.commit()
    db.refresh(item)
    return item


@pytest.fixture
def target(project, db):
    item = TargetPage(
        project_id=project.id,
        url="https://example.com/target-page?utm_source=test",
        original_url="https://example.com/target-page?utm_source=test",
        page_label="Target page",
        primary_keyword="example keyword",
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    return item


__all__ = [
    "TEST_PASSWORD",
    "accounts",
    "app",
    "clean_database",
    "client",
    "db",
    "extract_csrf",
    "login",
    "project",
    "publisher_client",
    "select",
    "target",
]
