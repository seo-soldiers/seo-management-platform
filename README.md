# Backlinks Checker

A self-hosted backlink verification and payout workspace. Administrators assign
projects to publishers, publishers upload backlink sheets, every link is checked
against the live source page, and approved links become a simple payable count.

Built with FastAPI, SQLAlchemy 2, Alembic, Jinja2, Bootstrap 5 and Chart.js.
Development uses SQLite; production uses PostgreSQL, Redis and RQ workers.

---

## Two roles

| | Administrator | Publisher |
| --- | --- | --- |
| Projects | All projects; creates them, assigns owners and sets the rate | Only assigned projects |
| Website pages | Imports page sheets, reviews duplicates, creates draft submissions | Sees only pages assigned through their own submissions |
| Submissions | Reviews every submission; sets deadlines, approves or returns | Uploads XLSX/CSV, fills drafts, fixes returned rows, resubmits |
| Verification detail | Sees automatic result and the flag reason | Sees only `Pending review`, `Approved`, `Needs correction` |
| Recrawl review | Sends issues, accepts replacements, deducts or waives | Supplies replacement links and notes |
| Payments | Full history, per-submission payouts, adjustments, marks paid | Own balance and payment history, rate and link counts |
| Trash | Restores or permanently deletes soft-deleted records | Can move own unapproved submissions to Trash |

The first administrator is bootstrapped from `APP_LOGIN_USERNAME` /
`APP_LOGIN_PASSWORD_HASH` when the `users` table is empty. After that, accounts
are managed per person and the environment credential is ignored.

---

## What it does

### Submission and review workflow
- A publisher uploads one sheet per project and period with **Target URL**,
  **Keyword** and **Source URL** (plus optional anchor, date and notes).
- Uploads and imports are parsed into a **preview first**. Nothing is written to
  the business tables until the preview is confirmed; the preview can be discarded.
- Admins can instead select pages from the **Website pages** inventory and create
  a draft submission for a publisher. The publisher fills the source URL and anchor
  on each planned row and submits it once.
- Every row must point at a target page that already belongs to the project.
- Each source page is fetched and parsed; the target URL must be present in real
  `<a>` HTML and the anchor text must contain the keyword.
- Results move the submission to **Under review** (or **Needs correction** when
  nothing is payable).
- An admin approves the payable links or returns the submission with a message.
  Deadlines can be set per submission and appear on the overview.
- Returned submissions stay editable until the publisher presses **Resubmit for
  review**. Only approved links are payable.
- Each submission has its own placement count, approved count and payout record.

### Publisher templates and review locks
- Every draft has a pre-filled XLSX template (Target URL, Keyword, Page Label,
  Source URL, Anchor Text, Notes) plus an Instructions sheet. Uploading the filled
  sheet updates the matching rows by Target URL + Keyword and never creates a
  second submission.
- Unmatched rows are reported, untouched rows are skipped, notes-only edits are
  allowed, and approved or paid rows can never be overwritten.
- Source URL, anchor and notes can be edited inline on the submission; unfilled
  rows can be removed while the submission is editable.
- Submitting locks the record. Locked submissions stay locked for administrators
  until an admin grants **Allow editing** with a reason; **End editing** locks it
  again. Both actions are audited with who, when and why.
- The submission screen shows **Locked**, **Editable** or **Edit authorised**
  together with the authorising admin and reason.

### Website pages
- One page inventory per project, with page URL and primary keyword (labels come
  from the imported sheet and notes are kept per page). Pages are shown after
  selecting a project, so the table never needs a Project column.
- XLSX/CSV import is deduplicated against existing pages and against repeats inside
  the same sheet. Only genuinely new pages are written on confirm.
- Rows can be selected and removed inside the preview, or the preview can be reset
  from the uploaded file before anything is written.
- After import, select pages and create one draft submission for a publisher.
  **Select all matching** covers every filtered page, not only the visible page.
  Selected pages can also be exported to the normal page-import sheet.
- Every confirmed page import is recorded with its file, project, counts and import
  date. A completed import can be undone while its pages still have no backlinks;
  undo moves the batch and its pages to Trash, where the batch can be restored,
  and writes an audit event.
- The import detail page can remove individual pages from a completed batch, select
  every page in that batch, or create a draft from exactly the chosen selection.
  Pages that already have backlinks are protected until those links are removed.
- Import **batches** can be moved to Trash individually or in bulk. The batch and
  the pages/links it created move together, and restoring the batch from Trash
  restores all of them. Batches with verified, submitted or paid links are blocked
  until those links are resolved. Permanently deleting a batch from Trash also
  permanently removes its trashed pages and links.
