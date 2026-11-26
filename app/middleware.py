"""Security middleware: auth gate, origin checks and secure headers.

The CSRF token itself is validated by the `require_csrf` dependency so that
request bodies (including file uploads) are parsed only once by FastAPI.
"""

from __future__ import annotations

import logging
from urllib.parse import quote, urlsplit

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse, Response

from .auth import (
    clear_session,
    csrf_token,
    is_authenticated,
    load_session_user,
    touch_session,
    validate_csrf,
)
from .config import Settings
from .database import SessionLocal

logger = logging.getLogger(__name__)

PUBLIC_PATHS = {"/login", "/healthz", "/favicon.ico"}
PUBLIC_PREFIXES = ("/static/",)
SAFE_METHODS = {"GET", "HEAD", "OPTIONS", "TRACE"}


def _wants_json(request: Request) -> bool:
    path = request.url.path
    return (
        path.startswith("/api")
        or request.headers.get("accept", "").startswith("application/json")
        or request.headers.get("x-requested-with") == "XMLHttpRequest"
    )


class AuthGateMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, settings: Settings):
        super().__init__(app)
        self.settings = settings

    async def dispatch(self, request: Request, call_next):
        path = request.url.path
        if path in PUBLIC_PATHS or any(path.startswith(p) for p in PUBLIC_PREFIXES):
            return await call_next(request)

        authenticated, reason = is_authenticated(request)
        user = None
        if authenticated:
            with SessionLocal() as db:
                user = load_session_user(db, request)
            if user is None:
                reason = "account_inactive_or_changed"
        if user is None:
            if request.session:
                clear_session(request)
            if _wants_json(request):
                return JSONResponse(
                    {"detail": "Authentication required", "reason": reason},
                    status_code=401,
                )
            next_path = path
            if request.url.query:
                next_path += "?" + request.url.query
            target = "/login?next=" + quote(next_path, safe="")
            return RedirectResponse(target, status_code=303)

        touch_session(request)
        request.state.authenticated = True
        request.state.user = user
        request.state.username = user.username
        request.state.role = user.role
        return await call_next(request)


class CSRFMiddleware(BaseHTTPMiddleware):
    """Origin/Referer check plus optional header token check.

    The full token validation (including form fields) is performed by the
    `require_csrf` FastAPI dependency on every router.
    """

    def __init__(self, app, settings: Settings):
        super().__init__(app)
        self.settings = settings

    async def dispatch(self, request: Request, call_next):
        if request.method in SAFE_METHODS:
            if not request.url.path.startswith("/static/"):
                csrf_token(request)
            return await call_next(request)

        host = request.headers.get("host", "")
        for header in ("origin", "referer"):
            value = request.headers.get(header)
            if not value:
                continue
            try:
                parts = urlsplit(value)
            except ValueError:
                return Response("Invalid request origin", status_code=403)
            if parts.netloc and parts.netloc != host:
                if _wants_json(request):
                    return JSONResponse(
                        {"detail": "Cross-origin request blocked"}, status_code=403
                    )
                return Response("Cross-origin request blocked", status_code=403)

        header_token = request.headers.get("x-csrf-token")
        if header_token and not validate_csrf(request, header_token):
            if _wants_json(request):
                return JSONResponse({"detail": "CSRF validation failed"}, status_code=403)
            return Response("Security check failed (CSRF).", status_code=403)
        return await call_next(request)


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, settings: Settings):
        super().__init__(app)
        self.settings = settings

    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault(
            "Referrer-Policy", "strict-origin-when-cross-origin"
        )
        response.headers.setdefault(
            "Permissions-Policy",
            "geolocation=(), microphone=(), camera=(), payment=(), usb=()",
        )
        response.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
        response.headers.setdefault("Cross-Origin-Resource-Policy", "same-origin")
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data:; font-src 'self'; connect-src 'self'; "
            "frame-ancestors 'none'; base-uri 'self'; form-action 'self' https://accounts.google.com; "
            "object-src 'none'",
        )
        if self.settings.is_production:
            response.headers.setdefault(
                "Strict-Transport-Security",
                "max-age=31536000; includeSubDomains",
            )
        return response
