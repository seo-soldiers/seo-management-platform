# Security model

This document describes the controls actually implemented in this codebase, the
threat model they address, and the residual risks you must accept or mitigate.

The app has **two roles**: `admin` (full access, reviews and pays) and `user`
(publisher: assigned projects only). Accounts are individual rows in the `users`
table; there is no public signup and no email-based password reset.

---

## 1. Authentication and sessions

| Control | Implementation |
| --- | --- |
| Password storage | Argon2id hash per account in `users.password_hash`. The environment hash is used once, only to bootstrap the first administrator when the table is empty. |
| Hash generation | `python -m app.cli hash-password` (Argon2id, memory 64 MiB, time 3, parallelism 2). |
| Account creation | Admin UI (`/users/new`), `create-admin` / `create-user`, or `bootstrap-admin`. |
| Login throttling | Failures counted per client IP inside `LOGIN_WINDOW_MINUTES`; lockout after `LOGIN_MAX_ATTEMPTS` for `LOGIN_LOCKOUT_MINUTES`. A successful login resets the failure window. |
| Timing | A constant dummy hash is verified when the username is wrong, so response time does not reveal whether the username exists. Random delay up to `LOGIN_MAX_DELAY_SECONDS` on failures. |
| Session storage | Signed, HTTP-only cookie (Starlette `SessionMiddleware`). No server-side session table. |
| Cookie flags | `HttpOnly`; `SameSite` from `COOKIE_SAMESITE` (default `Lax`); `Secure` when `COOKIE_SECURE=true` (mandatory in production). |
| Idle timeout | `SESSION_IDLE_TIMEOUT_SECONDS` (default 1 hour) enforced on each request; absolute lifetime `SESSION_MAX_AGE_SECONDS` (default 8 hours). |
| Credential rotation | Sessions store a fingerprint of user id, username, password hash and role. Changing any of them, or disabling the account, invalidates existing sessions on the next request. |
| Logout | `POST /logout` clears the session; only CSRF-validated requests are accepted. |

There is deliberately **no** "remember me" and no password reset by email. An
administrator resets a password from **Users** or with
`python -m app.cli set-password --username …`.

### Failed-login storage

Attempts are recorded in `login_attempts` with the client IP (respecting
`TRUST_PROXY_HEADERS` only when the app is behind a trusted proxy), a coarse
user-agent string and a timestamp. No passwords or tokens are stored or logged.

### Authorisation

- `current_user` loads the live account on every request; `admin_user` rejects
  non-admins with `403`.
- Publishers only see assigned projects, their own submissions and their own
  payments. Another publisher's project or submission returns `404`, not `403`,
  so IDs cannot be probed.
- Legacy operations pages (bulk import, manual checks, schedules, history,
  reports, settings, JSON API, technical crawler) are admin-only.
- Automatic verification results and `flag_reason` are rendered for admins only;
  publishers see `Pending review`, `Approved` or `Needs correction`.
- Approving a submission creates a payout; only admins can mark it paid. Audit
  events record approvals, returns, payout payments, user creation and password
  resets.

---

## 2. CSRF and cross-origin protection

- Every state-changing request must pass `require_csrf` (a FastAPI dependency on
  the POST routes) **or** carry a valid `X-CSRF-Token` header for JSON calls.
- Tokens are generated per session with `secrets.token_urlsafe` and compared with
  `secrets.compare_digest`.
- `CSRFMiddleware` additionally rejects state-changing requests whose `Origin` or
  `Referer` is present and does not match the request `Host`.
- Forms embed the token via a Jinja global; the token is never exposed in a
  cookie readable by JavaScript.
- `SameSite=Lax` provides defence in depth.

`GET` requests must remain side-effect free. Do not add state changes to GET
handlers.

---

## 3. Transport and headers

`SecurityHeadersMiddleware` adds:

| Header | Value |
| --- | --- |
| `Content-Security-Policy` | `default-src 'self'`; scripts/styles from self only; `frame-ancestors 'none'`; `object-src 'none'`; `base-uri 'self'` |
| `X-Content-Type-Options` | `nosniff` |
| `X-Frame-Options` | `DENY` |
| `Referrer-Policy` | `same-origin` |
| `Permissions-Policy` | camera, microphone, geolocation disabled |
| `Strict-Transport-Security` | Production only, 1 year |
| `Cache-Control` | `no-store` on authenticated HTML |

