"""Login and logout routes for individual accounts."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..auth import (
    authenticate_user,
    clear_session,
    dummy_password_check,
    establish_session,
    get_client_ip,
    is_authenticated,
    login_rate_limit,
    record_login_attempt,
    simulated_failure_delay,
)
from ..config import get_settings
from ..database import get_db
from ..models import User
from ..templating import flash, render
from ..url_utils import safe_next_path

router = APIRouter()


def _users_exist(db: Session) -> bool:
    return bool(db.execute(select(func.count()).select_from(User)).scalar_one())


@router.get("/login")
def login_page(request: Request, next: str = "", db: Session = Depends(get_db)):
    authenticated, _ = is_authenticated(request)
    if authenticated:
        return RedirectResponse(safe_next_path(next), status_code=303)
    response = render(
        request,
        "login.html",
        {
            "configured": _users_exist(db),
            "next": safe_next_path(next, ""),
            "error": None,
        },
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@router.post("/login")
async def login_submit(
    request: Request,
    db: Session = Depends(get_db),
    username: str = Form(""),
    password: str = Form(""),
    next: str = Form(""),
):
    settings = get_settings()
    ip = get_client_ip(request)
    if not _users_exist(db):
        response = render(
            request,
            "login.html",
            {
                "configured": False,
                "next": safe_next_path(next, ""),
                "error": "No accounts exist yet. Ask the administrator to create one.",
            },
        )
        response.headers["Cache-Control"] = "no-store"
        return response

    locked, retry_after, failures = login_rate_limit(db, ip)
    if locked:
        response = render(
            request,
            "login.html",
            {
                "configured": True,
                "next": safe_next_path(next, ""),
                "error": (
                    "Too many failed attempts. Temporary lockout is active. "
                    f"Try again in {max(1, retry_after // 60)} minute(s)."
                ),
            },
        )
        response.status_code = 429
        response.headers["Retry-After"] = str(max(1, retry_after))
        response.headers["Cache-Control"] = "no-store"
        return response

    clean_username = username.strip()
    user = await asyncio.to_thread(
        authenticate_user, db, clean_username, password
    )
    if user is None:
        await asyncio.to_thread(dummy_password_check)
        record_login_attempt(db, ip, clean_username, False)
        await simulated_failure_delay(failures + 1)
        newly_locked = failures + 1 >= settings.login_max_attempts
        response = render(
            request,
            "login.html",
            {
                "configured": True,
                "next": safe_next_path(next, ""),
                "error": (
                    "Invalid username or password."
                    if not newly_locked
                    else "Too many failed attempts. Temporary lockout is active."
                ),
            },
        )
        response.status_code = 429 if newly_locked else 401
        if newly_locked:
            response.headers["Retry-After"] = str(settings.login_lockout_minutes * 60)
        response.headers["Cache-Control"] = "no-store"
        return response

    record_login_attempt(db, ip, clean_username, True)
    establish_session(request, user)
    flash(request, f"Signed in as {user.display_name or user.username}.", "success")
    return RedirectResponse(safe_next_path(next), status_code=303)


@router.post("/logout")
def logout(request: Request):
    clear_session(request)
    flash(request, "You have been signed out.", "success")
    return RedirectResponse("/login", status_code=303)
