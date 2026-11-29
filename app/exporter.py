"""XLSX, CSV and HTML report generation with formula-injection protection."""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from sqlalchemy import select
from sqlalchemy.orm import Session

from .constants import (
    ACCESS_RESTRICTED_CODES,
    LINK_MISSING,
    MISSING_STATUSES,
    VERIFIED_STATUSES,
    status_category,
)
from .dashboard import get_dashboard_data, latest_http_results, parse_range
from .models import (
    BacklinkCheckResult,
    BacklinkCheckRun,
    BacklinkPlacement,
    CrawlPage,
    CrawlRun,
    HttpCheckResult,
    HttpCheckRun,
    LinkImpactScore,
    Project,
    TargetPage,
)


@dataclass
class ReportData:
    report_type: str
    title: str
    generated_at: datetime
    summary: list[tuple[str, str]] = field(default_factory=list)
    headers: list[str] = field(default_factory=list)
    rows: list[list[Any]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    filename: str = "report"


def sanitize_cell(value: Any) -> Any:
    """Prevent spreadsheet formula injection in exported cells."""
    if isinstance(value, datetime):
        return value.replace(tzinfo=None).isoformat(sep=" ")
    if value is None:
        return ""
    if isinstance(value, (int, float, bool)):
        return value
    text = str(value)
    if text[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text
    return text


def safe_filename(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", value).strip("-")
    return cleaned[:120] or "report"


def _fmt_dt(value: datetime | None) -> str:
    if not value:
        return ""
    return value.strftime("%Y-%m-%d %H:%M UTC")


def _recommend_http(result: HttpCheckResult) -> str:
    status = result.http_status
    if status is None:
        return "Retry and investigate DNS, TLS, timeout or connection error."
    if status in ACCESS_RESTRICTED_CODES:
        return "Access restricted; verify manually. Not counted as confirmed broken."
    if status in {404, 410}:
        return "Restore the page or update/remove links pointing to it."
    if 400 <= status < 500:
        return "Fix the request/page error and re-check."
    if 500 <= status < 600:
        return "Retry later; inspect server logs and application health."
    if result.redirect_hops > 0:
        return "Update internal links to the final URL if the redirect is permanent."
    return "No action required."


def _recommend_placement(placement: BacklinkPlacement) -> str:
    status = placement.verification_status
    mapping = {
        "Needs Source URL": "Add the source page URL, then verify the placement.",
        "Pending Verification": "Run backlink verification.",
        "Link Missing": "Contact the publisher or restore the link.",
        "Wrong Destination": "Ask the publisher to correct the link destination.",
        "Anchor Text Mismatch": "Ask the publisher to update the anchor text.",
        "Nofollow": "Review whether a nofollow link meets the campaign requirement.",
        "Sponsored": "Review the sponsored attribute and disclosure requirements.",
        "UGC": "Review the UGC attribute and link quality.",
        "Source Page Redirect": "Update the source URL to its final destination and re-check.",
        "Source Page 404": "Replace the removed source page or request restoration.",
        "Source Page 410": "Replace the removed source page.",
        "Source Page Server Error": "Retry later and monitor the publisher's server.",
        "Target Page Error": "Fix the target page before relying on this backlink.",
        "Timeout": "Retry the source page later.",
        "Access Blocked": "Verify manually; the publisher blocks automated requests.",
        "Parsing Error": "Inspect the source page HTML manually.",
        "Verification Inconclusive": "Retry and inspect the source page manually.",
        "DNS Failure": "Check the source hostname and retry.",
        "TLS/SSL Error": "Check the source site certificate and retry.",
        "Connection Error": "Retry later; the source server could not be reached.",
    }
    return mapping.get(status, "Review this placement manually.")


def _project_names(db: Session) -> dict[int, str]:
    return {p.id: p.name for p in db.execute(select(Project)).scalars().all()}


def _overview_report(db: Session, project_id: int | None, start_date, end_date) -> ReportData:
    data = get_dashboard_data(
        db, project_id=project_id, start_date=start_date, end_date=end_date
    )
    summary = data["summary"]
    report = ReportData(
        report_type="overview",
        title="SEO overview report",
        generated_at=datetime.now(timezone.utc),
        summary=[
            ("Total projects", str(summary["total_projects"])),
            ("Target URLs", str(summary["target_urls"])),
            ("Unique target URLs", str(summary["unique_target_urls"])),
            ("Planned backlink placements", str(summary["planned_placements"])),
            ("Backlinks verified", str(summary["verified"])),
            ("Backlinks missing", str(summary["missing"])),
            ("Backlinks requiring attention", str(summary["attention"])),
            ("Source URLs still missing", str(summary["source_missing"])),
            ("HTTP 4xx errors (confirmed)", str(summary["http_4xx"])),
            ("HTTP 5xx errors", str(summary["http_5xx"])),
            ("Redirects detected", str(summary["redirects"])),
            ("Timeouts / inaccessible", str(summary["inaccessible"])),
            ("Access restricted (not broken)", str(summary["access_restricted"])),
            ("Success rate", f"{summary['success_rate']}%"),
            ("Last scan", _fmt_dt(summary["last_scan_at"]) or "Never"),
            ("Changes since last completed scan", str(summary["changes_since_last_scan"])),
        ],
        headers=[
            "Project",
            "Target URLs",
            "Unique URLs",
            "Placements",
            "Verified",
            "Missing",
            "Needs Source URL",
            "Last scan",
        ],
        notes=[
            "Inaccessible, blocked or timed-out pages are not counted as confirmed "
            "missing backlinks.",
            "A source or target page returning HTTP 200 is not proof that a link exists; "
            "the source HTML must contain the link.",
        ],
        filename="seo-overview",
    )
    for project in data["projects"]:
        targets = db.execute(
            select(TargetPage).where(TargetPage.project_id == project.id)
        ).scalars().all()
        placements = db.execute(
            select(BacklinkPlacement).where(
                BacklinkPlacement.project_id == project.id,
                BacklinkPlacement.is_active.is_(True),
            )
        ).scalars().all()
        last = db.execute(
            select(HttpCheckRun)
            .where(
                HttpCheckRun.project_id == project.id,
                HttpCheckRun.deleted_at.is_(None),
            )
            .order_by(HttpCheckRun.created_at.desc())
            .limit(1)
        ).scalar_one_or_none()
        report.rows.append(
            [
                project.name,
                len(targets),
                len({t.url for t in targets}),
                len(placements),
                sum(1 for p in placements if p.verification_status in VERIFIED_STATUSES),
                sum(1 for p in placements if p.verification_status in MISSING_STATUSES),
                sum(1 for p in placements if not p.source_page_url),
                _fmt_dt(last.completed_at if last else None),
            ]
        )
    return report


def _project_report(db: Session, project_id: int | None, start_date, end_date) -> ReportData:
    if project_id is None:
        return _overview_report(db, None, start_date, end_date)
    project = db.get(Project, project_id)
    if project is None:
        raise ValueError("Project not found")
    placements = db.execute(
        select(BacklinkPlacement).where(
            BacklinkPlacement.project_id == project.id,
            BacklinkPlacement.is_active.is_(True),
        )
    ).scalars().all()
    targets = db.execute(
        select(TargetPage)
        .where(TargetPage.project_id == project.id)
        .order_by(TargetPage.id)
    ).scalars().all()
    verified = sum(1 for p in placements if p.verification_status in VERIFIED_STATUSES)
    missing = sum(1 for p in placements if p.verification_status in MISSING_STATUSES)
    attention = sum(
        1
        for p in placements
        if status_category(p.verification_status) in {"problem", "attention", "inconclusive"}
        and p.verification_status != LINK_MISSING
    )
    report = ReportData(
        report_type="project",
        title=f"Project report — {project.name}",
        generated_at=datetime.now(timezone.utc),
        summary=[
            ("Project", project.name),
            ("Website", project.website_url or "Not set"),
            ("Target URL rows", str(len(targets))),
            ("Unique target URLs", str(len({t.url for t in targets}))),
            ("Planned placements", str(len(placements))),
            ("Verified", str(verified)),
            ("Missing", str(missing)),
            ("Requiring attention", str(attention)),
            ("Source URLs missing", str(sum(1 for p in placements if not p.source_page_url))),
        ],
        headers=[
            "Target URL",
            "Page name",
            "Primary keyword",
            "Duplicate row",
            "Source URL",
            "Anchor",
            "Verification status",
            "Source HTTP",
            "Target HTTP",
            "Last checked",
            "Recommended action",
        ],
        notes=[
            "Duplicate target rows are preserved and flagged; they are never silently deleted.",
            "Needs Source URL means no source page exists yet and cannot be counted as missing.",
        ],
        filename=f"project-{safe_filename(project.name)}",
    )
    for target in targets:
        target_placements = [
            p for p in placements if p.target_page_id == target.id
        ] or [None]
        for placement in target_placements:
            report.rows.append(
                [
                    target.url,
                    target.page_label or "",
                    target.primary_keyword or "",
                    "Yes" if target.is_duplicate else "No",
                    placement.source_page_url if placement else "",
                    placement.expected_anchor_text if placement else "",
                    placement.verification_status if placement else "No placement",
                    placement.source_http_status if placement else "",
                    placement.target_http_status if placement else "",
                    _fmt_dt(placement.last_checked_at) if placement else "",
                    _recommend_placement(placement) if placement else "Create a placement",
                ]
            )
    return report


def _http_errors_report(db: Session, project_id: int | None, start_date, end_date) -> ReportData:
    start, end = parse_range(start_date, end_date)
    results = latest_http_results(db, project_id=project_id, start=start, end=end)
    names = _project_names(db)
    filtered = [
        r
        for r in results
        if r.error_category
        or r.http_status is None
        or (r.http_status and r.http_status >= 400)
        or r.redirect_hops > 0
    ]
    report = ReportData(
        report_type="http-errors",
        title="HTTP errors and inaccessible URLs",
        generated_at=datetime.now(timezone.utc),
        summary=[
            ("URLs in report", str(len(filtered))),
            ("4xx confirmed", str(sum(1 for r in filtered if r.http_status and 400 <= r.http_status < 500 and r.http_status not in ACCESS_RESTRICTED_CODES))),
            ("5xx", str(sum(1 for r in filtered if r.http_status and r.http_status >= 500))),
            ("Access restricted (403/401/429)", str(sum(1 for r in filtered if r.http_status in ACCESS_RESTRICTED_CODES))),
            ("No HTTP response", str(sum(1 for r in filtered if r.http_status is None))),
            ("Redirects detected", str(sum(1 for r in filtered if r.redirect_hops > 0))),
            ("Scan date", _fmt_dt(filtered[0].checked_at) if filtered else "No results"),
        ],
        headers=[
            "Project",
            "URL",
            "HTTP status",
            "Final URL",
            "Redirect hops",
            "Error category",
            "Previous status",
            "Status changed",
            "Method",
            "Response ms",
            "Checked at",
            "Recommended action",
        ],
        notes=[
            "Status 0 is never used for transport failures. No HTTP response is stored as blank/null.",
            "403, 401 and 429 are treated as access restrictions, not confirmed broken links.",
        ],
        filename="http-errors",
    )
    for result in filtered:
        report.rows.append(
            [
                names.get(result.project_id or -1, ""),
                result.url,
                result.http_status if result.http_status is not None else "",
                result.final_url or "",
                result.redirect_hops,
                result.error_category or "",
                result.previous_status if result.previous_status is not None else "",
                "Yes" if result.status_changed else "No",
                result.method or "",
                result.response_time_ms if result.response_time_ms is not None else "",
                _fmt_dt(result.checked_at),
                _recommend_http(result),
            ]
        )
    return report


def _placements_report(
    db: Session,
    project_id: int | None,
    start_date,
    end_date,
    *,
    missing_only: bool = False,
) -> ReportData:
    stmt = select(BacklinkPlacement).where(BacklinkPlacement.is_active.is_(True))
    if project_id is not None:
        stmt = stmt.where(BacklinkPlacement.project_id == project_id)
    if missing_only:
        stmt = stmt.where(BacklinkPlacement.verification_status == LINK_MISSING)
    placements = db.execute(stmt.order_by(BacklinkPlacement.id)).scalars().all()
    names = _project_names(db)
    verified = sum(1 for p in placements if p.verification_status in VERIFIED_STATUSES)
    missing = sum(1 for p in placements if p.verification_status in MISSING_STATUSES)
    report = ReportData(
        report_type="missing-backlinks" if missing_only else "placements",
        title="Missing backlinks" if missing_only else "Backlink placement report",
        generated_at=datetime.now(timezone.utc),
        summary=[
            ("Placements", str(len(placements))),
            ("Verified", str(verified)),
            ("Missing", str(missing)),
            ("Needs Source URL", str(sum(1 for p in placements if not p.source_page_url))),
            ("Success rate", f"{round(100 * verified / len(placements), 1) if placements else 0}%"),
        ],
        headers=[
            "Project",
            "Placement ID",
            "Target URL",
            "Source URL",
            "Expected anchor",
            "Actual anchor",
            "Expected destination",
            "Actual destination",
            "Rel",
            "Verification status",
            "Source HTTP",
            "Target HTTP",
            "First verified",
            "Last verified",
            "Error details",
            "Recommended action",
        ],
        notes=[
            "A link is only verified after the source page HTML contains a matching anchor.",
            "Needs Source URL and inaccessible results are not confirmed missing links.",
        ],
        filename="missing-backlinks" if missing_only else "backlink-placements",
    )
    for p in placements:
        report.rows.append(
            [
                names.get(p.project_id, ""),
                p.id,
                p.target_url,
                p.source_page_url or "",
                p.expected_anchor_text or "",
                p.actual_anchor_text or "",
                p.expected_destination_url or p.target_url,
                p.actual_destination_url or "",
                p.link_attribute or "",
                p.verification_status,
                p.source_http_status if p.source_http_status is not None else "",
                p.target_http_status if p.target_http_status is not None else "",
                _fmt_dt(p.first_verified_at),
                _fmt_dt(p.last_verified_at),
                p.error_details or "",
                _recommend_placement(p),
            ]
        )
    return report


def _scorecard_report(db: Session, project_id: int | None, start_date, end_date) -> ReportData:
    """Link-impact scorecard: the four gates and the payout verdict per link."""
    from .link_impact import gate_summary

    stmt = (
        select(LinkImpactScore, BacklinkPlacement)
        .join(BacklinkPlacement, LinkImpactScore.placement_id == BacklinkPlacement.id)
        .where(BacklinkPlacement.is_active.is_(True))
    )
    if project_id is not None:
        stmt = stmt.where(BacklinkPlacement.project_id == project_id)
    rows = db.execute(stmt.order_by(BacklinkPlacement.id)).all()
    names = _project_names(db)
    counts = {"keep": 0, "watch": 0, "kill": 0, "pending": 0, "not_live": 0}
    for score, placement in rows:
        verdict = gate_summary(score, placement)["verdict"]
        counts[verdict] = counts.get(verdict, 0) + 1
    report = ReportData(
        report_type="scorecard",
        title="Link-impact scorecard",
        generated_at=datetime.now(timezone.utc),
        summary=[
            ("Links scored", str(len(rows))),
            ("Indexed", str(sum(1 for s, _ in rows if s.indexed_status == "indexed"))),
            ("Not indexed", str(sum(1 for s, _ in rows if s.indexed_status == "not_indexed"))),
            ("In GSC Links", str(sum(1 for s, _ in rows if s.gsc_links_status == "appears"))),
            ("Payout blocked", str(sum(1 for s, _ in rows if s.payout_blocked))),
            ("Verdict keep", str(counts["keep"])),
            ("Verdict watch", str(counts["watch"])),
            ("Verdict kill", str(counts["kill"])),
        ],
        headers=[
            "Project",
            "Placement ID",
            "Source URL",
            "Target URL",
            "Anchor",
            "Anchor type",
            "Verification",
            "Indexed",
            "Index checked",
            "GSC Links",
            "Baseline impressions",
            "Latest impressions",
            "Impressions delta",
            "Baseline position",
            "Latest position",
            "Position delta",
            "Cost",
            "Payout blocked",
            "Blocked reason",
            "Gate 1",
            "Gate 2",
            "Gate 3",
            "Verdict",
            "Notes",
        ],
        notes=[
            "Gate 1 fails when a live link is not indexed; those placements are payout blocked.",
            "Gate 2 fails when Google's Links report never acknowledges the source domain.",
            "Gate 3 compares target-page impressions and position before and after publication.",
        ],
        filename="link-impact-scorecard",
    )
    for score, placement in rows:
        gates = gate_summary(score, placement)
        report.rows.append(
            [
                names.get(placement.project_id, ""),
                placement.id,
                placement.source_page_url or "",
                placement.target_url,
                placement.actual_anchor_text or placement.expected_anchor_text or "",
                score.anchor_type,
                placement.verification_status,
                score.indexed_status,
                _fmt_dt(score.indexed_checked_at),
                score.gsc_links_status,
                score.baseline_impressions if score.baseline_impressions is not None else "",
                gates["latest_impressions"]
                if gates["latest_impressions"] is not None
                else "",
                gates["impressions_delta"] if gates["impressions_delta"] is not None else "",
                score.baseline_position if score.baseline_position is not None else "",
                gates["latest_position"] if gates["latest_position"] is not None else "",
                gates["position_delta"] if gates["position_delta"] is not None else "",
                score.cost if score.cost is not None else "",
                "Yes" if score.payout_blocked else "No",
                score.blocked_reason or "",
                gates["gate1"],
                gates["gate2"],
                gates["gate3"],
                gates["verdict"],
                score.notes or "",
            ]
        )
    return report


def _redirects_report(db: Session, project_id: int | None, start_date, end_date) -> ReportData:
    start, end = parse_range(start_date, end_date)
    results = latest_http_results(db, project_id=project_id, start=start, end=end)
    redirects = [r for r in results if r.redirect_hops > 0]
    names = _project_names(db)
    report = ReportData(
        report_type="redirects",
        title="Redirect report",
        generated_at=datetime.now(timezone.utc),
        summary=[
            ("Redirects detected", str(len(redirects))),
            ("Permanent (301/308)", str(sum(1 for r in redirects if r.http_status in {301, 308}))),
            ("Temporary (302/303/307)", str(sum(1 for r in redirects if r.http_status in {302, 303, 307}))),
            ("Scan date", _fmt_dt(redirects[0].checked_at) if redirects else "No results"),
        ],
        headers=[
            "Project",
            "Original URL",
            "Final URL",
            "HTTP status",
            "Redirect hops",
            "Redirect chain",
            "Checked at",
            "Recommended action",
        ],
        notes=["Redirect chains are captured hop by hop by the HTTP checker."],
        filename="redirects",
    )
    for result in redirects:
        chain = " -> ".join(
            f"{hop.get('url')} [{hop.get('status')}]"
            for hop in (result.redirect_chain or [])
        )
        report.rows.append(
            [
                names.get(result.project_id or -1, ""),
                result.url,
                result.final_url or "",
                result.http_status if result.http_status is not None else "",
                result.redirect_hops,
                chain,
                _fmt_dt(result.checked_at),
                _recommend_http(result),
            ]
        )
    return report


def _scan_run_report(
    db: Session, run_type: str | None, run_id: int | None, project_id: int | None
) -> ReportData:
    if not run_id:
        raise ValueError("A scan run ID is required")
    generated = datetime.now(timezone.utc)
    if run_type == "crawl":
        # Crawl ids are independent of HTTP/backlink run ids, so the crawl
        # branch must be selected up front instead of falling through to the
        # backlink lookup below.
        return _crawl_run_report(db, run_id, generated)
    if run_type == "http" or run_type is None:
        run = db.get(HttpCheckRun, run_id)
        if run is not None:
            results = db.execute(
                select(HttpCheckResult)
                .where(HttpCheckResult.run_id == run.id)
                .order_by(HttpCheckResult.id)
            ).scalars().all()
            report = ReportData(
                report_type="scan-run",
                title=f"HTTP scan run #{run.id}",
                generated_at=generated,
                summary=[
                    ("Status", run.status),
                    ("Started", _fmt_dt(run.started_at)),
                    ("Completed", _fmt_dt(run.completed_at)),
                    ("Total URLs", str(run.total_urls)),
                    ("Checked", str(run.checked_count)),
                    ("Success", str(run.success_count)),
                    ("Redirects", str(run.redirect_count)),
                    ("4xx confirmed", str(run.client_error_count)),
                    ("5xx", str(run.server_error_count)),
                    ("Timeouts", str(run.timeout_count)),
                    ("Other errors", str(run.other_error_count)),
                    ("Changes", str(run.changed_count)),
                ],
                headers=[
                    "URL",
                    "Final URL",
                    "Status",
                    "Previous",
                    "Changed",
                    "Redirect hops",
                    "Method",
                    "Response ms",
                    "Error category",
                    "Checked at",
                ],
                notes=[run.error_message] if run.error_message else [],
                filename=f"http-run-{run.id}",
            )
            for result in results:
                report.rows.append(
                    [
                        result.url,
                        result.final_url or "",
                        result.http_status if result.http_status is not None else "",
                        result.previous_status if result.previous_status is not None else "",
                        "Yes" if result.status_changed else "No",
                        result.redirect_hops,
                        result.method or "",
                        result.response_time_ms if result.response_time_ms is not None else "",
                        result.error_category or "",
                        _fmt_dt(result.checked_at),
                    ]
                )
            return report

    run = db.get(BacklinkCheckRun, run_id)
    if run is not None:
        results = db.execute(
            select(BacklinkCheckResult)
            .where(BacklinkCheckResult.run_id == run.id)
            .order_by(BacklinkCheckResult.id)
        ).scalars().all()
        report = ReportData(
            report_type="scan-run",
            title=f"Backlink scan run #{run.id}",
            generated_at=generated,
            summary=[
                ("Status", run.status),
                ("Started", _fmt_dt(run.started_at)),
                ("Completed", _fmt_dt(run.completed_at)),
                ("Placements", str(run.total_placements)),
                ("Checked", str(run.checked_count)),
                ("Found", str(run.found_count)),
                ("Missing", str(run.missing_count)),
                ("Attention", str(run.attention_count)),
                ("Inconclusive", str(run.inconclusive_count)),
                ("Changes", str(run.changed_count)),
            ],
            headers=[
                "Placement ID",
                "Source URL",
                "Source HTTP",
                "Target HTTP",
                "Expected destination",
                "Actual destination",
                "Expected anchor",
                "Actual anchor",
                "Rel",
                "Status",
                "Error details",
            ],
            notes=[run.error_message] if run.error_message else [],
            filename=f"backlink-run-{run.id}",
        )
        for result in results:
            report.rows.append(
                [
                    result.placement_id,
                    result.source_url or "",
                    result.source_http_status if result.source_http_status is not None else "",
                    result.target_http_status if result.target_http_status is not None else "",
                    result.expected_destination or "",
                    result.actual_destination or "",
                    result.expected_anchor or "",
                    result.actual_anchor or "",
                    result.rel or "",
                    result.status,
                    result.error_details or "",
                ]
            )
        return report

    run = db.get(CrawlRun, run_id)
    if run is not None:
        return _crawl_run_report(db, run_id, generated)

    raise ValueError("Scan run not found")


def _crawl_run_report(db: Session, run_id: int, generated: datetime) -> ReportData:
    run = db.get(CrawlRun, run_id)
    if run is None:
        raise ValueError(f"Crawl run {run_id} not found")
    pages = db.execute(
        select(CrawlPage).where(CrawlPage.run_id == run.id).order_by(CrawlPage.id)
    ).scalars().all()
    report = ReportData(
        report_type="scan-run",
        title=(run.label if run.label else f"Site Audit #{run.id}"),
        generated_at=generated,
        summary=[
            ("Status", run.status),
            ("Start URL", run.start_url),
            ("Pages crawled", str(run.crawled_count)),
            ("Broken links", str(run.broken_link_count)),
            ("Errors", str(run.error_count)),
            ("Robots", run.robots_status or ""),
            ("Sitemap", run.sitemap_status or ""),
        ],
        headers=[
            "URL",
            "Status",
            "Title",
            "Meta description",
            "Meta description chars",
            "Canonical",
            "Canonical status",
            "H1",
            "H1 count",
            "Images missing alt",
            "Internal links",
            "External links",
            "Orphan",
            "Error",
        ],
        notes=[run.error_message] if run.error_message else [],
        filename=(run.label or f"site-audit-{run.id}"),
    )
    for page in pages:
        report.rows.append(
            [
                page.url,
                page.http_status if page.http_status is not None else "",
                page.title or "",
                page.meta_description or "",
                len(page.meta_description or ""),
                page.canonical_url or "",
                page.canonical_status if page.canonical_status is not None else "",
                (page.h1 or [""])[0] if page.h1 else "",
                len(page.h1 or []),
                page.images_missing_alt,
                page.internal_links_count,
                page.external_links_count,
                "Yes" if page.is_orphan else "No",
                page.error_category or page.error_message or "",
            ]
        )
    return report


def build_report(
    db: Session,
    report_type: str,
    *,
    project_id: int | None = None,
    run_id: int | None = None,
    run_type: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
) -> ReportData:
    if report_type == "overview":
        return _overview_report(db, project_id, start_date, end_date)
    if report_type == "project":
        return _project_report(db, project_id, start_date, end_date)
    if report_type == "http-errors":
        return _http_errors_report(db, project_id, start_date, end_date)
    if report_type == "placements":
        return _placements_report(db, project_id, start_date, end_date)
    if report_type == "missing-backlinks":
        return _placements_report(
            db, project_id, start_date, end_date, missing_only=True
        )
    if report_type == "redirects":
        return _redirects_report(db, project_id, start_date, end_date)
    if report_type == "scorecard":
        return _scorecard_report(db, project_id, start_date, end_date)
    if report_type == "scan-run":
        return _scan_run_report(db, run_type, run_id, project_id)
    raise ValueError(f"Unknown report type: {report_type}")


def xlsx_bytes(report: ReportData) -> bytes:
    wb = Workbook()
    summary = wb.active
    summary.title = "Summary"
    summary.append([report.title])
    summary["A1"].font = Font(bold=True, size=14, color="0F766E")
    summary.append([f"Generated: {_fmt_dt(report.generated_at)}"])
    summary.append([])
    summary.append(["Metric", "Value"])
    for cell in summary[4]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="0F766E")
    for label, value in report.summary:
        summary.append([sanitize_cell(label), sanitize_cell(value)])
    if report.notes:
        summary.append([])
        summary.append(["Notes"])
        summary["A" + str(summary.max_row)].font = Font(bold=True)
        for note in report.notes:
            summary.append([sanitize_cell(note)])
    summary.column_dimensions["A"].width = 38
    summary.column_dimensions["B"].width = 80

    details = wb.create_sheet("Details")
    details.append(report.headers)
    for cell in details[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="0F766E")
        cell.alignment = Alignment(vertical="center")
    for row in report.rows:
        details.append([sanitize_cell(value) for value in row])
    details.freeze_panes = "A2"
    details.auto_filter.ref = details.dimensions
    for idx, header in enumerate(report.headers, start=1):
        values = [str(header)] + [
            str(row[idx - 1]) if idx - 1 < len(row) and row[idx - 1] is not None else ""
            for row in report.rows[:200]
        ]
        width = min(max(len(v) for v in values) + 2, 60)
        details.column_dimensions[get_column_letter(idx)].width = max(12, width)

    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def csv_bytes(report: ReportData) -> bytes:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow([report.title])
    writer.writerow(["Generated", _fmt_dt(report.generated_at)])
    writer.writerow([])
    writer.writerow(["Metric", "Value"])
    for label, value in report.summary:
        writer.writerow([sanitize_cell(label), sanitize_cell(value)])
    if report.notes:
        writer.writerow([])
        writer.writerow(["Notes"])
        for note in report.notes:
            writer.writerow([sanitize_cell(note)])
    writer.writerow([])
    writer.writerow(report.headers)
    for row in report.rows:
        writer.writerow([sanitize_cell(value) for value in row])
    return ("\ufeff" + buffer.getvalue()).encode("utf-8")


def docx_bytes(report: ReportData) -> bytes:
    """Render a ReportData as a Word document (.docx)."""
    from docx import Document
    from docx.enum.section import WD_ORIENT
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Pt, RGBColor

    document = Document()
    style = document.styles["Normal"]
    style.font.name = "Calibri"
    style.font.size = Pt(10.5)

    # Word reports omit very wide free-text columns that the spreadsheet keeps.
    # For crawls the full meta description text is dropped and only its
    # character count is kept (with the 155-character target in the header) so
    # over-long or missing descriptions are obvious without the full text making
    # the table unusable.
    headers = list(report.headers)
    rows = report.rows[:5000]
    if report.report_type == "scan-run":
        if "Meta description" in headers:
            drop = {headers.index("Meta description")}
            headers = [header for index, header in enumerate(headers) if index not in drop]
            rows = [
                [value for index, value in enumerate(row) if index not in drop]
                for row in rows
            ]
        if "Meta description chars" in headers:
            headers[headers.index("Meta description chars")] = (
                "Meta description chars (max 155)"
            )

    # Wide scan tables are unreadable in portrait on A4/Letter.
    if len(headers) > 6:
        section = document.sections[0]
        section.orientation = WD_ORIENT.LANDSCAPE
        section.page_width, section.page_height = (
            section.page_height,
            section.page_width,
        )

    title = document.add_heading(report.title, level=0)
    for run in title.runs:
        run.font.color.rgb = RGBColor(0x0F, 0x76, 0x6E)

    meta = document.add_paragraph()
    meta.add_run("Generated: ").bold = True
    meta.add_run(_fmt_dt(report.generated_at))

    document.add_heading("Summary", level=1)
    table = document.add_table(rows=1, cols=2)
    table.style = "Table Grid"
    hdr = table.rows[0].cells
    hdr[0].text = "Metric"
    hdr[1].text = "Value"
    for cell in hdr:
        for p in cell.paragraphs:
            for r in p.runs:
                r.bold = True
    for label, value in report.summary:
        cells = table.add_row().cells
        cells[0].text = str(sanitize_cell(label))
        cells[1].text = str(sanitize_cell(value))

    if report.notes:
        document.add_heading("Notes", level=2)
        for note in report.notes:
            document.add_paragraph(str(sanitize_cell(note)), style="List Bullet")

    document.add_heading("Details", level=1)
    details = document.add_table(rows=1, cols=len(headers))
    details.style = "Table Grid"
    for idx, header in enumerate(headers):
        details.rows[0].cells[idx].text = str(sanitize_cell(header))
        for para in details.rows[0].cells[idx].paragraphs:
            for r in para.runs:
                r.bold = True
    # Repeat the header row on every page so long scan tables stay readable.
    header_props = details.rows[0]._tr.get_or_add_trPr()
    repeat_header = OxmlElement("w:tblHeader")
    repeat_header.set(qn("w:val"), "true")
    header_props.append(repeat_header)
    for row in rows:
        cells = details.add_row().cells
        for idx, value in enumerate(row):
            if idx < len(cells):
                cells[idx].text = str(sanitize_cell(value))

    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()
