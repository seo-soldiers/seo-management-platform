"""Small per-client request throttle.

The login form has its own lockout in :mod:`app.auth`; this middleware protects
the expensive, abusable endpoints (autocomplete, exports, run starts) plus a
generous global ceiling. Redis is used when configured so limits are shared by
all workers; otherwise an in-process sliding window is used.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import defaultdict, deque

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse

from .auth import get_client_ip
from .config import Settings

logger = logging.getLogger(__name__)


class RateLimiter:
    """Sliding-window limiter with an optional Redis backend."""

    def __init__(self) -> None:
        self._events: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()
        self._redis = None
        self._redis_failed_until = 0.0

    def reset(self) -> None:
        with self._lock:
            self._events.clear()

    def _redis_client(self, settings: Settings):
        if not settings.redis_url:
            return None
        if time.monotonic() < self._redis_failed_until:
            return None
        if self._redis is None:
            try:
                import redis

                self._redis = redis.Redis.from_url(
                    settings.redis_url,
                    socket_connect_timeout=0.2,
                    socket_timeout=0.2,
                    decode_responses=True,
                )
            except Exception:  # noqa: BLE001 - fall back to in-process limits
                logger.warning("Rate limiter could not create a Redis client")
                self._redis_failed_until = time.monotonic() + 60
                return None
        return self._redis

    def hit(self, settings: Settings, client_ip: str, bucket: str, limit: int) -> tuple[bool, int]:
        """Record a request and return ``(allowed, retry_after_seconds)``."""

        window = max(1, settings.rate_limit_window_seconds)
        now = time.monotonic()
        key = f"{bucket}:{client_ip}"
        redis_client = self._redis_client(settings)
        if redis_client is not None:
            epoch_bucket = int(time.time() // window)
            redis_key = f"blc:ratelimit:{key}:{epoch_bucket}"
            try:
                count = redis_client.incr(redis_key)
                if count == 1:
                    redis_client.expire(redis_key, window + 1)
                if count > limit:
                    retry = window - int(time.time() % window)
                    return False, max(1, retry)
                return True, 0
            except Exception:  # noqa: BLE001 - never fail closed on Redis errors
                self._redis_failed_until = time.monotonic() + 60
                logger.warning("Rate limiter Redis error; using in-process limits")

        with self._lock:
            events = self._events[key]
            cutoff = now - window
            while events and events[0] < cutoff:
                events.popleft()
            if len(events) >= limit:
                retry = max(1, int(window - (now - events[0])))
                return False, retry
            events.append(now)
            if len(self._events) > 20_000:
                for stale_key in [k for k, v in self._events.items() if not v]:
                    del self._events[stale_key]
        return True, 0


LIMITER = RateLimiter()


def _bucket_for(path: str, method: str) -> str:
    if path == "/search/suggestions":
        return "search"
    if (
        "/export" in path
        or "/exports/" in path
        or "/reports/download" in path
        or path.endswith("/template.xlsx")
        or path.endswith("/download")
    ):
        return "exports"
    if method == "POST" and (
        path == "/crawler"
        or path.endswith("/start")
        or path.endswith("/scan")
        or "/generate-placements" in path
    ):
        return "start"
    return "general"


def _limit_for(settings: Settings, bucket: str) -> int:
    return {
        "search": settings.rate_limit_search,
        "exports": settings.rate_limit_exports,
        "start": settings.rate_limit_start_run,
    }.get(bucket, settings.rate_limit_general)


class RateLimitMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, settings: Settings):
        super().__init__(app)
        self.settings = settings
        self.enabled = settings.rate_limit_enabled and settings.app_env != "test"

    async def dispatch(self, request: Request, call_next):
        path = request.url.path
        if (
            not self.enabled
            or request.method == "OPTIONS"
            or path.startswith("/static/")
            or path in {"/healthz", "/favicon.ico"}
        ):
            return await call_next(request)

        bucket = _bucket_for(path, request.method)
        limit = _limit_for(self.settings, bucket)
        allowed, retry_after = LIMITER.hit(
            self.settings, get_client_ip(request), bucket, limit
        )
        if not allowed:
            headers = {
                "Retry-After": str(retry_after),
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
            }
            if path.startswith("/api") or "application/json" in request.headers.get(
                "accept", ""
            ):
                return JSONResponse(
                    {"detail": "Too many requests. Please wait and try again."},
                    status_code=429,
                    headers=headers,
                )
            return HTMLResponse(
                "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
                "<title>Too many requests</title></head><body "
                "style=\"font-family:system-ui,sans-serif;max-width:32rem;margin:12vh auto;"
                "padding:1.5rem;color:#0f172a\">"
                "<h1 style=\"color:#0f766e\">Too many requests</h1>"
                f"<p>Please wait about {retry_after} second(s) and try again.</p>"
                "<p><a href=\"/dashboard\" style=\"color:#115e59\">Back to dashboard</a></p>"
                "</body></html>",
                status_code=429,
                headers=headers,
            )
        return await call_next(request)
