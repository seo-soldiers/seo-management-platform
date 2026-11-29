"""Jinja2 environment, filters and flash messages."""

from __future__ import annotations

import json
import time
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode

from fastapi import Request
from fastapi.templating import Jinja2Templates
from jinja2 import Undefined

from .auth import csrf_token
from .config import get_settings
from .constants import status_category
from .url_utils import normalize_whitespace

BASE_DIR = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))


_ASSET_VERSION_CHECKED_AT = 0.0
_ASSET_VERSION_CACHE = "0"


def _asset_version() -> str:
    """A cache-buster that changes whenever a static file changes.

    Browsers aggressively cache ``app.js`` and ``app.css``. Without a version
    query a deploy can leave users on stale JavaScript even after a reload, so
    templates append this value to every first-party asset URL. The value is
    refreshed in ``render()`` (rechecked at most once a second) rather than
    frozen at import, so local edits to a static file take effect without a
    server restart instead of serving the old cached copy.
    """

    global _ASSET_VERSION_CHECKED_AT, _ASSET_VERSION_CACHE
    now = time.monotonic()
    # Production static files only change on deploy, so a short cache is
    # plenty. Development keeps a small window so edits still show up quickly.
    interval = 30.0 if get_settings().is_production else 2.0
    if now - _ASSET_VERSION_CHECKED_AT < interval:
        return _ASSET_VERSION_CACHE
    latest = 0
    static_dir = BASE_DIR / "static"
    try:
        for path in static_dir.rglob("*"):
            if path.is_file():
                latest = max(latest, int(path.stat().st_mtime))
    except OSError:
        return "0"
    _ASSET_VERSION_CACHE = str(latest)
    _ASSET_VERSION_CHECKED_AT = now
    return _ASSET_VERSION_CACHE


FILTER_FRAGMENT_START = "<!-- filter:fragment:start -->"
FILTER_FRAGMENT_END = "<!-- filter:fragment:end -->"


def format_dt(value: datetime | None, fmt: str = "%d %b %Y, %H:%M") -> str:
    if not value:
        return "—"
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.strftime(fmt)


def format_date(value: datetime | None) -> str:
    return format_dt(value, "%d %b %Y")


def percent(value, digits: int = 1) -> str:
    try:
        return f"{float(value):.{digits}f}%"
    except (TypeError, ValueError):
        return "0%"


def money(value) -> str:
    try:
        return f"{float(value):,.2f}"
    except (TypeError, ValueError):
        return "0.00"


def truncate_url(value: str | None, length: int = 70) -> str:
    text = value or ""
    if len(text) <= length:
        return text
    return text[: max(10, length - 1)] + "…"


def badge_class(status: str | None) -> str:
    category = status_category(status)
    return {
        "success": "badge-success",
        "problem": "badge-problem",
        "attention": "badge-attention",
        "inconclusive": "badge-inconclusive",
        "pending": "badge-pending",
    }.get(category, "badge-neutral")


def http_badge_class(status: int | None) -> str:
    if status is None:
        return "badge-inconclusive"
    if 200 <= status < 300:
        return "badge-success"
    if 300 <= status < 400:
        return "badge-pending"
    if status in {401, 403, 429}:
        return "badge-attention"
    if 400 <= status < 500:
        return "badge-problem"
    if status >= 500:
        return "badge-problem"
    return "badge-neutral"


def json_safe(value) -> str:
    return json.dumps(value, default=str).replace("<", "\\u003c")


def flash(request: Request, message: str, category: str = "info") -> None:
    flashes = list(request.session.get("_flashes") or [])
    flashes.append({"message": message, "category": category})
    request.session["_flashes"] = flashes[-10:]


def get_flashes(request: Request) -> list[dict]:
    return list(request.session.pop("_flashes", []) or [])


def render(request: Request, template: str, context: dict | None = None):
    settings = get_settings()
    user = getattr(request.state, "user", None)
    data = {
        "request": request,
        "settings": settings,
        "csrf_token": csrf_token(request),
        "flashes": get_flashes(request),
        "active_path": request.url.path,
        "now": datetime.now(timezone.utc),
        "user": user,
        "username": getattr(user, "username", None),
        "display_name": getattr(user, "display_name", None),
        "role": getattr(user, "role", None),
        "is_admin": bool(getattr(user, "role", None) == "admin"),
        "gsc_available": any(
            getattr(r, "path", None) == "/gsc"
            or any(
                getattr(rr, "path", None) == "/gsc"
                for rr in getattr(getattr(r, "original_router", None) or getattr(r, "router", None), "routes", [])
            )
            for r in request.app.routes
        ),
    }
    data.update(context or {})
    templates.env.globals["asset_version"] = _asset_version()
    if user is not None and (
        "projects" not in data or "active_project" not in data or "permissions" not in data
    ):
        # Every screen carries the same project scope so navigation is stable,
        # and every template can branch on the effective permissions.
        from .database import SessionLocal
        from .permissions import permissions_for_user
        from .routes._helpers import project_context

        with SessionLocal() as db:
            if "projects" not in data or "active_project" not in data:
                for key, value in project_context(request, db, user).items():
                    data.setdefault(key, value)
            if "permissions" not in data:
                data["permissions"] = permissions_for_user(db, user)
    response = templates.TemplateResponse(request, template, data)
    if request.headers.get("x-filter-fragment", "").lower() in {"1", "true"}:
        # List screens mark the part that changes during filtering. Returning
        # only that block keeps AJAX refreshes small and avoids re-rendering the
        # sidebar, charts and other unrelated content.
        body = response.body.decode("utf-8")
        start = body.find(FILTER_FRAGMENT_START)
        end = body.find(FILTER_FRAGMENT_END, start + 1) if start >= 0 else -1
        if start >= 0 and end > start:
            fragment = body[start + len(FILTER_FRAGMENT_START) : end].strip()
            response.body = fragment.encode("utf-8")
            response.headers["content-type"] = "text/html; charset=utf-8"
            response.headers["content-length"] = str(len(response.body))
            response.headers["x-filter-fragment"] = "hit"
        response.headers["vary"] = "X-Filter-Fragment"
    return response


def _template_getattr(obj, attribute):
    """Prefer mapping keys so ``page.items`` works for pagination dicts.

    Missing keys/attributes resolve to Jinja's ``Undefined`` instead of raising,
    so partially populated summary dicts render cleanly in templates.
    """
    if isinstance(obj, Mapping):
        try:
            return obj[attribute]
        except KeyError:
            pass
    try:
        return getattr(obj, attribute)
    except AttributeError:
        return Undefined(name=attribute)


templates.env.getattr = _template_getattr
templates.env.filters["dt"] = format_dt
templates.env.filters["date"] = format_date
templates.env.filters["percent"] = percent
templates.env.filters["money"] = money
templates.env.filters["truncate_url"] = truncate_url
templates.env.filters["badge_class"] = badge_class
templates.env.filters["http_badge_class"] = http_badge_class
templates.env.filters["json_safe"] = json_safe
templates.env.filters["whitespace"] = normalize_whitespace
templates.env.globals["status_category"] = status_category
templates.env.globals["urlencode"] = urlencode
templates.env.globals["app_name"] = get_settings().app_name
templates.env.globals["asset_version"] = _asset_version()
