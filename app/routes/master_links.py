"""Master Links - track sheets/docs/links."""

from __future__ import annotations

import io
from datetime import date, datetime, timezone

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import RedirectResponse, StreamingResponse
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from ..database import get_db
from ..dependencies import admin_user
from ..models import MasterLink, User
from ..templating import render
from ._helpers import flash_error, flash_success, page_arg, paginate, per_page_arg

router = APIRouter()


def _clean_url(value: str | None) -> str:
    return (value or "").strip()


def _looks_like_url(value: str) -> bool:
    v = (value or "").strip().lower()
    return v.startswith("http://") or v.startswith("https://")


@router.get("/master-links")
def master_links_page(
    request: Request,
    db: Session = Depends(get_db),
    _admin: User = Depends(admin_user),
    q: str = "",
    category: str = "",
    status: str = "active",
):
    q = (q or "").strip()
    category = (category or "").strip()
    status = (status or "active").strip()
    page = page_arg(request)
    per_page = per_page_arg(request, 30)

    stmt = select(MasterLink)
    if status == "archived":
        stmt = stmt.where(MasterLink.is_archived.is_(True))
    elif status == "important":
        stmt = stmt.where(MasterLink.is_archived.is_(False), MasterLink.is_important.is_(True))
    elif status == "pinned":
        stmt = stmt.where(MasterLink.is_archived.is_(False), MasterLink.is_pinned.is_(True))
    else:
        status = "active"
        stmt = stmt.where(MasterLink.is_archived.is_(False))

    if q:
        like = f"%{q}%"
        stmt = stmt.where(
            or_(
                MasterLink.title.ilike(like),
                MasterLink.url.ilike(like),
                MasterLink.category.ilike(like),
                MasterLink.notes.ilike(like),
            )
        )
    if category:
        stmt = stmt.where(MasterLink.category == category)

    stmt = stmt.order_by(
        MasterLink.is_pinned.desc(),
        MasterLink.is_important.desc(),
        MasterLink.added_date.desc(),
        MasterLink.id.desc(),
    )
    page_obj = paginate(db, stmt, page, per_page)

    categories = list(
        db.execute(
            select(MasterLink.category)
            .where(MasterLink.category != "")
            .distinct()
            .order_by(MasterLink.category)
        )
        .scalars()
        .all()
    )
    counts = {
        "active": int(
            db.execute(select(func.count()).select_from(MasterLink).where(MasterLink.is_archived.is_(False))).scalar() or 0
        ),
        "important": int(
            db.execute(
                select(func.count())
                .select_from(MasterLink)
                .where(MasterLink.is_archived.is_(False), MasterLink.is_important.is_(True))
            ).scalar()
            or 0
        ),
        "pinned": int(
            db.execute(
                select(func.count())
                .select_from(MasterLink)
                .where(MasterLink.is_archived.is_(False), MasterLink.is_pinned.is_(True))
            ).scalar()
            or 0
        ),
        "archived": int(
            db.execute(select(func.count()).select_from(MasterLink).where(MasterLink.is_archived.is_(True))).scalar() or 0
        ),
    }

    return render(
        request,
        "master_links.html",
        {
            "page_title": "Master Links",
            "rows": page_obj["items"],
            "page_obj": page_obj,
            "q": q,
            "category": category,
            "status": status,
            "categories": categories,
            "counts": counts,
            "per_page": "all" if per_page > 1000 else per_page,
            "today": date.today().isoformat(),
        },
    )


@router.post("/master-links/new")
def master_links_new(
    request: Request,
    db: Session = Depends(get_db),
    _admin: User = Depends(admin_user),
    title: str = Form(""),
    url: str = Form(""),
    category: str = Form("General"),
    notes: str = Form(""),
    added_date: str = Form(""),
    is_important: str = Form(""),
):
    url = _clean_url(url)
    if not _looks_like_url(url):
        flash_error(request, "A valid URL starting with http:// or https:// is required.")
        return RedirectResponse("/master-links", status_code=303)
    try:
        d = date.fromisoformat(added_date) if (added_date or "").strip() else date.today()
    except Exception:
        d = date.today()
    row = MasterLink(
        title=(title or "").strip() or url,
        url=url,
        category=(category or "").strip() or "General",
        notes=(notes or "").strip() or None,
        is_important=str(is_important).strip() in {"1", "true", "True", "on", "yes"},
        added_date=d,
    )
    db.add(row)
    db.commit()
    flash_success(request, "Link added.")
    return RedirectResponse("/master-links", status_code=303)


