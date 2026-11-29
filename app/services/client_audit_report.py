"""Branded client-facing SEO audit report generation (PDF + DOCX).

Keeps the existing raw crawl export untouched; this module builds a
client-ready report from user-edited form data and optional screenshots.
"""
from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from docx import Document
from docx.enum.section import WD_SECTION
from docx.enum.style import WD_STYLE_TYPE
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Mm, Pt, RGBColor
from PIL import Image as PILImage
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_JUSTIFY
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.platypus import (
    Image,
    KeepTogether,
    ListFlowable,
    ListItem,
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

BRAND = RGBColor(0x1B, 0x4D, 0x3E)  # deep green
BRAND_HEX = colors.HexColor("#1B4D3E")
ACCENT_HEX = colors.HexColor("#E8F3EE")
MUTED_HEX = colors.HexColor("#555555")
DANGER_HEX = colors.HexColor("#B42318")
WARN_HEX = colors.HexColor("#B54708")
OK_HEX = colors.HexColor("#067647")

LOGO_PATH = Path(__file__).resolve().parents[1] / "static" / "img" / "freshora-logo.webp"
WATERMARK_PATH = Path(__file__).resolve().parents[1] / "static" / "img" / "freshora-watermark.png"
MAX_IMAGE_BYTES = 6 * 1024 * 1024
MAX_IMAGES_PER_SLOT = 4
ALLOWED_IMAGE_TYPES = {"image/png", "image/jpeg", "image/webp", "image/jpg"}


@dataclass
class ClientAuditData:
    website_name: str = ""
    website_url: str = ""
    report_date: str = ""
    prepared_by: str = "Freshora Digital Technologies"
    total_pages: str = ""
    executive_summary: str = ""
    scope_method: str = ""
    website_snapshot: str = ""
    key_issues_high: str = ""
    key_issues_medium: str = ""
    key_issues_low: str = ""
    performance_notes: str = ""
    offpage_notes: str = ""
    recommendations: str = ""
    priority: str = "Medium"

    @classmethod
    def from_form(cls, form: Any) -> "ClientAuditData":
        def g(key: str, default: str = "") -> str:
            val = form.get(key, default)
            return str(val).strip() if val is not None else default
        return cls(
            website_name=g("website_name"),
            website_url=g("website_url"),
            report_date=g("report_date") or date.today().isoformat(),
            prepared_by=g("prepared_by", "Freshora Digital Technologies"),
            total_pages=g("total_pages"),
            executive_summary=g("executive_summary"),
            scope_method=g("scope_method"),
            website_snapshot=g("website_snapshot"),
            key_issues_high=g("key_issues_high"),
            key_issues_medium=g("key_issues_medium"),
            key_issues_low=g("key_issues_low"),
            performance_notes=g("performance_notes"),
            offpage_notes=g("offpage_notes"),
            recommendations=g("recommendations"),
            priority=g("priority", "Medium"),
        )


def _lines(text: str) -> list[str]:
    return [ln.strip() for ln in (text or "").replace("\r\n", "\n").split("\n") if ln.strip()]


def _safe_filename(name: str) -> str:
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", (name or "report")).strip("-")
    return name[:120] or "report"


def load_logo_bytes() -> bytes | None:
    for path in (WATERMARK_PATH, LOGO_PATH):
        if not path.exists():
            continue
        try:
            with PILImage.open(path) as im:
                im = im.convert("RGBA")
                buf = io.BytesIO()
                im.save(buf, format="PNG")
                return buf.getvalue()
        except Exception:
            continue
    return None


def normalize_images(files: list[Any]) -> list[tuple[str, bytes]]:
    out: list[tuple[str, bytes]] = []
    for f in files[:MAX_IMAGES_PER_SLOT]:
        if not f or not getattr(f, "filename", ""):
            continue
        ctype = (getattr(f, "content_type", "") or "").lower().split(";")[0].strip()
        if ctype not in ALLOWED_IMAGE_TYPES:
            continue
        data = f.file.read(MAX_IMAGE_BYTES + 1)
        if not data or len(data) > MAX_IMAGE_BYTES:
            continue
        try:
            with PILImage.open(io.BytesIO(data)) as im:
                im.verify()
            with PILImage.open(io.BytesIO(data)) as im:
                im = im.convert("RGB")
                buf = io.BytesIO()
                im.save(buf, format="JPEG", quality=88, optimize=True)
                out.append((f.filename, buf.getvalue()))
        except Exception:
            continue
    return out


def collect_images(form_files: Any) -> dict[str, list[tuple[str, bytes]]]:
    slots = ["mobile_speed", "desktop_speed", "offpage_backlinks", "offpage_da", "additional"]
    images: dict[str, list[tuple[str, bytes]]] = {}
    for slot in slots:
        raw = form_files.getlist(slot) if hasattr(form_files, "getlist") else []
        images[slot] = normalize_images(raw)
    return images


# ----------------------------- PDF -----------------------------

def _pdf_styles():
    ss = getSampleStyleSheet()
    ss.add(ParagraphStyle(name="BrandTitle", parent=ss["Title"], fontSize=24, leading=30, textColor=BRAND_HEX, spaceAfter=12, alignment=TA_CENTER))
    ss.add(ParagraphStyle(name="BrandSub", parent=ss["Normal"], fontSize=13, leading=16, textColor=BRAND_HEX, spaceAfter=18, alignment=TA_CENTER, fontName="Helvetica-Bold"))
    ss.add(ParagraphStyle(name="Section", parent=ss["Heading2"], fontSize=14, leading=18, textColor=BRAND_HEX, spaceBefore=10, spaceAfter=8))
    ss.add(ParagraphStyle(name="SubSection", parent=ss["Heading3"], fontSize=11, leading=14, textColor=BRAND_HEX, spaceBefore=6, spaceAfter=4))
    ss.add(ParagraphStyle(name="Body", parent=ss["Normal"], fontSize=9.5, leading=14, spaceAfter=6))
    ss.add(ParagraphStyle(name="BodySmall", parent=ss["Normal"], fontSize=9, leading=13, textColor=MUTED_HEX, spaceAfter=4))
    ss.add(ParagraphStyle(name="Cell", parent=ss["Normal"], fontSize=9, leading=12))
    ss.add(ParagraphStyle(name="CellHead", parent=ss["Normal"], fontSize=9, leading=12, textColor=colors.white, fontName="Helvetica-Bold"))
    return ss


def _pdf_page_decor(canvas, doc, logo_bytes: bytes | None):
    canvas.saveState()
    w, h = A4
    # 4-side border
    margin = 12 * mm
    canvas.setStrokeColor(colors.HexColor("#1B4D3E"))
    canvas.setLineWidth(1.2)
    canvas.rect(margin, margin, w - 2 * margin, h - 2 * margin, stroke=1, fill=0)
    # watermark image (centered, large ~200%)
    if logo_bytes:
        try:
            img = ImageReader(io.BytesIO(logo_bytes))
            iw, ih = img.getSize()
            target_w = w * 0.82  # large watermark
            target_h = target_w * (ih / float(iw))
            if target_h > h * 0.55:
                target_h = h * 0.55
                target_w = target_h * (iw / float(ih))
            x = (w - target_w) / 2
            y = (h - target_h) / 2
            try:
                canvas.setFillAlpha(0.08)
                canvas.setStrokeAlpha(0.08)
            except Exception:
                pass
            canvas.drawImage(img, x, y, width=target_w, height=target_h, preserveAspectRatio=True, mask='auto')
        except Exception:
            pass
    canvas.restoreState()


def _pdf_bullets(items: list[str], ss):
    if not items:
        return [Paragraph("<i>No items provided.</i>", ss["BodySmall"])]
    return [ListFlowable([ListItem(Paragraph(i, ss["Body"]), leftIndent=8) for i in items], bulletType='bullet', leftIndent=4, bulletFontSize=8)]


def _pdf_images(images: list[tuple[str, bytes]], max_width=170 * mm):
    flows = []
    for name, data in images:
        try:
            img = Image(io.BytesIO(data))
            iw, ih = img.imageWidth, img.imageHeight
            scale = min(max_width / float(iw), (90 * mm) / float(ih), 1.0)
            img.drawWidth = iw * scale
            img.drawHeight = ih * scale
            img.hAlign = 'CENTER'
            flows.append(img)
            flows.append(Spacer(1, 2 * mm))
        except Exception:
            continue
    return flows


def build_client_audit_pdf(data: ClientAuditData, images: dict[str, list[tuple[str, bytes]]]) -> bytes:
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm, topMargin=18 * mm, bottomMargin=18 * mm)
    ss = _pdf_styles()
    logo = load_logo_bytes()
    story = []

    story.append(Paragraph("Freshora Digital Technologies", ss["BrandSub"]))
    story.append(Paragraph(f"SEO Audit Report – {data.website_name or 'Client Website'}", ss["BrandTitle"]))
    story.append(Spacer(1, 2 * mm))

    meta = [
        [Paragraph("<b>Website Name:</b>", ss["Cell"]), Paragraph(data.website_name or "-", ss["Cell"]),
         Paragraph("<b>Date:</b>", ss["Cell"]), Paragraph(data.report_date or "-", ss["Cell"])],
        [Paragraph("<b>Total Website Pages:</b>", ss["Cell"]), Paragraph(data.total_pages or "-", ss["Cell"]),
         Paragraph("<b>Website URLs:</b>", ss["Cell"]), Paragraph(data.website_url or "-", ss["Cell"])],
    ]
    mt = Table(meta, colWidths=[34*mm, 48*mm, 28*mm, 60*mm])
    mt.setStyle(TableStyle([
        ('BACKGROUND', (0,0), (-1,-1), colors.HexColor('#F7FAF9')),
        ('BOX', (0,0), (-1,-1), 0.5, colors.HexColor('#D9E5E0')),
        ('INNERGRID', (0,0), (-1,-1), 0.25, colors.HexColor('#D9E5E0')),
        ('VALIGN', (0,0), (-1,-1), 'TOP'),
        ('PADDING', (0,0), (-1,-1), 6),
    ]))
    story.append(mt)
    story.append(Spacer(1, 6 * mm))

    story.append(Paragraph("1. Executive Summary", ss["Section"]))
    for p in _lines(data.executive_summary) or ["No executive summary provided."]:
        story.append(Paragraph(p, ss["Body"]))

    story.append(Paragraph("2. Scope & Method", ss["Section"]))
    story.extend(_pdf_bullets(_lines(data.scope_method), ss))

    story.append(Paragraph("3. Website Snapshot", ss["Section"]))
    for p in _lines(data.website_snapshot) or ["No snapshot provided."]:
        story.append(Paragraph(p, ss["Body"]))

    story.append(Paragraph("4. Key Issues", ss["Section"]))
    for label, text, color in [("High Priority", data.key_issues_high, DANGER_HEX), ("Medium Priority", data.key_issues_medium, WARN_HEX), ("Low Priority", data.key_issues_low, OK_HEX)]:
        story.append(Paragraph(f'<font color="{color.hexval()}"><b>{label}</b></font>', ss["SubSection"]))
        story.extend(_pdf_bullets(_lines(text), ss))

    story.append(Paragraph("5. Performance Observations", ss["Section"]))
    for p in _lines(data.performance_notes) or ["No performance observations provided."]:
        story.append(Paragraph(p, ss["Body"]))
    if images.get("mobile_speed"):
        story.append(Paragraph("<b>Mobile Speed</b>", ss["SubSection"]))
        story.extend(_pdf_images(images["mobile_speed"]))
    if images.get("desktop_speed"):
        story.append(Paragraph("<b>Desktop Speed</b>", ss["SubSection"]))
        story.extend(_pdf_images(images["desktop_speed"]))

    story.append(Paragraph("6. Off-Page SEO Elements", ss["Section"]))
    for p in _lines(data.offpage_notes) or ["No off-page observations provided."]:
        story.append(Paragraph(p, ss["Body"]))
    if images.get("offpage_backlinks"):
        story.append(Paragraph("<b>Backlinks</b>", ss["SubSection"]))
        story.extend(_pdf_images(images["offpage_backlinks"]))
    if images.get("offpage_da"):
        story.append(Paragraph("<b>Domain Authority</b>", ss["SubSection"]))
        story.extend(_pdf_images(images["offpage_da"]))

    if images.get("additional"):
        story.append(Paragraph("7. Additional Screenshots / Evidence", ss["Section"]))
        story.extend(_pdf_images(images["additional"]))

    story.append(Paragraph("8. Recommendations & Next Steps", ss["Section"]))
    story.extend(_pdf_bullets(_lines(data.recommendations), ss))

    doc.build(story, onFirstPage=lambda c,d: _pdf_page_decor(c,d,logo), onLaterPages=lambda c,d: _pdf_page_decor(c,d,logo))
    return buf.getvalue()


