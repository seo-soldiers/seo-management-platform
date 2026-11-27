"""Command-line utilities for setup, inspection and bulk import.

Examples
--------
    python -m app.cli generate-secret
    python -m app.cli hash-password
    python -m app.cli check-config
    python -m app.cli init-db
    python -m app.cli import-workbook "October Backlinks.xlsx" --dry-run
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
from pathlib import Path


def _mask(value: str, keep: int = 4) -> str:
    if not value:
        return "(not set)"
    if len(value) <= keep:
        return "*" * len(value)
    return value[:keep] + "…" + "*" * min(8, max(0, len(value) - keep))


def cmd_generate_secret(_args: argparse.Namespace) -> int:
    import secrets

    print(secrets.token_urlsafe(48))
    return 0


def cmd_hash_password(args: argparse.Namespace) -> int:
    from .auth import hash_password

    password = args.password
    if not password:
        password = getpass.getpass("New password: ")
        confirm = getpass.getpass("Repeat password: ")
        if password != confirm:
            print("Passwords do not match.", file=sys.stderr)
            return 2
    if len(password) < 12:
        print(
            "Warning: use at least 12 characters for an internet-facing account.",
            file=sys.stderr,
        )
    print(hash_password(password))
    return 0


def cmd_create_user(args: argparse.Namespace) -> int:
    from .auth import create_user
    from .database import session_scope

    password = args.password
    if not password:
        password = getpass.getpass(f"Password for {args.username}: ")
        confirm = getpass.getpass("Repeat password: ")
        if password != confirm:
            print("Passwords do not match.", file=sys.stderr)
            return 2
    with session_scope() as db:
        try:
            user = create_user(
                db,
                username=args.username,
                password=password,
                role=args.role,
                display_name=args.display_name,
            )
        except ValueError as exc:
            print(f"Could not create user: {exc}", file=sys.stderr)
            return 2
    print(f"Created {user.role} account {user.username!r} (id {user.id}).")
    return 0


def cmd_set_password(args: argparse.Namespace) -> int:
    from .auth import hash_password
    from .database import session_scope
    from .models import User
    from sqlalchemy import func, select

    password = args.password
    if not password:
        password = getpass.getpass(f"New password for {args.username}: ")
        confirm = getpass.getpass("Repeat password: ")
        if password != confirm:
            print("Passwords do not match.", file=sys.stderr)
            return 2
    if len(password) < 8:
        print("Password must be at least 8 characters.", file=sys.stderr)
        return 2
    with session_scope() as db:
        user = db.execute(
            select(User).where(func.lower(User.username) == args.username.strip().lower())
        ).scalars().first()
        if user is None:
            print(f"No such user: {args.username}", file=sys.stderr)
            return 2
        user.password_hash = hash_password(password)
    print(f"Password updated for {args.username}.")
    return 0


def cmd_list_users(_args: argparse.Namespace) -> int:
    from sqlalchemy import select

    from .database import session_scope
    from .models import User

    with session_scope() as db:
        users = list(db.execute(select(User).order_by(User.username)).scalars().all())
    if not users:
        print("No accounts yet. Run `python -m app.cli create-admin`.")
        return 0
    for user in users:
        state = "active" if user.is_active else "disabled"
        print(f"{user.id:>4}  {user.username:<24} {user.role:<8} {state}")
    return 0


def cmd_bootstrap_admin(_args: argparse.Namespace) -> int:
    from .auth import bootstrap_admin
    from .database import session_scope

    with session_scope() as db:
        created = bootstrap_admin(db)
    if created is None:
        print(
            "No account was created: either accounts already exist or "
            "APP_LOGIN_USERNAME / APP_LOGIN_PASSWORD_HASH are not configured."
        )
        return 0
    print(f"Bootstrapped administrator {created.username!r}.")
    return 0


def cmd_check_config(_args: argparse.Namespace) -> int:
    from .config import get_settings
    from .database import healthcheck

    try:
        settings = get_settings()
    except Exception as exc:  # noqa: BLE001
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 1

    rows = {
        "APP_ENV": settings.app_env,
        "APP_BASE_URL": settings.app_base_url,
        "DATABASE_URL": settings.database_url,
        "JOB_MODE": settings.job_mode,
        "REDIS_URL": settings.redis_url or "(not set)",
        "SECRET_KEY": _mask(settings.secret_key),
        "APP_LOGIN_USERNAME": settings.app_login_username or "(not set)",
        "APP_LOGIN_PASSWORD_HASH": (
            "Argon2id hash configured"
            if settings.app_login_password_hash.startswith("$argon2id$")
            else "(not set or not Argon2id)"
        ),
        "COOKIE_SECURE": str(settings.cookie_secure),
        "ALLOWED_HOSTS": settings.allowed_hosts,
        "SSRF_ALLOW_PRIVATE_NETWORKS": str(settings.ssrf_allow_private_networks),
    }
    width = max(len(k) for k in rows)
    for key, value in rows.items():
        print(f"{key.ljust(width)} : {value}")
    print(f"{'DATABASE_REACHABLE'.ljust(width)} : {healthcheck()}")
    return 0


def cmd_init_db(_args: argparse.Namespace) -> int:
    from .config import get_settings
    from .database import Base, engine

    settings = get_settings()
    if settings.is_production:
        print(
            "Refusing to create tables directly in production. Run "
            "`alembic upgrade head` instead.",
            file=sys.stderr,
        )
        return 2
    Base.metadata.create_all(bind=engine)
    print(f"Development schema created at {settings.database_url}")
    return 0


def cmd_import_workbook(args: argparse.Namespace) -> int:
    from .config import get_settings
    from .database import session_scope
    from .importer import (
        ImportOptions,
        commit_import,
        file_sha256,
        preview_import,
    )

    path = Path(args.path).expanduser().resolve()
    if not path.exists():
        print(f"File not found: {path}", file=sys.stderr)
        return 2

    settings = get_settings()
    options = ImportOptions(
        default_project_id=args.project_id,
        create_projects=not args.no_create_projects,
        placements_per_target=max(0, args.placements_per_target),
        generate_placements=not args.no_placements,
        duplicate_mode=args.duplicate_mode,
        use_keyword_as_anchor=not args.no_keyword_anchor,
        allow_reimport=args.allow_reimport,
    )
    with session_scope() as db:
        try:
            batch, summary, errors = preview_import(
                db,
                path,
                file_name=path.name,
                options=options,
                max_bytes=settings.max_upload_bytes,
            )
        except Exception as exc:  # noqa: BLE001
            print(f"Preview failed: {type(exc).__name__}: {exc}", file=sys.stderr)
            return 1

        totals = summary["totals"]
        print(json.dumps({k: totals[k] for k in sorted(totals)}, indent=2))
        print(f"batch_id     : {batch.id}")
        print(f"sha256       : {file_sha256(path)}")
        print(f"sheets       : {', '.join(batch.sheet_names or [])}")
        print(f"errors       : {sum(1 for e in errors if e['severity'] == 'error')}")
        print(f"warnings     : {sum(1 for e in errors if e['severity'] == 'warning')}")

        if args.dry_run:
            print("Dry run: batch left in preview state; nothing was committed.")
            return 0

        result = commit_import(db, batch, options=options, force_reimport=args.allow_reimport)
        print("Committed import:")
        print(json.dumps(result, indent=2, default=str))
        return 0


def cmd_scheduler(args: argparse.Namespace) -> int:
    from .jobs import wait_for_inline_jobs
    from .scheduler import run_scheduler_once, scheduler_loop

    if args.once:
        result = run_scheduler_once()
        print(json.dumps(result, indent=2, default=str))
        wait_for_inline_jobs()
        return 0
    scheduler_loop()
    return 0


def cmd_replacements_dry_run(args: argparse.Namespace) -> int:
    """Preview/apply replacement rows against DB. Default is dry-run (no writes)."""
    import re
    from collections import Counter, defaultdict

    import openpyxl

    from sqlalchemy import select

    from .database import session_scope
    from .models import BacklinkPlacement, Project
    from .url_utils import URLValidationError, comparison_key, normalize_url

    if args.apply and not args.yes:
        print("Refusing to apply without --yes. Run with --apply --yes to commit DB changes.", file=sys.stderr)
        return 2

    path = Path(args.path).expanduser().resolve()
    if not path.exists():
        print(f"File not found: {path}", file=sys.stderr)
        return 2

    out_path = Path(args.report).expanduser().resolve() if args.report else path.with_name(path.stem + "-apply-report.xlsx")

    def norm_key(value: str | None) -> str:
        if not value:
            return ""
        try:
            return comparison_key(normalize_url(str(value)))
        except Exception:
            s = str(value).strip().lower()
            s = re.sub(r"^https?://", "", s)
            s = re.sub(r"^www\.", "", s)
            return s.rstrip("/")

    def looks_like_url(s: str) -> bool:
        s = (s or "").strip().lower()
        return s.startswith(("http://", "https://", "www."))

    def looks_like_domain(s: str) -> bool:
        s = (s or "").strip().lower()
        if looks_like_url(s):
            return False
        return bool(re.match(r"^[a-z0-9][a-z0-9\-\.]+\.[a-z]{2,}(/.*)?$", s)) and " " not in s

    def domain_from_value(s: str) -> str:
        k = norm_key(s)
        return k.split("/")[0] if k else ""

    wb = openpyxl.load_workbook(path, data_only=True)
    sheet_name = args.sheet or ("Replacement_Pairs" if "Replacement_Pairs" in wb.sheetnames else wb.sheetnames[0])
    if sheet_name not in wb.sheetnames:
        print(f"Sheet not found: {sheet_name}", file=sys.stderr)
        return 2
    ws = wb[sheet_name]

    # map headers
    headers = [str(c.value or "").strip() for c in ws[1]]
    idx = {h.lower(): i for i, h in enumerate(headers)}
    def get(row, *names):
        for n in names:
            j = idx.get(n.lower())
            if j is not None and j < len(row):
                v = row[j]
                return "" if v is None else str(v).strip()
        return ""

    rows = []
    for r in ws.iter_rows(min_row=2, values_only=True):
        if not r or not any(v is not None and str(v).strip() for v in r):
            continue
        rows.append(r)

    report_rows = []
    apply_count = 0
    skip_count = 0
    ambiguous_count = 0
    not_found_count = 0

    with session_scope() as db:
        projects = list(db.execute(select(Project)).scalars().all())
        by_project_id = {p.id: p for p in projects}

        def resolve_project(label: str, guessed_sheet: str):
            candidates = []
            for val in [label, guessed_sheet]:
                v = (val or "").strip().lower()
                if not v:
                    continue
                for p in projects:
                    pn = (p.name or "").lower()
                    if pn == v or v in pn or pn in v:
                        candidates.append(p)
            # unique by id
            seen = set(); outp = []
            for p in candidates:
                if p.id in seen: continue
                seen.add(p.id); outp.append(p)
            return outp

        for raw in rows:
            project_label = get(raw, "Project")
            guessed_sheet = get(raw, "Project Sheet (guessed)", "Matched Project Sheet")
            old_id = get(raw, "Old Identifier", "Old Source URL")
            new_url_raw = get(raw, "New Source URL", "Replacement URL", "New URL")
            issue = get(raw, "Issue")
            notes = get(raw, "Notes")

            action = "skip"
            reason = ""
            match_ids = []
            match_urls = []
            match_targets = []

            proj_candidates = resolve_project(project_label, guessed_sheet)
            proj = proj_candidates[0] if len(proj_candidates) == 1 else None
            if not proj_candidates:
                # try all projects if not resolvable
                proj = None
            if len(proj_candidates) > 1 and not proj:
                action = "ambiguous_project"
                reason = "Multiple project matches: " + ", ".join(p.name for p in proj_candidates[:5])
                ambiguous_count += 1

            # normalize new URL
            new_url = ""
            if new_url_raw:
                try:
                    new_url = normalize_url(new_url_raw)
                except URLValidationError as exc:
                    action = "invalid_new_url"
                    reason = str(exc)
                    skip_count += 1

            if action == "skip":
                if not new_url:
                    action = "invalid_new_url"
                    reason = "Missing/invalid New Source URL"
                    skip_count += 1

            # find matches
            if action == "skip":
                matches = []
                old_key = norm_key(old_id)
                if old_key:
                    q = select(BacklinkPlacement).where(BacklinkPlacement.deleted_at.is_(None))
                    if proj:
                        q = q.where(BacklinkPlacement.project_id == proj.id)
                    allp = list(db.execute(q).scalars().all())
                    for p in allp:
                        src = norm_key(p.source_page_url)
                        if src and src == old_key:
                            matches.append((p, "old_source_url"))
                    if not matches:
                        dom = domain_from_value(old_id)
                        if dom and (looks_like_domain(old_id) or looks_like_url(old_id)):
                            for p in allp:
                                if domain_from_value(p.source_page_url) == dom:
                                    matches.append((p, "referring_domain"))
                    if not matches and proj and not looks_like_url(old_id) and not looks_like_domain(old_id):
                        kw = old_id.strip().lower()
                        for p in allp:
                            pk = (p.keyword or "").strip().lower()
                            ak = (p.expected_anchor_text or "").strip().lower()
                            if kw and (kw == pk or kw == ak):
                                matches.append((p, "keyword"))
                else:
                    matches = []

                # dedupe by placement id
                seen_ids=set(); uniq=[]
                for p,b in matches:
                    if p.id in seen_ids: continue
                    seen_ids.add(p.id); uniq.append((p,b))
                matches=uniq

                match_ids = [m[0].id for m in matches]
                match_urls = [m[0].source_page_url or "" for m in matches]
                match_targets = [m[0].target_url or "" for m in matches]
                basis = ",".join(sorted({m[1] for m in matches}))

                if len(matches) == 0:
                    action = "not_found"
                    reason = "No matching placement found in DB"
                    not_found_count += 1
                elif len(matches) > 1:
                    action = "ambiguous_match"
                    reason = f"{len(matches)} matches ({basis})"
                    ambiguous_count += 1
                else:
                    placement, basis1 = matches[0]
                    locked = bool(
                        placement.review_status == "approved"
                        or placement.paid_at
                        or placement.payout_id
                        or placement.first_verified_at and placement.submission_id
                    )
                    if locked and not args.include_locked:
                        action = "skipped_locked"
                        reason = "Placement is approved/paid/submitted-verified; review manually"
                        skip_count += 1
                    else:
                        action = "will_apply" if not args.apply else "applied"
                        reason = f"Matched by {basis1}"
                        if args.apply:
                            old_src = placement.source_page_url
                            placement.source_page_url = new_url
                            placement.source_page_url_original = old_src or placement.source_page_url_original
                            placement.verification_status = "Pending Verification"
                            placement.previous_verification_status = placement.previous_verification_status
                            placement.last_checked_at = None
                            placement.actual_anchor_text = None
                            placement.actual_destination_url = None
                            placement.error_details = None
                            placement.change_type = "replacement_import"
                            note_line = f"Replacement import: {old_src or old_id} -> {new_url}"
                            if issue: note_line += f" ({issue})"
                            placement.notes = ((placement.notes + "\n") if placement.notes else "") + note_line
                            apply_count += 1
                        else:
                            apply_count += 1

            report_rows.append({
                "Project": project_label,
                "Project Sheet (guessed)": guessed_sheet,
                "Old Identifier": old_id,
                "New Source URL": new_url_raw,
                "Normalized New Source URL": new_url,
                "Issue": issue,
                "Action": action,
                "Reason": reason,
                "Match Count": len(match_ids),
                "Matched Placement IDs": ",".join(map(str, match_ids)),
                "Matched Source URLs": " || ".join(match_urls)[:1000],
                "Matched Target URLs": " || ".join(match_targets)[:1000],
                "Notes": notes,
            })

        if args.apply:
            db.commit()
        else:
            db.rollback()

    # write report
    out_wb = openpyxl.Workbook()
    ws_out = out_wb.active
    ws_out.title = "Replacement_Apply_Report"
    cols = ["Project","Project Sheet (guessed)","Old Identifier","New Source URL","Normalized New Source URL","Issue","Action","Reason","Match Count","Matched Placement IDs","Matched Source URLs","Matched Target URLs","Notes"]
    ws_out.append(cols)
    for rr in report_rows:
        ws_out.append([rr.get(c,"") for c in cols])
    ws_sum = out_wb.create_sheet("Summary")
    ws_sum.append(["Replacement apply dry-run report" if not args.apply else "Replacement apply report"])
    ws_sum.append(["Source", str(path)])
    ws_sum.append(["Mode", "APPLY" if args.apply else "DRY-RUN"])
    ws_sum.append(["Rows", len(report_rows)])
    counts = Counter(r["Action"] for r in report_rows)
    ws_sum.append([])
    ws_sum.append(["Action", "Count"])
    for k,v in counts.most_common():
        ws_sum.append([k,v])
    out_wb.save(out_path)

    print(f"Report: {out_path}")
    print(f"Rows: {len(report_rows)}")
    for k,v in Counter(r['Action'] for r in report_rows).most_common():
        print(f"  {k}: {v}")
    if not args.apply:
        print("Dry-run only. No database changes were committed. Use --apply --yes to apply will_apply rows.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.cli",
        description="Backlinks Checker administration utilities",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("generate-secret", help="Print a new SECRET_KEY value")
    p.set_defaults(func=cmd_generate_secret)

    p = sub.add_parser("hash-password", help="Hash a password with Argon2id")
    p.add_argument(
        "--password",
        help="Password to hash (omit to be prompted; avoids shell history)",
    )
    p.set_defaults(func=cmd_hash_password)

    p = sub.add_parser("create-admin", help="Create an administrator account")
    p.add_argument("--username", required=True)
    p.add_argument("--password", help="Omit to be prompted")
    p.add_argument("--display-name", default="")
    p.set_defaults(func=cmd_create_user, role="admin")

    p = sub.add_parser("create-user", help="Create a publisher account")
    p.add_argument("--username", required=True)
    p.add_argument("--password", help="Omit to be prompted")
    p.add_argument("--display-name", default="")
    p.set_defaults(func=cmd_create_user, role="user")

    p = sub.add_parser("set-password", help="Change an account password")
    p.add_argument("--username", required=True)
    p.add_argument("--password", help="Omit to be prompted")
    p.set_defaults(func=cmd_set_password)

    p = sub.add_parser("list-users", help="List accounts")
    p.set_defaults(func=cmd_list_users)

    p = sub.add_parser(
        "bootstrap-admin",
        help="Create the first admin from APP_LOGIN_USERNAME / APP_LOGIN_PASSWORD_HASH",
    )
    p.set_defaults(func=cmd_bootstrap_admin)

    p = sub.add_parser("check-config", help="Print effective configuration and DB health")
    p.set_defaults(func=cmd_check_config)

    p = sub.add_parser("init-db", help="Create development tables with SQLAlchemy")
    p.set_defaults(func=cmd_init_db)

    p = sub.add_parser(
        "import-workbook", help="Preview and optionally commit an XLSX/CSV import"
    )
    p.add_argument("path", help="Path to the workbook")
    p.add_argument("--project-id", type=int, help="Default project id")
    p.add_argument("--placements-per-target", type=int, default=3)
    p.add_argument("--duplicate-mode", choices=["flag", "skip", "update"], default="flag")
    p.add_argument("--no-placements", action="store_true", help="Do not generate placements")
    p.add_argument("--no-create-projects", action="store_true")
    p.add_argument("--no-keyword-anchor", action="store_true")
    p.add_argument("--allow-reimport", action="store_true")
    p.add_argument("--dry-run", action="store_true", help="Preview only")
    p.set_defaults(func=cmd_import_workbook)

    p = sub.add_parser("scheduler", help="Run scheduled scans")
    p.add_argument("--once", action="store_true", help="Run one due-scan pass and exit")
    p.set_defaults(func=cmd_scheduler)

    p = sub.add_parser(
        "replacements-dry-run",
        help="Dry-run (or apply) replacement rows from a normalized Replacement_Pairs xlsx",
    )
    p.add_argument("path", help="Path to Replacement_Pairs xlsx/csv-exported xlsx")
    p.add_argument("--sheet", default="", help="Sheet name (default: Replacement_Pairs)")
    p.add_argument("--report", default="", help="Output report xlsx path")
    p.add_argument("--apply", action="store_true", help="Apply will_apply rows to DB")
    p.add_argument("--yes", action="store_true", help="Required with --apply")
    p.add_argument("--include-locked", action="store_true", help="Include approved/paid/submitted-verified placements (use with care)")
    p.set_defaults(func=cmd_replacements_dry_run)

    return parser


def main(argv: list[str] | None = None) -> int:
    # Windows consoles occasionally report a non-UTF-8 codepage; force UTF-8.
    if os.name == "nt":
        try:
            sys.stdout.reconfigure(encoding="utf-8")
            sys.stderr.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args) or 0)


if __name__ == "__main__":
    raise SystemExit(main())