- The project overview and project edit screens share one page table with live
  search (no separate Filter button), multi-select delete, and per-page **Edit**
  actions.
- Deleting a page moves it to Trash together with its planned backlinks; verified,
  submitted or paid backlinks keep their stored URL and history instead of being
  removed by an inventory cleanup.
- Pages can be edited inline: double-click a row, change the URL or keyword, press
  **Enter** to save (or **Esc** to cancel). The row updates in place without leaving
  the list, and fields you did not touch (label, notes, links) are preserved.
- The page editor can update the URL, keyword, label and notes. URL replacement
  updates planned links and is blocked when verified, submitted or paid links exist.
  Saving it returns to the screen the edit came from, with a **Back** button.
- The same page inventory feeds coverage, target selection and page-based drafts, so
  routine submissions do not require a new Excel file.

### Project scope and navigation
- The project selector in the sidebar is persistent, like Ubersuggest. The choice is
  remembered across overview, coverage, pages, submissions, payments and recrawl review.
- Admins can choose **All projects** for aggregate metrics and a per-project breakdown.
- Publishers only see assigned projects and their own work. There is no **All
  projects** option for publishers; dashboard metrics, deadlines, coverage,
  payments and submission lists are scoped to their own projects and to pages
  reached through their own submissions.
- The **Website pages** menu is hidden for publishers unless an administrator
  enables it. Even when shown, the list only contains pages assigned through the
  publisher's own submissions.

### Visibility and permissions
- **Users → Visibility & permissions** (`/settings/permissions`) controls publisher
  access to projects, assigned pages, the Website pages nav, coverage, recrawl
  review, payments, exports and crawler access.
- Permission defaults live in code; database overrides are sparse, and
  administrators always keep full access. Changes are audited and a one-click
  **Reset to defaults** removes every override.
- Enforcement is server-side through `require_permission`, so hidden links are
  not the only protection: a direct URL request returns 403.

### Live filters and search
- List screens filter as you type, on dropdown changes, and on **Enter** without
  reloading the page. Pagination keeps the search, status, date range, period,
  deadline, per-target values and selection state.
- Filter values stay in the URL so a filtered view can be copied or bookmarked, and
  are also kept in session storage for the current tab.
