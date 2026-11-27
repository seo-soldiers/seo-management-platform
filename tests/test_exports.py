"""Report generation and spreadsheet formula-injection protection."""

from __future__ import annotations

import io
from datetime import datetime, timezone

import openpyxl
import pytest

from app.database import utcnow
from app.exporter import (
    ReportData,
    build_report,
    csv_bytes,
    docx_bytes,
    safe_filename,
    sanitize_cell,
    xlsx_bytes,
)
from app.models import HttpCheckResult, HttpCheckRun


@pytest.mark.parametrize(
    "value",
    ["=cmd|' /C calc'!A0", "+1+2", "-2+3", "@SUM(A1:A2)", "\tpayload", "\rpayload"],
)
def test_formula_like_cells_are_prefixed(value):
    assert sanitize_cell(value) == "'" + value


def test_safe_values_are_unchanged():
    assert sanitize_cell("normal text") == "normal text"
    assert sanitize_cell(42) == 42
    assert sanitize_cell(None) == ""
    assert sanitize_cell(True) is True


def test_xlsx_and_csv_escape_injection():
    report = ReportData(
        report_type="test",
        title="Test report",
        generated_at=datetime.now(timezone.utc),
        summary=[("Untrusted", "=HYPERLINK(\"http://evil\")")],
        headers=["URL", "Note"],
        rows=[["https://example.com", "=1+1"]],
    )
    data = xlsx_bytes(report)
    wb = openpyxl.load_workbook(io.BytesIO(data))
    assert wb["Details"]["B2"].value == "'=1+1"
    assert wb["Summary"]["B5"].value.startswith("'=")

    csv_text = csv_bytes(report).decode("utf-8-sig")
    assert "'=1+1" in csv_text
    assert "'=HYPERLINK" in csv_text


def test_safe_filename_strips_path_characters():
    name = safe_filename("../../etc/passwd")
    assert "/" not in name and "\\" not in name
    assert name.endswith("etc-passwd")
    assert safe_filename("report 2026/10") == "report-2026-10"
    assert safe_filename("///") == "report"


def test_http_errors_report_separates_access_restricted(db, project):
    run = HttpCheckRun(project_id=project.id, status="completed")
    db.add(run)
    db.commit()

    rows = [
        ("https://example.com/missing", 404, None, 0),
        ("https://example.com/private", 403, None, 0),
        ("https://example.com/slow", None, "timeout", 0),
        ("https://example.com/redirected", 200, None, 2),
        ("https://example.com/ok", 200, None, 0),
    ]
    for url, status, error, hops in rows:
        db.add(
            HttpCheckResult(
                run_id=run.id,
                project_id=project.id,
                url=url,
                final_url=url,
                http_status=status,
                error_category=error,
                redirect_hops=hops,
                method="GET",
                checked_at=utcnow(),
            )
        )
    db.commit()

    report = build_report(db, "http-errors", project_id=project.id)
    urls = [row[1] for row in report.rows]

    assert "https://example.com/missing" in urls
    assert "https://example.com/private" in urls
    assert "https://example.com/slow" in urls
    assert "https://example.com/redirected" in urls
    assert "https://example.com/ok" not in urls

    summary = dict(report.summary)
    assert summary["4xx confirmed"] == "1"  # 403 is not "confirmed"
    assert summary["Access restricted (403/401/429)"] == "1"
    assert summary["No HTTP response"] == "1"

    slow = next(row for row in report.rows if row[2] == "")
    assert slow[1] == "https://example.com/slow"
    assert "Retry" in slow[-1]

    restricted = next(row for row in report.rows if row[2] == 403)
    assert "Not counted as confirmed broken" in restricted[-1]

    assert any("Status 0 is never used" in note for note in report.notes)


def test_crawl_export_does_not_resolve_to_backlink_run(db):
    """A crawl run and a backlink run can share the same numeric id."""
    from app.models import BacklinkCheckRun, CrawlPage, CrawlRun

    backlink_run = BacklinkCheckRun(status="completed", run_type="manual")
    db.add(backlink_run)
    db.commit()

    crawl_run = CrawlRun(start_url="https://crawl.example/", status="completed")
    db.add(crawl_run)
    db.commit()
    db.add(
        CrawlPage(
            run_id=crawl_run.id,
            url="https://crawl.example/page",
            http_status=200,
            title="Crawl page",
        )
    )
    db.commit()

    assert backlink_run.id == crawl_run.id  # the collision this guards against

    report = build_report(db, "scan-run", run_type="crawl", run_id=crawl_run.id)

    assert report.title == f"Crawl run #{crawl_run.id}"
    assert report.headers[0] == "URL"
    assert report.rows[0][0] == "https://crawl.example/page"


def test_crawl_docx_replaces_meta_description_with_char_count(db):
    from docx import Document

    from app.models import CrawlPage, CrawlRun

    short = "A description kept in the spreadsheet export"
    long = "x" * 170
    crawl_run = CrawlRun(start_url="https://crawl.example/", status="completed")
    db.add(crawl_run)
    db.commit()
    db.add_all(
        [
            CrawlPage(
                run_id=crawl_run.id,
                url="https://crawl.example/short",
                http_status=200,
                title="Short description",
                meta_description=short,
            ),
            CrawlPage(
                run_id=crawl_run.id,
                url="https://crawl.example/long",
                http_status=200,
                title="Long description",
                meta_description=long,
            ),
            CrawlPage(
                run_id=crawl_run.id,
                url="https://crawl.example/missing",
                http_status=200,
                title="Missing description",
            ),
        ]
    )
    db.commit()

    report = build_report(db, "scan-run", run_type="crawl", run_id=crawl_run.id)
    assert "Meta description" in report.headers
    assert short in report.rows[0]

    document = Document(io.BytesIO(docx_bytes(report)))
    details = document.tables[1]
    headers = [cell.text for cell in details.rows[0].cells]
    rows = [[cell.text for cell in row.cells] for row in details.rows[1:]]

    assert "Meta description" not in headers
    count_index = headers.index("Meta description chars (max 155)")
    assert [row[count_index] for row in rows] == [str(len(short)), str(len(long)), "0"]
    assert short not in [value for row in rows for value in row]
    assert long not in [value for row in rows for value in row]
    assert len(headers) == len(rows[0])
