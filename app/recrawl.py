"""On-demand recrawls for selected website pages or import batches.

The site crawler normally walks a whole site from one start URL. Selected
recrawls reuse the crawler engine with explicit seed URLs so every chosen page
is fetched again (title, meta description, canonical, status, links) without
crawling the rest of the site.
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from .jobs import launch_seeded_crawl
from .models import Project, TargetPage


def launch_page_recrawls(
    db: Session,
    pages: list[TargetPage],
    *,
    label_prefix: str = "Recrawl",
    triggered_by: str = "team",
) -> list[int]:
    """Start one seeded crawl per project and return the new crawl run ids."""
    groups: dict[int | None, list[TargetPage]] = {}
    for page in pages:
        groups.setdefault(page.project_id, []).append(page)

    run_ids: list[int] = []
    for project_id, items in groups.items():
        project = db.get(Project, project_id) if project_id else None
        urls = list(dict.fromkeys(page.url for page in items if page.url))
        if not urls:
            continue
        start_url = (
            (project.website_url or "").strip() if project is not None else ""
        ) or urls[0]
        label = f"{label_prefix} — {len(urls)} page(s)"
        if project is not None:
            label = f"{label} — {project.name}"
        run_ids.append(
            launch_seeded_crawl(
                project_id,
                start_url,
                urls,
                label=label,
                respect_robots=(
                    project.crawl_respect_robots if project is not None else True
                ),
                concurrency=(
                    project.crawl_concurrency if project is not None else 3
                ),
                per_host_delay=(
                    project.crawl_per_host_delay if project is not None else 1.0
                ),
                triggered_by=triggered_by,
            )
        )
    return run_ids
