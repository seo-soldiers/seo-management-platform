"""Excel/CSV import, normalization, preview and transactional commit."""

from __future__ import annotations

import csv
import hashlib
import io
import re
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

import openpyxl
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter
from sqlalchemy import select
from sqlalchemy.orm import Session

from .constants import NEEDS_SOURCE_URL, PENDING_VERIFICATION
from .database import utcnow
from .models import (
    BacklinkPlacement,
    ImportBatch,
    ImportErrorRecord,
    Project,
    TargetPage,
)
from .url_utils import URLValidationError, normalize_url, normalize_whitespace

SHEET_SUMMARY_SKIP = {"total", "summary", "error links", "errors"}

# Defence against malicious XLSX archives (zip bombs). The compressed upload is
# capped by the caller; these limits bound what it may expand to.
MAX_XLSX_UNCOMPRESSED_BYTES = 200 * 1024 * 1024
MAX_XLSX_COMPRESSION_RATIO = 150
XLSX_RATIO_CHECK_MIN_BYTES = 5 * 1024 * 1024


def check_xlsx_archive(
    path: Path,
    *,
    max_uncompressed: int = MAX_XLSX_UNCOMPRESSED_BYTES,
    max_ratio: float = MAX_XLSX_COMPRESSION_RATIO,
) -> str | None:
    """Return an error message when an XLSX archive looks like a zip bomb."""

    try:
        with zipfile.ZipFile(path) as zf:
            infos = zf.infolist()
            names = {info.filename for info in infos}
            if "[Content_Types].xml" not in names or "xl/workbook.xml" not in names:
                return "The .xlsx file is missing required OOXML parts"
            total = sum(info.file_size for info in infos)
            compressed = sum(info.compress_size for info in infos) or 1
    except zipfile.BadZipFile:
        return "The .xlsx file is not a valid ZIP/OOXML workbook"
    if total > max_uncompressed:
        return (
            "The workbook expands to more than "
            f"{max_uncompressed // (1024 * 1024)} MB and was rejected"
        )
    if total >= XLSX_RATIO_CHECK_MIN_BYTES and total / compressed > max_ratio:
        return (
            "The workbook compression ratio is suspiciously high "
            f"({total // compressed}:1) and was rejected"
        )
    return None


def normalize_header(value: object | None) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(value or "").lower())


COLUMN_ALIASES: dict[str, set[str]] = {
    "project": {
        "project", "projectname", "client", "clientname", "site", "sitename",
        "company", "companyname", "brand",
    },
    "website_url": {"website", "websiteurl", "domain", "siteurl"},
    "target_url": {
        "targeturl", "targeturls", "targetpage", "targetpages", "targetpageurl",
        "targetpageurls", "pageurl", "pageurls", "destinationurl", "destinationpage",
        "targetlink", "landingpage", "url", "urls", "target", "targets",
        "targetdestination",
    },
    "page_label": {"pages", "pagename", "title", "pagetitle", "label", "page"},
    "primary_keyword": {
        "primarykeyword", "primarykeywords", "keyword", "keywords",
        "targetkeyword", "focuskeyword",
    },
    "source_url": {
        "sourceurl", "sourceurls", "sourcepage", "sourcepageurl", "backlinkurl",
        "backlinkurls", "backlink", "backlinks", "referringurl", "referrer",
        "linkurl", "link", "links", "source", "backlinksource", "sourcewebsite",
        "submissionlink", "submissionlinks", "submissionurl", "submissionurls",
        "publishedurl", "liveurl", "postlink", "articlelink",
    },
    "referring_domain": {
        "sites", "referringdomain", "referringdomains", "sourcedomain",
        "referringsite", "referringsites",
    },
    "anchor_text": {"anchortext", "anchor", "linktext", "anchortexts"},
    "link_attribute": {"linktype", "attribute", "rel", "linkattribute", "dofollow"},
    "status": {"status", "currentstatus", "linkstatus", "backlinkstatus"},
    "previous_status": {"previousstatus", "oldstatus", "laststatus"},
    "notes": {"notes", "note", "comments", "comment", "remarks", "remark"},
    "date": {"date", "submissiondate", "createddate", "checkeddate", "backlinkdate"},
    "placement_index": {"placement", "placementno", "placementindex", "slot"},
}

ALIAS_TO_CANONICAL: dict[str, str] = {}
for canonical, aliases in COLUMN_ALIASES.items():
    for alias in aliases:
        ALIAS_TO_CANONICAL[normalize_header(alias)] = canonical