# ----------------------------- DOCX -----------------------------

def _docx_set_run_font(run, size=10, bold=False, color=None, italic=False, name="Calibri"):
    run.font.name = name
    run._element.rPr.rFonts.set(qn('w:eastAsia'), name)
    run.font.size = Pt(size)
    run.bold = bold
    run.italic = italic
    if color:
        run.font.color.rgb = color


def _docx_para(doc, text="", size=10, bold=False, color=None, italic=False, space_before=0, space_after=6, align=None):
    p = doc.add_paragraph()
    if align is not None:
        p.alignment = align
    pf = p.paragraph_format
    pf.space_before = Pt(space_before)
    pf.space_after = Pt(space_after)
    if text:
        r = p.add_run(text)
        _docx_set_run_font(r, size=size, bold=bold, color=color, italic=italic)
    return p


def _docx_heading(doc, text, level=1):
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(12 if level == 1 else 8)
    p.paragraph_format.space_after = Pt(6)
    r = p.add_run(text)
    _docx_set_run_font(r, size=15 if level == 1 else 12, bold=True, color=BRAND)
    return p


def _docx_bullets(doc, items: list[str]):
    if not items:
        _docx_para(doc, "No items provided.", size=9, italic=True, color=RGBColor(0x66,0x66,0x66))
        return
    for item in items:
        p = doc.add_paragraph(style='List Bullet')
        p.paragraph_format.space_after = Pt(2)
        r = p.add_run(item)
        _docx_set_run_font(r, size=10)


