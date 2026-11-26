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
    page_urls: list[str] | None = None,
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
