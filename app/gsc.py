"""Minimal Google Search Console OAuth + read-only API helpers."""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import get_settings
from .models import ApplicationSetting

GSC_SCOPE = "https://www.googleapis.com/auth/webmasters.readonly"
TOKEN_KEY = "gsc_oauth_token"


def is_configured() -> bool:
    settings = get_settings()
    return bool(settings.gsc_client_id and settings.gsc_client_secret)


def _client_config() -> dict[str, Any]:
    settings = get_settings()
    return {
        "web": {
            "client_id": settings.gsc_client_id,
            "client_secret": settings.gsc_client_secret,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "redirect_uris": [settings.gsc_redirect_uri],
        }
    }


def build_auth_url(state: str) -> tuple[str, str | None]:
    from google_auth_oauthlib.flow import Flow

    flow = Flow.from_client_config(_client_config(), scopes=[GSC_SCOPE])
    flow.redirect_uri = get_settings().gsc_redirect_uri
    url, _ = flow.authorization_url(
        access_type="offline",
        include_granted_scopes="true",
        prompt="consent",
        state=state,
    )
    return url, getattr(flow, "code_verifier", None)


def exchange_code(code: str, code_verifier: str | None = None) -> dict[str, Any]:
    from google_auth_oauthlib.flow import Flow

    flow = Flow.from_client_config(_client_config(), scopes=[GSC_SCOPE])
    flow.redirect_uri = get_settings().gsc_redirect_uri
    if code_verifier:
        flow.code_verifier = code_verifier
    flow.fetch_token(code=code)
    creds = flow.credentials
    return {
        "token": creds.token,
        "refresh_token": creds.refresh_token,
        "token_uri": creds.token_uri,
        "client_id": creds.client_id,
        "client_secret": creds.client_secret,
        "scopes": list(creds.scopes or []),
    }


def save_token(db: Session, token_data: dict[str, Any]) -> None:
    row = db.execute(
        select(ApplicationSetting).where(ApplicationSetting.key == TOKEN_KEY)
    ).scalar_one_or_none()
    payload = json.dumps(token_data)
    if row is None:
        db.add(ApplicationSetting(key=TOKEN_KEY, value=payload))
    else:
        row.value = payload
    db.commit()


def load_token(db: Session) -> dict[str, Any] | None:
    row = db.execute(
        select(ApplicationSetting).where(ApplicationSetting.key == TOKEN_KEY)
    ).scalar_one_or_none()
    if row is None or not row.value:
        return None
    try:
        return json.loads(row.value)
    except json.JSONDecodeError:
        return None


def clear_token(db: Session) -> None:
    row = db.execute(
        select(ApplicationSetting).where(ApplicationSetting.key == TOKEN_KEY)
    ).scalar_one_or_none()
    if row is not None:
        db.delete(row)
        db.commit()


def get_credentials(db: Session):
    from google.oauth2.credentials import Credentials
    from google.auth.transport.requests import Request as GoogleRequest

    token_data = load_token(db)
    if not token_data:
        return None
    creds = Credentials(
        token=token_data.get("token"),
        refresh_token=token_data.get("refresh_token"),
        token_uri=token_data.get("token_uri") or "https://oauth2.googleapis.com/token",
        client_id=token_data.get("client_id") or get_settings().gsc_client_id,
        client_secret=token_data.get("client_secret") or get_settings().gsc_client_secret,
        scopes=token_data.get("scopes") or [GSC_SCOPE],
    )
    if creds.expired and creds.refresh_token:
        creds.refresh(GoogleRequest())
        token_data["token"] = creds.token
        save_token(db, token_data)
    return creds


def list_sites(db: Session) -> list[dict[str, str]]:
    from googleapiclient.discovery import build

    creds = get_credentials(db)
    if creds is None:
        raise ValueError("Google Search Console is not connected.")
    service = build("searchconsole", "v1", credentials=creds, cache_discovery=False)
    response = service.sites().list().execute() or {}
    sites = []
    for entry in response.get("siteEntry", []):
        sites.append(
            {
                "siteUrl": entry.get("siteUrl", ""),
                "permissionLevel": entry.get("permissionLevel", ""),
            }
        )
    return sites


def search_analytics(
    db: Session,
    site_url: str,
    start_date: str,
    end_date: str,
    *,
    dimensions: list[str] | None = None,
    row_limit: int = 100,
    start_row: int = 0,
    page_urls: list[str] | None = None,
    data_state: str = "final",
) -> list[dict[str, Any]]:
    from googleapiclient.discovery import build

    creds = get_credentials(db)
    if creds is None:
        raise ValueError("Google Search Console is not connected.")
    service = build("searchconsole", "v1", credentials=creds, cache_discovery=False)
    body: dict[str, Any] = {
        "startDate": start_date,
        "endDate": end_date,
        "dimensions": dimensions or ["page"],
        "rowLimit": max(1, min(int(row_limit), 25000)),
        "startRow": max(0, int(start_row)),
        "dataState": data_state if data_state in {"final", "all"} else "final",
    }
    filters = []
    for url in page_urls or []:
        url = (url or "").strip()
        if url:
            filters.append({"dimension": "page", "operator": "equals", "expression": url})
    if filters:
        # Search Analytics supports OR within a group; use one group for selected pages.
        body["dimensionFilterGroups"] = [{"groupType": "or", "filters": filters}]
    response = (
        service.searchanalytics()
        .query(siteUrl=site_url, body=body)
        .execute()
        or {}
    )
    rows = []
    for row in response.get("rows", []):
        keys = row.get("keys", [])
        item = {
            "keys": keys,
            "clicks": row.get("clicks", 0),
            "impressions": row.get("impressions", 0),
            "ctr": row.get("ctr", 0),
            "position": row.get("position", 0),
        }
        for idx, dim in enumerate(body["dimensions"]):
            if idx < len(keys):
                item[dim] = keys[idx]
        rows.append(item)
    return rows