def _docx_add_images(doc, images: list[tuple[str, bytes]]):
    for name, data in images:
        try:
            with PILImage.open(io.BytesIO(data)) as im:
                w, h = im.size
            max_w = 6.5  # inches
            max_h = 3.8
            scale = min(max_w / (w / 96), max_h / (h / 96), 1.0)
            width = Inches((w / 96) * scale)
            pic = doc.add_picture(io.BytesIO(data), width=width)
            doc.paragraphs[-1].alignment = WD_ALIGN_PARAGRAPH.CENTER
            _docx_para(doc, "", space_after=2)
        except Exception:
            continue


def _docx_add_picture_watermark(doc):
    """Best-effort picture watermark in header (no visible header/footer text)."""
    try:
        logo = load_logo_bytes()
        if not logo:
            return
        section = doc.sections[0]
        header = section.header
        for para in list(header.paragraphs):
            p_elm = para._element
            parent = p_elm.getparent()
            if parent is not None:
                parent.remove(p_elm)
        p = header.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.paragraph_format.space_before = Pt(140)
        run = p.add_run()
        run.add_picture(io.BytesIO(logo), width=Inches(6.8))
    except Exception:
        pass


def _docx_add_page_borders(section):
    try:
        pgBorders = OxmlElement('w:pgBorders')
        pgBorders.set(qn('w:offsetFrom'), 'page')
        for side in ('top','left','bottom','right'):
            b = OxmlElement(f'w:{side}')
            b.set(qn('w:val'), 'single')
            b.set(qn('w:sz'), '12')
            b.set(qn('w:space'), '24')
            b.set(qn('w:color'), '1B4D3E')
            pgBorders.append(b)
        section._sectPr.append(pgBorders)
    except Exception:
        pass