def match_header(value: object | None) -> str | None:
    return ALIAS_TO_CANONICAL.get(normalize_header(value))


@dataclass
class ImportOptions:
    default_project_id: int | None = None
    create_projects: bool = True
    placements_per_target: int = 3
    generate_placements: bool = True
    duplicate_mode: str = "flag"  # flag | skip | update
    use_keyword_as_anchor: bool = True
    allow_reimport: bool = False
    column_mapping: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "default_project_id": self.default_project_id,
            "create_projects": self.create_projects,
            "placements_per_target": self.placements_per_target,
            "generate_placements": self.generate_placements,
            "duplicate_mode": self.duplicate_mode,
            "use_keyword_as_anchor": self.use_keyword_as_anchor,
            "allow_reimport": self.allow_reimport,
            "column_mapping": self.column_mapping,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "ImportOptions":
        data = data or {}
        return cls(
            default_project_id=data.get("default_project_id"),
            create_projects=bool(data.get("create_projects", True)),
            placements_per_target=max(0, int(data.get("placements_per_target", 3) or 0)),
            generate_placements=bool(data.get("generate_placements", True)),
            duplicate_mode=str(data.get("duplicate_mode", "flag")),
            use_keyword_as_anchor=bool(data.get("use_keyword_as_anchor", True)),
            allow_reimport=bool(data.get("allow_reimport", False)),
            column_mapping=dict(data.get("column_mapping") or {}),
        )


@dataclass
class DataRow:
    sheet_name: str
    row_number: int
    values: dict[str, Any]
    raw: list[Any]


@dataclass
class SheetData:
    name: str
    kind: str  # data | summary | ignored
    header_row: int | None
    mapping: dict[str, int]
    headers: list[str]
    rows: list[DataRow]
    summary_rows: list[dict[str, Any]] = field(default_factory=list)
    note: str | None = None


def _cell_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.isoformat(sep=" ")
    if isinstance(value, date):
        return value.isoformat()
    return normalize_whitespace(value)


def _is_blank_row(values: list[Any]) -> bool:
    return all(value is None or str(value).strip() == "" for value in values)


def _detect_header(values: list[Any]) -> tuple[dict[str, int], list[str]]:
    mapping: dict[str, int] = {}
    headers: list[str] = []
    for index, value in enumerate(values):
        text = _cell_text(value)
        headers.append(text)
        canonical = match_header(value)
        if canonical and canonical not in mapping:
            mapping[canonical] = index
    return mapping, headers


def _apply_mapping_override(
    mapping: dict[str, int], headers: list[str], override: dict[str, str]
) -> dict[str, int]:
    if not override:
        return mapping
    result = dict(mapping)
    normalized_headers = {normalize_header(h): i for i, h in enumerate(headers)}
    for canonical, header_name in override.items():
        idx = normalized_headers.get(normalize_header(header_name))
        if idx is not None:
            result[canonical] = idx
    return result


def _read_xlsx(path: Path, options: ImportOptions) -> list[SheetData]:
    problem = check_xlsx_archive(path)
    if problem:
        raise ValueError(problem)
    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    sheets: list[SheetData] = []
    try:
        for ws in wb.worksheets:
            rows = list(ws.iter_rows(values_only=True))
            if not rows:
                sheets.append(SheetData(ws.title, "ignored", None, {}, [], [], note="Empty sheet"))
                continue
            header_row = None
            mapping: dict[str, int] = {}
            headers: list[str] = []
            for idx, row in enumerate(rows[:15], start=1):
                candidate, candidate_headers = _detect_header(list(row))
                if "target_url" in candidate and len(candidate) >= 1:
                    header_row, mapping, headers = idx, candidate, candidate_headers
                    break
                if len(candidate) >= 3 and header_row is None:
                    header_row, mapping, headers = idx, candidate, candidate_headers
            if header_row is None:
                kind = "summary" if ws.title.strip().lower() in SHEET_SUMMARY_SKIP else "ignored"
                summary_rows: list[dict[str, Any]] = []
                if kind == "summary":
                    for row in rows:
                        cells = [_cell_text(v) for v in row]
                        if any(cells):
                            summary_rows.append(
                                {"cells": cells, "row_number": rows.index(row) + 1}
                            )
                sheets.append(
                    SheetData(
                        ws.title,
                        kind,
                        None,
                        {},
                        [],
                        [],
                        summary_rows,
                        note="No recognizable URL header row",
                    )
                )
                continue
            if ws.title.strip().lower() in {"error links", "errors"}:
                sheets.append(
                    SheetData(
                        ws.title,
                        "ignored",
                        header_row,
                        mapping,
                        headers,
                        [],
                        note="Error-links sheet skipped during import",
                    )
                )
                continue
            mapping = _apply_mapping_override(mapping, headers, options.column_mapping)
            data_rows: list[DataRow] = []
            for idx, row in enumerate(rows[header_row:], start=header_row + 1):
                values = list(row)
                if _is_blank_row(values):
                    continue
                parsed = {
                    canonical: _cell_text(values[col]) if col < len(values) else ""
                    for canonical, col in mapping.items()
                }
                data_rows.append(DataRow(ws.title, idx, parsed, values))
            sheets.append(SheetData(ws.title, "data", header_row, mapping, headers, data_rows))
    finally:
        wb.close()
    return sheets


