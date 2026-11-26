"""Link-impact scorecard: anchor classification, gates and index checks.

A live backlink is not automatically a valuable backlink. This module records
the four gates used by the link audit:

1. the source post is indexed by Google,
2. Google's Links report acknowledges the source domain,
3. the linked target page moved (impressions/position) after publication,
4. the movement produced a business outcome.

The first two gates are hard payout gates: a placement that is live but never
indexed is flagged ``payout_blocked`` and excluded from submission approval.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
from bs4 import BeautifulSoup
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import get_settings
from .constants import VERIFIED_STATUSES
from .database import SessionLocal, utcnow
from .metrics import hosting_host, registrable_domain
from .models import BacklinkPlacement, LinkImpactRun, LinkImpactScore
from .security import safe_fetch

GENERIC_ANCHORS = frozenset(
    {
        "click here",
        "here",
        "learn more",
        "more",
        "more info",
        "read more",
        "see more",
        "this page",
        "visit",
        "website",
        "web page",
        "link",
    }
)

GATE_BLOCK_REASON = "Live but not indexed (Gate 1 failed)."


def classify_anchor(placement: BacklinkPlacement) -> str:
    """Return the anchor type: exact, partial, brand, naked_url, generic, other."""
    anchor = (placement.actual_anchor_text or placement.expected_anchor_text or "").strip()
    if not anchor:
        return "unknown"
    text = " ".join(anchor.split()).casefold()
    target = placement.expected_destination_url or placement.target_url or ""
    host = hosting_host(target)
    if host and (
        text == host
        or text == f"www.{host}"
        or text == (target or "").casefold()
        or text.startswith("http://")
        or text.startswith("https://")
        or text.startswith("www.")
    ):
        return "naked_url"
    keyword = (placement.keyword or "").strip().casefold()
    expected = (placement.expected_anchor_text or "").strip().casefold()
    if keyword and text == keyword:
        return "exact"
    if expected and text == expected and (not keyword or keyword in expected):
        return "exact"
    if keyword and keyword in text:
        return "partial"
    if text in GENERIC_ANCHORS:
        return "generic"
    brand = registrable_domain(target).split(".")[0]
    if brand and brand in text:
        return "brand"
    return "other"


def get_or_create_score(db: Session, placement: BacklinkPlacement) -> LinkImpactScore:
    if placement.impact_score is not None:
        return placement.impact_score
    score = db.execute(
        select(LinkImpactScore).where(LinkImpactScore.placement_id == placement.id)
    ).scalar_one_or_none()
    if score is None:
        score = LinkImpactScore(
            placement_id=placement.id, anchor_type=classify_anchor(placement)
        )
        db.add(score)
        db.flush()
        placement.impact_score = score
    return score


def sync_anchor_type(db: Session, placement: BacklinkPlacement) -> str:
    score = get_or_create_score(db, placement)
    score.anchor_type = classify_anchor(placement)
    return score.anchor_type


@dataclass
class Metrics:
    impressions: int | None = None
    position: float | None = None
    sessions: int | None = None
    at: object | None = None


def latest_metrics(score: LinkImpactScore) -> Metrics:
    """Return the most recent check that has any metric recorded."""
    if (
        score.check2_impressions is not None
        or score.check2_position is not None
        or score.check2_sessions is not None
    ):
        return Metrics(
            score.check2_impressions,
            score.check2_position,
            score.check2_sessions,
            score.check2_at,
        )
    if (
        score.check1_impressions is not None
        or score.check1_position is not None
        or score.check1_sessions is not None
    ):
        return Metrics(
            score.check1_impressions,
            score.check1_position,
            score.check1_sessions,
            score.check1_at,
        )
    return Metrics()


def deltas(score: LinkImpactScore) -> dict[str, float | int | None]:
    """Before/after differences. Position delta is positive when it improved."""
    latest = latest_metrics(score)
    impressions = (
        latest.impressions - score.baseline_impressions
        if latest.impressions is not None and score.baseline_impressions is not None
        else None
    )
    position = (
        score.baseline_position - latest.position
        if latest.position is not None and score.baseline_position is not None
        else None
    )
    sessions = (
        latest.sessions - score.baseline_sessions
        if latest.sessions is not None and score.baseline_sessions is not None
        else None
    )
    return {
        "latest_impressions": latest.impressions,
        "latest_position": latest.position,
        "latest_sessions": latest.sessions,
        "latest_at": latest.at,
        "impressions_delta": impressions,
        "position_delta": position,
        "sessions_delta": sessions,
    }


def gate_summary(score: LinkImpactScore, placement: BacklinkPlacement) -> dict:
    """Return the gate states and the resulting keep/watch/kill verdict."""
    live = placement.verification_status in VERIFIED_STATUSES
    gate1 = {
        "indexed": "pass",
        "not_indexed": "fail",
        "inconclusive": "pending",
        "unknown": "pending",
    }.get(score.indexed_status, "pending")
    gate2 = {
        "appears": "pass",
        "absent": "fail",
        "not_applicable": "na",
        "unknown": "pending",
    }.get(score.gsc_links_status, "pending")
    d = deltas(score)
    gate3 = "pending"
    if d["impressions_delta"] is not None or d["position_delta"] is not None:
        improved = (d["impressions_delta"] or 0) > 0 or (d["position_delta"] or 0) > 0.5
        declined = (
            d["impressions_delta"] is not None
            and d["impressions_delta"] < 0
            and (d["position_delta"] is None or d["position_delta"] < -0.5)
        )
        gate3 = "up" if improved else ("down" if declined else "flat")

    if not live:
        verdict = "not_live"
    elif gate1 == "fail":
        verdict = "kill"
    elif gate1 == "pass" and gate2 == "fail" and score.check2_at is not None:
        # 90 days in the Links report without acknowledgement: stop paying.
        verdict = "kill"
    elif gate1 == "pass" and gate2 == "pass" and gate3 == "up":
        verdict = "keep"
    elif gate1 == "pass" and gate3 == "up":
        verdict = "keep" if gate2 == "pass" else "watch"
    else:
        verdict = "watch"
    return {
        "live": live,
        "gate1": gate1,
        "gate2": gate2,
        "gate3": gate3,
        "verdict": verdict,
        **d,
    }


def unblock_if_indexed(score: LinkImpactScore) -> None:
    if score.indexed_status == "indexed" and (
        score.blocked_reason or ""
    ).startswith("Live but not indexed"):
        score.payout_blocked = False
        score.blocked_reason = None


def flag_live_unindexed(db: Session, project_id: int | None = None) -> int:
    """Block payout for live placements whose source page is not indexed."""
    stmt = (
        select(LinkImpactScore, BacklinkPlacement)
        .join(
            BacklinkPlacement,
            LinkImpactScore.placement_id == BacklinkPlacement.id,
        )
        .where(
            BacklinkPlacement.deleted_at.is_(None),
            BacklinkPlacement.is_active.is_(True),
            BacklinkPlacement.verification_status.in_(sorted(VERIFIED_STATUSES)),
            LinkImpactScore.indexed_status == "not_indexed",
        )
    )
    if project_id is not None:
        stmt = stmt.where(BacklinkPlacement.project_id == project_id)
    flagged = 0
    for score, _placement in db.execute(stmt).all():
        if not score.payout_blocked:
            score.payout_blocked = True
            score.blocked_reason = GATE_BLOCK_REASON
            flagged += 1
    db.commit()
    return flagged


async def check_index_status(
    url: str,
    settings=None,
    client: httpx.AsyncClient | None = None,
) -> tuple[str, str, str]:
    """Best-effort Google index check for one source URL.

    Returns ``(status, note, method)`` where status is ``indexed``,
    ``not_indexed`` or ``inconclusive``. Google blocks automated queries often,
    so an inconclusive result must be confirmed manually in Search Console.
    """
    settings = settings or get_settings()
    host = hosting_host(url)
    if not host:
        return "inconclusive", "Source URL is missing or invalid.", "google_site_query"
    query = f"site:{url}"
    search_url = "https://www.google.com/search?" + urlencode(
        {"q": query, "hl": "en", "gbv": "1", "num": "20"}
    )
    result = await safe_fetch(
        search_url,
        settings=settings,
        want_body=True,
        timeout=15,
        client=client,
        extra_headers={"Accept-Language": "en-US,en;q=0.9"},
    )
    if result.error_category:
        return (
            "inconclusive",
            f"Search request failed: {result.error_message or result.error_category}",
            "google_site_query",
        )
    if result.status_code in {403, 429}:
        return (
            "inconclusive",
            f"Google blocked the query (HTTP {result.status_code}); verify in Search Console.",
            "google_site_query",
        )
    if result.status_code != 200:
        return (
            "inconclusive",
            f"Google returned HTTP {result.status_code}; verify in Search Console.",
            "google_site_query",
        )
    text = result.text()
    lowered = text.lower()
    if "did not match any documents" in lowered or "no results found" in lowered:
        return "not_indexed", "Google reports no indexed page for this URL.", "google_site_query"
    if any(
        marker in lowered
        for marker in ("captcha", "unusual traffic", "before you continue", "enablejs")
    ):
        return (
            "inconclusive",
            "Google returned a consent/CAPTCHA page; verify in Search Console.",
            "google_site_query",
        )
    target_path = urlsplit(url).path.rstrip("/")
    try:
        soup = BeautifulSoup(text, "html.parser")
    except Exception:  # noqa: BLE001 - parsing a search page must never fail a run
        soup = None
    if soup is not None:
        for anchor in soup.find_all("a", href=True):
            href = anchor["href"]
            if href.startswith("/url?q="):
                href = parse_qs(urlsplit(href).query).get("q", [""])[0]
            if not href.startswith("http"):
                continue
            parsed = urlsplit(href)
            result_host = (parsed.hostname or "").lower()
            if not result_host or "google." in result_host:
                continue
            if result_host == host and (
                not target_path or parsed.path.rstrip("/") == target_path
            ):
                return (
                    "indexed",
                    f"Found in Google results: {href}",
                    "google_site_query",
                )
    return (
        "inconclusive",
        "No conclusive Google result; confirm with URL Inspection in Search Console.",
        "google_site_query",
    )


async def _run_index_checks_async(
    run_id: int, placement_ids: list[int] | None = None
) -> dict:
    settings = get_settings()
    db = SessionLocal()
    try:
        run = db.get(LinkImpactRun, run_id)
        if run is None:
            return {"error": "link impact run not found"}
        run.status = "running"
        run.started_at = utcnow()
        run.error_message = None
        db.commit()

        stmt = select(BacklinkPlacement).where(
            BacklinkPlacement.deleted_at.is_(None),
            BacklinkPlacement.is_active.is_(True),
            BacklinkPlacement.source_page_url.is_not(None),
            BacklinkPlacement.source_page_url != "",
        )
        if placement_ids:
            stmt = stmt.where(BacklinkPlacement.id.in_(placement_ids))
        elif run.project_id is not None:
            stmt = stmt.where(BacklinkPlacement.project_id == run.project_id)
        placements = list(db.execute(stmt.order_by(BacklinkPlacement.id)).scalars().all())
        run.total = len(placements)
        db.commit()
        if not placements:
            run.status = "completed"
            run.completed_at = utcnow()
            db.commit()
            return {"link_impact_run_id": run.id, "status": run.status, "checked": 0}

        semaphore = asyncio.Semaphore(max(1, settings.http_max_concurrency))
        client = httpx.AsyncClient(
            verify=settings.http_verify_tls,
            timeout=settings.http_timeout_seconds,
            trust_env=False,
            limits=httpx.Limits(
                max_connections=max(4, settings.http_max_concurrency * 2),
                max_keepalive_connections=settings.http_max_concurrency,
            ),
        )

        async def check_one(placement: BacklinkPlacement):
            async with semaphore:
                return placement, await check_index_status(
                    placement.source_page_url or "", settings, client
                )

        try:
            results = await asyncio.gather(
                *(check_one(placement) for placement in placements)
            )
        finally:
            await client.aclose()

        counts = {"indexed": 0, "not_indexed": 0, "inconclusive": 0}
        for placement, (status, note, method) in results:
            score = get_or_create_score(db, placement)
            score.indexed_status = status
            score.indexed_checked_at = utcnow()
            score.indexed_method = method
            score.indexed_note = note
            counts[status] = counts.get(status, 0) + 1
            unblock_if_indexed(score)
        db.commit()

        run = db.get(LinkImpactRun, run_id)
        if run is not None:
            run.checked_count = len(results)
            run.indexed_count = counts["indexed"]
            run.not_indexed_count = counts["not_indexed"]
            run.inconclusive_count = counts["inconclusive"]
            run.flagged_count = flag_live_unindexed(db, run.project_id)
            run.status = "completed"
            run.completed_at = utcnow()
            db.commit()
            return {
                "link_impact_run_id": run.id,
                "status": run.status,
                "checked": run.checked_count,
                "indexed": run.indexed_count,
                "not_indexed": run.not_indexed_count,
                "inconclusive": run.inconclusive_count,
                "flagged": run.flagged_count,
            }
        return {"error": "link impact run disappeared"}
    except Exception as exc:  # noqa: BLE001 - record and surface the failure
        db.rollback()
        run = db.get(LinkImpactRun, run_id)
        if run is not None:
            run.status = "failed"
            run.error_message = f"{type(exc).__name__}: {exc}"[:2000]
            run.completed_at = utcnow()
            db.commit()
        return {"link_impact_run_id": run_id, "status": "failed", "error": str(exc)}
    finally:
        db.close()


def run_index_checks(run_id: int, placement_ids: list[int] | None = None) -> dict:
    return asyncio.run(_run_index_checks_async(run_id, placement_ids))
