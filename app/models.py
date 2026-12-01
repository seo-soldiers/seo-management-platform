"""SQLAlchemy ORM models.

Accounts are per-person with an ``admin`` or ``user`` role. Admins see every
project; users only see projects assigned to them. Backlinks enter the system
through a submission that an admin reviews before it becomes payable.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .constants import NEEDS_SOURCE_URL
from .database import Base, utcnow


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False, index=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )


class User(TimestampMixin, Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(80), nullable=False, unique=True, index=True)
    display_name: Mapped[str | None] = mapped_column(String(200))
    role: Mapped[str] = mapped_column(String(20), default="user", nullable=False, index=True)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False, index=True)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    submissions: Mapped[list["Submission"]] = relationship(
        back_populates="user", foreign_keys="Submission.user_id"
    )
    projects: Mapped[list["Project"]] = relationship(back_populates="owner")


class Project(TimestampMixin, Base):
    __tablename__ = "projects"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False, unique=True)
    slug: Mapped[str] = mapped_column(String(220), nullable=False, unique=True, index=True)
    website_url: Mapped[str | None] = mapped_column(String(2048))
    gsc_property: Mapped[str | None] = mapped_column(String(500))
    notes: Mapped[str | None] = mapped_column(Text)
    is_archived: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False, index=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    owner_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    # Amount paid for one approved (live, verified) backlink.
    payout_rate: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)

    # Legacy project-level default; new submissions carry their own count.
    placements_per_target: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    crawl_max_depth: Mapped[int] = mapped_column(Integer, default=4, nullable=False)
    crawl_max_pages: Mapped[int] = mapped_column(Integer, default=250, nullable=False)
    crawl_concurrency: Mapped[int] = mapped_column(Integer, default=3, nullable=False)
    crawl_per_host_delay: Mapped[float] = mapped_column(Float, default=1.0, nullable=False)
    crawl_include_patterns: Mapped[str | None] = mapped_column(Text)
    crawl_exclude_patterns: Mapped[str | None] = mapped_column(Text)
    crawl_include_subdomains: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    crawl_respect_robots: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    crawl_use_sitemap: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    owner: Mapped["User | None"] = relationship(back_populates="projects")
    target_pages: Mapped[list["TargetPage"]] = relationship(
        back_populates="project", cascade="all, delete-orphan"
    )
    placements: Mapped[list["BacklinkPlacement"]] = relationship(
        back_populates="project", cascade="all, delete-orphan"
    )
    schedules: Mapped[list["ScanSchedule"]] = relationship(
        back_populates="project", cascade="all, delete-orphan"
    )
    submissions: Mapped[list["Submission"]] = relationship(
        back_populates="project", cascade="all, delete-orphan"
    )
    payouts: Mapped[list["Payout"]] = relationship(
        back_populates="project", cascade="all, delete-orphan"
    )
    recheck_issues: Mapped[list["RecheckIssue"]] = relationship(
        back_populates="project", cascade="all, delete-orphan"
    )
    adjustments: Mapped[list["PayoutAdjustment"]] = relationship(
        back_populates="project", cascade="all, delete-orphan"
    )


class TargetPage(TimestampMixin, Base):
    __tablename__ = "target_pages"
    __table_args__ = (
        Index("ix_target_pages_project_url", "project_id", "url"),
        Index("ix_target_pages_project_duplicate", "project_id", "is_duplicate"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    url: Mapped[str] = mapped_column(String(2048), nullable=False)
    original_url: Mapped[str | None] = mapped_column(Text)
    page_label: Mapped[str | None] = mapped_column(String(500))
    primary_keyword: Mapped[str | None] = mapped_column(String(500))
    notes: Mapped[str | None] = mapped_column(Text)

    source_sheet: Mapped[str | None] = mapped_column(String(200))
    source_row: Mapped[int | None] = mapped_column(Integer)
    import_batch_id: Mapped[int | None] = mapped_column(
        ForeignKey("import_batches.id", ondelete="SET NULL"), index=True
    )
    is_duplicate: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    duplicate_of_id: Mapped[int | None] = mapped_column(
        ForeignKey("target_pages.id", ondelete="SET NULL")
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)

    project: Mapped["Project"] = relationship(back_populates="target_pages")
    placements: Mapped[list["BacklinkPlacement"]] = relationship(
        back_populates="target_page"
    )
    http_results: Mapped[list["HttpCheckResult"]] = relationship(
        back_populates="target_page"
    )


class BacklinkPlacement(TimestampMixin, Base):
    __tablename__ = "backlink_placements"
    __table_args__ = (
        Index("ix_placements_project_status", "project_id", "verification_status"),
        Index("ix_placements_project_source", "project_id", "source_page_url"),
        Index("ix_placements_project_target", "project_id", "target_url"),
        Index("ix_placements_project_updated", "project_id", "updated_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    target_page_id: Mapped[int | None] = mapped_column(
        ForeignKey("target_pages.id", ondelete="SET NULL"), index=True
    )

    target_url: Mapped[str] = mapped_column(String(2048), nullable=False)
    source_page_url: Mapped[str | None] = mapped_column(String(2048))
    source_page_url_original: Mapped[str | None] = mapped_column(Text)
    expected_anchor_text: Mapped[str | None] = mapped_column(Text)
    actual_anchor_text: Mapped[str | None] = mapped_column(Text)
    expected_destination_url: Mapped[str | None] = mapped_column(String(2048))
    actual_destination_url: Mapped[str | None] = mapped_column(String(2048))
    link_attribute: Mapped[str | None] = mapped_column(String(200))

    source_http_status: Mapped[int | None] = mapped_column(Integer)
    target_http_status: Mapped[int | None] = mapped_column(Integer)
    source_final_url: Mapped[str | None] = mapped_column(String(2048))

    verification_status: Mapped[str] = mapped_column(
        String(60), default=NEEDS_SOURCE_URL, nullable=False, index=True
    )
    previous_verification_status: Mapped[str | None] = mapped_column(String(60))
    change_type: Mapped[str | None] = mapped_column(String(60))

    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    first_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    error_details: Mapped[str | None] = mapped_column(Text)
    evidence_html: Mapped[str | None] = mapped_column(Text)
    match_method: Mapped[str | None] = mapped_column(String(120))
    notes: Mapped[str | None] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False, index=True)

    # The keyword is the anchor contract: an anchor must contain it to count.
    keyword: Mapped[str | None] = mapped_column(String(500))
    # Registrable host of the source page, used for referring-domain counts.
    source_domain: Mapped[str | None] = mapped_column(String(255), index=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    lost_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)

    # Submission / review workflow. review_status is what the user sees.
    submission_id: Mapped[int | None] = mapped_column(
        ForeignKey("submissions.id", ondelete="SET NULL"), index=True
    )
    submitted_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    review_status: Mapped[str] = mapped_column(
        String(20), default="pending", nullable=False, index=True
    )
    flag_reason: Mapped[str | None] = mapped_column(Text)
    payout_id: Mapped[int | None] = mapped_column(
        ForeignKey("payouts.id", ondelete="SET NULL"), index=True
    )
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)

    import_batch_id: Mapped[int | None] = mapped_column(
        ForeignKey("import_batches.id", ondelete="SET NULL"), index=True
    )
    placement_index: Mapped[int | None] = mapped_column(Integer)

    project: Mapped["Project"] = relationship(back_populates="placements")
    target_page: Mapped["TargetPage | None"] = relationship(back_populates="placements")
    submission: Mapped["Submission | None"] = relationship(back_populates="placements")
    submitted_by: Mapped["User | None"] = relationship(foreign_keys=[submitted_by_id])
    payout: Mapped["Payout | None"] = relationship(back_populates="placements")
    check_results: Mapped[list["BacklinkCheckResult"]] = relationship(
        back_populates="placement", cascade="all, delete-orphan"
    )
    recheck_issues: Mapped[list["RecheckIssue"]] = relationship(
        back_populates="placement", cascade="all, delete-orphan"
    )
    impact_score: Mapped["LinkImpactScore | None"] = relationship(
        back_populates="placement", uselist=False, cascade="all, delete-orphan"
    )


class LinkImpactScore(TimestampMixin, Base):
    """Per-placement link-impact scorecard.

    The scorecard records the four gates from the link audit: indexation of the
    source page, whether Google's Links report acknowledges the source domain,
    the anchor type, and before/after metrics for the linked target page. A
    placement can be blocked from payout when it is live but never indexed.
    """

    __tablename__ = "link_impact_scores"

    id: Mapped[int] = mapped_column(primary_key=True)
    placement_id: Mapped[int] = mapped_column(
        ForeignKey("backlink_placements.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
        index=True,
    )
    # exact | partial | brand | naked_url | generic | other | unknown
    anchor_type: Mapped[str] = mapped_column(
        String(30), default="unknown", nullable=False, index=True
    )

    # unknown | indexed | not_indexed | inconclusive
    indexed_status: Mapped[str] = mapped_column(
        String(20), default="unknown", nullable=False, index=True
    )
    indexed_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    indexed_method: Mapped[str | None] = mapped_column(String(40))
    indexed_note: Mapped[str | None] = mapped_column(Text)

    # unknown | appears | absent | not_applicable
    gsc_links_status: Mapped[str] = mapped_column(
        String(20), default="unknown", nullable=False, index=True
    )
    gsc_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # Gate 3: target-page performance before publication and after 28/90 days.
    baseline_impressions: Mapped[int | None] = mapped_column(Integer)
    baseline_position: Mapped[float | None] = mapped_column(Float)
    baseline_sessions: Mapped[int | None] = mapped_column(Integer)
    baseline_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    check1_impressions: Mapped[int | None] = mapped_column(Integer)
    check1_position: Mapped[float | None] = mapped_column(Float)
    check1_sessions: Mapped[int | None] = mapped_column(Integer)
    check1_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    check2_impressions: Mapped[int | None] = mapped_column(Integer)
    check2_position: Mapped[float | None] = mapped_column(Float)
    check2_sessions: Mapped[int | None] = mapped_column(Integer)
    check2_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    cost: Mapped[float | None] = mapped_column(Float)
    payout_blocked: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False, index=True
    )
    blocked_reason: Mapped[str | None] = mapped_column(Text)
    notes: Mapped[str | None] = mapped_column(Text)

    placement: Mapped["BacklinkPlacement"] = relationship(back_populates="impact_score")


class LinkImpactRun(TimestampMixin, Base):
    """Progress record for a bulk index check of live source pages."""

    __tablename__ = "link_impact_runs"
    __table_args__ = (
        Index("ix_impact_runs_project_created", "project_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int | None] = mapped_column(
        ForeignKey("projects.id", ondelete="SET NULL"), index=True
    )
    status: Mapped[str] = mapped_column(
        String(40), default="pending", nullable=False, index=True
    )
    label: Mapped[str | None] = mapped_column(String(300))
    total: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    checked_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    indexed_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    not_indexed_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    inconclusive_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    flagged_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    job_id: Mapped[str | None] = mapped_column(String(120), index=True)
    triggered_by: Mapped[str | None] = mapped_column(String(80), default="team")
    error_message: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class HttpCheckRun(TimestampMixin, Base):
    __tablename__ = "http_check_runs"
    __table_args__ = (Index("ix_http_runs_project_created", "project_id", "created_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int | None] = mapped_column(
        ForeignKey("projects.id", ondelete="SET NULL"), index=True
    )
    run_type: Mapped[str] = mapped_column(String(40), default="manual", nullable=False)
    status: Mapped[str] = mapped_column(String(40), default="pending", nullable=False, index=True)
    label: Mapped[str | None] = mapped_column(String(300))
    total_urls: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    checked_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    success_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    redirect_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    client_error_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    access_restricted_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    server_error_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    timeout_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    other_error_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    changed_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    current_url_index: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    job_id: Mapped[str | None] = mapped_column(String(120), index=True)
    scan_schedule_id: Mapped[int | None] = mapped_column(
        ForeignKey("scan_schedules.id", ondelete="SET NULL")
    )
    triggered_by: Mapped[str | None] = mapped_column(String(80), default="team")
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    error_message: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)

    results: Mapped[list["HttpCheckResult"]] = relationship(
        back_populates="run", cascade="all, delete-orphan"
    )
    events: Mapped[list["ScanJobEvent"]] = relationship(
        back_populates="http_run", cascade="all, delete-orphan"
    )


class HttpCheckResult(Base):
    __tablename__ = "http_check_results"
    __table_args__ = (
        Index("ix_http_results_run", "run_id", "id"),
        Index("ix_http_results_url_checked", "url", "checked_at"),
        Index("ix_http_results_project_url", "project_id", "url"),
        Index("ix_http_results_status", "http_status"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(
        ForeignKey("http_check_runs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    project_id: Mapped[int | None] = mapped_column(
        ForeignKey("projects.id", ondelete="SET NULL"), index=True
    )
    target_page_id: Mapped[int | None] = mapped_column(
        ForeignKey("target_pages.id", ondelete="SET NULL")
    )
    url: Mapped[str] = mapped_column(String(2048), nullable=False)
    original_url: Mapped[str | None] = mapped_column(Text)
    final_url: Mapped[str | None] = mapped_column(String(2048))
    http_status: Mapped[int | None] = mapped_column(Integer)
    method: Mapped[str | None] = mapped_column(String(10))
    redirect_chain: Mapped[list[Any] | None] = mapped_column(JSON)
    redirect_hops: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    response_time_ms: Mapped[int | None] = mapped_column(Integer)
    content_type: Mapped[str | None] = mapped_column(String(300))
    content_length: Mapped[int | None] = mapped_column(Integer)
    error_category: Mapped[str | None] = mapped_column(String(60), index=True)
    error_message: Mapped[str | None] = mapped_column(Text)
    previous_status: Mapped[int | None] = mapped_column(Integer)
    previous_error_category: Mapped[str | None] = mapped_column(String(60))
    status_changed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    change_type: Mapped[str | None] = mapped_column(String(60))
    checked_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )

    run: Mapped["HttpCheckRun"] = relationship(back_populates="results")
    target_page: Mapped["TargetPage | None"] = relationship(back_populates="http_results")


class CrawlRun(TimestampMixin, Base):
    __tablename__ = "crawl_runs"
    __table_args__ = (Index("ix_crawl_runs_project_created", "project_id", "created_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int | None] = mapped_column(
        ForeignKey("projects.id", ondelete="SET NULL"), index=True
    )
    label: Mapped[str | None] = mapped_column(String(300))
    start_url: Mapped[str] = mapped_column(String(2048), nullable=False)
    allowed_hosts: Mapped[list[Any] | None] = mapped_column(JSON)
    seed_urls: Mapped[list[Any] | None] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(40), default="pending", nullable=False, index=True)
    total_pages: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    crawled_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    error_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    broken_link_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    max_depth: Mapped[int] = mapped_column(Integer, default=4, nullable=False)
    max_pages: Mapped[int] = mapped_column(Integer, default=250, nullable=False)
    concurrency: Mapped[int] = mapped_column(Integer, default=3, nullable=False)
    per_host_delay: Mapped[float] = mapped_column(Float, default=1.0, nullable=False)
    include_patterns: Mapped[str | None] = mapped_column(Text)
    exclude_patterns: Mapped[str | None] = mapped_column(Text)
    include_subdomains: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    respect_robots: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    use_sitemap: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    robots_status: Mapped[str | None] = mapped_column(String(200))
    sitemap_status: Mapped[str | None] = mapped_column(String(200))
    job_id: Mapped[str | None] = mapped_column(String(120), index=True)
    triggered_by: Mapped[str | None] = mapped_column(String(80), default="team")
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    error_message: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)

    pages: Mapped[list["CrawlPage"]] = relationship(
        back_populates="run", cascade="all, delete-orphan"
    )
    links: Mapped[list["DiscoveredLink"]] = relationship(
        back_populates="run", cascade="all, delete-orphan"
    )


class CrawlPage(Base):
    __tablename__ = "crawl_pages"
    __table_args__ = (
        Index("ix_crawl_pages_run_status", "run_id", "http_status"),
        Index("ix_crawl_pages_run_url", "run_id", "url"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(
        ForeignKey("crawl_runs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    project_id: Mapped[int | None] = mapped_column(
        ForeignKey("projects.id", ondelete="SET NULL"), index=True
    )
    url: Mapped[str] = mapped_column(String(2048), nullable=False)
    final_url: Mapped[str | None] = mapped_column(String(2048))
    http_status: Mapped[int | None] = mapped_column(Integer, index=True)
    content_type: Mapped[str | None] = mapped_column(String(300))
    depth: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    redirect_chain: Mapped[list[Any] | None] = mapped_column(JSON)
    title: Mapped[str | None] = mapped_column(Text)
    meta_description: Mapped[str | None] = mapped_column(Text)
    canonical_url: Mapped[str | None] = mapped_column(String(2048))
    canonical_status: Mapped[int | None] = mapped_column(Integer)
    canonical_error: Mapped[str | None] = mapped_column(String(300))
    meta_robots: Mapped[str | None] = mapped_column(String(500))
    h1: Mapped[list[Any] | None] = mapped_column(JSON)
    h2: Mapped[list[Any] | None] = mapped_column(JSON)
    word_count: Mapped[int | None] = mapped_column(Integer)
    image_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    images_missing_alt: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    internal_links_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    external_links_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    is_orphan: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False, index=True)
    error_category: Mapped[str | None] = mapped_column(String(60))
    error_message: Mapped[str | None] = mapped_column(Text)
    response_time_ms: Mapped[int | None] = mapped_column(Integer)
    checked_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )

    run: Mapped["CrawlRun"] = relationship(back_populates="pages")
    links: Mapped[list["DiscoveredLink"]] = relationship(
        back_populates="source_page", cascade="all, delete-orphan"
    )


class DiscoveredLink(Base):
    __tablename__ = "discovered_links"
    __table_args__ = (
        Index("ix_discovered_links_run", "run_id", "id"),
        Index("ix_discovered_links_run_broken", "run_id", "is_broken"),
        Index("ix_discovered_links_target", "target_url"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(
        ForeignKey("crawl_runs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    source_page_id: Mapped[int | None] = mapped_column(
        ForeignKey("crawl_pages.id", ondelete="CASCADE"), index=True
    )
    source_url: Mapped[str] = mapped_column(String(2048), nullable=False)
    target_url: Mapped[str] = mapped_column(String(2048), nullable=False)
    final_url: Mapped[str | None] = mapped_column(String(2048))
    link_text: Mapped[str | None] = mapped_column(Text)
    rel: Mapped[str | None] = mapped_column(String(300))
    is_internal: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False, index=True)
    is_external: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False, index=True)
    http_status: Mapped[int | None] = mapped_column(Integer)
    error_category: Mapped[str | None] = mapped_column(String(60))
    is_broken: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    run: Mapped["CrawlRun"] = relationship(back_populates="links")
    source_page: Mapped["CrawlPage | None"] = relationship(back_populates="links")


class BacklinkCheckRun(TimestampMixin, Base):
    __tablename__ = "backlink_check_runs"
    __table_args__ = (Index("ix_backlink_runs_project_created", "project_id", "created_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int | None] = mapped_column(
        ForeignKey("projects.id", ondelete="SET NULL"), index=True
    )
    run_type: Mapped[str] = mapped_column(String(40), default="manual", nullable=False)
    status: Mapped[str] = mapped_column(String(40), default="pending", nullable=False, index=True)
    label: Mapped[str | None] = mapped_column(String(300))
    scope: Mapped[str | None] = mapped_column(String(80))
    anchor_match_mode: Mapped[str] = mapped_column(String(20), default="strict", nullable=False)
    total_placements: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    checked_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    found_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    missing_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    attention_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    inconclusive_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    pending_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    changed_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    current_index: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    job_id: Mapped[str | None] = mapped_column(String(120), index=True)
    scan_schedule_id: Mapped[int | None] = mapped_column(
        ForeignKey("scan_schedules.id", ondelete="SET NULL")
    )
    triggered_by: Mapped[str | None] = mapped_column(String(80), default="team")
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    error_message: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)

    results: Mapped[list["BacklinkCheckResult"]] = relationship(
        back_populates="run", cascade="all, delete-orphan"
    )


class BacklinkCheckResult(Base):
    __tablename__ = "backlink_check_results"
    __table_args__ = (
        Index("ix_backlink_results_run", "run_id", "id"),
        Index("ix_backlink_results_placement_checked", "placement_id", "checked_at"),
        Index("ix_backlink_results_status", "status"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(
        ForeignKey("backlink_check_runs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    placement_id: Mapped[int] = mapped_column(
        ForeignKey("backlink_placements.id", ondelete="CASCADE"), nullable=False, index=True
    )
    project_id: Mapped[int | None] = mapped_column(
        ForeignKey("projects.id", ondelete="SET NULL"), index=True
    )
    previous_status: Mapped[str | None] = mapped_column(String(60))
    status: Mapped[str] = mapped_column(String(60), nullable=False, index=True)
    change_type: Mapped[str | None] = mapped_column(String(60))
    source_url: Mapped[str | None] = mapped_column(String(2048))
    source_final_url: Mapped[str | None] = mapped_column(String(2048))
    source_http_status: Mapped[int | None] = mapped_column(Integer)
    target_http_status: Mapped[int | None] = mapped_column(Integer)
    expected_destination: Mapped[str | None] = mapped_column(String(2048))
    actual_destination: Mapped[str | None] = mapped_column(String(2048))
    expected_anchor: Mapped[str | None] = mapped_column(Text)
    actual_anchor: Mapped[str | None] = mapped_column(Text)
    rel: Mapped[str | None] = mapped_column(String(200))
    match_method: Mapped[str | None] = mapped_column(String(120))
    evidence_html: Mapped[str | None] = mapped_column(Text)
    error_details: Mapped[str | None] = mapped_column(Text)
    checked_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False, index=True
    )

    run: Mapped["BacklinkCheckRun"] = relationship(back_populates="results")
    placement: Mapped["BacklinkPlacement"] = relationship(back_populates="check_results")


class ScanSchedule(TimestampMixin, Base):
    __tablename__ = "scan_schedules"
    __table_args__ = (
        UniqueConstraint("project_id", "scan_type", name="uq_schedule_project_type"),
        Index("ix_schedules_next_run", "is_enabled", "next_run_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    scan_type: Mapped[str] = mapped_column(String(40), nullable=False)
    frequency: Mapped[str] = mapped_column(String(20), default="weekly", nullable=False)
    time_of_day: Mapped[str] = mapped_column(String(5), default="02:00", nullable=False)
    weekday: Mapped[int | None] = mapped_column(Integer)  # 0 = Monday
    day_of_month: Mapped[int | None] = mapped_column(Integer)
    timezone: Mapped[str] = mapped_column(String(80), default="Asia/Kolkata", nullable=False)
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False, index=True)
    retry_count: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)

    project: Mapped["Project"] = relationship(back_populates="schedules")


class ScanJobEvent(Base):
    __tablename__ = "scan_job_events"
    __table_args__ = (Index("ix_job_events_job", "job_id", "created_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    job_id: Mapped[str | None] = mapped_column(String(120), index=True)
    run_id: Mapped[int | None] = mapped_column(Integer)
    run_type: Mapped[str | None] = mapped_column(String(40))
    project_id: Mapped[int | None] = mapped_column(
        ForeignKey("projects.id", ondelete="SET NULL"), index=True
    )
    level: Mapped[str] = mapped_column(String(20), default="info", nullable=False)
    event_type: Mapped[str] = mapped_column(String(60), nullable=False)
    message: Mapped[str | None] = mapped_column(Text)
    progress: Mapped[int | None] = mapped_column(Integer)
    http_run_id: Mapped[int | None] = mapped_column(
        ForeignKey("http_check_runs.id", ondelete="CASCADE")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False, index=True
    )

    http_run: Mapped["HttpCheckRun | None"] = relationship(back_populates="events")


class ImportBatch(TimestampMixin, Base):
    __tablename__ = "import_batches"
    __table_args__ = (Index("ix_import_batches_sha", "file_sha256"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int | None] = mapped_column(
        ForeignKey("projects.id", ondelete="SET NULL"), index=True
    )
    # "backlinks" for the multi-sheet workbook importer, "pages" for the
    # website-page inventory importer. Kept as a short string so new import
    # kinds do not need a schema change.
    kind: Mapped[str] = mapped_column(
        String(20), default="backlinks", nullable=False, index=True
    )
    file_name: Mapped[str] = mapped_column(String(500), nullable=False)
    stored_path: Mapped[str | None] = mapped_column(String(1000))
    file_type: Mapped[str] = mapped_column(String(20), nullable=False)
    file_sha256: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(40), default="preview", nullable=False, index=True)
    sheet_names: Mapped[list[Any] | None] = mapped_column(JSON)
    mapping: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    summary: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    total_rows: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    imported_rows: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    skipped_rows: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    error_rows: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    duplicate_rows: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    target_pages_created: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    placements_created: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)

    project: Mapped["Project | None"] = relationship()
    errors: Mapped[list["ImportErrorRecord"]] = relationship(
        back_populates="batch", cascade="all, delete-orphan"
    )


class ImportErrorRecord(Base):
    __tablename__ = "import_errors"
    __table_args__ = (Index("ix_import_errors_batch", "batch_id", "severity"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    batch_id: Mapped[int] = mapped_column(
        ForeignKey("import_batches.id", ondelete="CASCADE"), nullable=False, index=True
    )
    sheet_name: Mapped[str | None] = mapped_column(String(200))
    row_number: Mapped[int | None] = mapped_column(Integer)
    column_name: Mapped[str | None] = mapped_column(String(200))
    severity: Mapped[str] = mapped_column(String(20), default="error", nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    raw_value: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )

    batch: Mapped["ImportBatch"] = relationship(back_populates="errors")


class ApplicationSetting(TimestampMixin, Base):
    __tablename__ = "application_settings"

    key: Mapped[str] = mapped_column(String(120), primary_key=True)
    value: Mapped[str | None] = mapped_column(Text)


class GscPerformanceRow(TimestampMixin, Base):
    """Daily Search Console performance snapshot row.

    Stored idempotently by (project, property, date, query, page, country, device)
    so scheduled syncs can refresh recent days without duplicates.
    """

    __tablename__ = "gsc_performance_rows"
    __table_args__ = (
        UniqueConstraint(
            "project_id",
            "property_url",
            "date",
            "query",
            "page",
            "country",
            "device",
            name="uq_gsc_perf_row",
        ),
        Index("ix_gsc_perf_project_date", "project_id", "date"),
        Index("ix_gsc_perf_property_date", "property_url", "date"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    property_url: Mapped[str] = mapped_column(String(500), nullable=False)
    date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    query: Mapped[str] = mapped_column(String(1000), default="", nullable=False)
    page: Mapped[str] = mapped_column(Text, default="", nullable=False)
    country: Mapped[str] = mapped_column(String(10), default="", nullable=False)
    device: Mapped[str] = mapped_column(String(20), default="", nullable=False)
    clicks: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    impressions: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    ctr: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    position: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    data_state: Mapped[str] = mapped_column(String(20), default="final", nullable=False)
    pulled_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )

    project: Mapped["Project"] = relationship()


class RolePermission(TimestampMixin, Base):
    """A per-role feature toggle managed by an administrator.

    Rows are sparse: a missing row means the catalogue default applies, so a new
    permission can ship without a data backfill.
    """

    __tablename__ = "role_permissions"
    __table_args__ = (
        UniqueConstraint("role", "permission", name="uq_role_permission"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    role: Mapped[str] = mapped_column(String(20), default="user", nullable=False, index=True)
    permission: Mapped[str] = mapped_column(String(80), nullable=False, index=True)
    allowed: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class LoginAttempt(Base):
    __tablename__ = "login_attempts"
    __table_args__ = (Index("ix_login_attempts_ip_time", "ip_address", "attempted_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    ip_address: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    username: Mapped[str | None] = mapped_column(String(200))
    success: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    attempted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False, index=True
    )


class Submission(TimestampMixin, Base):
    """A user's claimed set of backlinks for one project and period."""

    __tablename__ = "submissions"
    __table_args__ = (
        Index("ix_submissions_project_created", "project_id", "created_at"),
        Index("ix_submissions_user_status", "user_id", "status"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    period_label: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    file_name: Mapped[str | None] = mapped_column(String(500))
    # checking | draft | review | returned | approved
    status: Mapped[str] = mapped_column(
        String(20), default="checking", nullable=False, index=True
    )
    # upload = publisher spreadsheet, pages = admin selection of site pages
    kind: Mapped[str] = mapped_column(
        String(20), default="upload", nullable=False, index=True
    )
    # Per-submission expected placements per target (falls back to project).
    placements_per_target: Mapped[int | None] = mapped_column(Integer)
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    declared_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    valid_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    verified_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    flagged_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    approved_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    returned_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    error_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    summary: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    admin_message: Mapped[str | None] = mapped_column(Text)
    run_id: Mapped[int | None] = mapped_column(
        ForeignKey("backlink_check_runs.id", ondelete="SET NULL"), index=True
    )
    reviewed_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # A locked submission can be opened for a publisher by an administrator.
    # The reason is kept with the row for the audit trail and cleared when the
    # publisher submits again.
    edit_authorised_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    edit_authorised_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    edit_authorised_reason: Mapped[str | None] = mapped_column(Text)

    project: Mapped["Project"] = relationship(back_populates="submissions")
    user: Mapped["User | None"] = relationship(
        back_populates="submissions", foreign_keys=[user_id]
    )
    reviewed_by: Mapped["User | None"] = relationship(foreign_keys=[reviewed_by_id])
    edit_authorised_by: Mapped["User | None"] = relationship(
        foreign_keys=[edit_authorised_by_id]
    )
    placements: Mapped[list["BacklinkPlacement"]] = relationship(
        back_populates="submission", cascade="all, delete-orphan"
    )
    payout: Mapped["Payout | None"] = relationship(back_populates="submission")


class Payout(TimestampMixin, Base):
    """A payable count of approved links. Deliberately simple: count x rate."""

    __tablename__ = "payouts"
    __table_args__ = (
        Index("ix_payouts_user_status", "user_id", "status"),
        Index("ix_payouts_project_created", "project_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    submission_id: Mapped[int | None] = mapped_column(
        ForeignKey("submissions.id", ondelete="SET NULL"), unique=True
    )
    period_label: Mapped[str] = mapped_column(String(40), nullable=False)
    link_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    rate: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    amount: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    adjustment_total: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    notes: Mapped[str | None] = mapped_column(Text)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    # due | awaiting_acceptance | accepted(paid) | disputed
    status: Mapped[str] = mapped_column(
        String(20), default="due", nullable=False, index=True
    )
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    note: Mapped[str | None] = mapped_column(Text)
    created_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )

    # Payment acceptance workflow (admin marks paid -> publisher accepts).
    marked_paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    marked_paid_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    accepted_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    dispute_message: Mapped[str | None] = mapped_column(Text)
    disputed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    project: Mapped["Project"] = relationship(back_populates="payouts")
    user: Mapped["User | None"] = relationship(foreign_keys=[user_id])
    submission: Mapped["Submission | None"] = relationship(back_populates="payout")
    placements: Mapped[list["BacklinkPlacement"]] = relationship(back_populates="payout")
    adjustments: Mapped[list["PayoutAdjustment"]] = relationship(back_populates="payout")


class PayoutAdjustment(TimestampMixin, Base):
    """A debit or credit carried into the next payout for a publisher.

    A lost link that the admin chooses to deduct creates a negative adjustment.
    It stays ``pending`` until a payout is generated, then it is applied and the
    original amount is preserved for the audit trail.
    """

    __tablename__ = "payout_adjustments"
    __table_args__ = (
        Index("ix_adjustments_user_status", "user_id", "status"),
        Index("ix_adjustments_project_created", "project_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    submission_id: Mapped[int | None] = mapped_column(
        ForeignKey("submissions.id", ondelete="SET NULL"), index=True
    )
    placement_id: Mapped[int | None] = mapped_column(
        ForeignKey("backlink_placements.id", ondelete="SET NULL"), index=True
    )
    recheck_issue_id: Mapped[int | None] = mapped_column(
        ForeignKey("recheck_issues.id", ondelete="SET NULL"), index=True
    )
    amount: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    reason: Mapped[str | None] = mapped_column(Text)
    # pending | applied | waived
    status: Mapped[str] = mapped_column(
        String(20), default="pending", nullable=False, index=True
    )
    applied_payout_id: Mapped[int | None] = mapped_column(
        ForeignKey("payouts.id", ondelete="SET NULL"), index=True
    )
    created_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )

    project: Mapped["Project"] = relationship(back_populates="adjustments")
    user: Mapped["User | None"] = relationship(foreign_keys=[user_id])
    submission: Mapped["Submission | None"] = relationship()
    placement: Mapped["BacklinkPlacement | None"] = relationship()
    issue: Mapped["RecheckIssue | None"] = relationship(back_populates="adjustment")
    payout: Mapped["Payout | None"] = relationship(back_populates="adjustments")


class RecheckIssue(TimestampMixin, Base):
    """A change found by a recrawl that an admin reviews and acts on."""

    __tablename__ = "recheck_issues"
    __table_args__ = (
        Index("ix_recheck_issues_status_created", "status", "created_at"),
        Index("ix_recheck_issues_project", "project_id", "status"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    placement_id: Mapped[int] = mapped_column(
        ForeignKey("backlink_placements.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    run_id: Mapped[int | None] = mapped_column(
        ForeignKey("backlink_check_runs.id", ondelete="SET NULL"), index=True
    )
    result_id: Mapped[int | None] = mapped_column(
        ForeignKey("backlink_check_results.id", ondelete="SET NULL")
    )
    # lost | gained | anchor_changed | rel_changed | status_changed
    issue_type: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    # open | sent | replacement | deducted | waived | resolved
    status: Mapped[str] = mapped_column(
        String(20), default="open", nullable=False, index=True
    )
    previous_status: Mapped[str | None] = mapped_column(String(60))
    current_status: Mapped[str | None] = mapped_column(String(60))
    detected_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False, index=True
    )
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolved_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    resolution: Mapped[str | None] = mapped_column(String(40))
    admin_note: Mapped[str | None] = mapped_column(Text)
    publisher_note: Mapped[str | None] = mapped_column(Text)

    project: Mapped["Project"] = relationship(back_populates="recheck_issues")
    placement: Mapped["BacklinkPlacement"] = relationship(back_populates="recheck_issues")
    run: Mapped["BacklinkCheckRun | None"] = relationship()
    result: Mapped["BacklinkCheckResult | None"] = relationship()
    adjustment: Mapped["PayoutAdjustment | None"] = relationship(
        back_populates="issue", uselist=False
    )


class AuditEvent(Base):
    __tablename__ = "audit_events"
    __table_args__ = (Index("ix_audit_created", "created_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    actor_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    actor_name: Mapped[str | None] = mapped_column(String(80))
    action: Mapped[str] = mapped_column(String(80), nullable=False, index=True)
    entity_type: Mapped[str | None] = mapped_column(String(60))
    entity_id: Mapped[int | None] = mapped_column(Integer)
    detail: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )


class SeoReportTeamMember(TimestampMixin, Base):
    __tablename__ = "seo_report_team_members"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(20), default="active", nullable=False)
    leave_date: Mapped[date | None] = mapped_column(Date)


class SeoReportTeamMemberLeave(TimestampMixin, Base):
    __tablename__ = "seo_report_team_member_leaves"
    __table_args__ = (
        Index("ix_seo_team_member_leaves_member_date", "team_member_id", "date"),
        Index("ix_seo_team_member_leaves_member_range", "team_member_id", "start_date", "end_date"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    team_member_id: Mapped[int] = mapped_column(
        ForeignKey("seo_report_team_members.id", ondelete="CASCADE"), nullable=False, index=True
    )
    date: Mapped[date | None] = mapped_column(Date, nullable=True)  # legacy, kept for compat/backfill
    start_date: Mapped[date | None] = mapped_column(Date, nullable=True, index=True)
    end_date: Mapped[date | None] = mapped_column(Date, nullable=True, index=True)
    leave_type: Mapped[str] = mapped_column(String(40), default="leave", nullable=False)
    reason: Mapped[str | None] = mapped_column(Text)
    duration_days: Mapped[float] = mapped_column(Float, default=1.0, nullable=False)

    team_member: Mapped["SeoReportTeamMember"] = relationship()

    @property
    def leave_start(self) -> date | None:
        return self.start_date or self.date

    @property
    def leave_end(self) -> date | None:
        return self.end_date or self.start_date or self.date


class SeoReportProject(TimestampMixin, Base):
    __tablename__ = "seo_report_projects"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False, index=True)
    website_url: Mapped[str | None] = mapped_column(String(2048))
    status: Mapped[str] = mapped_column(String(20), default="active", nullable=False, index=True)
    assigned_to_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    team_member_id: Mapped[int | None] = mapped_column(
        ForeignKey("seo_report_team_members.id", ondelete="SET NULL"), index=True
    )
    start_date: Mapped[date | None] = mapped_column(Date)
    end_date: Mapped[date | None] = mapped_column(Date)

    assigned_to: Mapped["User | None"] = relationship(foreign_keys=[assigned_to_id])
    team_member: Mapped["SeoReportTeamMember | None"] = relationship()
    pages: Mapped[list["SeoReportPage"]] = relationship(
        back_populates="project", cascade="all, delete-orphan"
    )


class SeoReportPage(TimestampMixin, Base):
    __tablename__ = "seo_report_pages"
    __table_args__ = (
        Index("ix_seo_report_pages_project_url", "project_id", "url", unique=True),
        Index("ix_seo_report_pages_project_type", "project_id", "page_type"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("seo_report_projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    url: Mapped[str] = mapped_column(String(2048), nullable=False)
    page_type: Mapped[str] = mapped_column(String(40), default="other", nullable=False, index=True)
    source: Mapped[str] = mapped_column(String(40), default="sitemap", nullable=False)
    title: Mapped[str | None] = mapped_column(String(500))
    last_crawled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sitemap_lastmod: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    http_status: Mapped[int | None] = mapped_column(Integer)

    project: Mapped["SeoReportProject"] = relationship(back_populates="pages")


class SeoReportImpression(TimestampMixin, Base):
    __tablename__ = "seo_report_impressions"
    __table_args__ = (
        Index("ix_seo_report_impressions_project_date", "project_id", "date", unique=True),
        Index("ix_seo_report_impressions_date", "date"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("seo_report_projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    date: Mapped[date] = mapped_column(Date, nullable=False)
    impressions: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    project: Mapped["SeoReportProject"] = relationship()


class SeoReportRankingTarget(TimestampMixin, Base):
    __tablename__ = "seo_report_ranking_targets"
    __table_args__ = (
        Index("ix_seo_ranking_targets_project_url_keyword", "project_id", "url", "keyword", unique=True),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("seo_report_projects.id", ondelete="CASCADE"), nullable=False, index=True)
    page_name: Mapped[str | None] = mapped_column(String(500))
    url: Mapped[str] = mapped_column(String(2048), nullable=False)
    keyword: Mapped[str] = mapped_column(String(500), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    project: Mapped["SeoReportProject"] = relationship()
    updates: Mapped[list["SeoReportRankingUpdate"]] = relationship(back_populates="target", cascade="all, delete-orphan")


class SeoReportRankingUpdate(TimestampMixin, Base):
    __tablename__ = "seo_report_ranking_updates"
    __table_args__ = (
        Index("ix_seo_ranking_updates_target_date", "target_id", "checked_date"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    target_id: Mapped[int] = mapped_column(ForeignKey("seo_report_ranking_targets.id", ondelete="CASCADE"), nullable=False, index=True)
    checked_date: Mapped[date] = mapped_column(Date, nullable=False)
    position: Mapped[int | None] = mapped_column(Integer)
    serp_page: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(30), default="not_ranking", nullable=False)
    note: Mapped[str | None] = mapped_column(String(500))
    status_date: Mapped[date | None] = mapped_column(Date, nullable=True)

    target: Mapped["SeoReportRankingTarget"] = relationship(back_populates="updates")


class MasterLink(TimestampMixin, Base):
    __tablename__ = "master_links"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    url: Mapped[str] = mapped_column(Text, nullable=False)
    category: Mapped[str] = mapped_column(String(120), nullable=False, default="General", index=True)
    login_details: Mapped[str | None] = mapped_column(Text)
    notes: Mapped[str | None] = mapped_column(Text)
    is_important: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False, index=True)
    is_pinned: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False, index=True)
    is_archived: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False, index=True)
    added_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)


class SeoReportDabl(TimestampMixin, Base):
    __tablename__ = "seo_report_dabl"
    __table_args__ = (
        Index("ix_seo_report_dabl_project_date", "project_id", "date", unique=True),
        Index("ix_seo_report_dabl_date", "date"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("seo_report_projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    date: Mapped[date] = mapped_column(Date, nullable=False)
    # With WWW metrics
    domain_authority: Mapped[int | None] = mapped_column(Integer)
    backlinks: Mapped[str | None] = mapped_column(String(50))
    backlinks_dofollow: Mapped[str | None] = mapped_column(String(50))
    referring_domains: Mapped[str | None] = mapped_column(String(50))
    referring_domains_dofollow: Mapped[str | None] = mapped_column(String(50))
    # Without WWW metrics
    domain_authority_nowww: Mapped[int | None] = mapped_column(Integer)
    backlinks_nowww: Mapped[str | None] = mapped_column(String(50))
    backlinks_dofollow_nowww: Mapped[str | None] = mapped_column(String(50))
    referring_domains_nowww: Mapped[str | None] = mapped_column(String(50))
    referring_domains_dofollow_nowww: Mapped[str | None] = mapped_column(String(50))

    project: Mapped["SeoReportProject"] = relationship()


class SeoReportWeeklyReport(TimestampMixin, Base):
    __tablename__ = "seo_report_weekly_reports"
    __table_args__ = (
        Index("ix_seo_report_weekly_reports_project_date", "project_id", "report_date"),
        Index("ix_seo_report_weekly_reports_date", "report_date"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("seo_report_projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    project_name_snapshot: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    project_start_date: Mapped[date | None] = mapped_column(Date)
    report_date: Mapped[date] = mapped_column(Date, nullable=False)
    status: Mapped[str] = mapped_column(String(40), nullable=False, default="In Progress")
    client_greeting: Mapped[str] = mapped_column(String(200), nullable=False, default="Dear Client,")
    intro_text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    overview_items: Mapped[list[Any] | None] = mapped_column(JSON)
    onpage_title: Mapped[str] = mapped_column(String(200), nullable=False, default="ON-PAGE :")
    onpage_items: Mapped[list[Any] | None] = mapped_column(JSON)
    offpage_title: Mapped[str] = mapped_column(String(200), nullable=False, default="OFF PAGE:")
    offpage_items: Mapped[list[Any] | None] = mapped_column(JSON)
    closing_text: Mapped[str] = mapped_column(Text, nullable=False, default="Best regards,\nFreshora Digital Technologies")

    project: Mapped["SeoReportProject"] = relationship()