Bootstrap and Chart.js are **vendored locally** under `app/static/vendor/`
specifically so the CSP does not need `unsafe-inline` or third-party CDNs.

In production Caddy terminates TLS with automatic certificates and adds HSTS.
The origin app should not be exposed directly.

---

## 4. SSRF protection (outbound fetches)

All outbound HTTP — status checks and backlink verification — goes through
`app/security.py`.

Controls:

1. **Scheme allow-list** — only `http` and `https`.
2. **Syntax validation** — rejects credentials in URLs, empty hosts, control
   characters and over-long URLs.
3. **DNS resolution before every request** — every resolved address is tested;
   if **any** address is private, loopback, link-local, multicast, reserved,
   CGNAT or metadata, the request is blocked.
4. **Per-redirect revalidation** — redirects are followed manually (not by httpx)
   and each hop's URL is re-resolved and re-validated. A public URL cannot bounce
   you to `127.0.0.1` or `169.254.169.254`.
5. **Peer check** — when the transport exposes the connected socket, the actual
   peer address is checked again after connection (mitigates DNS rebinding).
6. **Host allow-list option** — `SSRF_ALLOWED_HOSTS` permits specific internal
   hosts when `SSRF_ALLOW_PRIVATE_NETWORKS=false`.
7. **Download caps** — response body limited to `HTTP_MAX_DOWNLOAD_BYTES`;
   content types limited to `HTTP_ALLOWED_CONTENT_TYPES`; timeouts and redirect
   limits enforced.
8. **No credential replay** — the fetcher never forwards cookies or auth headers
   from the browser request.

### Escape hatch

`SSRF_ALLOW_PRIVATE_NETWORKS=true` disables private-range blocking. Use it **only**
on a trusted internal network and never on a public deployment. Production
checklists should assert it is `false`.

### Residual risk: DNS rebinding

DNS can change between the validation lookup and the connection. The peer check
closes most of that window but is not a hard guarantee on every platform. If you
need stronger isolation, run workers in a network namespace that cannot reach
your cloud metadata endpoint, and block `169.254.169.254` at the host firewall.

---

## 5. Input handling and uploads

- Uploads are size-capped (`MAX_UPLOAD_BYTES`) and limited to `.xlsx`/`.csv`
  extensions with magic-byte/structural inspection by `openpyxl`/`csv`.
- XLSX archives are rejected when they expand past 200 MB or have an extreme
  compression ratio (zip-bomb guard). The check runs before `openpyxl` parses
  the workbook.
- Imported strings are length-clamped and stored as-is; they are never evaluated.
- URLs are normalised with query strings preserved. Fragments are ignored for
  destination comparison.
- All SQL goes through SQLAlchemy parameters; there is no string-built SQL.
- Jinja2 autoescaping is enabled. The custom `getattr` filter only reads
  attributes and does not mark output safe.
- Imported file names are never used as filesystem paths; uploads get generated
  names inside `UPLOAD_DIR`.

### Spreadsheet formula injection

Exports sanitise any cell starting with `=`, `+`, `-`, `@`, tab or CR by
prefixing an apostrophe, so a malicious imported page title cannot execute in
Excel/Sheets when a report is opened. This is covered by tests.

---

## 6. Secrets and logging

- `.env` is git-ignored; `.env.example` / `.env.production.example` contain
  placeholders only.
- Settings are read once at startup. The password hash is never included in
  templates, API responses or logs.
- The settings page shows configuration **names and safe values**, never secrets.
- Exception handlers log the server-side traceback and return a generic message
  to the browser.
- `python -m app.cli check-config` reports whether required secrets are present
  without printing them.

**Production fail-safe:** the app raises at startup if `SECRET_KEY` is shorter
than 32 characters, the password hash is not Argon2id, `APP_LOGIN_USERNAME` is
empty, `COOKIE_SECURE` is false, the database is SQLite, `REDIS_URL` is missing,
or `JOB_MODE` is not `rq`. It will not silently run in an insecure mode.

