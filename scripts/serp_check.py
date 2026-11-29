#!/usr/bin/env python
"""
KV Commercial rank checker - Serper.dev (Google, AU).

Reads keywords from an .xlsx, checks each keyword up to N Google result pages,
finds the target domain, and writes Page / Position back out in the same
shape as the "positions" sheet.

Page / Position semantics match the sheet exactly:
    page_count     = which Google results page the URL appeared on (1..N)
    position_count = position ON that page (1..10)
    absolute       = (page_count - 1) * 10 + position_count

Usage
-----
    # put SERPER_API_KEY=... in .env (repo root) or export it
    python scripts/serp_check.py --input "%USERPROFILE%\\Downloads\\positions-13.xlsx"

    # cheap smoke test: first 2 keywords, 3 pages max
    python scripts/serp_check.py --input positions-13.xlsx --limit 2 --pages 3

    # deeper crawl
    python scripts/serp_check.py --input positions-13.xlsx --pages 15

Cost: 1 Serper credit per page request. A keyword found on page 1 costs 1 credit;
a keyword not found in N pages costs N credits.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import time
from datetime import date
from pathlib import Path

import httpx
from openpyxl import Workbook, load_workbook

SERPER_URL = "https://google.serper.dev/search"
ACCOUNT_URL = "https://google.serper.dev/account"

# City in the keyword -> Google location sent to Serper.
CITY_HINTS = [
    "Parramatta", "Blacktown", "Burwood", "Liverpool", "Randwick", "Surry Hills",
    "Bella Vista", "Chatswood", "Mascot", "Kellyville", "Abbotsford",
    "Alexandria", "Artarmon", "Sydney",
]
DEFAULT_LOCATION = "Sydney, New South Wales, Australia"


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def load_env(path: str | Path | None) -> None:
    """Minimal .env loader (KEY=VALUE). Real environment variables win."""
    if not path:
        return
    p = Path(path)
    if not p.is_file():
        return
    for line in p.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def normalize_host(url: str) -> str:
    host = re.sub(r"^https?://", "", (url or "").strip().lower())
    host = host.split("/", 1)[0].split("?", 1)[0]
    return host[4:] if host.startswith("www.") else host


def domain_matches(link: str, domain: str) -> bool:
    host = normalize_host(link)
    target = normalize_host(domain)
    return host == target or host.endswith("." + target)


def location_for(keyword: str) -> str:
    low = keyword.lower()
    for city in CITY_HINTS:
        if city.lower() in low:
            return f"{city}, New South Wales, Australia"
    return DEFAULT_LOCATION


def read_keywords(path: Path, only: str | None = None) -> list[str]:
    wb = load_workbook(path, read_only=True, data_only=True)
    seen: dict[str, None] = {}
    for ws in wb.worksheets:
        for row in ws.iter_rows(min_row=1, max_col=5, values_only=True):
            if not row or not row[0]:
                continue
            kw = str(row[0]).strip()
            if not kw or kw.lower() == "keyword" or kw == "-":
                continue
            kw = kw.lstrip("-").strip()
            if not kw:
                continue
            if only and only.lower() not in kw.lower():
                continue
            seen.setdefault(kw, None)
    wb.close()
    return list(seen)


# --------------------------------------------------------------------------- #
# core
# --------------------------------------------------------------------------- #
def check_keyword(
    client: httpx.Client,
    api_key: str,
    keyword: str,
    domain: str,
    pages: int,
    sleep: float,
    gl: str,
    hl: str,
) -> tuple[tuple[int, int, str] | None, int]:
    """Return ((page, position, url) | None, credits_used)."""
    headers = {"X-API-KEY": api_key, "Content-Type": "application/json"}
    payload_common = {
        "q": keyword,
        "gl": gl,
        "hl": hl,
        "num": 10,
        "location": location_for(keyword),
    }
    credits = 0
    for page in range(1, pages + 1):
        resp = client.post(SERPER_URL, headers=headers, json={**payload_common, "page": page})
        resp.raise_for_status()
        data = resp.json()
        credits += int(data.get("credits") or 1)
        organic = data.get("organic") or []
        if not organic:
            # Google has no results this deep; nothing further to find.
            break
        for item in organic:
            if domain_matches(item.get("link", ""), domain):
                return (page, int(item.get("position") or 0), item.get("link", "")), credits
        if sleep:
            time.sleep(sleep)
    return None, credits


def main() -> int:
    ap = argparse.ArgumentParser(description="Check Google rankings via Serper.dev")
    ap.add_argument("--input", required=True, help="Input .xlsx with keywords in column A")
    ap.add_argument("--output", help="Output .xlsx (default: <input>-checked-<date>.xlsx)")
    ap.add_argument("--domain", default="kvcommercialcleaningsydney.com.au", help="Domain to look for")
    ap.add_argument("--pages", type=int, default=10, help="Max result pages per keyword (default 10)")
    ap.add_argument("--gl", default="au", help="Google country code (default au)")
    ap.add_argument("--hl", default="en", help="Google language (default en)")
    ap.add_argument("--limit", type=int, default=0, help="Only check the first N keywords")
    ap.add_argument("--only", help="Only keywords containing this text")
    ap.add_argument("--sleep", type=float, default=0.3, help="Delay between page calls (seconds)")
    ap.add_argument("--api-key", help="Serper API key (otherwise SERPER_API_KEY env/.env)")
    ap.add_argument("--env", default=".env", help="Path to .env file")
    ap.add_argument("--dry-run", action="store_true", help="List keywords and exit")
    args = ap.parse_args()

    load_env(args.env)
    api_key = args.api_key or os.environ.get("SERPER_API_KEY", "")
    if not api_key and not args.dry_run:
        print("ERROR: no API key. Set SERPER_API_KEY in .env or pass --api-key.", file=sys.stderr)
        return 2

    src = Path(args.input).expanduser()
    if not src.is_file():
        print(f"ERROR: input not found: {src}", file=sys.stderr)
        return 2

    keywords = read_keywords(src, args.only)
    if args.limit:
        keywords = keywords[: args.limit]
    if not keywords:
        print("No keywords found.")
        return 1

    out = Path(args.output) if args.output else src.with_name(
        f"{src.stem}-checked-{date.today().isoformat()}.xlsx"
    )

    print(f"Input     : {src}")
    print(f"Domain    : {args.domain}")
    print(f"Keywords  : {len(keywords)} (max {args.pages} pages each)")
    print(f"Output    : {out}")
    if args.dry_run:
        for kw in keywords:
            print(f"  - {kw}  ->  {location_for(kw)}")
        print(f"\nMax credits if nothing is found: {len(keywords) * args.pages}")
        return 0

    with httpx.Client(timeout=60.0) as client:
        try:
            bal = client.get(ACCOUNT_URL, headers={"X-API-KEY": api_key}).json()
            print(f"Credits   : {bal.get('balance')} available")
        except Exception:
            pass

        wb = Workbook()
        ws = wb.active
        ws.title = "positions"
        ws.append([
            "keyword", "date", "page_count", "position_count", "remark",
            "absolute_position", "matched_url", "credits",
        ])

        total_credits = 0
        found_count = 0
        started = time.time()

        for i, kw in enumerate(keywords, 1):
            try:
                hit, credits = check_keyword(
                    client, api_key, kw, args.domain, args.pages, args.sleep, args.gl, args.hl
                )
            except httpx.HTTPStatusError as exc:
                code = exc.response.status_code
                print(f"[{i}/{len(keywords)}] {kw}  -> HTTP {code}")
                if code in (401, 403):
                    print("API key rejected. Stopping.", file=sys.stderr)
                    break
                ws.append([kw, date.today().isoformat(), None, None, f"error {code}", None, None, 0])
                continue

            total_credits += credits
            if hit:
                page, pos, url = hit
                absolute = (page - 1) * 10 + pos
                found_count += 1
                ws.append([kw, date.today().isoformat(), page, pos, "", absolute, url, credits])
                print(f"[{i}/{len(keywords)}] {kw}  -> page {page}, position {pos}  (#{absolute})  [{credits} cr]")
            else:
                ws.append([
                    kw, date.today().isoformat(), None, None,
                    f"not in top {args.pages * 10}", None, None, credits,
                ])
                print(f"[{i}/{len(keywords)}] {kw}  -> not in top {args.pages * 10}  [{credits} cr]")

            if args.sleep:
                time.sleep(args.sleep)

        for col, width in zip("ABCDEFGH", (46, 12, 12, 15, 18, 18, 60, 9)):
            ws.column_dimensions[col].width = width
        ws.freeze_panes = "A2"
        out.parent.mkdir(parents=True, exist_ok=True)
        wb.save(out)

    elapsed = time.time() - started
    print("\n" + "-" * 60)
    print(f"Checked   : {len(keywords)} keywords in {elapsed:.0f}s")
    print(f"Found     : {found_count}/{len(keywords)}")
    print(f"Credits   : {total_credits} used")
    print(f"Saved     : {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