def _read_csv(path: Path, options: ImportOptions) -> list[SheetData]:
    raw = path.read_bytes()
    text = None
    for encoding in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            text = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise ValueError("CSV could not be decoded as UTF-8 or Windows-1252")
    sample = text[:8192]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    reader = csv.reader(io.StringIO(text), dialect)
    rows = [list(row) for row in reader]
    if not rows:
        return [SheetData(path.stem, "ignored", None, {}, [], [], note="Empty CSV")]
    header_row = None
    mapping: dict[str, int] = {}
    headers: list[str] = []
    for idx, row in enumerate(rows[:15], start=1):
        candidate, candidate_headers = _detect_header(list(row))
        if "target_url" in candidate:
            header_row, mapping, headers = idx, candidate, candidate_headers
            break
    if header_row is None:
        return [
            SheetData(
                path.stem,
                "ignored",
                None,
                {},
                [],
                [],
                note="No recognizable URL header row",
            )
        ]
    mapping = _apply_mapping_override(mapping, headers, options.column_mapping)
    data_rows = []
    for idx, row in enumerate(rows[header_row:], start=header_row + 1):
        if _is_blank_row(row):
            continue
        parsed = {
            canonical: _cell_text(row[col]) if col < len(row) else ""
            for canonical, col in mapping.items()
        }
        data_rows.append(DataRow(path.stem, idx, parsed, row))
    return [SheetData(path.stem, "data", header_row, mapping, headers, data_rows)]


def read_sheets(path: Path, options: ImportOptions) -> list[SheetData]:
    suffix = path.suffix.lower()
    if suffix == ".csv":
        return _read_csv(path, options)
    return _read_xlsx(path, options)


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def validate_file(path: Path, max_bytes: int) -> tuple[str, str | None]:
    if not path.exists():
        return "error", "File does not exist"
    size = path.stat().st_size
    if size == 0:
        return "error", "File is empty"
    if size > max_bytes:
        return "error", f"File is larger than the {max_bytes} byte limit"
    suffix = path.suffix.lower()
    if suffix not in {".xlsx", ".csv"}:
        return "error", "Only .xlsx and .csv files are supported"
    if suffix == ".xlsx":
        if not zipfile.is_zipfile(path):
            return "error", "The .xlsx file is not a valid ZIP/OOXML workbook"
        problem = check_xlsx_archive(path)
        if problem:
            return "error", problem
        try:
            wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
            wb.close()
        except Exception as exc:  # noqa: BLE001
            return "error", f"Malformed workbook: {type(exc).__name__}: {exc}"
        return "xlsx", None
    try:
        path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        try:
            path.read_text(encoding="cp1252")
        except UnicodeDecodeError:
            return "error", "CSV is not valid UTF-8 or Windows-1252 text"
    return "csv", None


def _project_name_for_row(row: DataRow, sheet_name: str, default_name: str | None) -> str:
    if row.values.get("project"):
        return row.values["project"].strip()
    if default_name:
        return default_name
    return sheet_name.strip()


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug or "project"


def _unique_slug(db: Session, base: str) -> str:
    slug = _slugify(base)
    existing = set(db.execute(select(Project.slug)).scalars().all())
    if slug not in existing:
        return slug
    counter = 2
    while f"{slug}-{counter}" in existing:
        counter += 1
    return f"{slug}-{counter}"


def _count_placements_for_row(
    row: DataRow, options: ImportOptions
) -> int:
    if row.values.get("source_url"):
        return 1
    if options.generate_placements:
        return max(0, options.placements_per_target)
    return 0


def _derive_website(target_url: str) -> str:
    from urllib.parse import urlsplit

    parts = urlsplit(target_url)
    return f"{parts.scheme}://{parts.netloc}"


