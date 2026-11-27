"""Role feature permissions and server-side enforcement.

The catalogue lives in code so a permission always has a safe default. Sparse
``role_permissions`` rows override that default for publishers; administrators
always keep full access.
"""

from __future__ import annotations

from typing import Any

from fastapi import Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from .database import get_db
from .dependencies import current_user
from .models import RolePermission, User

PUBLISHER_ROLE = "user"

PERMISSION_CATALOG: dict[str, dict[str, Any]] = {
    "projects": {
        "label": "Projects",
        "group": "Workspace",
        "default": True,
        "description": "Open the project list and project pages for assigned projects.",
    },
    "pages": {
        "label": "Assigned website pages",
        "group": "Workspace",
        "default": True,
        "description": (
            "Open the Website pages screen. Publishers only ever see pages "
            "assigned through their own submissions."
        ),
    },
    "pages_nav": {
        "label": "Show Website pages in the publisher menu",
        "group": "Visibility",
        "default": False,
        "description": (
            "Add the Website pages item to publisher navigation. Access is "
            "still limited by the Assigned website pages permission."
        ),
    },
    "coverage": {
        "label": "Coverage",
        "group": "Workspace",
        "default": True,
        "description": "See coverage for their own assigned pages and links.",
    },
    "rechecks": {
        "label": "Recrawl review",
        "group": "Workspace",
        "default": True,
        "description": "See lost-link issues that an administrator sent to them.",
    },
    "payments": {
        "label": "My payments",
        "group": "Workspace",
        "default": True,
        "description": "See their own payouts and pending adjustments.",
    },
    "exports": {
        "label": "Downloads and exports",
        "group": "Data",
        "default": True,
        "description": "Download submission templates, exports and payment CSVs.",
    },
    "crawler": {
        "label": "Technical crawler",
        "group": "Data",
        "default": False,
        "description": (
            "Reserved for the technical crawler module. Administrators keep "
            "access even when this toggle is off."
        ),
    },
}


def permission_default(permission: str) -> bool:
    return bool(PERMISSION_CATALOG.get(permission, {}).get("default", False))


def role_permissions(db: Session, role: str) -> dict[str, bool]:
    """Effective permissions for one role, with catalogue defaults applied."""

    values = {
        key: permission_default(key) for key in PERMISSION_CATALOG
    }
    rows = db.execute(
        select(RolePermission).where(RolePermission.role == role)
    ).scalars().all()
    for row in rows:
        if row.permission in values:
            values[row.permission] = bool(row.allowed)
    return values


def permissions_for_user(db: Session, user: User | None) -> dict[str, bool]:
    if user is None:
        return {key: False for key in PERMISSION_CATALOG}
    if user.role == "admin":
        return {key: True for key in PERMISSION_CATALOG}
    return role_permissions(db, user.role or PUBLISHER_ROLE)


def has_permission(db: Session, user: User | None, permission: str) -> bool:
    if user is None:
        return False
    if user.role == "admin":
        return True
    if permission not in PERMISSION_CATALOG:
        return False
    return bool(permissions_for_user(db, user).get(permission, False))


def require_permission(permission: str):
    """FastAPI dependency factory that returns the current user or 403."""

    def dependency(
        user: User = Depends(current_user),
        db: Session = Depends(get_db),
    ) -> User:
        if not has_permission(db, user, permission):
            raise HTTPException(
                status_code=403,
                detail="This feature is not enabled for your account.",
            )
        return user

    return dependency
