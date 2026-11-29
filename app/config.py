"""Application configuration loaded from environment variables.

Only non-secret defaults are provided. In production the application refuses
to start unless a session secret and an Argon2id password hash are configured.
"""

from __future__ import annotations

import secrets
from functools import lru_cache
from typing import Literal

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # ------------------------------------------------------------------ app
    app_name: str = "Backlinks Checker"
    app_env: Literal["development", "test", "production"] = "development"
    app_base_url: str = "http://localhost:8000"
    app_timezone: str = "Asia/Kolkata"
    log_level: str = "INFO"
    allowed_hosts: str = "*"
    trust_proxy_headers: bool = False

    # ---------------------------------------------------------- rate limiting
    rate_limit_enabled: bool = True
    rate_limit_window_seconds: int = 60
    rate_limit_general: int = 240
    rate_limit_search: int = 60
    rate_limit_exports: int = 30
    rate_limit_start_run: int = 10

    # --------------------------------------------------------------- secrets
    secret_key: str = ""
    app_login_username: str = ""
    app_login_password_hash: str = ""
    session_cookie_name: str = "blc_session"
    session_max_age_seconds: int = 60 * 60 * 8
    session_idle_timeout_seconds: int = 60 * 60
    cookie_secure: bool = False
    cookie_samesite: Literal["lax", "strict", "none"] = "lax"

    # ------------------------------------------------------------- database
    database_url: str = "sqlite:///./data/backlinks.db"

    # ---------------------------------------------------------------- queue
    redis_url: str = ""
    queue_name: str = "backlinks"
    job_mode: Literal["sync", "inline", "rq"] = "inline"
    scheduler_poll_seconds: int = 60

    # ------------------------------------------------------------ login/rate
    login_max_attempts: int = 5
    login_window_minutes: int = 15
    login_lockout_minutes: int = 15
    login_max_delay_seconds: float = 2.0

    # ------------------------------------------------------------ http client
    user_agent: str = "BacklinksCheckerBot/1.0 (+https://example.com/bot)"
    http_timeout_seconds: float = 20.0
    http_connect_timeout_seconds: float = 7.0
    http_max_concurrency: int = 5
    http_per_host_delay_seconds: float = 1.0
    http_max_redirects: int = 10
    http_max_download_bytes: int = 5 * 1024 * 1024
    http_prefer_head: bool = False
    http_verify_tls: bool = True
    http_allowed_content_types: str = (
        "text/html,application/xhtml+xml,text/plain,application/xml,"
        "text/xml,application/json"
    )
    # Optional JS render fallback for 200 HTML pages where static HTML finds no link.
    # Never bypasses CAPTCHA/bot challenges; used only when no challenge is detected.
    verification_js_fallback: bool = False
    verification_js_fallback_timeout_seconds: int = 20

    # ------------------------------------------------------------- GSC / Google
    gsc_client_id: str = ""
    gsc_client_secret: str = ""
    google_maps_api_key: str = ""

    # ------------------------------------------------------------- SERP / Serper
    serper_api_key: str = ""
    gsc_redirect_uri: str = "http://127.0.0.1:8000/settings/gsc/callback"

    # ---------------------------------------------------------------- crawler
    crawl_max_pages: int = 2000
    crawl_max_depth: int = 5
    crawl_max_runtime_seconds: int = 900
    crawl_external_check_limit: int = 100
    sitemap_max_bytes: int = 5 * 1024 * 1024

    # ------------------------------------------------------------------ SSRF
    ssrf_allow_private_networks: bool = False
    ssrf_allowed_hosts: str = ""
    ssrf_dns_cache_seconds: int = 60

    # --------------------------------------------------------------- uploads
    max_upload_bytes: int = 20 * 1024 * 1024
    upload_dir: str = "./data/uploads"
    export_dir: str = "./data/exports"

    # --------------------------------------------------------------- reports
    report_row_limit: int = 50000

    # --------------------------------------------------------------- derived
    @property
    def is_production(self) -> bool:
        return self.app_env == "production"

    @property
    def ssrf_allowed_host_set(self) -> set[str]:
        return {
            h.strip().lower()
            for h in self.ssrf_allowed_hosts.split(",")
            if h.strip()
        }

    @property
    def allowed_content_type_set(self) -> set[str]:
        return {
            t.strip().lower()
            for t in self.http_allowed_content_types.split(",")
            if t.strip()
        }

    @property
    def allowed_host_list(self) -> list[str]:
        return [h.strip() for h in self.allowed_hosts.split(",") if h.strip()]

    @model_validator(mode="after")
    def _validate(self) -> "Settings":
        if not self.secret_key:
            if self.is_production:
                raise ValueError(
                    "SECRET_KEY is required in production. Generate one with "
                    "`python -m app.cli generate-secret`."
                )
            # Ephemeral development/test key. Sessions do not survive a restart.
            object.__setattr__(self, "secret_key", secrets.token_urlsafe(48))

        if self.is_production:
            problems: list[str] = []
            if len(self.secret_key) < 32:
                problems.append("SECRET_KEY must be at least 32 characters")
            if not self.app_login_username:
                problems.append("APP_LOGIN_USERNAME is required")
            if not self.app_login_password_hash.startswith("$argon2id$"):
                problems.append(
                    "APP_LOGIN_PASSWORD_HASH must be an Argon2id hash produced "
                    "by `python -m app.cli hash-password`"
                )
            if not self.cookie_secure:
                problems.append("COOKIE_SECURE must be true in production")
            if self.database_url.startswith("sqlite"):
                problems.append(
                    "SQLite is not supported for production; configure PostgreSQL"
                )
            if not self.allowed_host_list or self.allowed_host_list == ["*"]:
                problems.append(
                    "ALLOWED_HOSTS must list your real domain(s) in production"
                )
            if not self.app_base_url.startswith("https://"):
                problems.append("APP_BASE_URL must be an https:// URL in production")
            if not self.redis_url:
                problems.append("REDIS_URL is required in production")
            if self.job_mode != "rq":
                problems.append("JOB_MODE must be 'rq' in production")
            if problems:
                raise ValueError("Invalid production configuration: " + "; ".join(problems))

        if self.cookie_samesite == "none" and not self.cookie_secure:
            raise ValueError("COOKIE_SAMESITE=none requires COOKIE_SECURE=true")
        if self.http_max_concurrency < 1:
            raise ValueError("HTTP_MAX_CONCURRENCY must be >= 1")
        if self.crawl_max_pages < 1:
            raise ValueError("CRAWL_MAX_PAGES must be >= 1")
        if self.rate_limit_window_seconds < 1:
            raise ValueError("RATE_LIMIT_WINDOW_SECONDS must be >= 1")
        for name in (
            "rate_limit_general",
            "rate_limit_search",
            "rate_limit_exports",
            "rate_limit_start_run",
        ):
            if getattr(self, name) < 1:
                raise ValueError(f"{name.upper()} must be >= 1")
        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


def reset_settings_cache() -> None:
    get_settings.cache_clear()
