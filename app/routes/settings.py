"""Application settings / diagnostics page (never exposes secrets)."""

from __future__ import annotations

import secrets

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from .. import gsc
from ..auth import cleanup_old_login_attempts
from ..config import get_settings
from ..database import get_db, healthcheck, utcnow
from ..dependencies import admin_user
from ..models import (
    BacklinkPlacement,
    CrawlRun,
    HttpCheckRun,
    ImportBatch,
    LoginAttempt,
    Project,
    RolePermission,
    ScanSchedule,
    TargetPage,
    User,
)
from ..permissions import PERMISSION_CATALOG, role_permissions
from ..templating import render
from ._helpers import flash_error, flash_success, record_audit, truthy

router = APIRouter()


def _mask(value: str | None) -> str:
    if not value:
        return "not set"
    if len(value) <= 6:
        return "set"
    return value[:3] + "…" + value[-2:]


@router.get("/settings")
def settings_page(request: Request, db: Session = Depends(get_db)):
    settings = get_settings()
    counts = {
        "projects": db.execute(select(func.count()).select_from(Project)).scalar_one(),
        "targets": db.execute(select(func.count()).select_from(TargetPage)).scalar_one(),
        "placements": db.execute(
            select(func.count()).select_from(BacklinkPlacement)
        ).scalar_one(),
        "http_runs": db.execute(
            select(func.count()).select_from(HttpCheckRun)
        ).scalar_one(),
        "crawl_runs": db.execute(select(func.count()).select_from(CrawlRun)).scalar_one(),
        "schedules": db.execute(
            select(func.count()).select_from(ScanSchedule)
        ).scalar_one(),
        "imports": db.execute(
            select(func.count()).select_from(ImportBatch)
        ).scalar_one(),
        "login_attempts": db.execute(
            select(func.count()).select_from(LoginAttempt)
        ).scalar_one(),
    }
    config = {
        "Environment": settings.app_env,
        "Database": "SQLite (development)"
        if settings.database_url.startswith("sqlite")
        else "PostgreSQL / other",
        "Job mode": settings.job_mode,
        "Redis configured": "yes" if settings.redis_url else "no",
        "Session cookie": settings.session_cookie_name,
        "Cookie secure": "yes" if settings.cookie_secure else "no",
        "Session max age": f"{settings.session_max_age_seconds // 3600} h",
        "Idle timeout": f"{settings.session_idle_timeout_seconds // 60} min",
        "Login attempts before lockout": str(settings.login_max_attempts),
        "Lockout window": f"{settings.login_lockout_minutes} min",
        "HTTP concurrency": str(settings.http_max_concurrency),
        "HTTP timeout": f"{settings.http_timeout_seconds:g} s",
        "Per-host delay": f"{settings.http_per_host_delay_seconds:g} s",
        "Max redirects": str(settings.http_max_redirects),
        "Max download size": f"{settings.http_max_download_bytes // (1024 * 1024)} MB",
        "Crawl max pages": str(settings.crawl_max_pages),
        "Crawl max depth": str(settings.crawl_max_depth),
        "SSRF: private networks": "allowed (NOT RECOMMENDED)"
        if settings.ssrf_allow_private_networks
        else "blocked",
        "SSRF allow-list": settings.ssrf_allowed_hosts or "none",
        "Max upload": f"{settings.max_upload_bytes // (1024 * 1024)} MB",
        "Login username": settings.app_login_username or "not configured",
        "Password hash": _mask(settings.app_login_password_hash),
    }
    gsc_status = {
        "configured": gsc.is_configured(),
        "connected": False,
        "sites": [],
        "error": None,
    }
    if gsc_status["configured"] and gsc.load_token(db):
        gsc_status["connected"] = True
        try:
            gsc_status["sites"] = gsc.list_sites(db)
        except Exception as exc:  # noqa: BLE001 - show actionable status in UI
            gsc_status["error"] = str(exc)

    return render(
        request,
        "settings.html",
        {
            "page_title": "Settings",
            "config": config,
            "counts": counts,
            "database_ok": healthcheck(),
            "gsc": gsc_status,
        },
    )


@router.post("/settings/cleanup-login-attempts")
def cleanup_login_attempts(
    request: Request,
    db: Session = Depends(get_db),
    days: int = Form(30),
):
    removed = cleanup_old_login_attempts(db, max(1, min(3650, int(days))))
    flash_success(request, f"Removed {removed} login attempt record(s).")
    return RedirectResponse("/settings", status_code=303)


PERMISSION_KEYS = tuple(PERMISSION_CATALOG)