- Active filters appear as removable chips with **Clear all**. **/** focuses search
  and **Esc** clears the focused filter or the whole filter bar.
- Search matches URLs, page labels, keywords, notes, project and publisher names,
  periods and file names, with synonym expansion (`seo` also finds
  `search engine optimization`), prefix matching and typo tolerance.
- Bulk lists can select every matching result across pagination, not just the visible
  page, and show both the on-page count and the total matching count.

### Backlink verification
- Target URL and **source page URL are separate fields**.
- Fetches the source HTML and inspects real `<a>` elements; a 200 response alone
  never proves a link exists.
- Verifies destination (query strings preserved, fragments ignored), keyword in
  anchor text, `rel` attributes and source/target status.
- Records evidence HTML for each match.
- Blank source URL creates a **Needs Source URL** placement, never a false
  "missing backlink".
- Duplicate source + target pairs are flagged and never paid twice.
- Detects newly missing, newly found, recovered, anchor-changed, rel-changed and
  status-changed links between runs.

### Payments
- Payment = **approved link count × project rate**, plus or minus queued recrawl
  adjustments. No invoices or tax logic.
- Every approved submission creates its own payout with status `due`, so totals can
  be filtered per submission, project, publisher, status and date.
- A lost link can be deducted in **Recrawl review**; the negative adjustment is
  applied to the next payout for that publisher and project. Waiving it applies nothing.
- Admins see every payout, filter by publisher/project/submission and mark them paid.
- Publishers see their due balance, paid total, adjustments and payment history.
- Nothing is payable until an admin approves a verified link.

### Recrawl review
- Weekly or monthly scheduled scans recrawl every active backlink in a project.
- A link that disappears, returns, changes anchor or changes `rel`/status creates a
  review issue instead of silently changing payment.
- Admins can send the issue to the publisher in-app, accept a replacement source,
  deduct the link value, or waive it.
- A replacement is verified automatically. A successful replacement closes the issue;
  a failed one returns to the admin queue.

### On-demand recrawls
- **Crawl site** on a project, or **Recrawl selected** on Website pages or an import
  batch, starts a crawl immediately instead of waiting for a schedule.
- Selected-page recrawls fetch exactly those URLs (depth 0, no sitemap) and record
  status, title, meta description, canonical and outbound links for each page.
- A schedule's **Run now** button launches that schedule's scan at once and still
  updates its last/next run times.

### Coverage and trends
- Coverage per target page: approved, pending, returned and planned counts.
- Lists target pages that still have no approved backlink.
- Referring domains are counted from the hosting source URL, grouped by registrable
  root domain, so subdomains do not inflate the number.
- Gained/lost counts by month and within the selected 7/30/90-day, month or custom range.

### Imports, exports and undo
- Flexible XLSX/CSV reader for publisher submissions, the page inventory and the admin
  bulk import of historical workbooks.
- Every import is previewed and explicitly confirmed; cancel/discard leaves the
  database untouched.
- The import history supports multi-select batch deletion. The batch and the data
  it imported move to Trash together and can be restored as one unit. Undoing an
  import uses the same unit: the batch and the pages it created move to Trash and
  can be restored together.
- CSV exports for submissions and payment history, plus XLSX export of selected
  website pages in the normal page-import format.
- Spreadsheet cells beginning with `=`, `+`, `-` or `@` are prefixed with an
  apostrophe to block formula injection.
- XLSX uploads are rejected when the archive expands past 200 MB or has an
  extreme compression ratio (zip-bomb guard).
- Projects, pages, submissions, backlinks and due payments are **soft deleted**. They
  move to **Trash**, where an admin can restore them or delete them permanently after
  a second confirmation.

### Operations
- Background work modes: `sync` (tests), `inline` (single-process dev) and
  `rq` (Redis + worker, production).
- `/healthz` is a minimal readiness probe (`{"status":"ok"}`); it reports database
  reachability without disclosing the environment or version.
- Per-client throttling covers login, autocomplete, exports, run starts and a
  general ceiling. With Redis/RQ the counters are shared by all workers.
- Legacy admin-only tools remain available for bulk import, manual checks,
  schedules and reports.
- The technical SEO crawler is registered as an admin-only tool (sidebar
  "Site crawler") with sitemap discovery, outbound-domain aggregation and
  XLSX/CSV/DOCX exports. Publisher access is not granted.

---

## Stack

| Layer | Choice |
| --- | --- |
| Web | FastAPI 0.162, Starlette, Jinja2, Bootstrap 5, Chart.js |
| Data | SQLAlchemy 2.1, Alembic, SQLite (dev) / PostgreSQL 16 (prod) |
| Jobs | Redis 7 + RQ 2, standalone scheduler process |
| HTTP | httpx, BeautifulSoup, lxml |
| Auth | Per-person accounts, Argon2id, `admin`/`user` roles, signed session, CSRF |
| Packaging | Docker, Docker Compose, Caddy automatic HTTPS |

Python 3.12+ is required (tested on 3.12-compatible code with Python 3.13 locally).

---

## Quick start (Windows, local development)

```powershell
cd "D:\Web Development\Backlinks Checker"
.\scripts\setup-dev.ps1
.\scripts\run-dev.ps1
```

`setup-dev.ps1` creates `.venv`, installs dependencies, creates `.env`, generates
a `SECRET_KEY`, asks for the first administrator password, stores only its
Argon2id hash and applies the SQLite migrations.

Open <http://127.0.0.1:8000> and sign in with:

- **Username:** `team` (configurable with `APP_LOGIN_USERNAME`)
- **Password:** the one you chose during setup

That environment credential only creates the first administrator. Create more
accounts from **Users → New user**, or from the CLI:

```powershell
.\.venv\Scripts\python.exe -m app.cli create-admin --username admin
.\.venv\Scripts\python.exe -m app.cli create-user --username publisher --display-name "Publisher name"
.\.venv\Scripts\python.exe -m app.cli list-users
.\.venv\Scripts\python.exe -m app.cli set-password --username publisher
```

Manual equivalent:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
Copy-Item .env.example .env
.\.venv\Scripts\python.exe -m app.cli generate-secret      # put in SECRET_KEY
.\.venv\Scripts\python.exe -m app.cli hash-password        # put in APP_LOGIN_PASSWORD_HASH
.\.venv\Scripts\python.exe -m alembic upgrade head
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload
```

---

## Using the October workbook

`October Backlinks.xlsx` contains 8 sheets:

| Sheet | Role |
| --- | --- |
| `Total` | Summary sheet (skipped as data) |
| `Error Links` | Error summary sheet (skipped as data) |
| 6 project sheets | Target pages: `S.NO.`, `Pages`, `URL`, `Primary Keywords` |

Verified counts: **194 target rows**, **186 unique URLs**, **8 duplicate rows**
(all in *Madurai Meenakshi Travels*). With 3 placements per target row this
produces **582 planned slots**, stored with status `planned` until a publisher
submits real source URLs.

The workbook has no source URLs or anchors per placement, so the app never claims
a backlink exists from it. Import via **Admin tools → Bulk import** or:

```powershell
.\scripts\import-workbook.ps1 -Path "October Backlinks.xlsx" -DryRun
.\scripts\import-workbook.ps1 -Path "October Backlinks.xlsx"
```

Commit is transactional and only happens after reviewing the preview.

---

## Background jobs

| `JOB_MODE` | Behaviour | Use |
| --- | --- | --- |
| `sync` | Runs inline in the request | Tests only |
| `inline` | In-process thread pool | Single-process development |
| `rq` | Enqueues to Redis/RQ | Production |

Production Compose runs three processes: `web`, `worker` and `scheduler`.

```powershell
.\scripts\run-worker.ps1
.\scripts\run-scheduler.ps1
```

---

## Tests

```powershell
.\scripts\run-tests.ps1
# or
.\.venv\Scripts\python.exe -m pytest tests -q
```

Current local result: **134 passed**. Covered areas: per-user login, sessions, CSRF
and cross-origin blocking, role separation and project scoping, submission
parsing and verification, admin approve/return, correction and resubmit, payout
creation and marking paid, SSRF/private-network blocking, URL normalization and
query preservation, HTTP status accounting, change detection, backlink HTML
matching (including JS-only links and nofollow), import preview/commit/duplicates,
report generation with formula-injection protection, publisher templates, edit
locks and authorisation, approved-row protection, permission toggles and scoped
coverage/dashboard metrics.

Tests use a throwaway SQLite database and do not make outbound network calls.

---

## Project layout

```
app/
  main.py              app factory, middleware, routes, health endpoint
  config.py            environment settings and production fail-safe
  models.py            users, projects, submissions, placements, payouts, audit
  security.py          SSRF-safe fetch, redirects, rate limiting
  ratelimit.py         per-client request throttle (Redis or in-process)
  http_checker.py      status checking and change history
  backlink_verifier.py HTML anchor verification
  submissions.py       sheet parsing, verification finalisation, review, payouts
  coverage.py          per-target coverage and gained/lost trends
  importer.py          workbook preview and transactional import
  exporter.py          XLSX/CSV reports with injection protection
  jobs.py              job dispatch and run launchers
  scheduler.py         next-run calculation and scheduler loop
  auth.py              per-user login, roles, sessions, CSRF, throttling
  dependencies.py      current_user / admin_user guards
  cli.py               setup, account and maintenance commands
  routes/              HTML and JSON routes
  templates/           Jinja2 templates
  static/              CSS, JS and vendored Bootstrap/Chart.js
alembic/               migrations (initial schema + roles/submissions/payouts)
tests/                 pytest suite
scripts/               Windows PowerShell helpers
deploy/Caddyfile       reverse proxy + automatic HTTPS
Dockerfile
docker-compose.yml
```

---

## Documentation

- [DEPLOYMENT.md](DEPLOYMENT.md) — Docker, VPS sizing, hosting costs, backups, scaling.
- [SECURITY.md](SECURITY.md) — threat model, controls, limitations and hardening.
- [API.md](API.md) — JSON polling endpoints.
- [docs/MANUAL-CHECKLIST-CYCLE-B.md](docs/MANUAL-CHECKLIST-CYCLE-B.md) — step-by-step
  sample-dataset acceptance checklist for templates, locks, permissions and the
  existing approval/payment/export/Trash flows.

---

## Known limitations

- **JavaScript-only links cannot be verified.** Verification uses server-side
  HTML parsing, not a headless browser. Such placements are reported as
  `Link Missing` or `Inconclusive`, with an explanation in the error details.
- Sites behind aggressive bot protection may return 403/429. These are shown as
  `Access Blocked`, not as confirmed broken or missing.
- Link verification checks the HTML of the source page at scan time. It cannot
  observe links injected by client-side JS, tag managers or A/B tools.
- Redirect chains are capped (`HTTP_MAX_REDIRECTS`, default 10).
- SSRF protection resolves DNS before every request and revalidates each redirect,
  but DNS can change between resolution and connection. The connected peer is
  checked when the transport exposes it; see SECURITY.md.
- Crawls are intentionally polite and bounded. The crawler is an admin-only
  tool with bounded page/depth/runtime limits and XLSX/CSV/DOCX exports.
- Schedules use the configured IANA timezone; server and worker clocks should be
  NTP-synchronised.
- Payments are deliberately simple counts × rate. There are no invoices, taxes,
  partial payments or currency conversion.
- The current download formats are XLSX/CSV, plus DOCX for crawl-run
  reports. A Google Sheets API integration is not implemented; publishers
  can export a Google Sheet to CSV first.