def inspect_url(db: Session, site_url: str, inspection_url: str) -> dict[str, Any]:
    from googleapiclient.discovery import build

    creds = get_credentials(db)
    if creds is None:
        raise ValueError("Google Search Console is not connected.")
    service = build("searchconsole", "v1", credentials=creds, cache_discovery=False)
    body = {"inspectionUrl": inspection_url, "siteUrl": site_url}
    response = (
        service.urlInspection()
        .index()
        .inspect(body=body)
        .execute()
        or {}
    )
    result = response.get("inspectionResult", {}).get("indexStatusResult", {})
    verdict = (result.get("verdict") or "").upper()
    coverage = (result.get("coverageState") or "").strip()
    indexing_state = (result.get("indexingState") or "").strip()
    if verdict == "PASS" or indexing_state.upper() == "INDEXING_ALLOWED":
        status = "indexed"
    elif verdict in {"NEUTRAL", "PARTIAL"}:
        status = "inconclusive"
    elif verdict == "FAIL":
        status = "not_indexed"
    else:
        status = "inconclusive"
    note_parts = [p for p in [coverage, f"Verdict: {verdict}" if verdict else ""] if p]
    return {
        "status": status,
        "verdict": verdict,
        "coverageState": coverage,
        "indexingState": indexing_state,
        "lastCrawlTime": result.get("lastCrawlTime"),
        "pageFetchState": result.get("pageFetchState"),
        "googleCanonical": result.get("googleCanonical"),
        "userCanonical": result.get("userCanonical"),
        "referringUrls": result.get("referringUrls") or [],
        "note": "; ".join(note_parts) or "No inspection details returned.",
        "raw": result,
    }


def fetch_search_analytics_all(
    db: Session,
    site_url: str,
    start_date: str,
    end_date: str,
    *,
    dimensions: list[str] | None = None,
    row_limit: int = 25000,
    page_urls: list[str] | None = None,
    data_state: str = "final",
    max_rows: int = 250000,
) -> list[dict[str, Any]]:
    """Fetch all Search Analytics rows by paginating startRow."""
    dims = dimensions or ["query", "page", "country", "device"]
    out: list[dict[str, Any]] = []
    start_row = 0
    limit = max(1, min(int(row_limit), 25000))
    while True:
        batch = search_analytics(
            db,
            site_url,
            start_date,
            end_date,
            dimensions=dims,
            row_limit=limit,
            start_row=start_row,
            page_urls=page_urls,
            data_state=data_state,
        )
        if not batch:
            break
        out.extend(batch)
        if len(batch) < limit or len(out) >= max_rows:
            break
        start_row += limit
    return out[:max_rows]


def sync_gsc_performance(
    db: Session,
    *,
    project_id: int,
    property_url: str,
    start_date,
    end_date,
    dimensions: list[str] | None = None,
    page_urls: list[str] | None = None,
    data_state: str = "final",
    refresh_days: int = 3,
) -> dict[str, Any]:
    """Pull daily GSC Search Analytics and store idempotent snapshot rows.

    Refreshes the last `refresh_days` ending at end_date to account for GSC lag.
    """
    from datetime import date, datetime, timedelta, timezone
    from sqlalchemy import delete
    from .models import GscPerformanceRow

    dims = dimensions or ["query", "page", "country", "device"]
    if isinstance(start_date, str):
        start_date = date.fromisoformat(start_date)
    if isinstance(end_date, str):
        end_date = date.fromisoformat(end_date)
    if end_date < start_date:
        start_date, end_date = end_date, start_date

    # Always refresh recent days to handle GSC data lag/finalization.
    refresh_from = end_date - timedelta(days=max(int(refresh_days) - 1, 0))
    effective_start = min(start_date, refresh_from)

    total_rows = 0
    days = 0
    pulled_at = datetime.now(timezone.utc)
    current = effective_start
    while current <= end_date:
        day_str = current.isoformat()
        rows = fetch_search_analytics_all(
            db,
            property_url,
            day_str,
            day_str,
            dimensions=dims,
            page_urls=page_urls,
            data_state=data_state,
        )
        # Idempotent refresh for this day/property/project.
        db.execute(
            delete(GscPerformanceRow).where(
                GscPerformanceRow.project_id == project_id,
                GscPerformanceRow.property_url == property_url,
                GscPerformanceRow.date == current,
                GscPerformanceRow.data_state == data_state,
            )
        )
        for row in rows:
            keys = row.get("keys") or []
            key_map = {dim: (keys[i] if i < len(keys) else "") for i, dim in enumerate(dims)}
            db.add(
                GscPerformanceRow(
                    project_id=project_id,
                    property_url=property_url,
                    date=current,
                    query=str(key_map.get("query", "") or "")[:1000],
                    page=str(key_map.get("page", "") or ""),
                    country=str(key_map.get("country", "") or "")[:10],
                    device=str(key_map.get("device", "") or "")[:20],
                    clicks=int(row.get("clicks", 0) or 0),
                    impressions=int(row.get("impressions", 0) or 0),
                    ctr=float(row.get("ctr", 0) or 0),
                    position=float(row.get("position", 0) or 0),
                    data_state=data_state,
                    pulled_at=pulled_at,
                )
            )
        total_rows += len(rows)
        days += 1
        current += timedelta(days=1)
    db.commit()
    return {
        "project_id": project_id,
        "property_url": property_url,
        "start_date": effective_start.isoformat(),
        "end_date": end_date.isoformat(),
        "days": days,
        "rows": total_rows,
        "dimensions": dims,
        "data_state": data_state,
    }
