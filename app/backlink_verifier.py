"""HTML-based backlink verification engine.

A target URL returning 200 never proves a backlink exists, and neither does a
200 response from the source page. This module fetches the source HTML and
inspects real anchor elements. JavaScript-injected links are not visible to an
HTTP client and are reported as Link Missing or Inconclusive (documented).
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin

import httpx
from bs4 import BeautifulSoup
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import Settings, get_settings
from .constants import (
    ACCESS_BLOCKED,
    ANCHOR_TEXT_MISMATCH,
    ATTENTION_STATUSES,
    CHANGE_ANCHOR_CHANGED,
    CHANGE_NEWLY_FOUND,
    CHANGE_NEWLY_MISSING,
    CHANGE_RECOVERED,
    CHANGE_REL_CHANGED,
    CHANGE_SOURCE_STATUS,
    CHANGE_STATUS_CHANGED,
    CHANGE_TARGET_STATUS,
    CHANGE_UNCHANGED,
    CONNECTION_ERROR,
    DNS_FAILURE,
    INCONCLUSIVE_STATUSES,
    INVALID_URL,
    LINK_FOUND,
    LINK_MISSING,
    NEEDS_SOURCE_URL,
    NOFOLLOW,
    PARSING_ERROR,
    PENDING_VERIFICATION,
    PENDING_STATUSES,
    RESPONSE_TOO_LARGE,
    SOURCE_PAGE_404,
    SOURCE_PAGE_410,
    SOURCE_PAGE_REDIRECT,
    SOURCE_PAGE_SERVER_ERROR,
    SPONSORED,
    SSRF_BLOCKED,
    TARGET_PAGE_ERROR,
    TIMEOUT,
    TLS_ERROR,
    UGC,
    UNSUPPORTED_CONTENT,
    VERIFICATION_INCONCLUSIVE,
    VERIFIED_STATUSES,
    WRONG_DESTINATION,
    WRONG_DESTINATION_UNRELATED,
)
from .database import SessionLocal, utcnow
from .metrics import domain_for_url
from .models import (
    BacklinkCheckResult,
    BacklinkCheckRun,
    BacklinkPlacement,
    RecheckIssue,
    ScanJobEvent,
)
from .security import DomainRateLimiter, FetchResult, safe_fetch
from .url_utils import (
    URLValidationError,
    anchor_match,
    destination_match,
    normalize_url,
    normalize_whitespace,
)

IGNORED_HREF_PREFIXES = (
    "javascript:",
    "mailto:",
    "tel:",
    "data:",
    "sms:",
    "ftp:",
    "file:",
    "#",
)

BOT_CHALLENGE_MARKERS = (
    "cf-chl",
    "cf-browser-verification",
    "challenge-platform",
    "just a moment",
    "attention required",
    "verify you are human",
    "checking your browser",
    "enable javascript and cookies",
    "g-recaptcha",
    "h-captcha",
    "hcaptcha",
    "captcha",
    "datadome",
    "incapsula",
    "imperva",
    "perimeterx",
    "px-captcha",
    "akamai",
    "access denied",
    "request blocked",
    "bot detection",
    "unusual traffic",
)


def detect_bot_challenge(html_text: str, *, status_code: int | None = None) -> str | None:
    """Heuristic detection for CAPTCHA/WAF/bot-challenge pages.

    This never bypasses protections. It only classifies the response as
    inconclusive/blocked so the checker does not report a false Link Missing.
    """
    text = (html_text or "").lower()
    if not text:
        return None
    title = ""
    try:
        soup = BeautifulSoup(html_text, "lxml")
        title = (soup.title.get_text(" ", strip=True) if soup.title else "").lower()
        body_text = soup.get_text(" ", strip=True).lower()
    except Exception:  # noqa: BLE001
        body_text = text
    haystack = "\n".join([title, body_text[:12000], text[:12000]])
    hits = [m for m in BOT_CHALLENGE_MARKERS if m in haystack]
    if not hits:
        return None
    strong = {
        "cf-chl",
        "cf-browser-verification",
        "challenge-platform",
        "just a moment",
        "verify you are human",
        "checking your browser",
        "g-recaptcha",
        "h-captcha",
        "hcaptcha",
        "px-captcha",
        "datadome",
    }
    if not any(h in strong for h in hits):
        if status_code not in {401, 403, 429} and len(body_text) > 2500:
            return None
    unique = []
    for h in hits:
        if h not in unique:
            unique.append(h)
        if len(unique) >= 5:
            break
    return "Bot/CAPTCHA challenge detected (" + ", ".join(unique) + ")."


@dataclass
class LinkCandidate:
    href_raw: str
    url: str
    anchor: str
    rel: str
    element_html: str
    rel_tokens: frozenset[str] = field(default_factory=frozenset)


@dataclass
class VerificationOutcome:
    status: str
    source_http_status: int | None = None
    source_final_url: str | None = None
    target_http_status: int | None = None
    actual_destination: str | None = None
    actual_anchor: str | None = None
    rel: str | None = None
    match_method: str | None = None
    evidence_html: str | None = None
    error_details: str | None = None
    destination_matched: bool = False
    anchor_matched: bool = False


def extract_links(html_text: str, base_url: str) -> list[LinkCandidate]:
    """Extract real anchor/area links from HTML, resolving relative URLs."""
    soup = BeautifulSoup(html_text, "lxml")
    links: list[LinkCandidate] = []
    for tag in soup.find_all(["a", "area"]):
        href = tag.get("href")
        if href is None:
            continue
        href_raw = str(href).strip()
        if not href_raw or href_raw.lower().startswith(IGNORED_HREF_PREFIXES):
            continue
        try:
            resolved = urljoin(base_url, href_raw)
            normalized = normalize_url(resolved)
        except (URLValidationError, ValueError):
            continue
        anchor = tag.get_text(" ", strip=True)
        if not anchor:
            img = tag.find("img")
            if img is not None:
                anchor = normalize_whitespace(img.get("alt") or img.get("title") or "")
        rel_value = tag.get("rel") or []
        if isinstance(rel_value, str):
            rel_tokens = frozenset(
                token.strip().lower() for token in rel_value.split() if token.strip()
            )
        else:
            rel_tokens = frozenset(
                str(token).strip().lower() for token in rel_value if str(token).strip()
            )
        rel = " ".join(sorted(rel_tokens))
        links.append(
            LinkCandidate(
                href_raw=href_raw,
                url=normalized,
                anchor=normalize_whitespace(anchor),
                rel=rel,
                element_html=str(tag)[:4000],
                rel_tokens=rel_tokens,
            )
        )
    return links


def _fetch_error_status(result: FetchResult) -> str:
    mapping = {
        "timeout": TIMEOUT,
        "dns_failure": DNS_FAILURE,
        "tls_error": TLS_ERROR,
        "connection_error": CONNECTION_ERROR,
        "invalid_url": INVALID_URL,
        "ssrf_blocked": SSRF_BLOCKED,
        "response_too_large": RESPONSE_TOO_LARGE,
    }
    return mapping.get(result.error_category or "", VERIFICATION_INCONCLUSIVE)


def _source_status_from_fetch(result: FetchResult) -> str | None:
    status = result.status_code
    if status is None:
        return _fetch_error_status(result)
    if status in {401, 403, 429}:
        return ACCESS_BLOCKED
    if status == 404:
        return SOURCE_PAGE_404
    if status == 410:
        return SOURCE_PAGE_410
    if 500 <= status < 600:
        return SOURCE_PAGE_SERVER_ERROR
    if 400 <= status < 500:
        return VERIFICATION_INCONCLUSIVE
    if 300 <= status < 400:
        return SOURCE_PAGE_REDIRECT
    return None


def _rel_status(link: LinkCandidate) -> str | None:
    if "nofollow" in link.rel_tokens:
        return NOFOLLOW
    if "sponsored" in link.rel_tokens:
        return SPONSORED
    if "ugc" in link.rel_tokens:
        return UGC
    return None


async def _render_js_html(url: str, *, timeout_seconds: int = 20) -> str | None:
    """Optional JS render fallback. Never bypasses CAPTCHA/bot challenges."""
    try:
        from playwright.async_api import async_playwright
    except Exception:
        return None
    try:
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True)
            context = await browser.new_context(
                user_agent="BacklinksChecker/1.0 (+verification; JS fallback)",
                java_script_enabled=True,
            )
            page = await context.new_page()
            await page.goto(url, wait_until="networkidle", timeout=max(5000, int(timeout_seconds) * 1000))
            html = await page.content()
            await context.close()
            await browser.close()
            return html
    except Exception:
        return None


def choose_match(
    links: list[LinkCandidate],
    target_url: str,
    expected_anchor: str | None,
    anchor_mode: str,
) -> tuple[LinkCandidate | None, str, bool, bool, str | None, bool]:
    """Choose the best matching link.

    Returns (link, status, destination_matched, anchor_matched, match_method, found_any_destination).
    """
    dest_matches: list[tuple[LinkCandidate, str]] = []
    anchor_matches: list[tuple[LinkCandidate, str]] = []
    for link in links:
        dest = destination_match(link.url, target_url)
        if dest.matched:
            dest_matches.append((link, dest.method))
        anchor_ok, anchor_method = anchor_match(link.anchor, expected_anchor, anchor_mode)
        if anchor_ok and normalize_whitespace(expected_anchor):
            anchor_matches.append((link, anchor_method))

    if dest_matches:
        chosen: LinkCandidate | None = None
        chosen_dest_method = ""
        chosen_anchor_method = ""
        for candidate, dest_method in dest_matches:
            ok, method = anchor_match(candidate.anchor, expected_anchor, anchor_mode)
            if ok:
                chosen = candidate
                chosen_dest_method = dest_method
                chosen_anchor_method = method
                break
        if chosen is None:
            chosen, chosen_dest_method = dest_matches[0]
            _, chosen_anchor_method = anchor_match(
                chosen.anchor, expected_anchor, anchor_mode
            )
        _, anchor_ok_final = anchor_match(chosen.anchor, expected_anchor, anchor_mode)
        method = f"{chosen_dest_method}+{chosen_anchor_method}"
        if not anchor_ok_final:
            return (
                chosen,
                ANCHOR_TEXT_MISMATCH,
                True,
                False,
                method,
                True,
            )
        rel_status = _rel_status(chosen)
        return (
            chosen,
            rel_status or LINK_FOUND,
            True,
            True,
            method,
            True,
        )

    if anchor_matches:
        chosen, anchor_method = anchor_matches[0]
        return (
            chosen,
            WRONG_DESTINATION,
            False,
            True,
            f"destination_mismatch+{anchor_method}",
            False,
        )

    return None, LINK_MISSING, False, False, None, False


async def _fetch_target_status(
    target_url: str,
    *,
    settings: Settings,
    client: httpx.AsyncClient,
    cache: dict[str, FetchResult],
    locks: dict[str, asyncio.Lock],
    allow_private: bool | None,
) -> FetchResult:
    if target_url in cache:
        return cache[target_url]
    lock = locks.setdefault(target_url, asyncio.Lock())
    async with lock:
        if target_url in cache:
            return cache[target_url]
        result = await safe_fetch(
            target_url,
            settings=settings,
            method="GET",
            want_body=False,
            allow_private=allow_private,
            timeout=settings.http_timeout_seconds,
        )
        cache[target_url] = result
        return result


async def verify_placement(
    placement: BacklinkPlacement,
    *,
    settings: Settings,
    client: httpx.AsyncClient,
    anchor_mode: str = "strict",
    check_target: bool = True,
    target_cache: dict[str, FetchResult] | None = None,
    target_locks: dict[str, asyncio.Lock] | None = None,
    allow_private: bool | None = None,
) -> VerificationOutcome:
    source_url = normalize_whitespace(placement.source_page_url)
    target_url = normalize_whitespace(placement.target_url)
    expected_anchor = normalize_whitespace(placement.expected_anchor_text)

    if not source_url:
        return VerificationOutcome(
            status=NEEDS_SOURCE_URL,
            error_details="No source page URL was supplied; no backlink can be verified.",
        )
    try:
        source_norm = normalize_url(source_url)
    except URLValidationError as exc:
        return VerificationOutcome(
            status=INVALID_URL,
            error_details=f"Invalid source URL: {exc}",
        )
    try:
        target_norm = normalize_url(target_url)
    except URLValidationError as exc:
        return VerificationOutcome(
            status=TARGET_PAGE_ERROR,
            error_details=f"Invalid target URL: {exc}",
        )

    source_result = await safe_fetch(
        source_norm,
        settings=settings,
        method="GET",
        want_body=True,
        allow_private=allow_private,
        timeout=settings.http_timeout_seconds,
    )
    outcome = VerificationOutcome(
        status=VERIFICATION_INCONCLUSIVE,
        source_http_status=source_result.status_code,
        source_final_url=source_result.final_url,
        actual_destination=None,
        match_method=None,
    )
    if source_result.error_category == "response_too_large" or source_result.too_large:
        outcome.status = RESPONSE_TOO_LARGE
        outcome.error_details = source_result.error_message
        return outcome
    source_error_status = _source_status_from_fetch(source_result)
    if source_error_status:
        outcome.status = source_error_status
        outcome.error_details = (
            source_result.error_message
            or f"Source page returned HTTP {source_result.status_code}"
        )
        return outcome

    if not source_result.is_html:
        outcome.status = UNSUPPORTED_CONTENT
        outcome.error_details = (
            f"Source page content type is {source_result.content_type or 'unknown'}, "
            "not HTML; the link cannot be verified."
        )
        return outcome

    html_text = source_result.text()
    challenge_reason = detect_bot_challenge(html_text, status_code=source_result.status_code)
    if challenge_reason:
        outcome.status = ACCESS_BLOCKED
        outcome.error_details = (
            challenge_reason
            + " Automated verification cannot confirm presence or absence; manual review required."
        )
        return outcome

    try:
        links = extract_links(html_text, source_result.final_url or source_norm)
    except Exception as exc:  # noqa: BLE001 - malformed HTML is data, not a crash
        outcome.status = PARSING_ERROR
        outcome.error_details = f"Could not parse source HTML: {type(exc).__name__}: {exc}"
        return outcome

    chosen, status, dest_ok, anchor_ok, method, _found_dest = choose_match(
        links, target_norm, expected_anchor, anchor_mode
    )
    outcome.status = status
    outcome.destination_matched = dest_ok
    outcome.anchor_matched = anchor_ok
    outcome.match_method = method
    if chosen:
        outcome.actual_destination = chosen.url
        if status == WRONG_DESTINATION:
            # Distinguish a wrong destination that still references the source
            # page or the target URL (a "second link") from one that is
            # completely unrelated.
            haystack = chosen.url or ""
            source_present = (bool(source_norm) and source_norm in haystack) or (
                bool(target_norm) and target_norm in haystack
            )
            if not source_present:
                outcome.status = WRONG_DESTINATION_UNRELATED
        outcome.actual_anchor = chosen.anchor
        outcome.rel = chosen.rel or None
        outcome.evidence_html = chosen.element_html

    if source_result.redirect_hops > 0:
        redirect_note = (
            f"Source page redirected {source_result.redirect_hops} hop(s) to "
            f"{source_result.final_url or source_norm}."
        )
        if status == LINK_MISSING:
            outcome.status = SOURCE_PAGE_REDIRECT
            outcome.error_details = redirect_note
        else:
            outcome.error_details = redirect_note
    elif status == LINK_MISSING:
        outcome.error_details = (
            f"No anchor to {target_norm} was found in the static HTML "
            f"({len(links)} links inspected). JavaScript-only links cannot be detected."
        )
        if settings.verification_js_fallback:
            rendered = await _render_js_html(
                source_result.final_url or source_norm,
                timeout_seconds=getattr(settings, "verification_js_fallback_timeout_seconds", 20),
            )
            if rendered:
                rendered_challenge = detect_bot_challenge(rendered, status_code=source_result.status_code)
                if not rendered_challenge:
                    try:
                        js_links = extract_links(rendered, source_result.final_url or source_norm)
                        chosen2, status2, dest2, anchor2, method2, _ = choose_match(
                            js_links, target_norm, expected_anchor, anchor_mode
                        )
                        if status2 != LINK_MISSING:
                            outcome.status = status2
                            outcome.destination_matched = dest2
                            outcome.anchor_matched = anchor2
                            outcome.match_method = (method2 or "") + "+js_fallback"
                            if chosen2:
                                outcome.actual_destination = chosen2.url
                                outcome.actual_anchor = chosen2.anchor
                                outcome.rel = chosen2.rel or None
                                outcome.evidence_html = chosen2.element_html
                            outcome.error_details = "Found after JS render fallback (static HTML missed it)."
                            status = status2
                            chosen = chosen2
                        else:
                            outcome.error_details += " JS render fallback also found no matching link."
                    except Exception:
                        outcome.error_details += " JS render fallback failed to parse."
                else:
                    outcome.error_details += " JS render fallback detected a bot/CAPTCHA challenge; manual review required."

    if status == ANCHOR_TEXT_MISMATCH:
        outcome.error_details = (
            f"Destination matched but anchor text differs. Expected "
            f"{expected_anchor!r}, found {outcome.actual_anchor!r}."
        )
    elif status == WRONG_DESTINATION and chosen:
        outcome.error_details = (
            f"A link with the expected anchor points to {chosen.url!r} instead of "
            f"{target_norm!r}."
        )
    elif status == WRONG_DESTINATION_UNRELATED and chosen:
        outcome.error_details = (
            f"A link with the expected anchor points to an unrelated URL "
            f"{chosen.url!r} (no reference to {source_norm!r} or {target_norm!r})."
        )

    if check_target:
        cache = target_cache if target_cache is not None else {}
        locks = target_locks if target_locks is not None else {}
        target_result = await _fetch_target_status(
            target_norm,
            settings=settings,
            client=client,
            cache=cache,
            locks=locks,
            allow_private=allow_private,
        )
        outcome.target_http_status = target_result.status_code
        if (
            status in VERIFIED_STATUSES
            and target_result.status_code is not None
            and target_result.status_code >= 400
            and target_result.status_code not in {401, 403, 429}
        ):
            outcome.status = TARGET_PAGE_ERROR
            outcome.error_details = (
                f"Backlink was found, but the target page returned HTTP "
                f"{target_result.status_code}."
            )
    return outcome


def _change_type(
    previous: str | None,
    new_status: str,
    placement: BacklinkPlacement,
    outcome: VerificationOutcome,
) -> tuple[str, bool]:
    if previous is None or previous == "":
        return CHANGE_NEWLY_FOUND if new_status in VERIFIED_STATUSES else CHANGE_UNCHANGED, False
    if previous == new_status:
        changed_details = False
        if (
            new_status in VERIFIED_STATUSES
            and placement.actual_anchor_text
            and outcome.actual_anchor
            and normalize_whitespace(placement.actual_anchor_text)
            != normalize_whitespace(outcome.actual_anchor)
        ):
            return CHANGE_ANCHOR_CHANGED, True
        if (
            new_status in VERIFIED_STATUSES
            and (placement.link_attribute or "") != (outcome.rel or "")
        ):
            return CHANGE_REL_CHANGED, True
        if (
            placement.source_http_status is not None
            and outcome.source_http_status is not None
            and placement.source_http_status != outcome.source_http_status
        ):
            return CHANGE_SOURCE_STATUS, True
        if (
            placement.target_http_status is not None
            and outcome.target_http_status is not None
            and placement.target_http_status != outcome.target_http_status
        ):
            return CHANGE_TARGET_STATUS, True
        return CHANGE_UNCHANGED, changed_details
    if new_status in VERIFIED_STATUSES and previous in INCONCLUSIVE_STATUSES:
        return CHANGE_RECOVERED, True
    if new_status in VERIFIED_STATUSES and previous in {LINK_MISSING, WRONG_DESTINATION}:
        return CHANGE_NEWLY_FOUND, True
    if new_status == LINK_MISSING and previous in VERIFIED_STATUSES:
        return CHANGE_NEWLY_MISSING, True
    return CHANGE_STATUS_CHANGED, True


def _record_recheck_issue(
    db: Session,
    run: BacklinkCheckRun,
    placement: BacklinkPlacement,
    previous: str,
    outcome,
    change_type: str,
) -> None:
    """Queue a recrawl change for admin review, without duplicates."""
    mapping = {
        CHANGE_NEWLY_MISSING: "lost",
        CHANGE_NEWLY_FOUND: "gained",
        CHANGE_RECOVERED: "gained",
        CHANGE_ANCHOR_CHANGED: "anchor_changed",
        CHANGE_REL_CHANGED: "rel_changed",
        CHANGE_TARGET_STATUS: "status_changed",
        CHANGE_SOURCE_STATUS: "status_changed",
        CHANGE_STATUS_CHANGED: "status_changed",
    }
    issue_type = mapping.get(change_type)
    if not issue_type:
        return
    existing = db.execute(
        select(RecheckIssue.id).where(
            RecheckIssue.placement_id == placement.id,
            RecheckIssue.status.in_(["open", "sent", "replacement"]),
        )
    ).first()
    if existing:
        return
    db.add(
        RecheckIssue(
            project_id=placement.project_id,
            placement_id=placement.id,
            run_id=run.id,
            issue_type=issue_type,
            status="open",
            previous_status=previous,
            current_status=outcome.status,
            detected_at=utcnow(),
        )
    )


def apply_outcome(
    db: Session,
    run: BacklinkCheckRun,
    placement: BacklinkPlacement,
    outcome: VerificationOutcome,
) -> BacklinkCheckResult:
    previous = placement.verification_status
    change_type, changed = _change_type(previous, outcome.status, placement, outcome)
    now = utcnow()

    placement.previous_verification_status = previous
    placement.verification_status = outcome.status
    placement.change_type = change_type
    placement.last_checked_at = now
    placement.actual_destination_url = outcome.actual_destination
    placement.actual_anchor_text = outcome.actual_anchor
    placement.link_attribute = outcome.rel
    placement.source_http_status = outcome.source_http_status
    placement.target_http_status = outcome.target_http_status
    placement.source_final_url = outcome.source_final_url
    placement.source_domain = domain_for_url(placement.source_page_url)
    placement.error_details = outcome.error_details
    placement.evidence_html = outcome.evidence_html
    placement.match_method = outcome.match_method
    if outcome.status in VERIFIED_STATUSES:
        placement.last_verified_at = now
        if placement.first_verified_at is None:
            placement.first_verified_at = now
        placement.lost_at = None
    elif outcome.status == LINK_MISSING:
        placement.lost_at = now
    if changed:
        run.changed_count += 1

    if (
        previous
        and run.run_type not in {"submission", "correction"}
        and change_type
        in {
            CHANGE_NEWLY_MISSING,
            CHANGE_NEWLY_FOUND,
            CHANGE_RECOVERED,
            CHANGE_ANCHOR_CHANGED,
            CHANGE_REL_CHANGED,
            CHANGE_STATUS_CHANGED,
            CHANGE_TARGET_STATUS,
            CHANGE_SOURCE_STATUS,
        }
    ):
        _record_recheck_issue(db, run, placement, previous, outcome, change_type)

    result = BacklinkCheckResult(
        run_id=run.id,
        placement_id=placement.id,
        project_id=placement.project_id,
        previous_status=previous,
        status=outcome.status,
        change_type=change_type,
        source_url=placement.source_page_url,
        source_final_url=outcome.source_final_url,
        source_http_status=outcome.source_http_status,
        target_http_status=outcome.target_http_status,
        expected_destination=placement.target_url,
        actual_destination=outcome.actual_destination,
        expected_anchor=placement.expected_anchor_text,
        actual_anchor=outcome.actual_anchor,
        rel=outcome.rel,
        match_method=outcome.match_method,
        evidence_html=outcome.evidence_html,
        error_details=outcome.error_details,
        checked_at=now,
    )
    db.add(result)
    return result


def count_status(run: BacklinkCheckRun, status: str) -> None:
    if status in VERIFIED_STATUSES:
        run.found_count += 1
    elif status == LINK_MISSING:
        run.missing_count += 1
    if status in PENDING_STATUSES:
        run.pending_count += 1
    elif status in INCONCLUSIVE_STATUSES:
        run.inconclusive_count += 1
    elif status in ATTENTION_STATUSES and status != LINK_MISSING:
        run.attention_count += 1


async def _verify_run_async(
    run_id: int,
    placement_ids: list[int] | None,
    anchor_mode: str,
    check_target: bool,
    allow_private: bool | None,
) -> dict[str, Any]:
    settings = get_settings()
    db = SessionLocal()
    try:
        run = db.get(BacklinkCheckRun, run_id)
        if run is None:
            return {"error": "run not found"}
        stmt = select(BacklinkPlacement).where(BacklinkPlacement.is_active.is_(True))
        if run.project_id is not None:
            stmt = stmt.where(BacklinkPlacement.project_id == run.project_id)
        if placement_ids:
            stmt = stmt.where(BacklinkPlacement.id.in_(placement_ids))
        placements = list(db.execute(stmt.order_by(BacklinkPlacement.id)).scalars().all())
        run.status = "running"
        run.started_at = utcnow()
        run.total_placements = len(placements)
        run.anchor_match_mode = anchor_mode
        run.error_message = None
        db.commit()

        target_cache: dict[str, FetchResult] = {}
        target_locks: dict[str, asyncio.Lock] = {}
        limiter = DomainRateLimiter(settings.http_per_host_delay_seconds)
        semaphore = asyncio.Semaphore(max(1, min(settings.http_max_concurrency, 5)))
        headers = {
            "User-Agent": settings.user_agent,
            "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
        }

        async def one(placement_id: int) -> tuple[int, VerificationOutcome]:
            async with semaphore:
                p = db.get(BacklinkPlacement, placement_id)
                assert p is not None
                source = p.source_page_url
                if source:
                    await limiter.wait(source)
                outcome = await verify_placement(
                    p,
                    settings=settings,
                    client=client,
                    anchor_mode=anchor_mode,
                    check_target=check_target,
                    target_cache=target_cache,
                    target_locks=target_locks,
                    allow_private=allow_private,
                )
                return placement_id, outcome

        async with httpx.AsyncClient(
            verify=settings.http_verify_tls,
            trust_env=False,
            headers=headers,
            limits=httpx.Limits(
                max_connections=max(4, settings.http_max_concurrency * 2),
                max_keepalive_connections=settings.http_max_concurrency,
            ),
        ) as client:
            tasks = [asyncio.create_task(one(p.id)) for p in placements]
            cancelled = False
            pending_tasks = set(tasks)
            while pending_tasks:
                db.refresh(run)
                if run.cancel_requested:
                    cancelled = True
                    for pending in pending_tasks:
                        pending.cancel()
                    break
                done, pending_tasks = await asyncio.wait(
                    pending_tasks, return_when=asyncio.FIRST_COMPLETED
                )
                for task in done:
                    if task.cancelled():
                        continue
                    placement_id, outcome = task.result()
                    placement = db.get(BacklinkPlacement, placement_id)
                    if placement is None:
                        continue
                    apply_outcome(db, run, placement, outcome)
                    count_status(run, outcome.status)
                    run.checked_count += 1
                    run.current_index = run.checked_count
                    db.commit()
                    if run.checked_count % 20 == 0:
                        db.add(
                            ScanJobEvent(
                                job_id=run.job_id,
                                run_id=run.id,
                                run_type="backlink",
                                project_id=run.project_id,
                                event_type="progress",
                                message=(
                                    f"Verified {run.checked_count} of "
                                    f"{run.total_placements} placements"
                                ),
                                progress=int(
                                    100 * run.checked_count / max(1, run.total_placements)
                                ),
                            )
                        )
                        db.commit()
            if cancelled:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)

        db.refresh(run)
        if run.cancel_requested:
            run.status = "cancelled"
        elif run.inconclusive_count:
            run.status = "completed_with_errors"
        else:
            run.status = "completed"
        run.completed_at = utcnow()
        db.add(
            ScanJobEvent(
                job_id=run.job_id,
                run_id=run.id,
                run_type="backlink",
                project_id=run.project_id,
                event_type="completed" if run.status != "cancelled" else "cancelled",
                message=f"Backlink verification finished: {run.checked_count} placements",
                progress=100 if run.status != "cancelled" else None,
            )
        )
        db.commit()
        return {
            "run_id": run.id,
            "status": run.status,
            "checked": run.checked_count,
            "found": run.found_count,
            "missing": run.missing_count,
            "attention": run.attention_count,
            "inconclusive": run.inconclusive_count,
            "changed": run.changed_count,
        }
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        run = db.get(BacklinkCheckRun, run_id)
        if run:
            run.status = "failed"
            run.error_message = f"{type(exc).__name__}: {exc}"[:2000]
            run.completed_at = utcnow()
            db.add(
                ScanJobEvent(
                    job_id=run.job_id,
                    run_id=run.id,
                    run_type="backlink",
                    project_id=run.project_id,
                    event_type="failed",
                    level="error",
                    message=run.error_message,
                )
            )
            db.commit()
        return {"run_id": run_id, "status": "failed", "error": str(exc)}
    finally:
        db.close()


def run_backlink_check(
    run_id: int,
    placement_ids: list[int] | None = None,
    *,
    anchor_mode: str = "strict",
    check_target: bool = True,
    allow_private: bool | None = None,
) -> dict[str, Any]:
    return asyncio.run(
        _verify_run_async(run_id, placement_ids, anchor_mode, check_target, allow_private)
    )


def placements_for_scope(
    db: Session, project_id: int | None, scope: str = "all"
) -> list[BacklinkPlacement]:
    stmt = select(BacklinkPlacement).where(
        BacklinkPlacement.is_active.is_(True),
        BacklinkPlacement.deleted_at.is_(None),
    )
    if project_id is not None:
        stmt = stmt.where(BacklinkPlacement.project_id == project_id)
    if scope == "pending":
        stmt = stmt.where(
            BacklinkPlacement.verification_status.in_(
                [PENDING_VERIFICATION, NEEDS_SOURCE_URL]
            )
        )
    elif scope == "missing":
        stmt = stmt.where(BacklinkPlacement.verification_status == LINK_MISSING)
    elif scope == "attention":
        stmt = stmt.where(
            BacklinkPlacement.verification_status.in_(sorted(ATTENTION_STATUSES))
        )
    elif scope == "with_source":
        stmt = stmt.where(
            BacklinkPlacement.source_page_url.is_not(None),
            BacklinkPlacement.source_page_url != "",
        )
    return list(db.execute(stmt.order_by(BacklinkPlacement.id)).scalars().all())
