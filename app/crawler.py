"""Polite website crawler and technical SEO extractor."""

from __future__ import annotations

import asyncio
import fnmatch
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import httpx
from bs4 import BeautifulSoup
from lxml import etree

from .config import Settings, get_settings
from .constants import HTTP_ERROR, is_confirmed_broken
from .database import SessionLocal, utcnow
from .models import CrawlPage, CrawlRun, DiscoveredLink, ScanJobEvent
from .security import DomainRateLimiter, FetchResult, safe_check, safe_fetch
from .url_utils import (
    URLValidationError,
    comparison_key,
    host_in_scope,
    normalize_url,
    normalize_whitespace,
)

MAX_LINKS_PER_PAGE = 2000
MAX_IMAGES_PER_PAGE = 2000


@dataclass
class CrawlOptions:
    start_url: str
    allowed_hosts: list[str] = field(default_factory=list)
    seed_urls: list[str] = field(default_factory=list)
    max_depth: int = 4
    max_pages: int = 250
    concurrency: int = 3
    per_host_delay: float = 1.0
    include_patterns: str = ""
    exclude_patterns: str = ""
    include_subdomains: bool = False
    respect_robots: bool = True
    use_sitemap: bool = True
    external_check_limit: int = 100
    max_runtime_seconds: int = 900


@dataclass
class ParsedPage:
    url: str
    depth: int
    result: FetchResult
    title: str | None = None
    meta_description: str | None = None
    canonical_url: str | None = None
    meta_robots: str | None = None
    h1: list[str] = field(default_factory=list)
    h2: list[str] = field(default_factory=list)
    word_count: int | None = None
    image_count: int = 0
    images_missing_alt: int = 0
    links: list[dict[str, Any]] = field(default_factory=list)
    internal_links_count: int = 0
    external_links_count: int = 0
    discovered_internal: list[str] = field(default_factory=list)
    blocked_by_robots: bool = False


def _patterns(value: str | None) -> list[str]:
    if not value:
        return []
    return [p.strip() for p in value.replace("\n", ",").split(",") if p.strip()]


def _matches_any(url: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatch(url, pattern) for pattern in patterns)


def url_allowed_by_patterns(url: str, include: str, exclude: str) -> bool:
    includes = _patterns(include)
    excludes = _patterns(exclude)
    if includes and not _matches_any(url, includes):
        return False
    if excludes and _matches_any(url, excludes):
        return False
    return True


async def load_robots(
    start_url: str, *, settings: Settings, allow_private: bool | None = None
) -> tuple[RobotFileParser | None, str]:
    parts = urlsplit(start_url)
    robots_url = f"{parts.scheme}://{parts.netloc}/robots.txt"
    result = await safe_fetch(
        robots_url,
        settings=settings,
        method="GET",
        want_body=True,
        allow_private=allow_private,
        timeout=settings.http_timeout_seconds,
    )
    parser = RobotFileParser()
    parser.set_url(robots_url)
    if result.status_code == 200 and result.body:
        try:
            text = result.text()
            parser.parse(text.splitlines())
            return parser, f"robots.txt loaded (HTTP 200, {len(text)} bytes)"
        except Exception as exc:  # noqa: BLE001
            return None, f"robots.txt could not be parsed: {exc}"
    if result.status_code in {401, 403}:
        return None, f"robots.txt returned HTTP {result.status_code}; crawling disabled"
    if result.status_code == 404 or result.status_code == 410:
        parser.parse([])
        return parser, f"robots.txt not found (HTTP {result.status_code}); crawl allowed"
    if result.status_code and result.status_code >= 500:
        return None, f"robots.txt returned HTTP {result.status_code}; crawl disabled"
    if result.error_category:
        return None, f"robots.txt unavailable ({result.error_category}); crawl disabled"
    parser.parse([])
    return parser, f"robots.txt returned HTTP {result.status_code}; crawl allowed"


