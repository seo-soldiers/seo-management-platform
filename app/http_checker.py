"""HTTP status checking with redirect tracking and change history."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

import httpx
from sqlalchemy import select

from .config import get_settings
from .constants import (
    CHANGE_NEW,
    CHANGE_STATUS_CHANGED,
    CHANGE_UNCHANGED,
    HTTP_ACCESS_RESTRICTED,
    HTTP_CLIENT_ERROR,
    HTTP_ERROR,
    HTTP_REDIRECT,
    HTTP_SERVER_ERROR,
    HTTP_SUCCESS,
    HTTP_TIMEOUT,
    http_category,
)
from .database import SessionLocal, utcnow
from .models import HttpCheckResult, HttpCheckRun, ScanJobEvent, TargetPage
from .security import DomainRateLimiter, FetchResult, safe_check
from .url_utils import URLValidationError, normalize_url


@dataclass
class UrlItem:
    url: str
    target_page_id: int | None = None
    original_url: str | None = None


def parse_pasted_urls(text: str) -> list[str]:
    """Split newline/comma separated pasted URLs, preserving order and deduping."""
    import re

    chunks = re.split(r"[\r\n,]+", text or "")
    seen: set[str] = set()
    urls: list[str] = []
    for chunk in chunks:
        value = chunk.strip().strip('"').strip("'")
        if not value:
            continue
        if value not in seen:
            seen.add(value)
            urls.append(value)
    return urls


def validate_url_list(urls: list[str]) -> tuple[list[str], list[dict[str, Any]]]:
    valid: list[str] = []
    errors: list[dict[str, Any]] = []
    for raw in urls:
        try:
            normalized = normalize_url(raw)
            valid.append(normalized)
        except URLValidationError as exc:
            errors.append({"url": raw, "error": str(exc)})
    return valid, errors


async def _check_one(
    item: UrlItem,
    *,
    settings,
    semaphore: asyncio.Semaphore,
    limiter: DomainRateLimiter,
    client: httpx.AsyncClient,
    retry_count: int,
    allow_private: bool | None,
) -> FetchResult:
    async with semaphore:
        attempt = 0
        result: FetchResult | None = None
        while attempt <= retry_count:
            await limiter.wait(item.url)
            result = await safe_check(
                item.url,
                settings=settings,
                allow_private=allow_private,
                timeout=settings.http_timeout_seconds,
                prefer_head=settings.http_prefer_head,
            )
            transient = result.status_code in {500, 502, 503, 504} or (
                result.error_category in {HTTP_TIMEOUT, HTTP_ERROR}
            )
            if not transient or attempt >= retry_count:
                break
            attempt += 1
            await asyncio.sleep(min(2.0 * attempt, 5.0))
        assert result is not None
        result.url = item.url
        return result


async def _timed_check(item: UrlItem, **kwargs) -> tuple[UrlItem, FetchResult]:
    return item, await _check_one(item, **kwargs)


def _previous_result(db, run: HttpCheckRun, url: str) -> HttpCheckResult | None:
    stmt = (
        select(HttpCheckResult)
        .where(HttpCheckResult.url == url, HttpCheckResult.run_id != run.id)
        .order_by(HttpCheckResult.checked_at.desc(), HttpCheckResult.id.desc())
        .limit(1)
    )
    if run.project_id is not None:
        stmt = stmt.where(HttpCheckResult.project_id == run.project_id)
    return db.execute(stmt).scalar_one_or_none()


def _record_result(
    db, run: HttpCheckRun, item: UrlItem, result: FetchResult
) -> HttpCheckResult:
    previous = _previous_result(db, run, item.url)
    previous_status = previous.http_status if previous else None
    previous_error = previous.error_category if previous else None
    if previous is None:
        change_type = CHANGE_NEW
        changed = False
    elif previous_status != result.status_code or previous_error != result.error_category:
        change_type = CHANGE_STATUS_CHANGED
        changed = True
    else:
        change_type = CHANGE_UNCHANGED
        changed = False

    row = HttpCheckResult(
        run_id=run.id,
        project_id=run.project_id,
        target_page_id=item.target_page_id,
        url=item.url,
        original_url=item.original_url or item.url,
        final_url=result.final_url,
        http_status=result.status_code,
        method=result.method,
        redirect_chain=result.redirect_chain or None,
        redirect_hops=result.redirect_hops,
        response_time_ms=result.response_time_ms,
        content_type=result.content_type,
        content_length=result.content_length,
        error_category=result.error_category,
        error_message=result.error_message,
        previous_status=previous_status,
        previous_error_category=previous_error,
        status_changed=changed,
        change_type=change_type,
        checked_at=utcnow(),
    )
    db.add(row)

    category = http_category(result.status_code, result.error_category)
    if category == HTTP_SUCCESS:
        run.success_count += 1
    elif category == HTTP_REDIRECT:
        # A trailing 3xx (no followable Location) is a valid answer, not an
        # error. Redirecting URLs are also counted by redirect_hops below.
        pass
    elif category == HTTP_CLIENT_ERROR:
        run.client_error_count += 1
    elif category == HTTP_ACCESS_RESTRICTED:
        run.access_restricted_count += 1
    elif category == HTTP_SERVER_ERROR:
        run.server_error_count += 1
    elif category == HTTP_TIMEOUT:
        run.timeout_count += 1
    else:
        run.other_error_count += 1
    if result.redirect_hops > 0:
        run.redirect_count += 1
    if changed:
        run.changed_count += 1
    run.checked_count += 1
    run.current_url_index = run.checked_count
    return row


async def _run_async(
    run_id: int,
    items: list[UrlItem],
    retry_count: int,
    allow_private: bool | None,
) -> dict[str, Any]:
    settings = get_settings()
    db = SessionLocal()
    try:
        run = db.get(HttpCheckRun, run_id)
        if run is None:
            return {"error": "run not found"}
        run.status = "running"
        run.started_at = utcnow()
        run.error_message = None
        run.total_urls = len(items)
        db.commit()

        semaphore = asyncio.Semaphore(max(1, settings.http_max_concurrency))
        limiter = DomainRateLimiter(settings.http_per_host_delay_seconds)
        headers = {
            "User-Agent": settings.user_agent,
            "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
        }
        async with httpx.AsyncClient(
            verify=settings.http_verify_tls,
            trust_env=False,
            headers=headers,
            limits=httpx.Limits(
                max_connections=max(4, settings.http_max_concurrency * 2),
                max_keepalive_connections=settings.http_max_concurrency,
            ),
        ) as client:
            tasks = [
                asyncio.create_task(
                    _timed_check(
                        item,
                        settings=settings,
                        semaphore=semaphore,
                        limiter=limiter,
                        client=client,
                        retry_count=retry_count,
                        allow_private=allow_private,
                    )
                )
                for item in items
            ]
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
                    item, result = task.result()
                    _record_result(db, run, item, result)
                    db.commit()
                    if run.checked_count % 25 == 0:
                        db.add(
                            ScanJobEvent(
                                job_id=run.job_id,
                                run_id=run.id,
                                run_type="http",
                                project_id=run.project_id,
                                event_type="progress",
                                message=f"Checked {run.checked_count} of {run.total_urls}",
                                progress=int(
                                    100 * run.checked_count / max(1, run.total_urls)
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
        elif run.other_error_count or run.timeout_count:
            run.status = "completed_with_errors"
        else:
            run.status = "completed"
        run.completed_at = utcnow()
        db.add(
            ScanJobEvent(
                job_id=run.job_id,
                run_id=run.id,
                run_type="http",
                project_id=run.project_id,
                event_type="completed" if run.status != "cancelled" else "cancelled",
                message=f"HTTP check finished: {run.checked_count} URLs checked",
                progress=100 if run.status != "cancelled" else None,
            )
        )
        db.commit()
        return {
            "run_id": run.id,
            "status": run.status,
            "checked": run.checked_count,
            "success": run.success_count,
            "redirects": run.redirect_count,
            "client_errors": run.client_error_count,
            "server_errors": run.server_error_count,
            "timeouts": run.timeout_count,
            "other_errors": run.other_error_count,
            "changed": run.changed_count,
        }
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        run = db.get(HttpCheckRun, run_id)
        if run:
            run.status = "failed"
            run.error_message = f"{type(exc).__name__}: {exc}"[:2000]
            run.completed_at = utcnow()
            db.add(
                ScanJobEvent(
                    job_id=run.job_id,
                    run_id=run.id,
                    run_type="http",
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


def run_http_check(
    run_id: int,
    items: list[UrlItem | str | dict[str, Any]],
    *,
    retry_count: int = 0,
    allow_private: bool | None = None,
) -> dict[str, Any]:
    """Synchronous entry point used by RQ, the local worker and tests."""
    parsed: list[UrlItem] = []
    for item in items:
        if isinstance(item, str):
            parsed.append(UrlItem(url=item))
        elif isinstance(item, dict):
            parsed.append(
                UrlItem(
                    url=item["url"],
                    target_page_id=item.get("target_page_id"),
                    original_url=item.get("original_url"),
                )
            )
        else:
            parsed.append(item)
    return asyncio.run(_run_async(run_id, parsed, retry_count, allow_private))


def urls_from_project(db, project_id: int) -> list[UrlItem]:
    rows = (
        db.execute(
            select(TargetPage)
            .where(
                TargetPage.project_id == project_id,
                TargetPage.deleted_at.is_(None),
            )
            .order_by(TargetPage.id)
        )
        .scalars()
        .all()
    )
    seen: set[str] = set()
    items: list[UrlItem] = []
    for page in rows:
        if page.url in seen:
            continue
        seen.add(page.url)
        items.append(
            UrlItem(
                url=page.url,
                target_page_id=page.id,
                original_url=page.original_url,
            )
        )
    return items
