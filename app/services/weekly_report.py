from __future__ import annotations

import io
from datetime import date
from typing import Any

from docx import Document
from docx.shared import Pt


def _s(v: Any) -> str:
    if v is None:
        return ""
    return str(v).strip()


def default_overview_items() -> list[dict[str, str]]:
    return [
        {"label": "Total Pages", "value": ""},
        {"label": "Total Static Pages", "value": ""},
        {"label": "Total Blogs", "value": ""},
    ]


def default_offpage_items() -> list[dict[str, str]]:
    return [
        {"label": "Total Backlinks", "value": ""},
        {"label": "Total Referring Domains", "value": ""},
        {"label": "Domain Authority", "value": ""},
    ]


def normalize_items(items: Any, kind: str) -> list[dict[str, str]] | list[str]:
    if not isinstance(items, list):
        return [] if kind == "bullets" else []
    out: list[Any] = []
    for it in items:
        if kind == "bullets":
            if isinstance(it, dict):
                val = _s(it.get("value") or it.get("text") or it.get("label"))
            else:
                val = _s(it)
            if val:
                out.append(val)
        else:
            if isinstance(it, dict):
                label = _s(it.get("label"))
                value = _s(it.get("value"))
                if label or value:
                    out.append({"label": label, "value": value})
            elif isinstance(it, (list, tuple)) and len(it) >= 2:
                label, value = _s(it[0]), _s(it[1])
                if label or value:
                    out.append({"label": label, "value": value})
    return out


def format_date(d: date | None) -> str:
    if not d:
        return ""
    return d.strftime("%d-%m-%Y")


def build_whatsapp_text(report: dict[str, Any]) -> str:
    name = _s(report.get("project_name"))
    start = _s(report.get("project_start_date"))
    updated = _s(report.get("report_date"))
    greeting = _s(report.get("client_greeting")) or "Dear Client,"
    intro = _s(report.get("intro_text"))
    overview = normalize_items(report.get("overview_items"), "kv")
    onpage_title = _s(report.get("onpage_title")) or "ON-PAGE :"
    onpage = normalize_items(report.get("onpage_items"), "bullets")
    offpage_title = _s(report.get("offpage_title")) or "OFF PAGE:"
    offpage = normalize_items(report.get("offpage_items"), "kv")
    closing = _s(report.get("closing_text")) or "Best regards,\nFreshora Digital Technologies"

    lines: list[str] = []
    if name:
        lines.append(f"*{name}*")
        lines.append("")
    if name:
        lines.append(f"*Project Name:* {name}")
    if start:
        lines.append(f"*Project Start Date:* {start}")
    if updated:
        lines.append(f"*Weekly Update:* {updated}")
    if lines and lines[-1] != "":
        lines.append("")
    if greeting:
        lines.append(greeting)
        lines.append("")
    if intro:
        lines.append(intro)
        lines.append("")

    if overview:
        lines.append("*WEBSITE OVERVIEW*")
        for it in overview:
            label = _s(it.get("label"))
            value = _s(it.get("value"))
            if label and value:
                lines.append(f"• {label}: {value}")
            elif label:
                lines.append(f"• {label}")
            elif value:
                lines.append(f"• {value}")
        lines.append("")

    if onpage:
        lines.append(f"*{onpage_title.strip()}*")
        for b in onpage:
            b = _s(b)
            if b:
                # keep existing bullet style if user already included it
                if b.startswith(("•", "-", "*")):
                    lines.append(b)
                else:
                    lines.append(f"• {b}")
        lines.append("")

    if offpage:
        lines.append(f"*{offpage_title.strip()}*")
        for it in offpage:
            label = _s(it.get("label"))
            value = _s(it.get("value"))
            if label and value:
                lines.append(f"• {label} - {value}")
            elif label:
                lines.append(f"• {label}")
            elif value:
                lines.append(f"• {value}")
        lines.append("")

    if closing:
        lines.extend(closing.splitlines())

    # trim trailing blank lines
    while lines and lines[-1] == "":
        lines.pop()
    return "\n".join(lines)


def build_docx(report: dict[str, Any]) -> bytes:
    doc = Document()
    normal_style = doc.styles["Normal"]
    normal_style.font.name = "Calibri"
    normal_style.font.size = Pt(11)

    name = _s(report.get("project_name"))
    start = _s(report.get("project_start_date"))
    updated = _s(report.get("report_date"))
    greeting = _s(report.get("client_greeting")) or "Dear Client,"
    intro = _s(report.get("intro_text"))
    overview = normalize_items(report.get("overview_items"), "kv")
    onpage_title = _s(report.get("onpage_title")) or "ON-PAGE :"
    onpage = normalize_items(report.get("onpage_items"), "bullets")
    offpage_title = _s(report.get("offpage_title")) or "OFF PAGE:"
    offpage = normalize_items(report.get("offpage_items"), "kv")
    closing = _s(report.get("closing_text")) or "Best regards,\nFreshora Digital Technologies"

    if name:
        p = doc.add_paragraph()
        r = p.add_run(name)
        r.bold = True
        r.font.size = Pt(14)

    def add_kv(label: str, value: str) -> None:
        if not value and not label:
            return
        p = doc.add_paragraph()
        r1 = p.add_run(f"{label}: ")
        r1.bold = True
        p.add_run(value)

    if name:
        add_kv("Project Name", name)
    if start:
        add_kv("Project Start Date", start)
    if updated:
        add_kv("Weekly Update", updated)

    doc.add_paragraph("")
    doc.add_paragraph(greeting)
    doc.add_paragraph("")
    if intro:
        doc.add_paragraph(intro)

    if overview:
        p = doc.add_paragraph()
        r = p.add_run("WEBSITE OVERVIEW")
        r.bold = True
        for it in overview:
            label = _s(it.get("label"))
            value = _s(it.get("value"))
            txt = f"{label}: {value}" if label and value else (label or value)
            if txt:
                doc.add_paragraph(txt, style="List Bullet")

    if onpage:
        doc.add_paragraph("")
        p = doc.add_paragraph()
        r = p.add_run(onpage_title)
        r.bold = True
        for b in onpage:
            b = _s(b)
            if b:
                b = b.lstrip("•-* ").strip()
                doc.add_paragraph(b, style="List Bullet")

    if offpage:
        doc.add_paragraph("")
        p = doc.add_paragraph()
        r = p.add_run(offpage_title)
        r.bold = True
        for it in offpage:
            label = _s(it.get("label"))
            value = _s(it.get("value"))
            txt = f"{label} - {value}" if label and value else (label or value)
            if txt:
                doc.add_paragraph(txt, style="List Bullet")

    doc.add_paragraph("")
    for line in closing.splitlines():
        doc.add_paragraph(line)

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()