def _safe_xml_entries(body: bytes) -> tuple[list[dict[str, str | None]], bool]:
    parser = etree.XMLParser(resolve_entities=False, no_network=True, recover=True)
    root = etree.fromstring(body, parser=parser)
    tag = root.tag.lower()
    is_index = tag.endswith("sitemapindex")
    parent_tag = "sitemap" if is_index else "url"
    entries: list[dict[str, str | None]] = []
    for node in root.iter():
        if not isinstance(node.tag, str) or not node.tag.lower().endswith(parent_tag):
            continue
        loc = None
        lastmod = None
        for child in node:
            if not isinstance(child.tag, str):
                continue
            ctag = child.tag.lower()
            if ctag.endswith("loc") and child.text:
                loc = (child.text or "").strip()
            elif ctag.endswith("lastmod") and child.text:
                lastmod = (child.text or "").strip()
        if loc:
            entries.append({"loc": loc, "lastmod": lastmod})
    # Fallback for unusual sitemaps with locs but no url/sitemap wrappers
    if not entries:
        locs = [
            (node.text or "").strip()
            for node in root.iter()
            if isinstance(node.tag, str) and node.tag.lower().endswith("loc") and node.text
        ]
        entries = [{"loc": loc, "lastmod": None} for loc in locs]
    return entries, is_index


def _safe_xml_locs(body: bytes) -> tuple[list[str], bool]:
    entries, is_index = _safe_xml_entries(body)
    return [e["loc"] for e in entries if e.get("loc")], is_index


async def discover_sitemaps(
    start_url: str,
    robots: RobotFileParser | None,
    *,
    settings: Settings,
    allowed_hosts: set[str],
    include_subdomains: bool,
    allow_private: bool | None = None,
) -> tuple[list[str], str]:
    """Return sitemap URLs limited to the crawl scope."""
    parts = urlsplit(start_url)
    candidates: list[str] = [f"{parts.scheme}://{parts.netloc}/sitemap.xml"]
    if robots is not None:
        try:
            for line in getattr(robots, "site_maps", lambda: [])() or []:
                if line:
                    candidates.append(line.strip())
        except Exception:  # noqa: BLE001
            pass
    found: list[str] = []
    notes: list[str] = []
    seen: set[str] = set()
    queue = candidates[:6]
    while queue and len(seen) < 20:
        url = queue.pop(0)
        if url in seen:
            continue
        seen.add(url)
        result = await safe_fetch(
            url,
            settings=settings,
            method="GET",
            want_body=True,
            max_bytes=settings.sitemap_max_bytes,
            allow_private=allow_private,
        )
        if result.status_code != 200 or not result.body:
            notes.append(f"{url}: HTTP {result.status_code or result.error_category}")
            continue
        try:
            locs, is_index = _safe_xml_locs(result.body)
        except Exception as exc:  # noqa: BLE001
            notes.append(f"{url}: invalid XML ({type(exc).__name__})")
            continue
        if is_index:
            queue.extend(locs[:10])
        else:
            for loc in locs:
                try:
                    normalized = normalize_url(loc)
                except URLValidationError:
                    continue
                if host_in_scope(normalized, allowed_hosts, include_subdomains):
                    found.append(normalized)
        if locs:
            notes.append(f"{url}: {len(locs)} entries")
        else:
            notes.append(
                f"{url}: 0 entries (no <loc> tags; the URL may be protected by a "
                f"JavaScript challenge or is not a sitemap)"
            )
    return found, "; ".join(notes)[:800]