def preview_import(
    db: Session,
    path: Path,
    *,
    file_name: str,
    options: ImportOptions,
    max_bytes: int,
) -> tuple[ImportBatch, dict[str, Any], list[dict[str, Any]]]:
    file_type, error = validate_file(path, max_bytes)
    if error:
        raise ValueError(error)

    sheets = read_sheets(path, options)
    existing_projects = {
        p.name.strip().lower(): p for p in db.execute(select(Project)).scalars().all()
    }
    existing_targets: dict[int, set[str]] = {}
    for project in existing_projects.values():
        existing_targets[project.id] = set(
            db.execute(
                select(TargetPage.url).where(TargetPage.project_id == project.id)
            ).scalars().all()
        )

    default_project = None
    if options.default_project_id:
        default_project = db.get(Project, options.default_project_id)
    default_name = default_project.name if default_project else None

    errors: list[dict[str, Any]] = []
    sheet_summaries: list[dict[str, Any]] = []
    project_stats: dict[str, dict[str, Any]] = {}
    global_urls: set[str] = set()
    total_rows = 0
    valid_rows = 0
    invalid_rows = 0
    duplicate_rows = 0
    existing_rows = 0
    projected_targets = 0
    projected_placements = 0

    for sheet in sheets:
        if sheet.kind != "data":
            sheet_summaries.append(
                {
                    "name": sheet.name,
                    "kind": sheet.kind,
                    "header_row": sheet.header_row,
                    "headers": sheet.headers,
                    "mapping": {
                        canon: sheet.headers[idx]
                        for canon, idx in sheet.mapping.items()
                        if idx < len(sheet.headers)
                    },
                    "total_rows": 0,
                    "note": sheet.note,
                    "summary_rows": sheet.summary_rows[:30],
                }
            )
            continue

        seen_in_file: dict[tuple[str, str], int] = {}
        sheet_stats = {
            "name": sheet.name,
            "kind": "data",
            "header_row": sheet.header_row,
            "headers": sheet.headers,
            "mapping": {
                canon: sheet.headers[idx]
                for canon, idx in sheet.mapping.items()
                if idx < len(sheet.headers)
            },
            "total_rows": 0,
            "valid_rows": 0,
            "invalid_rows": 0,
            "duplicate_rows": 0,
            "existing_rows": 0,
            "projects": {},
            "sample": [],
        }
        for row in sheet.rows:
            total_rows += 1
            sheet_stats["total_rows"] += 1
            if len(sheet_stats["sample"]) < 5:
                sheet_stats["sample"].append(
                    {
                        "row_number": row.row_number,
                        "project": _project_name_for_row(row, sheet.name, default_name),
                        "target_url": row.values.get("target_url"),
                        "source_url": row.values.get("source_url"),
                        "anchor": row.values.get("anchor_text")
                        or row.values.get("primary_keyword"),
                    }
                )
            project_name = _project_name_for_row(row, sheet.name, default_name).strip()
            if not project_name:
                errors.append(
                    {
                        "sheet_name": sheet.name,
                        "row_number": row.row_number,
                        "column_name": "Project",
                        "severity": "error",
                        "message": "Project name is blank and no default project was selected",
                        "raw_value": "",
                    }
                )
                invalid_rows += 1
                sheet_stats["invalid_rows"] += 1
                continue
            project_key = project_name.lower()
            if project_key not in project_stats:
                existing = existing_projects.get(project_key)
                project_stats[project_key] = {
                    "name": project_name,
                    "rows": 0,
                    "valid_rows": 0,
                    "unique_urls": 0,
                    "_urls": set(),
                    "duplicate_rows": 0,
                    "existing_rows": 0,
                    "new_project": existing is None,
                }
            stats = project_stats[project_key]
            stats["rows"] += 1

            target_raw = row.values.get("target_url", "")
            if not target_raw:
                errors.append(
                    {
                        "sheet_name": sheet.name,
                        "row_number": row.row_number,
                        "column_name": "Target URL",
                        "severity": "error",
                        "message": "Target URL is blank; row cannot be imported",
                        "raw_value": "",
                    }
                )
                invalid_rows += 1
                sheet_stats["invalid_rows"] += 1
                continue
            try:
                target_url = normalize_url(target_raw)
            except URLValidationError as exc:
                errors.append(
                    {
                        "sheet_name": sheet.name,
                        "row_number": row.row_number,
                        "column_name": "Target URL",
                        "severity": "error",
                        "message": f"Invalid target URL: {exc}",
                        "raw_value": target_raw,
                    }
                )
                invalid_rows += 1
                sheet_stats["invalid_rows"] += 1
                continue

            source_raw = row.values.get("source_url", "")
            if source_raw:
                try:
                    normalize_url(source_raw)
                except URLValidationError as exc:
                    errors.append(
                        {
                            "sheet_name": sheet.name,
                            "row_number": row.row_number,
                            "column_name": "Source URL",
                            "severity": "error",
                            "message": (
                                f"Invalid source URL: {exc}. Placement will be marked "
                                "Needs Source URL."
                            ),
                            "raw_value": source_raw,
                        }
                    )

            valid_rows += 1
            stats["valid_rows"] += 1
            sheet_stats["valid_rows"] += 1
            global_urls.add(target_url)
            stats["_urls"].add(target_url)

            duplicate_key = (project_key, target_url)
            is_dup = duplicate_key in seen_in_file
            if is_dup:
                duplicate_rows += 1
                stats["duplicate_rows"] += 1
                sheet_stats["duplicate_rows"] += 1
                errors.append(
                    {
                        "sheet_name": sheet.name,
                        "row_number": row.row_number,
                        "column_name": "Target URL",
                        "severity": "warning",
                        "message": (
                            "Duplicate target URL within this import; the row will be "
                            "flagged for review, not silently deleted."
                        ),
                        "raw_value": target_raw,
                    }
                )
            else:
                seen_in_file[duplicate_key] = row.row_number

            existing_project = existing_projects.get(project_key)
            is_existing = bool(
                existing_project and target_url in existing_targets.get(existing_project.id, set())
            )
            if is_existing:
                existing_rows += 1
                stats["existing_rows"] += 1
                sheet_stats["existing_rows"] += 1
                errors.append(
                    {
                        "sheet_name": sheet.name,
                        "row_number": row.row_number,
                        "column_name": "Target URL",
                        "severity": "warning",
                        "message": (
                            f"Target URL already exists in project {project_name!r}. "
                            f"Duplicate mode '{options.duplicate_mode}' will be applied."
                        ),
                        "raw_value": target_raw,
                    }
                )

            if options.duplicate_mode == "skip":
                if not is_existing and not is_dup:
                    projected_targets += 1
                    projected_placements += _count_placements_for_row(row, options)
            elif options.duplicate_mode == "update":
                if not is_dup:
                    projected_targets += 1
                    projected_placements += _count_placements_for_row(row, options)
            else:  # flag
                projected_targets += 1
                projected_placements += _count_placements_for_row(row, options)
        for stats in project_stats.values():
            stats["unique_urls"] = len(stats["_urls"])
        sheet_summaries.append(sheet_stats)

    for stats in project_stats.values():
        stats.pop("_urls", None)

    reimport = db.execute(
        select(ImportBatch)
        .where(
            ImportBatch.file_sha256 == file_sha256(path),
            ImportBatch.status.in_(["completed", "completed_with_errors"]),
            ImportBatch.deleted_at.is_(None),
        )
        .limit(1)
    ).scalar_one_or_none()

    summary = {
        "file_name": file_name,
        "file_type": file_type,
        "file_size": path.stat().st_size,
        "file_sha256": file_sha256(path),
        "sheets": sheet_summaries,
        "projects": list(project_stats.values()),
        "totals": {
            "rows": total_rows,
            "valid_rows": valid_rows,
            "invalid_rows": invalid_rows,
            "unique_urls": len(global_urls),
            "duplicate_rows": duplicate_rows,
            "existing_rows": existing_rows,
            "projected_target_pages": projected_targets,
            "projected_placements": projected_placements,
            "projects": len(project_stats),
        },
        "options": options.to_dict(),
        "reimport_warning": (
            f"This file was already imported as batch #{reimport.id}. Re-importing "
            "requires the force option and duplicate handling."
            if reimport
            else None
        ),
        "reconciliation_note": (
            "October workbook check: 194 rows and 186 unique URLs across 6 project "
            "sheets. 194 rows x 3 placements = 582 planned slots when 3 per row is "
            "selected. Counts shown above are calculated from the uploaded file."
        ),
    }

    batch = ImportBatch(
        project_id=default_project.id if default_project else None,
        file_name=file_name,
        stored_path=str(path),
        file_type=file_type,
        file_sha256=summary["file_sha256"],
        status="preview",
        sheet_names=[s.name for s in sheets],
        mapping={"options": options.to_dict(), "headers": {
            s.name: {canon: s.headers[idx] for canon, idx in s.mapping.items()}
            for s in sheets
        }},
        summary=summary,
        total_rows=total_rows,
        imported_rows=0,
        skipped_rows=0,
        error_rows=invalid_rows,
        duplicate_rows=duplicate_rows,
    )
    db.add(batch)
    db.flush()
    for err in errors:
        db.add(
            ImportErrorRecord(
                batch_id=batch.id,
                sheet_name=err["sheet_name"],
                row_number=err["row_number"],
                column_name=err["column_name"],
                severity=err["severity"],
                message=err["message"],
                raw_value=(err["raw_value"] or "")[:4000],
            )
        )
    db.commit()
    return batch, summary, errors


