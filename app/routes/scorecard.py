"""Link-impact scorecard pages, bulk checks and exports."""

from __future__ import annotations

import io
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse, StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..constants import (
    ANCHOR_TYPES,
    ANCHOR_TYPE_LABELS,
    GSC_LINK_STATUSES,
    GSC_LINK_STATUS_LABELS,
    INDEX_STATUSES,
    INDEX_STATUS_LABELS,
    VERIFIED_STATUSES,
)
from ..database import get_db
from ..exporter import build_report, csv_bytes, safe_filename, xlsx_bytes
from ..jobs import launch_index_check_run
from ..link_impact import (
    classify_anchor,
    gate_summary,
    get_or_create_score,
)
from ..models import (
    BacklinkPlacement,
    LinkImpactRun,
    LinkImpactScore,
    Project,
)
from ..templating import render
from ._helpers import (
    active_projects,
    flash_error,
    flash_success,
    page_arg,
    parse_float,
    parse_int,
    parse_local_datetime,
    per_page_arg,
    project_arg,
    truthy,
)

router = APIRouter()

GATE_FILTERS = {
    "indexed": "Indexed",
    "not_indexed": "Not indexed",
    "unknown": "Index not checked",
    "gsc_appears": "In GSC Links",
    "gsc_absent": "Absent from GSC Links",
    "blocked": "Payout blocked",
    "keep": "Verdict: keep",
    "watch": "Verdict: watch",
    "kill": "Verdict: kill",
}


def _score_rows(
    db: Session, project_id: int | None
) -> list[tuple[LinkImpactScore, BacklinkPlacement]]:
    stmt = (
        select(LinkImpactScore, BacklinkPlacement)
        .join(
            BacklinkPlacement,
            LinkImpactScore.placement_id == BacklinkPlacement.id,
        )
        .where(
            BacklinkPlacement.deleted_at.is_(None),
            BacklinkPlacement.is_active.is_(True),
        )
    )
    if project_id is not None:
        stmt = stmt.where(BacklinkPlacement.project_id == project_id)
    return list(
        db.execute(stmt.order_by(BacklinkPlacement.id.desc())).all()
    )