---

## 7. Job and scheduler safety

- Job payloads contain only IDs, never URLs or credentials from the browser.
- Workers re-read state from the database; a forged job ID cannot escalate.
- Cancellation is cooperative: the run sets `cancel_requested` and workers stop
  scheduling new fetches, then mark the run cancelled.
- The scheduler runs as a separate process and only enqueues runs for due
  schedules. It does not accept external input.
- Under `JOB_MODE=rq` it holds a short Redis lock (`blc:scheduler:tick-lock`)
  before each tick, so extra scheduler replicas cannot launch the same scan
  twice. Redis errors fall back to the historical single-instance behaviour.
- `inline` mode is development-only and is rejected in production.

---

## 8. Network and deployment hardening

- PostgreSQL and Redis are not published by `docker-compose.yml`; they are only
  on the internal bridge network.
- Caddy publishes 80/443; the app container is not directly reachable.
- `ALLOWED_HOSTS` should list only the real hostname (TrustedHostMiddleware).
  Production startup rejects an empty list or the `*` wildcard.
- Set `TRUST_PROXY_HEADERS=true` only when a trusted reverse proxy is in front.
  Uvicorn itself does not trust forwarded headers; the app parses
  `X-Forwarded-For` only when this flag is on.
- `APP_BASE_URL` must be an `https://` URL in production.
- Firewall: allow 22 from your IP, 80/443 from anywhere. Deny everything else.
- Run containers as the non-root `app` user (the Dockerfile creates one).
- Keep the host, Docker and Python base image patched.

---

## 9. What this app does not protect against

- **A compromised publisher password.** The account can only see its assigned
  projects, its own submissions and its own payments. Disable the account or
  reset the password in **Users**; existing sessions invalidate immediately.
- **A compromised administrator password.** This is full access. Reset it with
  `set-password` or the Users page; every session using the old hash invalidates.
- **Malicious target sites.** The checker parses untrusted HTML. `BeautifulSoup`
  with `lxml` is used for parsing only; no HTML is rendered in a browser. Still,
  treat crawled content as hostile and keep dependencies patched.
- **Denial of service.** Login throttling and in-app per-client rate limits cover
  the common abuse paths, but there is no WAF or L7 DDoS protection. Keep Caddy
  or Cloudflare rate limits in front of a public deployment, and monitor `429`
  volume.
- **Data exfiltration by an administrator.** Admins can export all submissions
  and payments by design. Publishers can export only their own rows.
- **JavaScript-rendered links.** Verification is server-side HTML only; a link
  injected by client-side JS is reported as missing/inconclusive.
- **Bot-protected sites.** 401/403/429 are classified as access-restricted, not
  broken, to avoid false positives.
- **Audit trail.** Key actions (approval, return, payout paid, account changes)
  are recorded, but not every page view or field edit.

---

## 10. Hardening checklist

- [ ] `APP_ENV=production`, `COOKIE_SECURE=true`, `JOB_MODE=rq`.
- [ ] `SECRET_KEY` ≥ 32 chars, unique, stored in a password manager.
- [ ] First administrator bootstrapped with a unique 12+ character password; environment hash then treated as a seed only.
- [ ] Additional accounts created individually; publishers have no admin rights.
- [ ] `ALLOWED_HOSTS` restricted to the real hostname.
- [ ] `SSRF_ALLOW_PRIVATE_NETWORKS=false`.
- [ ] TLS via Caddy; HTTP redirects to HTTPS; HSTS enabled.
- [ ] Only 22/80/443 reachable from the internet.
- [ ] `.env` permissions `600`, owned by the deploy user.
- [ ] Backups encrypted off-host and restore tested.
- [ ] Dependency updates and container rebuilds scheduled monthly.
- [ ] Monitor `/healthz`, disk usage, failed logins and queue depth.

---

## 11. Reporting a vulnerability

This is a private internal tool. Report issues to the team member who owns the
deployment. Do not open public issues containing target URLs, credentials or
exported client data.
