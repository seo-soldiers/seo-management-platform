"""Application settings / diagnostics page (never exposes secrets)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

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
from ._helpers import flash_success, record_audit, truthy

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
    return render(
        request,
        "settings.html",
        {
            "page_title": "Settings",
            "config": config,
            "counts": counts,
            "database_ok": healthcheck(),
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