def build_client_audit_docx(data: ClientAuditData, images: dict[str, list[tuple[str, bytes]]]) -> bytes:
    doc = Document()
    section = doc.sections[0]
    section.page_width = Mm(210)
    section.page_height = Mm(297)
    section.left_margin = Mm(20)
    section.right_margin = Mm(20)
    section.top_margin = Mm(20)
    section.bottom_margin = Mm(20)
    _docx_add_page_borders(section)
    _docx_add_picture_watermark(doc)

    # Cover
    _docx_para(doc, "Freshora Digital Technologies", size=13, bold=True, color=BRAND, space_after=2, align=WD_ALIGN_PARAGRAPH.CENTER)
    _docx_para(doc, f"SEO Audit Report – {data.website_name or 'Client Website'}", size=28, bold=True, color=BRAND, space_after=10, align=WD_ALIGN_PARAGRAPH.CENTER)

    # Meta table
    table = doc.add_table(rows=2, cols=4)
    table.style = 'Light List Accent 1'
    vals = [
        ("Website Name:", data.website_name or "-", "Date:", data.report_date or "-"),
        ("Total Website Pages:", data.total_pages or "-", "Website URLs:", data.website_url or "-"),
    ]
    for i, (k1,v1,k2,v2) in enumerate(vals):
        row = table.rows[i].cells
        for j, txt in enumerate([k1,v1,k2,v2]):
            row[j].text = txt
            for para in row[j].paragraphs:
                for r in para.runs:
                    _docx_set_run_font(r, size=9, bold=(j % 2 == 0))
    doc.add_paragraph()

    _docx_heading(doc, "1. Executive Summary")
    for p in _lines(data.executive_summary) or ["No executive summary provided."]:
        _docx_para(doc, p, size=10, space_after=4)

    _docx_heading(doc, "2. Scope & Method")
    _docx_bullets(doc, _lines(data.scope_method))

    _docx_heading(doc, "3. Website Snapshot")
    for p in _lines(data.website_snapshot) or ["No snapshot provided."]:
        _docx_para(doc, p, size=10, space_after=4)

    _docx_heading(doc, "4. Key Issues")
    for label, text, color in [("High Priority", data.key_issues_high, RGBColor(0xB4,0x23,0x18)), ("Medium Priority", data.key_issues_medium, RGBColor(0xB5,0x47,0x08)), ("Low Priority", data.key_issues_low, RGBColor(0x06,0x76,0x47))]:
        _docx_para(doc, label, size=11, bold=True, color=color, space_before=6, space_after=2)
        _docx_bullets(doc, _lines(text))

    _docx_heading(doc, "5. Performance Observations")
    for p in _lines(data.performance_notes) or ["No performance observations provided."]:
        _docx_para(doc, p, size=10, space_after=4)
    if images.get("mobile_speed"):
        _docx_para(doc, "Mobile Speed", size=11, bold=True, color=BRAND, space_before=4, space_after=2)
        _docx_add_images(doc, images["mobile_speed"])
    if images.get("desktop_speed"):
        _docx_para(doc, "Desktop Speed", size=11, bold=True, color=BRAND, space_before=4, space_after=2)
        _docx_add_images(doc, images["desktop_speed"])

    _docx_heading(doc, "6. Off-Page SEO Elements")
    for p in _lines(data.offpage_notes) or ["No off-page observations provided."]:
        _docx_para(doc, p, size=10, space_after=4)
    if images.get("offpage_backlinks"):
        _docx_para(doc, "Backlinks", size=11, bold=True, color=BRAND, space_before=4, space_after=2)
        _docx_add_images(doc, images["offpage_backlinks"])
    if images.get("offpage_da"):
        _docx_para(doc, "Domain Authority", size=11, bold=True, color=BRAND, space_before=4, space_after=2)
        _docx_add_images(doc, images["offpage_da"])

    if images.get("additional"):
        _docx_heading(doc, "7. Additional Screenshots / Evidence")
        _docx_add_images(doc, images["additional"])

    _docx_heading(doc, "8. Recommendations & Next Steps")
    _docx_bullets(doc, _lines(data.recommendations))

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def report_filename(data: ClientAuditData, ext: str) -> str:
    base = _safe_filename(f"{data.website_name or 'client'}-seo-audit-report")
    return f"{base}.{ext.lstrip('.')}"