@router.post("/master-links/{link_id}/edit")
def master_links_edit(
    link_id: int,
    request: Request,
    db: Session = Depends(get_db),
    _admin: User = Depends(admin_user),
    title: str = Form(""),
    url: str = Form(""),
    category: str = Form("General"),
    notes: str = Form(""),
    added_date: str = Form(""),
    is_important: str = Form(""),
):
    row = db.get(MasterLink, link_id)
    if row is None:
        flash_error(request, "Link not found.")
        return RedirectResponse("/master-links", status_code=303)
    url = _clean_url(url)
    if not _looks_like_url(url):
        flash_error(request, "A valid URL starting with http:// or https:// is required.")
        return RedirectResponse("/master-links", status_code=303)
    try:
        d = date.fromisoformat(added_date) if (added_date or "").strip() else row.added_date
    except Exception:
        d = row.added_date
    row.title = (title or "").strip() or url
    row.url = url
    row.category = (category or "").strip() or "General"
    row.notes = (notes or "").strip() or None
    row.is_important = str(is_important).strip() in {"1", "true", "True", "on", "yes"}
    row.added_date = d
    db.commit()
    flash_success(request, "Link updated.")
    return RedirectResponse("/master-links", status_code=303)


@router.post("/master-links/{link_id}/toggle")
def master_links_toggle(
    link_id: int,
    request: Request,
    db: Session = Depends(get_db),
    _admin: User = Depends(admin_user),
    field: str = Form(""),
):
    row = db.get(MasterLink, link_id)
    if row is None:
        flash_error(request, "Link not found.")
        return RedirectResponse("/master-links", status_code=303)
    if field == "important":
        row.is_important = not bool(row.is_important)
    elif field == "pinned":
        row.is_pinned = not bool(row.is_pinned)
    elif field == "archived":
        row.is_archived = not bool(row.is_archived)
    else:
        flash_error(request, "Unknown action.")
        return RedirectResponse("/master-links", status_code=303)
    db.commit()
    return RedirectResponse(request.headers.get("referer") or "/master-links", status_code=303)


@router.post("/master-links/{link_id}/delete")
def master_links_delete(
    link_id: int,
    request: Request,
    db: Session = Depends(get_db),
    _admin: User = Depends(admin_user),
):
    row = db.get(MasterLink, link_id)
    if row is None:
        flash_error(request, "Link not found.")
        return RedirectResponse("/master-links", status_code=303)
    db.delete(row)
    db.commit()
    flash_success(request, "Link deleted.")
    return RedirectResponse(request.headers.get("referer") or "/master-links", status_code=303)


@router.post("/master-links/bulk")
async def master_links_bulk(
    request: Request,
    db: Session = Depends(get_db),
    _admin: User = Depends(admin_user),
):
    form = await request.form()
    raw = str(form.get("bulk_text") or "")
    category = str(form.get("category") or "General").strip() or "General"
    try:
        d = date.fromisoformat(str(form.get("added_date") or "").strip())
    except Exception:
        d = date.today()
    added = 0
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        title = ""
        url = ""
        if "|" in line:
            parts = [p.strip() for p in line.split("|", 1)]
            if len(parts) == 2 and _looks_like_url(parts[1]):
                title, url = parts[0], parts[1]
            elif len(parts) == 2 and _looks_like_url(parts[0]):
                url, title = parts[0], parts[1]
        if not url and "," in line:
            parts = [p.strip() for p in line.rsplit(",", 1)]
            if len(parts) == 2 and _looks_like_url(parts[1]):
                title, url = parts[0], parts[1]
        if not url and _looks_like_url(line):
            url = line
        if not url:
            # try to find any url-like token
            for tok in line.split():
                if _looks_like_url(tok.strip()):
                    url = tok.strip()
                    title = line.replace(tok, "").strip(" -|,")
                    break
        if not _looks_like_url(url):
            continue
        exists = db.execute(select(MasterLink.id).where(MasterLink.url == url)).first()
        if exists:
            continue
        db.add(MasterLink(title=title or url, url=url, category=category, added_date=d))
        added += 1
    db.commit()
    flash_success(request, f"Added {added} link(s).")
    return RedirectResponse("/master-links", status_code=303)


