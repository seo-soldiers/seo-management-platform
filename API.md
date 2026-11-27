# JSON API

There is no public API and no OpenAPI/Swagger UI (`docs_url`, `redoc_url` and
`openapi_url` are disabled). The only JSON endpoints are the small internal ones
the UI uses for progress polling and the unauthenticated health probe.

All `/api/*` routes require an authenticated **administrator** session. Requests
without a valid session are refused by `AuthGateMiddleware` (redirect for HTML,
`401` for JSON clients). Publishers receive `403`. State-changing calls require a
CSRF token.

---

## Authentication

1. `GET /login` — renders the form. Save the `blc_session` cookie.
2. Read the `csrf_token` hidden input from the form.
3. `POST /login` with `username`, `password` and `csrf_token`.
4. Reuse the session cookie for all API calls.
5. For `POST`/`DELETE` JSON calls, send the CSRF token in the `X-CSRF-Token`
   header (or a `csrf_token` form field).

Accounts are individual rows with an `admin` or `user` role. The environment
credential (`APP_LOGIN_USERNAME` / `APP_LOGIN_PASSWORD_HASH`) only bootstraps the
first administrator when no accounts exist.

---

## `GET /healthz`

Unauthenticated liveness probe for load balancers. Returns `200` when the
database answers, `503` otherwise.

```json
{ "status": "ok" }
```

The payload is intentionally minimal: it does not disclose the environment,
version, database details or configuration. `503` responses return
`{ "status": "degraded" }`. This endpoint is exempt from rate limiting.

---

## `GET /api/runs/{kind}/{run_id}`

Poll the state of a scan run.

| Path parameter | Values |
| --- | --- |
| `kind` | `http`, `backlink` |
| `run_id` | integer primary key |

Response for `kind=http`:

```json
{
  "kind": "http",
  "id": 42,
  "status": "running",
  "checked": 120,
  "total": 186,
  "progress": 64,
  "cancel_requested": false,
  "error_message": null,
  "started_at": "2026-10-28T09:14:02.113000",
  "completed_at": null,
  "success": 104,
  "redirects": 7,
  "client_errors": 5,
  "server_errors": 2,
  "timeouts": 1,
  "restricted": 1
}
```

Response for `kind=backlink`:

```json
{
  "kind": "backlink",
  "id": 17,
  "status": "completed",
  "checked": 582,
  "total": 582,
  "progress": 100,
  "cancel_requested": false,
  "error_message": null,
  "started_at": "2026-10-28T08:02:00",
  "completed_at": "2026-10-28T08:19:44",
  "found": 18,
  "missing": 3,
  "attention": 0,
  "inconclusive": 12,
  "pending": 549
}
```

Field notes:

- `status` — `pending`, `running`, `completed`, `completed_with_errors`,
  `failed` or `cancelled`.
- `checked` / `total` — processed units vs planned units.
- `progress` — integer 0–100. Terminal runs with zero work report `100`.
- Transport failures are counted separately; they never produce a fake `0` HTTP
  status.
- `401`, `403` and `429` are counted as `restricted`, not as broken links.

The technical SEO crawler is registered as an admin-only tool. `kind=crawl`
returns run progress for administrators; other authenticated users receive
`401`/`403`.

Errors:

| Status | Meaning |
| --- | --- |
| `401` | No valid session |
| `404` | Unknown `kind` or run ID |

---

## `POST /api/runs/{kind}/{run_id}/cancel`

Request cooperative cancellation. The worker stops scheduling new fetches and
marks the run `cancelled`; in-flight requests are cancelled.

```json
{
  "cancelled": true,
  "run_id": 42,
  "kind": "http"
}
```

Returns `404` for an unknown kind or run. The call is idempotent: cancelling an
already finished run returns `cancelled: false` and leaves it untouched.

Requires CSRF: send `X-CSRF-Token` matching the session token.

---

## `GET /api/summary`

Dashboard counters and the most recent runs, used by the dashboard refresh.

```json
{
  "summary": {
    "projects": 6,
    "target_pages": 194,
    "placements": 582,
    "needs_source": 582
  },
  "recent_runs": [
    {
      "kind": "http",
      "id": 42,
      "label": "October status sweep",
      "status": "completed",
      "url": "/checks/runs/42"
    }
  ]
}
```

The exact `summary` keys follow `app/dashboard.py`; treat extra keys as additive.

---

## `GET /search/suggestions`

Autocomplete endpoint backing the live search boxes. Called by `filters.js` while
the user types; the dropdown shows up to 8 scoped matches.

Query parameters:

| Name | Default | Notes |
| --- | --- | --- |
| `scope` | `/dashboard` | Current screen path; drives the search scope. |
| `field` | `q` | Filter field name, used to skip fields that do not apply. |
| `q` | *(empty)* | Search term, minimum 1 character. |

Response:

```json
{
  "items": [
    { "value": "gardening", "label": "gardening", "kind": "page" }
  ],
  "term": "gard"
}
```

`kind` is one of `page`, `project`, `submission`, `placement`, `import`,
`payment`, `user`, `trash` or `url`. Unknown scopes return an empty list.

---

## HTML endpoints

Everything else is server-rendered HTML:

| Area | Base path |
| --- | --- |
| Login / logout | `/login`, `/logout` |
| Dashboard | `/` |
| Projects and targets | `/projects`, `/projects/{id}/targets`, `/projects/{id}/targets/{target_id}`, `/projects/{id}/targets/{target_id}/edit`, `/projects/{id}/targets/{target_id}/inline`, `/projects/{id}/targets/bulk-delete` |
| Website pages, page imports and undo | `/pages`, `/pages/import/*`, `/pages/imports/{id}/undo`, `/pages/imports/{id}/remove-pages`, `/projects/{id}/targets/{target_id}/edit` |
| Live search suggestions | `/search/suggestions` |
| Submissions and review | `/submissions` |
| Coverage and trends | `/coverage` |
| Payments (admin) / my payments (publisher) | `/payouts`, `/payments` |
| Users (admin) | `/users` |
| HTTP checks (admin) | `/checks` |
| Backlink verification (admin) | `/backlinks` |
| Schedules (admin) | `/schedules` |
| Imports (admin) | `/imports`, `/imports/delete`, `/trash/batch/{id}/restore` |
| Run history (admin) | `/history` |
| Reports and downloads (admin) | `/reports` |
| Settings (admin) | `/settings` |

Downloads are streamed XLSX/CSV responses from `/reports/*`. They require a
session and apply spreadsheet formula-injection sanitisation.

---

## Conventions

- All timestamps are ISO-8601 without timezone suffix, stored in UTC; display
  converts to `APP_TIMEZONE`.
- Integer IDs are database primary keys; do not assume they are sequential across
  environments.
- Unknown fields may be added in future versions; clients should ignore extras.
- Rate limiting is applied per client IP: login has its own lockout, and the app
  throttles autocomplete, exports, run starts and general traffic. Exceeding a
  limit returns `429` with a `Retry-After` header. Do not poll progress more than
  once a second per run.
