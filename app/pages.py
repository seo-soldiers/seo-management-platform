"""Website-page inventory import.

A project has one inventory of pages that can receive backlinks. Sheets of
already-imported pages are welcome: duplicates are recognised against the
database and inside the file, and only genuinely new pages are offered for
commit.
"""

from __future__ import annotations

import csv
import io
from pathlib import Path
from typing import Any

import openpyxl
from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Project, TargetPage
from .url_utils import URLValidationError, comparison_key, normalize_url

PAGE_HEADERS = ["Page Name", "URL", "Primary Keywords"]

URL_ALIASES = {
    "url",
    "page url",
    "website url",
    "page",
    "pages",
    "target url",
    "link",
    "address",
}
KEYWORD_ALIASES = {
    "primary keywords",
    "primary keyword",
    "keyword",
    "keywords",
    "focus keyword",
}
LABEL_ALIASES = {
    "page name",
    "page label",
    "label",
    "title",
    "page title",
    "name",
}
NOTES_ALIASES = {"notes", "note", "comments", "remark"}


def _clean(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _read_rows(path: Path) -> list[list[str]]:
    if path.suffix.lower() == ".csv":
        raw = path.read_bytes()
        text = None
        for encoding in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
            try:
                text = raw.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        if text is None:
            raise ValueError("Could not decode the CSV file")
        return [list(row) for row in csv.reader(io.StringIO(text))]
    workbook = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        sheet = workbook.worksheets[0]
        return [list(row) for row in sheet.iter_rows(values_only=True)]
    finally:
        workbook.close()


def _header_map(row: list[str]) -> dict[str, int] | None:
    found: dict[str, int] = {}
    for index, cell in enumerate(row):
        label = _clean(cell).lower().rstrip(":*").strip()
        if not label:
            continue
        if label in URL_ALIASES and "url" not in found:
            found["url"] = index
        elif label in KEYWORD_ALIASES and "keyword" not in found:
            found["keyword"] = index
        elif label in LABEL_ALIASES and "label" not in found:
            found["label"] = index
        elif label in NOTES_ALIASES and "notes" not in found:
            found["notes"] = index
    return found if "url" in found else None


def existing_url_keys(db: Session, project_id: int) -> set[str]:
    urls = db.execute(
        select(TargetPage.url).where(
            TargetPage.project_id == project_id,
            TargetPage.deleted_at.is_(None),
        )
    ).scalars().all()
    keys: set[str] = set()
    for url in urls:
        try:
            keys.add(comparison_key(url))
        except URLValidationError:
            continue
    return keys


def parse_pages_file(
    db: Session, project: Project, path: Path
) -> dict[str, Any]:
    """Parse and classify every row without writing anything."""
    raw_rows = _read_rows(path)
    existing = existing_url_keys(db, project.id)
    header_index = None
    mapping: dict[str, int] | None = None
    for index, row in enumerate(raw_rows[:10]):
        candidate = _header_map([_clean(cell) for cell in row])
        if candidate:
            header_index = index
            mapping = candidate
            break

    rows: list[dict[str, Any]] = []
    seen: dict[str, int] = {}
    totals = {"rows": 0, "new": 0, "duplicates": 0, "invalid": 0, "in_file": 0}

    def value(raw: list[Any], key: str) -> str:
        if mapping is None or key not in mapping:
            return ""
        index = mapping[key]
        return _clean(raw[index]) if index < len(raw) else ""

    start = (header_index + 1) if header_index is not None else 0
    for offset, raw in enumerate(raw_rows[start:], start=start + 1):
        if not any(_clean(cell) for cell in raw):
            continue
        totals["rows"] += 1
        if mapping is not None:
            raw_url = value(raw, "url")
            keyword = value(raw, "keyword")
            label = value(raw, "label")
            notes = value(raw, "notes")
        else:
            # Backward compat: old order [URL, Keyword, Label, Notes].
            # New template order: [Page Name, URL, Primary Keywords].
            c0 = _clean(raw[0]) if raw else ""
            c1 = _clean(raw[1]) if len(raw) > 1 else ""
            c2 = _clean(raw[2]) if len(raw) > 2 else ""
            c3 = _clean(raw[3]) if len(raw) > 3 else ""
            c0_url = c0.lower().startswith(("http://", "https://", "www."))
            c1_url = c1.lower().startswith(("http://", "https://", "www."))
            if c1_url and not c0_url:
                label, raw_url, keyword, notes = c0, c1, c2, c3
            else:
                raw_url, keyword, label, notes = c0, c1, c2, c3
        normalized = ""
        problem = None
        status = "new"
        try:
            normalized = normalize_url(raw_url)
            key = comparison_key(normalized)
        except URLValidationError as exc:
            key = ""
            problem = f"Invalid URL: {exc}"
            status = "invalid"
        if status == "new" and key in existing:
            status = "duplicate"
            problem = "This page is already in the project inventory."
        if status == "new" and key in seen:
            status = "in_file"
            problem = f"Duplicate of row {seen[key]} in this sheet."
        if status == "new" and key:
            seen[key] = offset
        totals[status] = totals.get(status, 0) + 1
        rows.append(
            {
                "row": offset,
                "url": normalized or raw_url,
                "keyword": keyword,
                "label": label,
                "notes": notes,
                "status": status,
                "problem": problem,
            }
        )

    return {
        "rows": rows,
        "totals": totals,
        "project_id": project.id,
        "project_name": project.name,
        "sheet": None,
    }


def commit_pages_import(
    db: Session,
    project: Project,
    rows: list[dict[str, Any]],
    *,
    admin,
    import_batch_id: int | None = None,
    source_sheet: str | None = None,
) -> dict[str, int]:
    """Write only rows marked new; duplicates stay untouched.

    The caller owns the transaction so the import record and the pages it
    created are committed together.
    """
    existing = existing_url_keys(db, project.id)
    created = 0
    skipped = 0
    for row in rows:
        if row.get("status") != "new":
            skipped += 1
            continue
        try:
            normalized = normalize_url(row.get("url"))
            key = comparison_key(normalized)
        except URLValidationError:
            skipped += 1
            continue
        if key in existing:
            skipped += 1
            continue
        db.add(
            TargetPage(
                project_id=project.id,
                url=normalized,
                original_url=row.get("url"),
                page_label=(row.get("label") or None),
                primary_keyword=(row.get("keyword") or None),
                notes=(row.get("notes") or None),
                source_sheet=source_sheet,
                source_row=row.get("row"),
                import_batch_id=import_batch_id,
                is_duplicate=False,
            )
        )
        existing.add(key)
        created += 1
    db.flush()
    return {"created": created, "skipped": skipped}
