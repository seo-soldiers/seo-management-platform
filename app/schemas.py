"""Pydantic request/response schemas for the authenticated API."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator


class ProjectIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    website_url: str | None = None
    notes: str | None = None
    placements_per_target: int = Field(default=3, ge=0, le=100)
    crawl_max_depth: int = Field(default=4, ge=0, le=20)
    crawl_max_pages: int = Field(default=250, ge=1, le=5000)
    crawl_concurrency: int = Field(default=3, ge=1, le=10)
    crawl_per_host_delay: float = Field(default=1.0, ge=0, le=60)
    crawl_include_patterns: str | None = None
    crawl_exclude_patterns: str | None = None
    crawl_include_subdomains: bool = False
    crawl_respect_robots: bool = True
    crawl_use_sitemap: bool = True

    @field_validator("name")
    @classmethod
    def _strip_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Project name must not be blank")
        return value


class ProjectUpdate(ProjectIn):
    is_archived: bool | None = None


class TargetIn(BaseModel):
    url: str
    page_label: str | None = None
    primary_keyword: str | None = None
    notes: str | None = None
    placements_per_target: int | None = Field(default=None, ge=0, le=100)


class PlacementIn(BaseModel):
    target_url: str | None = None
    target_page_id: int | None = None
    source_page_url: str | None = None
    expected_anchor_text: str | None = None
    expected_destination_url: str | None = None
    notes: str | None = None


class HttpCheckIn(BaseModel):
    project_id: int | None = None
    urls: list[str] = Field(default_factory=list, max_length=5000)
    label: str | None = None
    retry_count: int = Field(default=0, ge=0, le=3)


class BacklinkCheckIn(BaseModel):
    project_id: int | None = None
    placement_ids: list[int] | None = None
    scope: Literal["all", "pending", "missing", "attention", "with_source"] = "all"
    anchor_mode: Literal["strict", "relaxed"] = "strict"
    check_target: bool = True


class CrawlIn(BaseModel):
    project_id: int | None = None
    start_url: str
    allowed_hosts: str | None = None
    max_depth: int = Field(default=4, ge=0, le=20)
    max_pages: int = Field(default=250, ge=1, le=5000)
    concurrency: int = Field(default=3, ge=1, le=10)
    per_host_delay: float = Field(default=1.0, ge=0, le=60)
    include_patterns: str | None = None
    exclude_patterns: str | None = None
    include_subdomains: bool = False
    respect_robots: bool = True
    use_sitemap: bool = True
    external_check_limit: int = Field(default=100, ge=0, le=1000)


class ScheduleIn(BaseModel):
    project_id: int
    name: str = Field(min_length=1, max_length=200)
    scan_type: Literal["full", "http", "backlink", "crawl"] = "full"
    frequency: Literal["daily", "weekly", "monthly", "manual"] = "weekly"
    time_of_day: str = "02:00"
    weekday: int | None = Field(default=0, ge=0, le=6)
    day_of_month: int | None = Field(default=1, ge=1, le=31)
    timezone: str = "Asia/Kolkata"
    is_enabled: bool = True
    retry_count: int = Field(default=1, ge=0, le=5)

    @field_validator("time_of_day")
    @classmethod
    def _validate_time(cls, value: str) -> str:
        try:
            hour, minute = value.split(":", 1)
            if not (0 <= int(hour) <= 23 and 0 <= int(minute) <= 59):
                raise ValueError
        except (ValueError, AttributeError):
            raise ValueError("Time must be HH:MM (24-hour)") from None
        return value


class CancelIn(BaseModel):
    kind: Literal["http", "backlink", "crawl"]
    run_id: int