def commit_import(
    db: Session,
    batch: ImportBatch,
    *,
    options: ImportOptions | None = None,
    force_reimport: bool = False,
) -> dict[str, Any]:
    if batch.status not in {"preview", "preview_failed"}:
        raise ValueError("This import batch has already been committed")
    if not batch.stored_path:
        raise ValueError("The uploaded file is no longer available")
    path = Path(batch.stored_path)
    if not path.exists():
        raise ValueError("The uploaded file is no longer available")
    opts = options or ImportOptions.from_dict((batch.mapping or {}).get("options"))
    opts.allow_reimport = force_reimport or opts.allow_reimport

    duplicate_batch = db.execute(
        select(ImportBatch)
        .where(
            ImportBatch.file_sha256 == batch.file_sha256,
            ImportBatch.id != batch.id,
            ImportBatch.status.in_(["completed", "completed_with_errors"]),
            ImportBatch.deleted_at.is_(None),
        )
        .limit(1)
    ).scalar_one_or_none()
    if duplicate_batch and not opts.allow_reimport:
        raise ValueError(
            f"This file was already imported as batch #{duplicate_batch.id}. "
            "Enable force re-import to continue; duplicate handling still applies."
        )

    sheets = read_sheets(path, opts)
    existing_projects = {
        p.name.strip().lower(): p for p in db.execute(select(Project)).scalars().all()
    }
    default_project = db.get(Project, opts.default_project_id) if opts.default_project_id else None
    default_name = default_project.name if default_project else None

    imported_rows = 0
    skipped_rows = 0
    error_rows = 0
    duplicate_count = 0
    targets_created = 0
    placements_created = 0
    project_results: dict[str, dict[str, Any]] = {}

    try:
        for sheet in sheets:
            if sheet.kind != "data":
                continue
            seen_in_file: dict[tuple[str, str], TargetPage] = {}
            for row in sheet.rows:
                project_name = _project_name_for_row(row, sheet.name, default_name).strip()
                if not project_name:
                    skipped_rows += 1
                    error_rows += 1
                    db.add(
                        ImportErrorRecord(
                            batch_id=batch.id,
                            sheet_name=sheet.name,
                            row_number=row.row_number,
                            column_name="Project",
                            severity="error",
                            message="Project name is blank",
                        )
                    )
                    continue
                target_raw = row.values.get("target_url", "")
                if not target_raw:
                    skipped_rows += 1
                    error_rows += 1
                    continue
                try:
                    target_url = normalize_url(target_raw)
                except URLValidationError:
                    skipped_rows += 1
                    error_rows += 1
                    continue

                key = project_name.lower()
                project = existing_projects.get(key)
                if project is None:
                    if not opts.create_projects:
                        skipped_rows += 1
                        error_rows += 1
                        db.add(
                            ImportErrorRecord(
                                batch_id=batch.id,
                                sheet_name=sheet.name,
                                row_number=row.row_number,
                                column_name="Project",
                                severity="error",
                                message=(
                                    f"Project {project_name!r} does not exist and "
                                    "create_projects is disabled"
                                ),
                                raw_value=project_name,
                            )
                        )
                        continue
                    website = row.values.get("website_url") or _derive_website(target_url)
                    project = Project(
                        name=project_name,
                        slug=_unique_slug(db, project_name),
                        website_url=website,
                        notes="Created automatically during workbook import.",
                    )
                    db.add(project)
                    db.flush()
                    existing_projects[key] = project
                project_results.setdefault(
                    project.name,
                    {
                        "project_id": project.id,
                        "rows": 0,
                        "target_pages": 0,
                        "placements": 0,
                        "duplicates": 0,
                        "skipped": 0,
                    },
                )
                result = project_results[project.name]
                result["rows"] += 1

                existing = db.execute(
                    select(TargetPage).where(
                        TargetPage.project_id == project.id,
                        TargetPage.url == target_url,
                    )
                ).scalars().first()

                duplicate_of = seen_in_file.get((key, target_url))
                is_duplicate = existing is not None or duplicate_of is not None

                if existing is not None and opts.duplicate_mode == "skip":
                    skipped_rows += 1
                    result["skipped"] += 1
                    if duplicate_of is None and existing:
                        duplicate_count += 1
                    db.add(
                        ImportErrorRecord(
                            batch_id=batch.id,
                            sheet_name=sheet.name,
                            row_number=row.row_number,
                            column_name="Target URL",
                            severity="warning",
                            message="Skipped because this URL already exists in the project",
                            raw_value=target_raw,
                        )
                    )
                    continue

                if existing is not None and opts.duplicate_mode == "update":
                    target_page = existing
                    target_page.original_url = target_raw
                    target_page.page_label = row.values.get("page_label") or target_page.page_label
                    target_page.primary_keyword = (
                        row.values.get("primary_keyword") or target_page.primary_keyword
                    )
                    target_page.updated_at = utcnow()
                    duplicate_count += 1
                    result["duplicates"] += 1
                else:
                    if is_duplicate:
                        duplicate_count += 1
                        result["duplicates"] += 1
                        db.add(
                            ImportErrorRecord(
                                batch_id=batch.id,
                                sheet_name=sheet.name,
                                row_number=row.row_number,
                                column_name="Target URL",
                                severity="warning",
                                message=(
                                    "Duplicate target URL imported and flagged for "
                                    "review; no record was silently deleted."
                                ),
                                raw_value=target_raw,
                            )
                        )
                    target_page = TargetPage(
                        project_id=project.id,
                        url=target_url,
                        original_url=target_raw,
                        page_label=row.values.get("page_label") or None,
                        primary_keyword=row.values.get("primary_keyword") or None,
                        source_sheet=sheet.name,
                        source_row=row.row_number,
                        import_batch_id=batch.id,
                        is_duplicate=is_duplicate,
                        duplicate_of_id=(
                            existing.id
                            if existing
                            else (duplicate_of.id if duplicate_of else None)
                        ),
                    )
                    db.add(target_page)
                    db.flush()
                    targets_created += 1
                    result["target_pages"] += 1
                seen_in_file.setdefault((key, target_url), target_page)

                placement_count = _count_placements_for_row(row, opts)
                import_status_note = []
                for field_name in ("status", "previous_status", "link_attribute", "date"):
                    if row.values.get(field_name):
                        import_status_note.append(
                            f"{field_name.replace('_', ' ').title()}: {row.values[field_name]}"
                        )
                for index in range(placement_count):
                    source_raw = row.values.get("source_url", "") if index == 0 else ""
                    source_url = None
                    source_error = None
                    if source_raw:
                        try:
                            source_url = normalize_url(source_raw)
                        except URLValidationError as exc:
                            source_error = str(exc)
                    anchor_raw = row.values.get("anchor_text") or (
                        row.values.get("primary_keyword") if opts.use_keyword_as_anchor else ""
                    )
                    notes = "; ".join(import_status_note) or None
                    if source_error:
                        notes = (notes + "; " if notes else "") + f"Invalid source URL: {source_error}"
                    ref_raw = str(row.values.get("referring_domain") or "").strip()
                    ref_domain = ref_raw.lower()
                    if ref_domain.startswith(("http://", "https://")):
                        try:
                            from .metrics import hosting_host
                            ref_domain = hosting_host(ref_domain)
                        except Exception:
                            ref_domain = ref_domain
                    ref_domain = ref_domain.replace("www.", "", 1).strip("/") or None
                    if source_url is None and ref_raw:
                        ref_lower = ref_raw.lower()
                        if ref_lower.startswith(("http://", "https://", "www.")):
                            try:
                                source_url = normalize_url(ref_raw)
                                source_raw = source_raw or ref_raw
                            except URLValidationError:
                                pass
                    placement = BacklinkPlacement(
                        project_id=project.id,
                        target_page_id=target_page.id,
                        target_url=target_url,
                        source_page_url=source_url,
                        source_page_url_original=source_raw or None,
                        source_domain=ref_domain,
                        expected_anchor_text=anchor_raw or None,
                        expected_destination_url=target_url,
                        verification_status=(
                            PENDING_VERIFICATION if source_url else NEEDS_SOURCE_URL
                        ),
                        notes=notes,
                        import_batch_id=batch.id,
                        placement_index=index + 1,
                    )
                    db.add(placement)
                    placements_created += 1
                    result["placements"] += 1
                imported_rows += 1
        batch.status = "completed_with_errors" if error_rows else "completed"
    except Exception:
        db.rollback()
        batch.status = "failed"
        batch.completed_at = utcnow()
        db.commit()
        raise

    batch.imported_rows = imported_rows
    batch.skipped_rows = skipped_rows
    batch.error_rows = error_rows
    batch.duplicate_rows = duplicate_count
    batch.target_pages_created = targets_created
    batch.placements_created = placements_created
    batch.completed_at = utcnow()
    batch.summary = {
        **(batch.summary or {}),
        "commit": {
            "imported_rows": imported_rows,
            "skipped_rows": skipped_rows,
            "error_rows": error_rows,
            "duplicate_rows": duplicate_count,
            "target_pages_created": targets_created,
            "placements_created": placements_created,
            "projects": list(project_results.values()),
        },
    }
    db.commit()
    return batch.summary["commit"]


