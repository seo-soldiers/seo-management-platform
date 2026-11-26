# Delivery plan and decisions

Status: **Cycles A and B implemented and ready for review**. Cycle C is queued.

## Approved decisions

| Topic | Decision |
| --- | --- |
| Search | Synonym expansion + typo tolerance + full-text search. No AI embeddings. |
| URL behaviour | Filter state stays in the URL for shareable/bookmarkable views. |
| Publisher page visibility | Hide **Website pages** from publisher navigation **and** restrict the page list to pages assigned through their own submissions. |
| Upload workflow | Upload → editable draft → review → submit → locked. Admin may return or explicitly unlock with an audit trail. |
| Crawler access | Admin-only. |
| Visibility settings | Per role first; project-level overrides later. |
| Deletions | Batch deletions are reversible; batch and its pages/links move to Trash together. |
| Project page table | One table shared by project detail and edit, with search, multi-select delete, per-row edit and add page. |
| Page URL replacement | Blocked when verified, submitted or paid links exist. |
| Inline editing | `POST /projects/{id}/targets/{id}/inline` with `X-Inline-Edit: 1`, JSON, referer fallback. |
| Return paths | `?next=` limited to local paths; edit links URL-encode the filtered return view. |
| Suggestions | `GET /search/suggestions`, scoped by screen and by the publisher's assigned pages. |

## Review cycles

| Cycle | Batches | Scope | Status |
| --- | --- | --- | --- |
| A | 0, 1, 2 | Safety baseline, live filters/search, page imports/undo | Implemented; awaiting review |
| B | 3, 4 | Publisher templates, edit/lock workflow, permissions, project scope | Implemented; awaiting review |
| C | 5, 6 | HTTP checker/crawler, UI polish | Not started |

## Cycle A delivered

### Batch 0 — baseline
- Local database backup at `data/backups/batch0-20261030-212726`.
- Regression coverage for filters, fragments, suggestions, pagination, inline
  editing, publisher scope, imports, undo and reversible batch deletion.

### Batch 1 — filters and search
- Every list screen uses `data-filter-form` with AJAX partial updates and a normal
  GET fallback.
- No Filter/Apply buttons. Typing is debounced; dropdowns, checkboxes and dates
  apply immediately; **Enter** applies even when no suggestion is highlighted.
- Filter state is written to the URL with `history.replaceState` and mirrored in
  session storage.
- Pagination preserves search, status, dates, period, deadline, per-target values
  and selection.