def parse_page(url: str, depth: int, result: FetchResult, allowed_hosts: set[str], include_subdomains: bool) -> ParsedPage:
    page = ParsedPage(url=url, depth=depth, result=result)
    if not result.is_html or not result.body:
        return page
    soup = BeautifulSoup(result.text(), "lxml")
    title_tag = soup.find("title")
    page.title = normalize_whitespace(title_tag.get_text() if title_tag else "") or None
    desc = soup.find("meta", attrs={"name": lambda v: v and v.lower() == "description"})
    page.meta_description = normalize_whitespace(desc.get("content")) if desc else None
    canonical = soup.find(
        "link",
        rel=lambda v: bool(v) and "canonical" in [
            str(x).lower() for x in (v if isinstance(v, (list, tuple)) else [v])
        ],
    )
    if canonical and canonical.get("href"):
        try:
            page.canonical_url = normalize_url(urljoin(result.final_url or url, canonical.get("href")))
        except URLValidationError:
            page.canonical_url = None
    robots = soup.find("meta", attrs={"name": lambda v: v and v.lower() == "robots"})
    page.meta_robots = normalize_whitespace(robots.get("content")) if robots else None
    page.h1 = [
        text
        for text in (
            normalize_whitespace(tag.get_text()) for tag in soup.find_all("h1")[:20]
        )
        if text
    ]
    page.h2 = [
        text
        for text in (
            normalize_whitespace(tag.get_text()) for tag in soup.find_all("h2")[:50]
        )
        if text
    ]
    body = soup.body or soup
    text = body.get_text(" ", strip=True)
    page.word_count = len(text.split()) if text else 0

    images = soup.find_all("img")[:MAX_IMAGES_PER_PAGE]
    page.image_count = len(images)
    page.images_missing_alt = sum(
        1 for img in images if not normalize_whitespace(img.get("alt"))
    )

    seen_links: set[str] = set()
    for tag in soup.find_all(["a", "area"]):
        href = tag.get("href")
        if not href:
            continue
        href_raw = str(href).strip()
        if not href_raw or href_raw.lower().startswith(
            ("javascript:", "mailto:", "tel:", "data:", "#")
        ):
            continue
        try:
            target = normalize_url(urljoin(result.final_url or url, href_raw))
        except URLValidationError:
            continue
        if target in seen_links:
            continue
        seen_links.add(target)
        internal = host_in_scope(target, allowed_hosts, include_subdomains)
        rel_value = tag.get("rel") or []
        if isinstance(rel_value, str):
            rel = " ".join(sorted(rel_value.split()))
        else:
            rel = " ".join(sorted(str(x) for x in rel_value))
        page.links.append(
            {
                "target_url": target,
                "link_text": normalize_whitespace(tag.get_text(" ", strip=True))[:2000] or None,
                "rel": rel[:300] or None,
                "is_internal": internal,
                "is_external": not internal,
            }
        )
        if internal:
            page.internal_links_count += 1
            page.discovered_internal.append(target)
        else:
            page.external_links_count += 1
        if len(page.links) >= MAX_LINKS_PER_PAGE:
            break
    return page


async def _check_external_links(
    db,
    run: CrawlRun,
    links: list[DiscoveredLink],
    *,
    settings: Settings,
    limit: int,
    allow_private: bool | None,
    limiter: DomainRateLimiter,
) -> int:
    targets: list[str] = []
    seen: set[str] = set()
    for link in links:
        if link.target_url not in seen:
            seen.add(link.target_url)
            targets.append(link.target_url)
        if len(targets) >= limit:
            break
    if not targets:
        return 0
    semaphore = asyncio.Semaphore(max(1, settings.http_max_concurrency))
    results: dict[str, FetchResult] = {}

    async def one(url: str) -> None:
        async with semaphore:
            await limiter.wait(url)
            results[url] = await safe_check(
                url, settings=settings, allow_private=allow_private
            )

    await asyncio.gather(*(one(url) for url in targets))
    broken = 0
    for link in links:
        if link.target_url in results:
            result = results[link.target_url]
            link.http_status = result.status_code
            link.error_category = result.error_category
            link.final_url = result.final_url
            link.checked_at = utcnow()
            if is_confirmed_broken(result.status_code, result.error_category):
                link.is_broken = True
                broken += 1
    run.broken_link_count = broken
    db.commit()
    return broken


