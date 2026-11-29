"""FastAPI application factory and wiring."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.sessions import SessionMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import __version__
from .auth import bootstrap_admin
from .config import get_settings
from .database import Base, SessionLocal, engine, healthcheck
from .dependencies import admin_user, require_csrf
from .middleware import AuthGateMiddleware, CSRFMiddleware, SecurityHeadersMiddleware
from .ratelimit import RateLimitMiddleware
from .routes import (
    api,
    auth,
    backlinks,
    checks,
    coverage,
    crawler,
    dashboard,
    gsc as gsc_routes,
    help as help_routes,
    history,
    imports,
    pages as pages_routes,
    payouts,
    projects,
    rechecks,
    reports,
    schedules,
    scorecard,
    search,
    seo_reports,
    master_links,
    settings as settings_routes,
    submissions,
    trash as trash_routes,
    users,
)
from .templating import render

logger = logging.getLogger(__name__)
BASE_DIR = Path(__file__).resolve().parent


def configure_logging() -> None:
    settings = get_settings()
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )


def init_database() -> None:
    """Create tables for development. Production uses Alembic migrations."""
    settings = get_settings()
    if settings.is_production:
        return
    Base.metadata.create_all(bind=engine)


def create_app() -> FastAPI:
    configure_logging()
    settings = get_settings()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        init_database()
        # The environment credential only seeds the very first administrator.
        try:
            with SessionLocal() as db:
                created = bootstrap_admin(db)
            if created is not None:
                logger.info("Bootstrapped first administrator account %r", created.username)
        except Exception:  # noqa: BLE001 - never block startup on a seed failure
            logger.exception("Could not bootstrap the administrator account")
        if not settings.is_production and settings.job_mode == "inline":
            logger.warning(
                "JOB_MODE=inline uses an in-process thread pool. Use Redis + RQ "
                "workers in production."
            )
        yield

    app = FastAPI(
        title=settings.app_name,
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )

    if settings.allowed_host_list and settings.allowed_host_list != ["*"]:
        app.add_middleware(
            TrustedHostMiddleware, allowed_hosts=settings.allowed_host_list
        )

    # Middleware executes outside-in, so the last added is the outermost.
    app.add_middleware(SecurityHeadersMiddleware, settings=settings)
    app.add_middleware(CSRFMiddleware, settings=settings)
    app.add_middleware(AuthGateMiddleware, settings=settings)
    app.add_middleware(
        SessionMiddleware,
        secret_key=settings.secret_key,
        session_cookie=settings.session_cookie_name,
        max_age=settings.session_max_age_seconds,
        same_site=settings.cookie_samesite,
        https_only=settings.cookie_secure,
        path="/",
    )
    # Outermost: reject abusive traffic before auth hits the database.
    app.add_middleware(RateLimitMiddleware, settings=settings)

    app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")

    csrf = [Depends(require_csrf)]
    guard = [Depends(require_csrf), Depends(admin_user)]

    # Shared pages (role-aware inside each route).
    app.include_router(auth.router, dependencies=csrf, tags=["auth"])
    app.include_router(dashboard.router, dependencies=csrf, tags=["dashboard"])
    app.include_router(projects.router, dependencies=csrf, tags=["projects"])
    app.include_router(submissions.router, dependencies=csrf, tags=["submissions"])
    app.include_router(pages_routes.router, dependencies=csrf, tags=["pages"])
    app.include_router(rechecks.router, dependencies=csrf, tags=["rechecks"])
    app.include_router(coverage.router, dependencies=csrf, tags=["coverage"])
    app.include_router(seo_reports.router, dependencies=csrf, tags=["seo-reports"])
    app.include_router(master_links.router, dependencies=csrf, tags=["master-links"])
    app.include_router(payouts.router, dependencies=csrf, tags=["payments"])
    app.include_router(users.router, dependencies=csrf, tags=["users"])
    app.include_router(help_routes.router, dependencies=csrf, tags=["help"])
    app.include_router(trash_routes.router, dependencies=guard, tags=["trash"])

    # Legacy operations pages are kept for administrators only.
    app.include_router(checks.router, dependencies=guard, tags=["checks"])
    app.include_router(backlinks.router, dependencies=guard, tags=["backlinks"])
    app.include_router(schedules.router, dependencies=guard, tags=["schedules"])
    app.include_router(history.router, dependencies=guard, tags=["history"])
    app.include_router(reports.router, dependencies=guard, tags=["reports"])
    app.include_router(scorecard.router, dependencies=guard, tags=["scorecard"])
    app.include_router(gsc_routes.router, dependencies=guard, tags=["gsc"])
    app.include_router(search.router, dependencies=csrf, tags=["search"])
    app.include_router(imports.router, dependencies=guard, tags=["imports"])
    app.include_router(settings_routes.router, dependencies=guard, tags=["settings"])
    app.include_router(api.router, dependencies=guard, tags=["api"])
    app.include_router(crawler.router, dependencies=guard, tags=["crawler"])

    @app.get("/healthz", include_in_schema=False)
    def healthz():
        ok = healthcheck()
        # Keep this endpoint minimal: it is public for load balancers and must
        # not disclose the environment, version or internals to the internet.
        return JSONResponse(
            {"status": "ok" if ok else "degraded"},
            status_code=200 if ok else 503,
        )

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon():
        icon = BASE_DIR / "static" / "img" / "favicon.svg"
        if icon.exists():
            return Response(icon.read_bytes(), media_type="image/svg+xml")
        return Response(status_code=204)

    @app.exception_handler(StarletteHTTPException)
    async def http_exception_handler(request: Request, exc: StarletteHTTPException):
        if (
            request.url.path.startswith("/api")
            or request.headers.get("accept", "").startswith("application/json")
        ):
            return JSONResponse(
                {"detail": exc.detail}, status_code=exc.status_code
            )
        if exc.status_code in {301, 302, 303, 307, 308}:
            return RedirectResponse(
                exc.headers.get("location", "/dashboard") if exc.headers else "/dashboard",
                status_code=exc.status_code,
            )
        try:
            response = render(
                request,
                "error.html",
                {
                    "page_title": f"Error {exc.status_code}",
                    "status_code": exc.status_code,
                    "message": str(exc.detail),
                    "active_project": None,
                },
            )
        except Exception:  # noqa: BLE001 - session unavailable
            return Response(
                f"Error {exc.status_code}: {exc.detail}",
                status_code=exc.status_code,
                media_type="text/plain",
            )
        response.status_code = exc.status_code
        return response

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(
        request: Request, exc: RequestValidationError
    ):
        if request.url.path.startswith("/api"):
            return JSONResponse(
                {"detail": exc.errors()}, status_code=422
            )
        try:
            response = render(
                request,
                "error.html",
                {
                    "page_title": "Invalid request",
                    "status_code": 422,
                    "message": (
                        "The submitted data was invalid. Check the form values and "
                        "try again."
                    ),
                    "active_project": None,
                },
            )
        except Exception:  # noqa: BLE001
            return Response("Invalid request", status_code=422, media_type="text/plain")
        response.status_code = 422
        return response

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception):
        logger.exception("Unhandled exception on %s", request.url.path)
        if request.url.path.startswith("/api"):
            return JSONResponse({"detail": "Internal server error"}, status_code=500)
        try:
            response = render(
                request,
                "error.html",
                {
                    "page_title": "Server error",
                    "status_code": 500,
                    "message": (
                        "An unexpected server error occurred. The details were "
                        "logged server-side."
                    ),
                    "active_project": None,
                },
            )
        except Exception:  # noqa: BLE001
            return Response("Internal server error", status_code=500)
        response.status_code = 500
        return response

    return app


app = create_app()