def _extract_rows_from_workbook(content: bytes) -> list[dict]:
    """Parse an .xlsx and return rows with only title and url."""
    try:
        from openpyxl import load_workbook
    except Exception as e:
        raise RuntimeError(f"openpyxl not available: {e}")

    wb = load_workbook(io.BytesIO(content), data_only=True)
    out: list[dict] = []
    for sheet_name in wb.sheetnames:
        ws = wb[sheet_name]
        rows = list(ws.iter_rows(values_only=True))
        if not rows:
            continue

        # Find header row in first 10 rows
        header_idx = None
        col_title = None
        col_url = None
        for i, row in enumerate(rows[:10]):
            cells = [str(c).strip().lower() if c is not None else "" for c in row]
            t = u = None
            for j, c in enumerate(cells):
                if c in {"description", "title", "label", "name", "link title", "link label"}:
                    t = j
                if c in {"links", "link", "url", "urls"}:
                    u = j
            if u is not None:
                header_idx = i
                col_title = t
                col_url = u
                break

        data_rows = rows[header_idx + 1 :] if header_idx is not None else rows
        if col_url is None:
            # fallback: detect columns by URL presence
            url_counts: dict[int, int] = {}
            for row in data_rows[:30]:
                for j, c in enumerate(row):
                    if _looks_like_url(str(c or "")):
                        url_counts[j] = url_counts.get(j, 0) + 1
            if url_counts:
                col_url = max(url_counts, key=url_counts.get)
                # pick a likely title column: nearest non-url text column to the left, else right
                for j in range(col_url - 1, -1, -1):
                    col_title = j
                    break
                if col_title is None:
                    for j in range(col_url + 1, max(len(r) for r in data_rows[:10]) if data_rows else col_url + 2):
                        col_title = j
                        break

        for row in data_rows:
            cells = [str(c).strip() if c is not None else "" for c in row]
            if col_url is not None and col_url < len(cells):
                url = _clean_url(cells[col_url])
            else:
                url = ""
                for c in cells:
                    if _looks_like_url(c):
                        url = c
                        break
            if not _looks_like_url(url):
                continue

            title = ""
            if col_title is not None and col_title < len(cells):
                title = cells[col_title]
            if not title:
                # first non-url non-empty cell
                for j, c in enumerate(cells):
                    if j == col_url:
                        continue
                    if c and not _looks_like_url(c):
                        title = c
                        break

            out.append({"title": title or url, "url": url})
    return out


@router.post("/master-links/upload")
async def master_links_upload(
    request: Request,
    db: Session = Depends(get_db),
    _admin: User = Depends(admin_user),
    file: UploadFile = File(...),
):
    name = (file.filename or "").lower()
    if not name.endswith(".xlsx"):
        flash_error(request, "Please upload an .xlsx file.")
        return RedirectResponse("/master-links", status_code=303)
    content = await file.read()
    if not content:
        flash_error(request, "Uploaded file is empty.")
        return RedirectResponse("/master-links", status_code=303)
    try:
        rows = _extract_rows_from_workbook(content)
    except Exception as e:
        flash_error(request, f"Could not read Excel: {e}")
        return RedirectResponse("/master-links", status_code=303)

    added = 0
    today = date.today()
    for item in rows:
        url = item["url"]
        exists = db.execute(select(MasterLink.id).where(MasterLink.url == url)).first()
        if exists:
            continue
        db.add(
            MasterLink(
                title=item["title"],
                url=url,
                category="General",
                added_date=today,
            )
        )
        added += 1
    db.commit()
    flash_success(request, f"Imported {added} link(s) from Excel.")
    return RedirectResponse("/master-links", status_code=303)


@router.get("/master-links/export")
def master_links_export(
    db: Session = Depends(get_db),
    _admin: User = Depends(admin_user),
    q: str = "",
    category: str = "",
    status: str = "active",
):
    q = (q or "").strip()
    category = (category or "").strip()
    status = (status or "active").strip()
    stmt = select(MasterLink)
    if status == "archived":
        stmt = stmt.where(MasterLink.is_archived.is_(True))
    elif status == "important":
        stmt = stmt.where(MasterLink.is_archived.is_(False), MasterLink.is_important.is_(True))
    elif status == "pinned":
        stmt = stmt.where(MasterLink.is_archived.is_(False), MasterLink.is_pinned.is_(True))
    else:
        status = "active"
        stmt = stmt.where(MasterLink.is_archived.is_(False))
    if q:
        like = f"%{q}%"
        stmt = stmt.where(or_(MasterLink.title.ilike(like), MasterLink.url.ilike(like), MasterLink.category.ilike(like), MasterLink.notes.ilike(like)))
    if category:
        stmt = stmt.where(MasterLink.category == category)
    stmt = stmt.order_by(MasterLink.is_pinned.desc(), MasterLink.is_important.desc(), MasterLink.added_date.desc(), MasterLink.id.desc())
    rows = list(db.execute(stmt).scalars().all())

    try:
        from openpyxl import Workbook
    except Exception as e:
        return RedirectResponse("/master-links", status_code=303)

    wb = Workbook()
    ws = wb.active
    ws.title = "Master Links"
    ws.append(["Title", "URL", "Category", "Added Date", "Notes"])
    for r in rows:
        ws.append([
            r.title,
            r.url,
            r.category,
            r.added_date.isoformat() if r.added_date else "",
            r.notes or "",
        ])
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    filename = f"master-links-{status}.xlsx"
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