@router.get("/scorecard")
def scorecard_page(
    request: Request,
    db: Session = Depends(get_db),
    gate: str = "",
    q: str = "",
):
    selected = project_arg(request)
    rows = _score_rows(db, selected)
    names = {project.id: project.name for project in db.execute(select(Project)).scalars()}

    items = []
    for score, placement in rows:
        items.append(
            {
                "score": score,
                "placement": placement,
                "gates": gate_summary(score, placement),
                "project_name": names.get(placement.project_id, "—"),
            }
        )

    counts = {
        "total": len(items),
        "indexed": sum(1 for item in items if item["score"].indexed_status == "indexed"),
        "not_indexed": sum(
            1 for item in items if item["score"].indexed_status == "not_indexed"
        ),
        "unknown": sum(
            1
            for item in items
            if item["score"].indexed_status in {"unknown", "inconclusive"}
        ),
        "gsc_appears": sum(
            1 for item in items if item["score"].gsc_links_status == "appears"
        ),
        "gsc_absent": sum(
            1 for item in items if item["score"].gsc_links_status == "absent"
        ),
        "blocked": sum(1 for item in items if item["score"].payout_blocked),
        "kill": sum(1 for item in items if item["gates"]["verdict"] == "kill"),
        "keep": sum(1 for item in items if item["gates"]["verdict"] == "keep"),
    }

    if q.strip():
        term = q.strip().casefold()
        items = [
            item
            for item in items
            if term
            in " ".join(
                [
                    item["placement"].source_page_url or "",
                    item["placement"].target_url or "",
                    item["placement"].actual_anchor_text or "",
                    item["placement"].expected_anchor_text or "",
                ]
            ).casefold()
        ]
    if gate in GATE_FILTERS:
        if gate == "indexed":
            items = [i for i in items if i["score"].indexed_status == "indexed"]
        elif gate == "not_indexed":
            items = [i for i in items if i["score"].indexed_status == "not_indexed"]
        elif gate == "unknown":
            items = [
                i
                for i in items
                if i["score"].indexed_status in {"unknown", "inconclusive"}
            ]
        elif gate == "gsc_appears":
            items = [i for i in items if i["score"].gsc_links_status == "appears"]
        elif gate == "gsc_absent":
            items = [i for i in items if i["score"].gsc_links_status == "absent"]
        elif gate == "blocked":
            items = [i for i in items if i["score"].payout_blocked]
        elif gate in {"keep", "watch", "kill"}:
            items = [i for i in items if i["gates"]["verdict"] == gate]

    per_page = per_page_arg(request, 100)
    page_number = page_arg(request)
    total = len(items)
    pages = max(1, (total + per_page - 1) // per_page)
    page_number = min(page_number, pages)
    start = (page_number - 1) * per_page
    page = {
        "items": items[start : start + per_page],
        "total": total,
        "page": page_number,
        "per_page": per_page,
        "pages": pages,
        "has_prev": page_number > 1,
        "has_next": page_number < pages,
        "start": start + 1 if total else 0,
        "end": min(start + per_page, total),
    }
    latest_run = db.execute(
        select(LinkImpactRun).order_by(LinkImpactRun.created_at.desc()).limit(1)
    ).scalar_one_or_none()
    return render(
        request,
        "scorecard.html",
        {
            "page_title": "Link impact",
            "active_project": db.get(Project, selected) if selected else None,
            "projects": active_projects(db),
            "page": page,
            "counts": counts,
            "gate": gate if gate in GATE_FILTERS else "",
            "gate_filters": GATE_FILTERS,
            "q": q,
            "selected_project_id": selected,
            "latest_run": latest_run,
            "anchor_labels": ANCHOR_TYPE_LABELS,
            "index_labels": INDEX_STATUS_LABELS,
            "gsc_labels": GSC_LINK_STATUS_LABELS,
            "base_qs": urlencode(
                {
                    k: v
                    for k, v in request.query_params.items()
                    if k not in {"page", "per_page"}
                }
            ),
        },
    )


@router.post("/scorecard/sync-anchors")
def scorecard_sync_anchors(
    request: Request,
    db: Session = Depends(get_db),
    project_id: str = Form(""),
):
    pid = int(project_id) if project_id.strip().isdigit() else None
    stmt = select(BacklinkPlacement).where(
        BacklinkPlacement.deleted_at.is_(None),
        BacklinkPlacement.is_active.is_(True),
    )
    if pid is not None:
        stmt = stmt.where(BacklinkPlacement.project_id == pid)
    placements = list(db.execute(stmt).scalars().all())
    changed = 0
    for placement in placements:
        score = get_or_create_score(db, placement)
        new_type = classify_anchor(placement)
        if score.anchor_type != new_type:
            score.anchor_type = new_type
            changed += 1
    db.commit()
    flash_success(
        request,
        f"Anchor types synced for {len(placements)} placement(s); {changed} changed.",
    )
    return RedirectResponse("/scorecard", status_code=303)


@router.post("/scorecard/check-index")
def scorecard_check_index(
    request: Request,
    db: Session = Depends(get_db),
    project_id: str = Form(""),
    only_live: str | None = Form("on"),
):
    pid = int(project_id) if project_id.strip().isdigit() else None
    stmt = select(BacklinkPlacement).where(
        BacklinkPlacement.deleted_at.is_(None),
        BacklinkPlacement.is_active.is_(True),
        BacklinkPlacement.source_page_url.is_not(None),
        BacklinkPlacement.source_page_url != "",
    )
    if pid is not None:
        stmt = stmt.where(BacklinkPlacement.project_id == pid)
    if truthy(only_live):
        stmt = stmt.where(
            BacklinkPlacement.verification_status.in_(sorted(VERIFIED_STATUSES))
        )
    placements = list(db.execute(stmt.order_by(BacklinkPlacement.id)).scalars().all())
    if not placements:
        flash_error(request, "No placements with a source URL matched this scope.")
        return RedirectResponse("/scorecard", status_code=303)
    run = LinkImpactRun(
        project_id=pid,
        status="pending",
        label=f"Index check ({len(placements)} links)",
        total=len(placements),
        triggered_by="team",
    )
    db.add(run)
    db.commit()
    launch_index_check_run(run.id, [placement.id for placement in placements])
    flash_success(
        request,
        f"Index check started for {len(placements)} link(s). Refresh to see results.",
    )
    return RedirectResponse("/scorecard", status_code=303)


@router.post("/scorecard/placements/{placement_id}")
def scorecard_update(
    request: Request,
    placement_id: int,
    db: Session = Depends(get_db),
    anchor_type: str = Form("unknown"),
    indexed_status: str = Form("unknown"),
    gsc_links_status: str = Form("unknown"),
    baseline_impressions: str = Form(""),
    baseline_position: str = Form(""),
    baseline_sessions: str = Form(""),
    baseline_at: str = Form(""),
    check1_impressions: str = Form(""),
    check1_position: str = Form(""),
    check1_sessions: str = Form(""),
    check1_at: str = Form(""),
    check2_impressions: str = Form(""),
    check2_position: str = Form(""),
    check2_sessions: str = Form(""),
    check2_at: str = Form(""),
    cost: str = Form(""),
    payout_blocked: str | None = Form(None),
    blocked_reason: str = Form(""),
    notes: str = Form(""),
):
    placement = db.get(BacklinkPlacement, placement_id)
    if placement is None:
        raise HTTPException(status_code=404, detail="Placement not found")
    score = get_or_create_score(db, placement)
    score.anchor_type = (
        anchor_type if anchor_type in ANCHOR_TYPES else classify_anchor(placement)
    )
    score.indexed_status = (
        indexed_status if indexed_status in INDEX_STATUSES else "unknown"
    )
    score.gsc_links_status = (
        gsc_links_status if gsc_links_status in GSC_LINK_STATUSES else "unknown"
    )
    score.baseline_impressions = (
        parse_int(baseline_impressions) if baseline_impressions.strip() else None
    )
    score.baseline_position = (
        parse_float(baseline_position) if baseline_position.strip() else None
    )
    score.baseline_sessions = (
        parse_int(baseline_sessions) if baseline_sessions.strip() else None
    )
    score.baseline_at = parse_local_datetime(baseline_at)
    score.check1_impressions = (
        parse_int(check1_impressions) if check1_impressions.strip() else None
    )
    score.check1_position = (
        parse_float(check1_position) if check1_position.strip() else None
    )
    score.check1_sessions = (
        parse_int(check1_sessions) if check1_sessions.strip() else None
    )
    score.check1_at = parse_local_datetime(check1_at)
    score.check2_impressions = (
        parse_int(check2_impressions) if check2_impressions.strip() else None
    )
    score.check2_position = (
        parse_float(check2_position) if check2_position.strip() else None
    )
    score.check2_sessions = (
        parse_int(check2_sessions) if check2_sessions.strip() else None
    )
    score.check2_at = parse_local_datetime(check2_at)
    score.cost = parse_float(cost) if cost.strip() else None
    score.notes = notes.strip() or None

    # A stale gate block is cleared when the page is confirmed indexed; an
    # explicit manual block is preserved.
    if score.indexed_status == "indexed" and (
        score.blocked_reason or ""
    ).startswith("Live but not indexed"):
        score.payout_blocked = False
        score.blocked_reason = None
    if truthy(payout_blocked):
        score.payout_blocked = True
        score.blocked_reason = (
            blocked_reason.strip() or score.blocked_reason or "Manually blocked."
        )
    elif score.indexed_status == "indexed":
        score.payout_blocked = False
        if (score.blocked_reason or "").startswith("Live but not indexed"):
            score.blocked_reason = None
    db.commit()
    flash_success(request, "Link-impact scorecard updated.")
    return RedirectResponse(f"/placements/{placement.id}", status_code=303)


@router.get("/scorecard/export/{fmt}")
def scorecard_export(
    request: Request,
    fmt: str,
    db: Session = Depends(get_db),
):
    report = build_report(db, "scorecard", project_id=project_arg(request))
    filename = safe_filename(report.filename)
    if fmt == "xlsx":
        return StreamingResponse(
            io.BytesIO(xlsx_bytes(report)),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="{filename}.xlsx"'},
        )
    if fmt == "csv":
        return StreamingResponse(
            io.BytesIO(csv_bytes(report)),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}.csv"'},
        )
    raise HTTPException(status_code=404, detail="Unsupported export format")
