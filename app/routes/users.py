"""Administrator user management."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..auth import create_user, hash_password
from ..database import get_db
from ..dependencies import admin_user
from ..models import AuditEvent, Payout, Project, Submission, User
from ..search import text_clause
from ..submissions import user_balance
from ..templating import render
from ._helpers import flash_error, flash_success

router = APIRouter()


@router.get("/users")
def users_page(
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
    q: str = "",
    role_filter: str = "",
    status_filter: str = "",
):
    stmt = select(User).order_by(User.username)
    search = text_clause(db, q, (User.username, User.display_name, User.role))
    if search is not None:
        stmt = stmt.where(search)
    if role_filter in {"admin", "user"}:
        stmt = stmt.where(User.role == role_filter)
    if status_filter == "active":
        stmt = stmt.where(User.is_active.is_(True))
    elif status_filter == "disabled":
        stmt = stmt.where(User.is_active.is_(False))
    users = list(db.execute(stmt).scalars().all())
    project_counts = dict(
        db.execute(
            select(Project.owner_id, func.count()).group_by(Project.owner_id)
        ).all()
    )
    submission_counts = dict(
        db.execute(
            select(Submission.user_id, func.count()).group_by(Submission.user_id)
        ).all()
    )
    balances = {user.id: user_balance(db, user.id) for user in users}
    return render(
        request,
        "users.html",
        {
            "page_title": "Users",
            "users": users,
            "project_counts": project_counts,
            "submission_counts": submission_counts,
            "balances": balances,
            "q": q,
            "role_filter": role_filter,
            "status_filter": status_filter,
        },
    )


@router.get("/users/new")
def user_new(
    request: Request, db: Session = Depends(get_db), admin: User = Depends(admin_user)
):
    return render(
        request,
        "user_new.html",
        {"page_title": "New user", "active_project": None},
    )


@router.post("/users/new")
def user_create(
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
    username: str = Form(...),
    display_name: str = Form(""),
    password: str = Form(...),
    role: str = Form("user"),
):
    try:
        user = create_user(
            db,
            username=username,
            password=password,
            role=role if role in {"admin", "user"} else "user",
            display_name=display_name,
        )
    except ValueError as exc:
        flash_error(request, str(exc))
        return RedirectResponse("/users/new", status_code=303)
    db.add(
        AuditEvent(
            actor_id=admin.id,
            actor_name=admin.username,
            action="user.created",
            entity_type="user",
            entity_id=user.id,
            detail=f"role={user.role}",
        )
    )
    db.commit()
    flash_success(request, f"User {user.username!r} created.")
    return RedirectResponse("/users", status_code=303)


@router.get("/users/{user_id}")
def user_detail(
    request: Request,
    user_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
):
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    projects = list(
        db.execute(select(Project).where(Project.owner_id == user.id)).scalars().all()
    )
    submissions = list(
        db.execute(
            select(Submission)
            .where(Submission.user_id == user.id)
            .order_by(Submission.created_at.desc())
            .limit(20)
        ).scalars().all()
    )
    payouts = list(
        db.execute(
            select(Payout)
            .where(Payout.user_id == user.id)
            .order_by(Payout.created_at.desc())
            .limit(20)
        ).scalars().all()
    )
    return render(
        request,
        "user_detail.html",
        {
            "page_title": user.username,
            "account": user,
            "projects": projects,
            "submissions": submissions,
            "payouts": payouts,
            "balance": user_balance(db, user.id),
        },
    )


@router.post("/users/{user_id}/toggle")
def user_toggle(
    request: Request,
    user_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
):
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    if user.id == admin.id:
        flash_error(request, "You cannot deactivate your own account.")
        return RedirectResponse("/users", status_code=303)
    user.is_active = not user.is_active
    db.add(
        AuditEvent(
            actor_id=admin.id,
            actor_name=admin.username,
            action="user.toggled",
            entity_type="user",
            entity_id=user.id,
            detail=f"active={user.is_active}",
        )
    )
    db.commit()
    flash_success(
        request,
        f"{user.username} is now {'active' if user.is_active else 'disabled'}.",
    )
    return RedirectResponse("/users", status_code=303)


@router.post("/users/{user_id}/password")
def user_password(
    request: Request,
    user_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
    password: str = Form(...),
):
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    if len(password) < 8:
        flash_error(request, "Password must be at least 8 characters.")
        return RedirectResponse(f"/users/{user.id}", status_code=303)
    user.password_hash = hash_password(password)
    db.add(
        AuditEvent(
            actor_id=admin.id,
            actor_name=admin.username,
            action="user.password_reset",
            entity_type="user",
            entity_id=user.id,
        )
    )
    db.commit()
    flash_success(request, f"Password updated for {user.username}.")
    return RedirectResponse(f"/users/{user.id}", status_code=303)