async def _crawl_async(
    crawl_run_id: int,
    options: CrawlOptions,
    allow_private: bool | None,
) -> dict[str, Any]:
    settings = get_settings()
    db = SessionLocal()
    try:
        run = db.get(CrawlRun, crawl_run_id)
        if run is None:
            return {"error": "crawl run not found"}
        run.status = "running"
        run.started_at = utcnow()
        run.error_message = None
        db.commit()

        try:
            start_url = normalize_url(options.start_url)
        except URLValidationError as exc:
            run.status = "failed"
            run.error_message = f"Invalid start URL: {exc}"
            run.completed_at = utcnow()
            db.commit()
            return {"crawl_run_id": run.id, "status": "failed", "error": run.error_message}

        start_host = urlsplit(start_url).hostname or ""
        allowed_hosts = {
            h.strip().lower() for h in options.allowed_hosts if h.strip()
        } or {start_host}
        if start_host:
            allowed_hosts.add(start_host)

        # Optional explicit seeds: recrawl a selected set of pages instead of
        # walking the whole site. Their hosts stay inside the crawl scope.
        extra_seeds: list[str] = []
        for raw_seed in options.seed_urls or []:
            try:
                candidate = normalize_url(raw_seed)
            except URLValidationError:
                continue
            candidate_host = urlsplit(candidate).hostname or ""
            if candidate_host:
                allowed_hosts.add(candidate_host)
            extra_seeds.append(candidate)

        robots: RobotFileParser | None = None
        if options.respect_robots:
            robots, robots_note = await load_robots(
                start_url, settings=settings, allow_private=allow_private
            )
            run.robots_status = robots_note[:200]
            db.commit()
            if robots is None:
                run.status = "failed"
                run.error_message = (
                    "robots.txt could not be loaded and enforcement is enabled: "
                    + robots_note
                )
                run.completed_at = utcnow()
                db.commit()
                return {
                    "crawl_run_id": run.id,
                    "status": "failed",
                    "error": run.error_message,
                }
        else:
            run.robots_status = "robots.txt enforcement disabled by user"
        db.commit()

        if extra_seeds:
            # Selective recrawl: fetch exactly the chosen pages and nothing
            # else, so the homepage is not crawled as an extra seed.
            seeds: list[tuple[str, int]] = [
                (seed, 0) for seed in dict.fromkeys(extra_seeds)
            ]
        else:
            seeds = [(start_url, 0)]
        if options.use_sitemap and not extra_seeds:
            sitemap_urls, sitemap_note = await discover_sitemaps(
                start_url,
                robots,
                settings=settings,
                allowed_hosts=allowed_hosts,
                include_subdomains=options.include_subdomains,
                allow_private=allow_private,
            )
            run.sitemap_status = sitemap_note[:200]
            seeds.extend((url, 1) for url in sitemap_urls[: options.max_pages])
        db.commit()

        visited: set[str] = set()
        frontier: list[tuple[str, int]] = []
        for seed, depth in seeds:
            if url_allowed_by_patterns(seed, options.include_patterns, options.exclude_patterns):
                key = comparison_key(seed)
                if key not in visited:
                    visited.add(key)
                    frontier.append((seed, depth))

        limiter = DomainRateLimiter(options.per_host_delay)
        semaphore = asyncio.Semaphore(max(1, options.concurrency))
        pages_by_url: dict[str, CrawlPage] = {}
        all_link_rows: list[DiscoveredLink] = []
        crawled = 0
        errors = 0
        started = time.monotonic()
        stopped_reason: str | None = None
        by_key: dict[str, CrawlPage] = {}

        async with httpx.AsyncClient(
            verify=settings.http_verify_tls,
            trust_env=False,
            headers={"User-Agent": settings.user_agent},
            limits=httpx.Limits(
                max_connections=max(4, options.concurrency * 2),
                max_keepalive_connections=options.concurrency,
            ),
        ) as client:

            async def crawl_one(url: str, depth: int) -> ParsedPage:
                async with semaphore:
                    await limiter.wait(url)
                    if robots is not None and not robots.can_fetch(settings.user_agent, url):
                        return ParsedPage(
                            url=url,
                            depth=depth,
                            result=FetchResult(url=url),
                            blocked_by_robots=True,
                        )
                    try:
                        result = await safe_fetch(
                            url,
                            settings=settings,
                            method="GET",
                            want_body=True,
                            allow_private=allow_private,
                            client=client,
                            timeout=settings.http_timeout_seconds,
                        )
                        if depth == 0 and result.final_url:
                            final_host = urlsplit(result.final_url).hostname
                            if final_host:
                                allowed_hosts.add(final_host)
                        return parse_page(
                            url, depth, result, allowed_hosts, options.include_subdomains
                        )
                    except Exception as exc:  # noqa: BLE001 - keep crawling on per-page blips
                        result = FetchResult(
                            url=url,
                            error_category=HTTP_ERROR,
                            error_message=f"{type(exc).__name__}: {exc}",
                        )
                        return ParsedPage(url=url, depth=depth, result=result)

            while frontier and crawled < options.max_pages:
                db.refresh(run)
                if run.cancel_requested:
                    stopped_reason = "Cancelled by user"
                    break
                batch_size = min(
                    max(1, options.concurrency), max(1, options.max_pages - crawled)
                )
                batch = frontier[:batch_size]
                frontier = frontier[batch_size:]
                parsed_pages = await asyncio.gather(
                    *(crawl_one(url, depth) for url, depth in batch)
                )
                for page in parsed_pages:
                    if page.blocked_by_robots:
                        row = CrawlPage(
                            run_id=run.id,
                            project_id=run.project_id,
                            url=page.url,
                            http_status=None,
                            depth=page.depth,
                            error_category="robots_blocked",
                            error_message="Blocked by robots.txt; page was not fetched",
                            checked_at=utcnow(),
                        )
                        db.add(row)
                        db.commit()
                        crawled += 1
                        run.crawled_count = crawled
                        db.commit()
                        continue
                    result = page.result
                    if result.error_category:
                        errors += 1
                    elif (
                        result.status_code is not None
                        and result.status_code >= 400
                        and result.status_code not in {401, 403, 429}
                    ):
                        errors += 1
                    row = CrawlPage(
                        run_id=run.id,
                        project_id=run.project_id,
                        url=page.url,
                        final_url=result.final_url,
                        http_status=result.status_code,
                        content_type=result.content_type,
                        depth=page.depth,
                        redirect_chain=result.redirect_chain or None,
                        title=page.title,
                        meta_description=page.meta_description,
                        canonical_url=page.canonical_url,
                        meta_robots=page.meta_robots,
                        h1=page.h1 or None,
                        h2=page.h2 or None,
                        word_count=page.word_count,
                        image_count=page.image_count,
                        images_missing_alt=page.images_missing_alt,
                        internal_links_count=page.internal_links_count,
                        external_links_count=page.external_links_count,
                        error_category=result.error_category,
                        error_message=result.error_message,
                        response_time_ms=result.response_time_ms,
                        checked_at=utcnow(),
                    )
                    db.add(row)
                    db.flush()
                    pages_by_url[page.url] = row
                    if result.final_url and result.final_url not in pages_by_url:
                        visited.add(comparison_key(result.final_url))
                    if result.final_url:
                        final_host = urlsplit(result.final_url).hostname
                        if final_host and final_host not in allowed_hosts and page.depth == 0:
                            allowed_hosts.add(final_host)
                    for link in page.links:
                        link_row = DiscoveredLink(
                            run_id=run.id,
                            source_page_id=row.id,
                            source_url=page.url,
                            target_url=link["target_url"],
                            link_text=link["link_text"],
                            rel=link["rel"],
                            is_internal=link["is_internal"],
                            is_external=link["is_external"],
                        )
                        db.add(link_row)
                        all_link_rows.append(link_row)
                    db.commit()
                    crawled += 1
                    run.crawled_count = crawled
                    run.error_count = errors
                    run.total_pages = max(run.total_pages, crawled + len(frontier))
                    db.commit()

                    if page.depth < options.max_depth:
                        for internal in page.discovered_internal:
                            key = comparison_key(internal)
                            if key in visited:
                                continue
                            if not url_allowed_by_patterns(
                                internal, options.include_patterns, options.exclude_patterns
                            ):
                                continue
                            visited.add(key)
                            frontier.append((internal, page.depth + 1))
                            if len(frontier) + crawled >= options.max_pages:
                                break
                if crawled >= options.max_pages:
                    # Stop exactly at the configured limit and stop advertising a
                    # larger queue: from here on the run is only finalising link
                    # and canonical checks, so the UI should read 100%.
                    run.total_pages = crawled
                    run.crawled_count = crawled
                    db.commit()
                    if frontier:
                        stopped_reason = "Maximum page limit reached"
                    break

            # Update internal link statuses from crawled pages.
            if pages_by_url:
                by_key = {comparison_key(url): page for url, page in pages_by_url.items()}
                for link in all_link_rows:
                    if not link.is_internal:
                        continue
                    target_page = by_key.get(comparison_key(link.target_url))
                    if target_page:
                        link.http_status = target_page.http_status
                        link.error_category = target_page.error_category
                        link.final_url = target_page.final_url
                        link.checked_at = utcnow()
                        if is_confirmed_broken(
                            target_page.http_status, target_page.error_category
                        ):
                            link.is_broken = True
                db.commit()

            internal_broken = sum(
                1 for link in all_link_rows if link.is_internal and link.is_broken
            )
            external_links = [link for link in all_link_rows if link.is_external]
            external_task = None
            if external_links:
                external_task = asyncio.create_task(
                    _check_external_links(
                        db,
                        run,
                        external_links,
                        settings=settings,
                        limit=options.external_check_limit,
                        allow_private=allow_private,
                        limiter=limiter,
                    )
                )

            # Canonical destination checks, limited and cached. Run them while the
            # external-link checks are in flight, and in parallel with each other
            # (still one polite request per host at a time) so finalisation does
            # not add minutes after the page limit is reached.
            canonical_urls = {
                row.canonical_url for row in pages_by_url.values() if row.canonical_url
            }
            canonical_targets = [
                canonical_url
                for canonical_url in canonical_urls
                if comparison_key(canonical_url) not in by_key
            ][:50]
            canonical_cache: dict[str, FetchResult] = {}
            if canonical_targets:
                canonical_sem = asyncio.Semaphore(
                    max(1, settings.http_max_concurrency)
                )

                async def check_canonical(canonical_url: str) -> None:
                    async with canonical_sem:
                        await limiter.wait(canonical_url)
                        canonical_cache[canonical_url] = await safe_check(
                            canonical_url,
                            settings=settings,
                            allow_private=allow_private,
                        )

                try:
                    await asyncio.gather(
                        *(check_canonical(url) for url in canonical_targets)
                    )
                finally:
                    if external_task is not None:
                        await external_task
            elif external_task is not None:
                await external_task

            run.broken_link_count = internal_broken + (run.broken_link_count or 0)
            db.commit()

            for row in pages_by_url.values():
                if row.canonical_url and row.canonical_url in canonical_cache:
                    result = canonical_cache[row.canonical_url]
                    row.canonical_status = result.status_code
                    if result.error_category:
                        row.canonical_error = result.error_category
                    elif result.status_code and result.status_code >= 400:
                        row.canonical_error = f"HTTP {result.status_code}"
            db.commit()

            # Orphan pages: crawled pages with no inbound internal link.
            inbound: set[str] = set()
            for link in all_link_rows:
                if link.is_internal:
                    inbound.add(comparison_key(link.target_url))
            for url, row in pages_by_url.items():
                if row.depth > 0 and comparison_key(url) not in inbound:
                    row.is_orphan = True
            db.commit()

        db.refresh(run)
        if run.cancel_requested:
            run.status = "cancelled"
        elif errors or run.broken_link_count or stopped_reason:
            run.status = "completed_with_errors"
        else:
            run.status = "completed"
        run.completed_at = utcnow()
        if stopped_reason:
            run.error_message = stopped_reason
        run.total_pages = crawled
        db.add(
            ScanJobEvent(
                job_id=run.job_id,
                run_id=run.id,
                run_type="crawl",
                project_id=run.project_id,
                event_type="completed" if run.status != "cancelled" else "cancelled",
                message=f"Crawl finished: {crawled} pages, {len(all_link_rows)} links",
                progress=100 if run.status != "cancelled" else None,
            )
        )
        db.commit()
        return {
            "crawl_run_id": run.id,
            "status": run.status,
            "pages": crawled,
            "links": len(all_link_rows),
            "errors": errors,
            "broken_links": run.broken_link_count,
        }
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        run = db.get(CrawlRun, crawl_run_id)
        if run:
            run.status = "failed"
            run.error_message = f"{type(exc).__name__}: {exc}"[:2000]
            run.completed_at = utcnow()
            db.add(
                ScanJobEvent(
                    job_id=run.job_id,
                    run_id=run.id,
                    run_type="crawl",
                    project_id=run.project_id,
                    event_type="failed",
                    level="error",
                    message=run.error_message,
                )
            )
            db.commit()
        return {"crawl_run_id": crawl_run_id, "status": "failed", "error": str(exc)}
    finally:
        db.close()


def run_crawl(crawl_run_id: int, options: CrawlOptions, *, allow_private: bool | None = None) -> dict[str, Any]:
    return asyncio.run(_crawl_async(crawl_run_id, options, allow_private))
