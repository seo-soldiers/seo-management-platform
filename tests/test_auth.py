"""Authentication, session and CSRF tests."""

from __future__ import annotations

from app.models import LoginAttempt
from tests.conftest import TEST_PASSWORD, extract_csrf, login


def test_dashboard_requires_login(client):
    response = client.get("/dashboard", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"].startswith("/login")
    assert "next=%2Fdashboard" in response.headers["location"] or "next=/dashboard" in response.headers["location"]


def test_login_page_sets_csrf_and_security_headers(client):
    response = client.get("/login")
    assert response.status_code == 200
    assert 'name="csrf_token"' in response.text
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["x-content-type-options"] == "nosniff"


def test_login_without_csrf_is_rejected(client):
    response = client.post(
        "/login",
        data={"username": "team", "password": TEST_PASSWORD},
        follow_redirects=False,
    )
    assert response.status_code == 403


def test_valid_login_creates_session_and_allows_dashboard(client):
    response = login(client)
    assert response.status_code == 303
    assert response.headers["location"].endswith("/dashboard")

    dashboard = client.get("/dashboard")
    assert dashboard.status_code == 200
    assert "Sign in" not in dashboard.text
    assert "Backlinks Checker" in dashboard.text

    cookie = response.headers.get("set-cookie", "").lower()
    assert "httponly" in cookie
    assert "samesite=lax" in cookie


def test_invalid_login_is_rejected_and_recorded(client, db):
    response = login(client, password="wrong-password")
    assert response.status_code == 401
    assert "Invalid username or password" in response.text

    attempts = db.query(LoginAttempt).all()
    assert len(attempts) == 1
    assert attempts[0].success is False
    assert attempts[0].username == "team"


def test_unknown_username_is_rejected(client):
    response = login(client, username="not-the-team")
    assert response.status_code == 401
    assert "Invalid username or password" in response.text


def test_logout_requires_csrf_and_clears_session(auth_client):
    no_token = auth_client.post("/logout", follow_redirects=False)
    assert no_token.status_code == 403

    token = extract_csrf(auth_client.get("/dashboard").text)
    response = auth_client.post(
        "/logout", data={"csrf_token": token}, follow_redirects=False
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/login"

    after = auth_client.get("/dashboard", follow_redirects=False)
    assert after.status_code == 303


def test_open_redirect_is_blocked(client):
    page = client.get("/login?next=https://evil.example/phish")
    token = extract_csrf(page.text)
    response = client.post(
        "/login",
        data={
            "username": "team",
            "password": TEST_PASSWORD,
            "next": "https://evil.example/phish",
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"].startswith("/")
    assert "evil.example" not in response.headers["location"]


def test_session_cookie_rejects_tampering(client):
    assert login(client).status_code == 303
    client.cookies.set("blc_session", "tampered-value")
    response = client.get("/dashboard", follow_redirects=False)
    assert response.status_code == 303