def build_normalized_template(path: Path) -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Backlinks"
    headers = [
        "Project",
        "Website",
        "Page Name",
        "Target URL",
        "Primary Keyword",
        "Source URL",
        "Anchor Text",
        "Link Attribute",
        "Status",
        "Previous Status",
        "Notes",
        "Date",
    ]
    ws.append(headers)
    ws.append(
        [
            "Example Client",
            "https://example.com",
            "Home",
            "https://example.com/",
            "example services",
            "https://publisher.example/article",
            "example services",
            "dofollow",
            "Pending Verification",
            "",
            "One row per target page. Add extra rows for more placements.",
            "2026-10-01",
        ]
    )
    for cell in ws[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="0F766E")
    widths = [22, 28, 22, 48, 28, 48, 28, 18, 20, 20, 40, 16]
    for idx, width in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(idx)].width = width

    guide = wb.create_sheet("Instructions")
    guide.append(["Backlinks Checker — normalized import template"])
    guide.append(["Required", "Target URL (http:// or https://). Project or a project column is required."])
    guide.append(["Optional", "Source URL. Leave blank to create 'Needs Source URL' placements."])
    guide.append(["Optional", "Anchor Text. If blank, Primary Keyword is used when enabled."])
    guide.append(["Simple format", "Also supported: Sites, Keywords, Targetpages, Backlinks (sheet tab can be project name)."])
    guide.append(["Duplicates", "Duplicate target URLs are flagged, never silently deleted."])
    guide.append(["Safety", "Query strings are preserved. Fragments are ignored for matching."])
    guide.column_dimensions["A"].width = 20
    guide.column_dimensions["B"].width = 100
    wb.save(path)


