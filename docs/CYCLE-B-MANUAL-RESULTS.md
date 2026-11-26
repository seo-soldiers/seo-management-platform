# Cycle B manual checklist — results

Run date: 2026-11-05
Checklist: `docs/MANUAL-CHECKLIST-CYCLE-B.md`
Dataset: disposable copy of the sample database (`data/backlinks.db`)
Environment: FastAPI app on `127.0.0.1:8001`, local verification site on `127.0.0.1:9000`
(`SSRF_ALLOW_PRIVATE_NETWORKS=true`), headless Chrome for failure screenshots.

The real sample database was never used for write tests. Temporary passwords
(`<redacted-test-password>`, `<redacted-test-password>`) existed only in disposable copies.
No commit was made.

## Summary

| Sections | Checks | Result |
| --- | --- | --- |
| 0–4. Preparation through edit lock | 52 | Pass |
| 5–7. Approval/payments, exports, CSRF/roles | 52 | Pass |
| 8. Page management and imports | 42 | **38 pass, 4 fail** |
| 9. Existing flows regression | 49 | Pass |
| 10. Final checks | 6 | Pass |

Recorded total for sections 0–9: **195 checks, 191 pass, 4 fail.**
Section 8 is the only failing section; all four failures are checklist/documentation
mismatches, not crashes.

## Post-run fixes applied

After the failing run above, the product was fixed so the checklist's expected
behaviour becomes the actual behaviour, and the fixes were re-verified (the full
automated suite covers the new semantics and passes: `pytest -q` → 136 passed).

### Page delete now trashes planned links with the page (checklist lines 162–164)

`soft_delete_page` (used by page delete, bulk delete and per-page delete) now
soft-deletes the page together with every not-yet-protected backlink placement
pointing at it, using a shared soft-delete stamp. Placements that are already
approved, verified, submitted or paid are left untouched, so paid/verified
evidence keeps its stored target URL and verification history and stays active.

### Import undo now moves the batch and its pages to Trash (checklist lines 165–166)

`POST /pages/imports/{batch_id}/undo` now also sets `import_batches.deleted_at`
together with the pages' soft-delete stamp and keeps the batch status
(`undone`). The batch therefore appears in **Trash** and restores together with
its pages; restoring from Trash resets the batch status to `completed`.

### All-projects scope accepted on list/export routes (additional finding)

The routes that previously declared `project_id: int | None` as a query
parameter now resolve the project scope through the shared `project_arg` helper,
which accepts an integer id or the `all` sentinel. The sidebar **All projects**
switcher therefore works on `/placements`, `/placements?project_id=all`,
`/backlink-checker`, `/crawler`, `/schedules`, `/schedules/new`,
`/http-checker`, `/broken-links`, `/redirects`, `/reports/download`,
`/exports/{report_type}.{fmt}` and `/placements/export/{fmt}`.

## Section 8 failures (original run)

### 1–2. Deleting a page does not move its links to Trash

Expected (checklist lines 162–164): deleting a page with links moves the page and
its links to Trash together, and a trashed link keeps its stored target URL.

Actual: `POST /projects/{project_id}/targets/{target_id}/delete` soft-deletes only
the page. The linked placements keep `deleted_at = NULL`, remain active in
`/placements`, and are therefore not present in Trash at all. The UI already tells
the user that links keep their stored URL/history after a page is removed.

Evidence:

- `docs/screenshots/cycle-b/manual-check-failure-page-trash.png` — the page is in
  Trash.
- `docs/screenshots/cycle-b/manual-check-failure-page-links-still-active.png` — its
  link is still active on `/placements`.

### 3–4. Undoing a page import does not move the batch to Trash

Expected (checklist lines 165–166): undoing an import moves the batch and its pages
to Trash and they restore together.

Actual: `POST /pages/imports/{batch_id}/undo` soft-deletes the imported pages and
sets the batch status to `undone`, but leaves `import_batches.deleted_at = NULL`.
The batch does not appear under `/trash?kind=batch` and cannot be restored with the
pages. Bulk batch delete (`POST /imports/delete`) does trash the batch and its data
together; the checklist conflates undo with batch delete. `README.md` already
documents the actual undo behaviour.

Evidence:

- `docs/screenshots/cycle-b/manual-check-failure-import-undo-not-in-trash.png` —
  `/trash?kind=batch` is empty.
- `docs/screenshots/cycle-b/manual-check-failure-import-undo-status.png` — the
  undone batch is still listed under `/imports`.

## Additional finding (outside the checklist)

The **Backlink Placements** filter bar (`/placements`, reachable from
**Settings → Backlink placements → Open**) fails with HTTP 422 whenever the
**Project** dropdown is left on **All projects**:

- The form renders `<option value="all" selected>All projects</option>`.
- The route declares `project_id: int | None`, so `?project_id=all` fails
  validation.
- Changing Category, Exact status or Search therefore shows
  `Filter request failed (422)` and no filtering occurs. A plain GET submit with
  JavaScript disabled fails the same way.

Reproduction: `GET /placements?project_id=all` → 422;
`GET /placements?category=pending` → 200.

Evidence:

- `docs/screenshots/cycle-b/manual-check-finding-placements-filter-bar.png`
- `docs/screenshots/cycle-b/manual-check-finding-placements-project-all-422.png`

This appears to pre-date Cycle B, but it is user-facing and should be fixed or
tracked separately.

## Interactive filter re-run

The server-side filter checks were re-run in a real browser on a fresh disposable
copy (`data/manual-cycle-b-ui.db`). All passed:

- Typing filters live and updates rows (debounced fragment request).
- Enter applies the typed filter immediately.
- Esc clears the field, chip and URL parameters.
- A chip's `×` removes only that filter.
- Dropdowns apply immediately (verified on `/submissions` status).
- URL reflects the filters, and opening the copied URL reproduces the filtered view.
- Pagination keeps the filter and the selection (34 selected across pages, 10 on
  the visible page).
- **Select all matching** selects across pages and shows both the total (34) and
  the on-page count (10).

## Final gates

- `pytest -q`: 136 passed (the Cycle B suite plus the new post-fix regression
  coverage for page-delete cascades, batch undo to Trash and the `all` project
  scope).
- `pyflakes app tests`: clean.
- `node --check app/static/js/app.js` and `filters.js`: clean.
- `alembic check`: no new upgrade operations.
- Sample database unchanged versus
  `data/backups/manual-cycle-b-20261105.db` (users 2, projects 1, target pages 35,
  submissions 1, placements 34, payouts 0, import batches 0, role permissions 0,
  audit events 2; zero Cycle B artifacts).
- Disposable databases, servers, uploads, exports, browser profile and scratch
  scripts removed. The original app still runs on `127.0.0.1:8000`.

## Follow-ups and manual decisions

The post-run fixes resolved the three product decisions that were open after the
failing run; the remaining items are unchanged.

1. **Audit UI** — there is no audit screen; `permissions.updated` and other events
   were verified directly in `audit_events`. Confirm that is acceptable.
2. **Credentials** — no credentials or live URLs were needed for this run. The
   sample database's real passwords are still unknown; reset one with
   `.\.venv\Scripts\python.exe -m app.cli set-password --username <name>` if you
   need to sign in on `:8000`.

