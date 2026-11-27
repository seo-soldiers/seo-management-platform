"""Per-user authentication, sessions, CSRF and login throttling.

Accounts live in the ``users`` table with an ``admin`` or ``user`` role. The
environment credential (``APP_LOGIN_USERNAME`` / ``APP_LOGIN_PASSWORD_HASH``) is
only used to bootstrap the first administrator when the table is empty.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import secrets
import time
from datetime import datetime, timedelta, timezone

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from fastapi import Request
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from .config import get_settings
from .database import utcnow
from .models import LoginAttempt, User

_hasher = PasswordHasher(
    time_cost=3,
    memory_cost=65536,
    parallelism=2,
    hash_len=32,
    salt_len=16,
)
DUMMY_HASH = _hasher.hash("not-a-real-password")

ADMIN = "admin"
USER = "user"
ROLES = {ADMIN, USER}


def hash_password(password: str) -> str:
    if not password:
        raise ValueError("Password must not be empty")
    return _hasher.hash(password)


def verify_hash(stored: str, password: str) -> bool:
    if not stored:
        return False
    try:
        return _hasher.verify(stored, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def authenticate_user(db: Session, username: str, password: str) -> User | None:
    username = (username or "").strip().lower()
    if not username:
        return None
    user = db.execute(
        select(User).where(func.lower(User.username) == username)
    ).scalars().first()
    if user is None or not user.is_active:
        return None
    if not verify_hash(user.password_hash, password):
        return None
    user.last_login_at = utcnow()
    db.commit()
    return user


def create_user(
    db: Session,
    *,
    username: str,
    password: str,
    role: str = USER,
    display_name: str | None = None,
) -> User:
    username = (username or "").strip().lower()
    if not username:
        raise ValueError("Username is required")
    if role not in ROLES:
        raise ValueError("Role must be 'admin' or 'user'")
    exists = db.execute(
        select(User).where(func.lower(User.username) == username)
    ).scalars().first()
    if exists is not None:
        raise ValueError(f"Username {username!r} already exists")
    if len(password or "") < 8:
        raise ValueError("Password must be at least 8 characters")
    user = User(
        username=username,
        display_name=(display_name or "").strip() or None,
        role=role,
        password_hash=hash_password(password),
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def bootstrap_admin(db: Session) -> User | None:
    """Create the first admin from the environment credential, once."""
    existing = db.execute(select(func.count()).select_from(User)).scalar_one()
    if existing:
        return None
    settings = get_settings()
    if not (
        settings.app_login_username
        and settings.app_login_password_hash.startswith("$argon2id$")
    ):
        return None
    user = User(
        username=settings.app_login_username.strip().lower() or "admin",
        display_name="Administrator",
        role=ADMIN,
        password_hash=settings.app_login_password_hash,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def session_fingerprint(user: User) -> str:
    material = f"{user.id}\0{user.username}\0{user.password_hash}\0{user.role}".encode()
    return hashlib.sha256(material).hexdigest()[:24]


def get_client_ip(request: Request) -> str:
    settings = get_settings()
    if settings.trust_proxy_headers:
        forwarded = request.headers.get("x-forwarded-for")
        if forwarded:
            return forwarded.split(",", 1)[0].strip()[:64]
    if request.client and request.client.host:
        return request.client.host[:64]
    return "unknown"


def now_ts() -> int:
    return int(time.time())


def is_authenticated(request: Request) -> tuple[bool, str]:
    settings = get_settings()
    session = request.session
    if not session.get("authenticated") or not session.get("user_id"):
        return False, "unauthenticated"
    try:
        auth_at = int(session.get("auth_at", 0))
        last_seen = int(session.get("last_seen", 0))
    except (TypeError, ValueError):
        return False, "invalid_session"
    now = now_ts()
    if not auth_at or now - auth_at > settings.session_max_age_seconds:
        return False, "expired"
    if not last_seen or now - last_seen > settings.session_idle_timeout_seconds:
        return False, "idle_expired"
    return True, "ok"


def session_user_id(request: Request) -> int | None:
    try:
        return int(request.session.get("user_id"))
    except (TypeError, ValueError):
        return None


def load_session_user(db: Session, request: Request) -> User | None:
    """Validate the signed session against the live account."""
    user_id = session_user_id(request)
    if not user_id:
        return None
    user = db.get(User, user_id)
    if user is None or not user.is_active:
        return None
    if not hmac.compare_digest(
        str(request.session.get("fingerprint", "")), session_fingerprint(user)
    ):
        return None
    return user


def touch_session(request: Request) -> None:
    session = request.session
    now = now_ts()
    try:
        last_seen = int(session.get("last_seen", 0))
    except (TypeError, ValueError):
        last_seen = 0
    if now - last_seen >= 60:
        session["last_seen"] = now


def establish_session(request: Request, user: User) -> None:
    """Rotate the session to prevent fixation and store the auth stamp."""
    request.session.clear()
    now = now_ts()
    request.session.update(
        {
            "authenticated": True,
            "user_id": user.id,
            "username": user.username,
            "role": user.role,
            "display_name": user.display_name or user.username,
            "auth_at": now,
            "last_seen": now,
            "csrf_token": secrets.token_urlsafe(32),
            "fingerprint": session_fingerprint(user),
        }
    )


def clear_session(request: Request) -> None:
    request.session.clear()


def csrf_token(request: Request) -> str:
    token = request.session.get("csrf_token")
    if not token:
        token = secrets.token_urlsafe(32)
        request.session["csrf_token"] = token
    return str(token)


def validate_csrf(request: Request, submitted: str | None) -> bool:
    expected = request.session.get("csrf_token")
    if not expected or not submitted:
        return False
    return hmac.compare_digest(str(expected), str(submitted))


def _last_success_time(db: Session, ip: str) -> datetime | None:
    return db.execute(
        select(LoginAttempt.attempted_at)
        .where(LoginAttempt.ip_address == ip, LoginAttempt.success.is_(True))
        .order_by(LoginAttempt.attempted_at.desc())
        .limit(1)
    ).scalar_one_or_none()


def login_rate_limit(db: Session, ip: str) -> tuple[bool, int, int]:
    """Return (locked, retry_after_seconds, recent_failure_count)."""
    settings = get_settings()
    cutoff = utcnow() - timedelta(minutes=settings.login_window_minutes)
    last_success = _last_success_time(db, ip)
    stmt = select(func.count()).select_from(LoginAttempt).where(
        LoginAttempt.ip_address == ip,
        LoginAttempt.success.is_(False),
        LoginAttempt.attempted_at >= cutoff,
    )
    if last_success is not None:
        stmt = stmt.where(LoginAttempt.attempted_at > last_success)
    failures = int(db.execute(stmt).scalar_one() or 0)
    if failures < settings.login_max_attempts:
        return False, 0, failures
    last_failure = db.execute(
        select(LoginAttempt.attempted_at)
        .where(
            LoginAttempt.ip_address == ip,
            LoginAttempt.success.is_(False),
        )
        .order_by(LoginAttempt.attempted_at.desc())
        .limit(1)
    ).scalar_one_or_none()
    if last_failure is None:
        return True, settings.login_lockout_minutes * 60, failures
    if last_failure.tzinfo is None:
        last_failure = last_failure.replace(tzinfo=timezone.utc)
    unlock_at = last_failure + timedelta(minutes=settings.login_lockout_minutes)
    remaining = int((unlock_at - utcnow()).total_seconds())
    if remaining <= 0:
        return False, 0, failures
    return True, remaining, failures


def record_login_attempt(db: Session, ip: str, username: str, success: bool) -> None:
    db.add(
        LoginAttempt(
            ip_address=ip,
            username=(username or "")[:200],
            success=success,
            attempted_at=utcnow(),
        )
    )
    db.commit()


def cleanup_old_login_attempts(db: Session, days: int = 30) -> int:
    cutoff = utcnow() - timedelta(days=days)
    result = db.execute(delete(LoginAttempt).where(LoginAttempt.attempted_at < cutoff))
    db.commit()
    return result.rowcount or 0


async def simulated_failure_delay(failures: int) -> None:
    """Increasing delay after repeated failures, capped by configuration."""
    settings = get_settings()
    delay = min(settings.login_max_delay_seconds, 0.15 * (2 ** max(0, failures)))
    if delay > 0:
        await asyncio.sleep(delay)


def dummy_password_check() -> None:
    """Equalize timing when the username is wrong."""
    try:
        _hasher.verify(DUMMY_HASH, "wrong-password")
    except Exception:  # noqa: BLE001
        pass