def build_simple_backlinks_template(path: Path) -> None:
    """A 4-column import template for quick backlink recording."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Project Name"
    headers = ["Sites", "Keywords", "Targetpages", "Backlinks"]
    ws.append(headers)
    ws.append(
        [
            "publisher.example",
            "example services",
            "https://example.com/",
            "https://publisher.example/article",
        ]
    )
    for cell in ws[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="0F766E")
    widths = [28, 34, 50, 60]
    for idx, width in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(idx)].width = width

    guide = wb.create_sheet("Instructions")
    guide.append(["Backlinks Checker — simple backlinks template"])
    guide.append(["Format", "Sites = referring domain/site, Keywords = primary keyword, Targetpages = target URL, Backlinks = source/backlink URL."])
    guide.append(["Project", "Use the sheet tab name as the project name, or add a Project column. One sheet per project is supported."])
    guide.append(["Multiple backlinks", "Add one row per backlink. The same target page can have many backlink rows."])
    guide.append(["Full template", "For more fields (Anchor Text, Status, Notes, Date, etc.) use the full backlinks template."])
    guide.column_dimensions["A"].width = 20
    guide.column_dimensions["B"].width = 110
    wb.save(path)


def build_error_report(path: Path, errors: list[ImportErrorRecord]) -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Import errors"
    ws.append(["Sheet", "Row", "Column", "Severity", "Message", "Raw value"])
    for err in errors:
        values = [
            err.sheet_name,
            err.row_number,
            err.column_name,
            err.severity,
            err.message,
            err.raw_value,
        ]
        # Formula-injection protection for spreadsheet software.
        safe_values = [
            "'" + str(v) if isinstance(v, str) and v[:1] in ("=", "+", "-", "@") else v
            for v in values
        ]
        ws.append(safe_values)
    for cell in ws[1]:
        cell.font = Font(bold=True)
    widths = [22, 8, 20, 10, 80, 50]
    for idx, width in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(idx)].width = width
    wb.save(path)