- Removable filter chips and **Clear all**.
- **/** focuses search; **Esc** clears the focused filter, or the whole bar.
- **Select all matching** requests every filtered ID from the server and keeps the
  selection across pagination. Both on-page and total counts are shown.
- Search covers URLs, labels, keywords, notes, project/publisher names, periods
  and file names, with synonyms, prefixes and typo tolerance.

### Batch 2 — page imports and batches
- Each page upload creates an `ImportBatch` with file, project, counts, status and
  the exact page rows linked by `TargetPage.import_batch_id`.
- Import history, batch detail, revert/undo, and page-level removal from a batch.
- Revert soft-deletes only that batch's pages and writes an `AuditEvent`; pages
  with backlinks are protected.
- Batch detail supports select-all in the batch, draft creation from exactly the
  selected pages, and XLSX export of the selection.
- The page inventory supports export of selected pages in the page-import format.
- Publishers see only pages assigned through their submissions. Their page menu and
  dashboard/coverage links are hidden; project detail is scoped and their
  suggestions cannot leak unassigned pages.

## Cycle B delivered

### Batch 3 — publisher templates, edits and review locks
- Publishers never see the admin-only **Placements per target** control.
- Every draft/submission has a pre-filled XLSX template with **Target URL**,
  **Keyword**, **Page Label**, **Source URL**, **Anchor Text** and **Notes**, plus
  an **Instructions** sheet.
- A filled template maps rows onto the existing submission by normalised
  **Target URL + Keyword**. It never creates a second submission or placement;
  unmatched rows are reported, untouched rows are skipped, and notes-only updates
  are allowed.
- Rows can be edited inline (source URL, anchor, notes) through
  `POST /submissions/{id}/rows/{placement_id}`; unfilled rows can be removed when
  the submission is editable.
- Submit locks the submission. Locked submissions stay locked for administrators
  too; an admin must press **Allow editing** with a reason (audited in
  `AuditEvent`) before rows can change, and **End editing** to lock again.
- The detail screen shows **Locked**, **Editable** or **Edit authorised** with the
  authorising admin, timestamp and reason.
- Admin approve and return remain audited; the return reason is stored in the
  submission message and the audit detail.
- Approved/paid rows are immutable through row fill, correction and template
  import.

### Batch 4 — role permissions and publisher scoping
- `RolePermission` stores sparse per-role overrides; the catalogue in
  `app/permissions.py` supplies safe defaults. Administrators always keep full
  access.
- **Visibility & permissions** (`/settings/permissions`) toggles projects, assigned
  pages, publisher pages nav, coverage, recrawl review, payments, exports and
  crawler access. Unchecked boxes are stored as `False`; changes are audited.
- Enforcement is server-side through `require_permission`, not just hidden links.
- Publishers have no **All projects** option. Dashboard metrics, deadlines,
  coverage, pages, payments and submission lists are scoped to their own assigned
  projects and to pages reached through their own submissions.
- Website pages stay hidden in the publisher nav unless the admin enables it, and
  the list itself stays limited to assigned pages.
- Admins can reset all overrides to the catalogue defaults.

## Verification

Run from `Backlinks Checker/`:

```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m pyflakes app tests
node --check app/static/js/filters.js
.\.venv\Scripts\python.exe -m alembic check
```

Latest Cycle B run:

- pytest: **134 passed**
- pyflakes: clean
- node `--check`: clean
- Alembic: `No new upgrade operations detected.`
- Browser smoke: admin sees **All projects** and the full admin nav; the
  permissions page saves toggles, writes a `permissions.updated` audit row and
  resets to defaults. The publisher has no **All projects**, sees only `KV
  Cleaning`, no Coverage or Website pages nav, receives 403 for `/coverage` and
  `/submissions/1/template.xlsx` while exports are disabled, and submission #1
  shows **Editable**, the template download/import card and the draft submit
  button.
- Screenshots: `docs/screenshots/cycle-b/`.
- Step-by-step manual checklist: `docs/MANUAL-CHECKLIST-CYCLE-B.md`.

Latest Cycle A run:

- pytest: **120 passed**
- pyflakes: clean
- node `--check`: clean
- Alembic: `No new upgrade operations detected.`
- Browser smoke test: admin `/pages` filters without reload, writes filters to the
  URL, shows removable chips, clears with Esc and selects all 34 matching pages;
  publisher sees no Website pages nav/dashboard card, sees only assigned pages and
  receives 403 for `/imports`, `/users` and `/trash`.

## Rollback

- **Cycle B schema:** `.\.venv\Scripts\python.exe -m alembic downgrade f1a2b3c4d5e6`
  removes `submissions.edit_authorised_at`, `edit_authorised_by_id`,
  `edit_authorised_reason` and the `role_permissions` table. Then revert the
  Cycle B code. To return to the latest schema, run `alembic upgrade head`.
- No schema migration was added in Cycle A. Roll back code only.
- Data changes are soft deletes and can be restored from **Trash**.
- The pre-cycle database backup is in `data/backups/batch0-20261030-212726`.

## Known limitations

- Docker/Redis/RQ production execution is not verified in this environment.
- Email sending is not configured; notifications are in-app only.
- Google Sheets sync is not implemented; sheets must be exported to CSV/XLSX.
- A real KV Cleaning page import deleted by the old non-reversible behaviour cannot
  be recovered.
