"""Small JSON API used by the UI for progress polling."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from ..database import get_db
from ..jobs import cancel_run
from ..models import BacklinkCheckRun, CrawlRun, HttpCheckRun

router = APIRouter(prefix="/api")

RUN_MODELS = {
    "http": HttpCheckRun,
    "backlink": BacklinkCheckRun,
    "crawl": CrawlRun,
}


def _run_payload(kind: str, run) -> dict:
    if kind == "http":
        total = run.total_urls
        done = run.checked_count
        extra = {
            "success": run.success_count,
            "redirects": run.redirect_count,
            "client_errors": run.client_error_count,
            "server_errors": run.server_error_count,
            "timeouts": run.timeout_count,
            "restricted": run.access_restricted_count,
        }
    elif kind == "backlink":
        total = run.total_placements
        done = run.checked_count
        extra = {
            "found": run.found_count,
            "missing": run.missing_count,
            "attention": run.attention_count,
            "inconclusive": run.inconclusive_count,
            "pending": run.pending_count,
        }
    else:
        total = run.total_pages
        done = run.crawled_count
        extra = {
            "errors": run.error_count,
            "broken_links": run.broken_link_count,
            "max_pages": run.max_pages,
        }
    payload = {
        "kind": kind,
        "id": run.id,
        "status": run.status,
        "checked": done,
        "total": total,
        "progress": int(100 * done / total) if total else (100 if run.status not in {"pending", "running"} else 0),
        "cancel_requested": bool(run.cancel_requested),
        "error_message": run.error_message,
        "started_at": run.started_at.isoformat() if run.started_at else None,
        "completed_at": run.completed_at.isoformat() if run.completed_at else None,
        **extra,
    }
    if (
        kind == "crawl"
        and run.status == "running"
        and (
            done >= max(1, run.max_pages)
            or (run.total_pages and done >= run.total_pages)
        )
    ):
        # Page limit reached; the worker is only checking external/canonical
        # destinations now. Surface that instead of looking stuck at 100%.
        payload["phase"] = "finalising"
        payload["progress"] = 100
    return payload


@router.get("/runs/{kind}/{run_id}")
def run_status(kind: str, run_id: int, db: Session = Depends(get_db)):
    model = RUN_MODELS.get(kind)
    if model is None:
        raise HTTPException(status_code=404, detail="Unknown run kind")
    run = db.get(model, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Run not found")
    return _run_payload(kind, run)


@router.post("/runs/{kind}/{run_id}/cancel")
def run_cancel(kind: str, run_id: int, db: Session = Depends(get_db)):
    if kind not in RUN_MODELS:
        raise HTTPException(status_code=404, detail="Unknown run kind")
    run = db.get(RUN_MODELS[kind], run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Run not found")
    cancelled = cancel_run(kind, run_id)
    return {"cancelled": cancelled, "run_id": run_id, "kind": kind}


@router.get("/summary")
def summary(db: Session = Depends(get_db)):
    from ..dashboard import get_dashboard_data

    data = get_dashboard_data(db)
    return {
        "summary": data["summary"],
        "recent_runs": [
            {
                "kind": item["kind"],
                "id": item["id"],
                "label": item["label"],
                "status": item["status"],
                "url": item["url"],
            }
            for item in data["recent_runs"]
        ],
    }
