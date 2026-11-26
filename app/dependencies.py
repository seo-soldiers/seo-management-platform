"""Shared FastAPI dependencies."""

from __future__ import annotations

import json

from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from .auth import ADMIN, load_session_user, validate_csrf
from .database import get_db
from .models import User

SAFE_METHODS = {"GET", "HEAD", "OPTIONS", "TRACE"}


async def require_csrf(request: Request) -> None:
    """Validate CSRF for state-changing requests.

    Accepts the token from X-CSRF-Token (APIs/JavaScript) or a form field
    (normal HTML forms). FastAPI caches the parsed form/body for the route.
    """
    if request.method in SAFE_METHODS:
        return
    token = request.headers.get("x-csrf-token")
    if not token:
        content_type = request.headers.get("content-type", "")
        try:
            if "application/json" in content_type:
                body = await request.body()
                if body:
                    payload = json.loads(body)
                    if isinstance(payload, dict):
                        token = payload.get("csrf_token")
            elif "form" in content_type:
                form = await request.form()
                token = form.get("csrf_token")
        except Exception:  # noqa: BLE001 - invalid body -> CSRF failure
            token = None
    if not validate_csrf(request, str(token) if token else None):
        if request.url.path.startswith("/api") or request.headers.get(
            "accept", ""
        ).startswith("application/json"):
            raise HTTPException(status_code=403, detail="CSRF validation failed")
        raise HTTPException(
            status_code=403,
            detail=(
                "Security check failed (CSRF token missing or invalid). "
                "Reload the page and try again."
            ),
        )


def is_htmx(request: Request) -> bool:
    return request.headers.get("hx-request") == "true"


def current_user(
    request: Request, db: Session = Depends(get_db)
) -> User:
    """Load and validate the signed-in account for this request."""
    user = getattr(request.state, "user", None)
    if isinstance(user, User):
        return user
    user = load_session_user(db, request)
    if user is None:
        request.session.clear()
        raise HTTPException(status_code=401, detail="Authentication required")
    request.state.user = user
    return user


def admin_user(user: User = Depends(current_user)) -> User:
    if user.role != ADMIN:
        raise HTTPException(status_code=403, detail="Administrator access required")
    return user


def is_admin(request: Request) -> bool:
    return request.session.get("role") == ADMIN