@router.get("/settings/permissions")
def settings_permissions(
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
):
    permissions = role_permissions(db, "user")
    return render(
        request,
        "permissions.html",
        {
            "page_title": "Visibility & permissions",
            "permissions": permissions,
            "catalog": PERMISSION_CATALOG,
            "is_admin": True,
        },
    )


def _flag(raw: str | None) -> bool:
    """A checkbox posts ``true`` when checked and nothing when unchecked."""

    return truthy(raw)


@router.post("/settings/permissions")
def settings_permissions_update(
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
    action: str = Form("save"),
    projects: str = Form(""),
    pages: str = Form(""),
    pages_nav: str = Form(""),
    coverage: str = Form(""),
    rechecks: str = Form(""),
    payments: str = Form(""),
    exports: str = Form(""),
    crawler: str = Form(""),
):
    values = {
        "projects": _flag(projects),
        "pages": _flag(pages),
        "pages_nav": _flag(pages_nav),
        "coverage": _flag(coverage),
        "rechecks": _flag(rechecks),
        "payments": _flag(payments),
        "exports": _flag(exports),
        "crawler": _flag(crawler),
    }
    if action == "reset":
        db.execute(delete(RolePermission).where(RolePermission.role == "user"))
        db.commit()
        flash_success(request, "Publisher permissions reset to their defaults.")
        return RedirectResponse("/settings/permissions", status_code=303)

    changed = False
    for key, allowed in values.items():
        existing = db.execute(
            select(RolePermission).where(
                RolePermission.role == "user",
                RolePermission.permission == key,
            )
        ).scalar_one_or_none()
        target = allowed
        if existing is None:
            db.add(
                RolePermission(
                    role="user",
                    permission=key,
                    allowed=target,
                    created_at=utcnow(),
                    updated_at=utcnow(),
                )
            )
            changed = True
        elif existing.allowed != target:
            existing.allowed = target
            existing.updated_at = utcnow()
            changed = True
    db.commit()
    if changed:
        record_audit(
            db,
            admin,
            "permissions.updated",
            "role",
            None,
            "publisher=" + ", ".join(f"{key}={str(values[key]).lower()}" for key in values),
        )
        db.commit()
    flash_success(request, "Publisher visibility permissions saved.")
    return RedirectResponse("/settings/permissions", status_code=303)


@router.post("/settings/gsc/connect")
def gsc_connect(
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
):
    if not gsc.is_configured():
        flash_error(request, "Add GSC_CLIENT_ID and GSC_CLIENT_SECRET to .env first.")
        return RedirectResponse("/settings", status_code=303)
    state = secrets.token_urlsafe(24)
    request.session["gsc_oauth_state"] = state
    try:
        url, code_verifier = gsc.build_auth_url(state)
        request.session["gsc_oauth_verifier"] = code_verifier
    except Exception as exc:  # noqa: BLE001 - surface config errors clearly
        flash_error(request, f"Could not start Google OAuth: {exc}")
        return RedirectResponse("/settings", status_code=303)
    return RedirectResponse(url, status_code=303)


@router.get("/settings/gsc/callback")
def gsc_callback(
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
    code: str = "",
    state: str = "",
    error: str = "",
):
    expected = request.session.pop("gsc_oauth_state", None)
    code_verifier = request.session.pop("gsc_oauth_verifier", None)
    if error:
        flash_error(request, f"Google OAuth returned an error: {error}")
        return RedirectResponse("/settings", status_code=303)
    if not code or not state or not expected or state != expected:
        flash_error(request, "Invalid Google OAuth callback. Please try connecting again.")
        return RedirectResponse("/settings", status_code=303)
    try:
        token_data = gsc.exchange_code(code, code_verifier=code_verifier)
        gsc.save_token(db, token_data)
        flash_success(request, "Google Search Console connected.")
    except Exception as exc:  # noqa: BLE001 - show OAuth/API errors to admin
        flash_error(request, f"Google OAuth failed: {exc}")
    return RedirectResponse("/settings", status_code=303)


@router.post("/settings/gsc/test")
def gsc_test(
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
):
    try:
        sites = gsc.list_sites(db)
        if sites:
            names = ", ".join(s["siteUrl"] for s in sites[:5])
            more = "" if len(sites) <= 5 else f" (+{len(sites) - 5} more)"
            flash_success(request, f"GSC API OK. Accessible properties: {names}{more}")
        else:
            flash_success(request, "GSC API OK, but no accessible properties were returned.")
    except Exception as exc:  # noqa: BLE001 - surface API errors to admin
        flash_error(request, f"GSC API test failed: {exc}")
    return RedirectResponse("/settings", status_code=303)


@router.post("/settings/gsc/disconnect")
def gsc_disconnect(
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
):
    gsc.clear_token(db)
    flash_success(request, "Google Search Console disconnected.")
    return RedirectResponse("/settings", status_code=303)
