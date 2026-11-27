# Deployment guide

This guide covers a single-host Docker Compose deployment (web + worker +
scheduler + PostgreSQL + Redis + Caddy). The same image can be deployed to any
container platform that provides PostgreSQL and Redis.

> No public deployment has been performed from this working copy. The steps below
> must be executed on your own server and domain.

---

## 1. Prerequisites

- A Linux VPS with **2 vCPU / 4 GB RAM** minimum (4 vCPU / 8 GB recommended).
- Docker Engine 24+ and Docker Compose v2.
- A domain (or subdomain) whose DNS `A`/`AAAA` record points at the server.
- Inbound TCP **80** and **443** open. Keep **22** restricted to your IP.
- Outbound HTTPS allowed: the checker must reach target sites.

The stack binds PostgreSQL and Redis only to the internal Compose network; only
Caddy publishes ports.

---

## 2. Configure secrets

```bash
cp .env.production.example .env
```

Edit `.env` and set at least:

```dotenv
APP_ENV=production
APP_DOMAIN=backlinks.example.com
ACME_EMAIL=ops@example.com
APP_BASE_URL=https://backlinks.example.com
ALLOWED_HOSTS=backlinks.example.com
TRUST_PROXY_HEADERS=true

SECRET_KEY=<64 random characters>
APP_LOGIN_USERNAME=team
APP_LOGIN_PASSWORD_HASH=<argon2id hash>

POSTGRES_DB=backlinks
POSTGRES_USER=blc
POSTGRES_PASSWORD=<long random password>
DATABASE_URL=postgresql+psycopg://blc:<same password>@db:5432/backlinks

JOB_MODE=rq
REDIS_URL=redis://redis:6379/0
COOKIE_SECURE=true

# Per-client throttling (optional; these are the defaults)
RATE_LIMIT_ENABLED=true
RATE_LIMIT_WINDOW_SECONDS=60
RATE_LIMIT_GENERAL=240
RATE_LIMIT_SEARCH=60
RATE_LIMIT_EXPORTS=30
RATE_LIMIT_START_RUN=10
```

Generate the two secrets locally:

```powershell
.\.venv\Scripts\python.exe -m app.cli generate-secret
.\.venv\Scripts\python.exe -m app.cli hash-password
```

Production startup **refuses to run** if any of these are true:

- `SECRET_KEY` is shorter than 32 characters.
- `APP_LOGIN_PASSWORD_HASH` is not an Argon2id hash.
- `DATABASE_URL` points at SQLite.
- `REDIS_URL` is empty or `JOB_MODE` is not `rq`.
- `COOKIE_SECURE` is false.
- `ALLOWED_HOSTS` is empty or contains the `*` wildcard.
- `APP_BASE_URL` is not an `https://` URL.

The check runs before the server binds a port, so a bad `.env` shows up as a
container that exits immediately with a clear message.

`docker-compose.yml` requires `POSTGRES_PASSWORD` and `APP_DOMAIN`; Compose will
fail early if they are unset.

---

## 3. Start the stack

```powershell
.\scripts\docker-up.ps1 -Build
# or
docker compose build
docker compose up -d
docker compose ps
docker compose logs -f web
```

What starts:

| Service | Purpose |
| --- | --- |
| `db` | PostgreSQL 16 with persistent volume |
| `redis` | Redis 7 with AOF persistence |
| `migrate` | Runs `alembic upgrade head` once, then exits |
| `web` | Uvicorn, 2 workers, behind Caddy |
| `worker` | RQ worker consuming the `backlinks` queue |
| `scheduler` | Polls due schedules and enqueues runs |
| `caddy` | Automatic HTTPS, HSTS, reverse proxy |

Verify:

```bash
curl -fsS https://backlinks.example.com/healthz
# {"status":"ok"}
```

Then open `https://backlinks.example.com/login` and sign in with the bootstrap
administrator username/password. The environment credential creates that first
admin only. Create publishers afterwards in **Users → New user**, or:

```bash
docker compose exec web python -m app.cli create-user --username publisher --display-name "Publisher"
```

Then assign each publisher their projects and set a rate per link on the project
edit page.

---

## 4. Hosting options and approximate costs

Prices below are indicative list prices gathered in October 2026. Verify current
pricing, VAT and region before purchasing. Hetzner's cost-optimized CX line is not
offered in every location or account and has sold out before — check availability
in the console before planning around it.

| Option | Typical spec | Approx. cost | Notes |
| --- | --- | --- | --- |
| Hetzner Cloud CX23 | 2 vCPU, 4 GB, 40 GB NVMe, 20 TB traffic (EU) | ~€5.99/mo incl. IPv4 | Best value for a single-team deployment; run Compose on one host. Subject to availability and VAT. |
| Hetzner Cloud CX33 | 4 vCPU, 8 GB, 80 GB NVMe, 20 TB traffic | ~€8.99/mo incl. IPv4 | Comfortable for larger crawls and several workers. Subject to availability and VAT. |
| DigitalOcean Basic | 2 GB / 1 vCPU, 50 GB, 2 TB transfer | $12/mo | Simpler UI, global regions. |
| DigitalOcean Basic | 4 GB / 2 vCPU, 80 GB, 4 TB transfer | $24/mo | Recommended DigitalOcean size. |
| Managed PaaS (Render/Railway/Fly) | Web + worker + PostgreSQL + Redis | ~$25–$100+/mo | Less ops work; confirm background-worker and Redis support. |
| Domain | `.com` | ~$10–$20/year | Included in DNS setup. |
| Backups | Provider snapshots or object storage | ~20–30% of compute | Prefer off-host backups. |

**Traffic:** scans are outbound HTTP. A check typically transfers a few KB because
bodies are not downloaded for status checks; backlink verification downloads source
HTML up to 5 MB. A 500-row backlink sheet with a 1 s per-host delay takes roughly
8–15 minutes.

**Scale-up path:** increase `HTTP_MAX_CONCURRENCY` modestly, then add worker
containers (`docker compose up -d --scale worker=2`). PostgreSQL and Redis remain
single instances in this Compose file; move to managed services when you outgrow
one host.

---

## 5. Backups

Database (compressed dump copied out of the container):

```powershell
.\scripts\backup-db.ps1
```

Schedule it with Task Scheduler or cron. Keep at least 7 daily and 4 weekly copies
off the host. Uploads/exports live in the `app_data` volume; they are reproducible
from the database except for pending import files, so back up the database first.

Restore:

```bash
gunzip -c backlinks-YYYYMMDD-HHMMSS.sql.gz | \
  docker compose exec -T db psql -U blc -d backlinks
```

Test a restore on a staging stack before relying on it.

---

## 6. Updates

```bash
git pull
docker compose build
docker compose up -d
```

The one-shot `migrate` service applies new Alembic revisions before `web`,
`worker` and `scheduler` start. To run migrations manually:

```bash
docker compose run --rm migrate alembic upgrade head
```

---

## 7. Operations

```bash
docker compose ps
docker compose logs -f web worker scheduler
docker compose restart worker
docker compose up -d --scale worker=2
```

Useful checks:

- `/healthz` — minimal readiness probe. `200 {"status":"ok"}` means the app can
  reach the database; `503 {"status":"degraded"}` means it cannot. The payload
  deliberately omits the environment and version.
- Settings page — effective configuration, data volumes and DB status.
- RQ queue length: `docker compose exec redis redis-cli LLEN rq:queue:backlinks`.
- Rate-limit counters (only when Redis is configured): keys matching
  `blc:ratelimit:*` in `redis-cli --scan`.

### Hardening notes

- The container runs plain `uvicorn` with no `--proxy-headers` and no wildcard
  forwarded-IP trust. The app reads `X-Forwarded-For` itself only when
  `TRUST_PROXY_HEADERS=true`, so a direct connection cannot spoof its client IP.
  Keep port 8000 unpublished and let Caddy set the header.
- `/healthz` is exempt from rate limiting so probes never trip the throttle.
- Per-client throttling is enforced in-app for search autocomplete, exports, run
  starts and a general ceiling. With `JOB_MODE=rq` it uses Redis, so all workers
  share the same counters; otherwise each process keeps its own window.
- XLSX imports are rejected when the archive expands beyond 200 MB or has an
  extreme compression ratio, which blocks zip-bomb uploads.
- The scheduler takes a Redis lock (`blc:scheduler:tick-lock`) before each tick,
  so running two `scheduler` containers never launches the same scan twice.
- PostgreSQL search expands plurals, synonyms and related words using `ILIKE`.
  Typo similarity is available on SQLite only; install `pg_trgm` and extend
  `app/search.py` if you need fuzzy matching in production.

### Firewall

Allow only 22 (your IP), 80 and 443. Do not publish 5432 or 6379. The Compose
network is internal, but host firewalls are still recommended.

### Timezone and clock

Schedules use IANA timezones from the UI and run in the scheduler process. Keep
the host clock synchronised (systemd-timesyncd or chrony).

---

## 8. Common errors and mistakes

### Startup and configuration

| Symptom | Likely cause | Fix |
| --- | --- | --- |
| `Invalid production configuration` then exit | One of the production guards failed | The message names the variable. Compare `.env` with `.env.production.example`. |
| `SECRET_KEY is required` / too short | Empty, placeholder or < 32 chars | `python -m app.cli generate-secret`, paste the whole value. |
| `Argon2id` hash error | Password hash is bcrypt, plain text or wrapped in quotes | Run `python -m app.cli hash-password`. In `.env`, wrap the `$argon2id$...` value in single quotes or escape `$` — Compose expands `$`. |
| `ALLOWED_HOSTS must list your real domain(s)` | Left as `*` or empty | Set `ALLOWED_HOSTS=backlinks.example.com` (no scheme, no port, comma-separated for more). |
| `APP_BASE_URL must be an https:// URL` | Still `http://` or localhost | Use the public HTTPS URL, e.g. `APP_BASE_URL=https://backlinks.example.com`. |
| `SQLite is not supported` | Copied the dev `DATABASE_URL` | Point at `postgresql+psycopg://...@db:5432/backlinks`. |
| `REDIS_URL is required` / `JOB_MODE` error | Dev `sync`/`inline` left in `.env` | `JOB_MODE=rq` and `REDIS_URL=redis://redis:6379/0`. |
| Caddy cannot get a certificate | DNS not pointing at the server, or 80/443 blocked | Check `dig +short backlinks.example.com`, then the provider firewall and `docker compose logs caddy`. Use staging ACME while testing to avoid rate limits. |
| `.env` values with `$`, spaces or `#` are mangled | Compose variable interpolation and inline comments | Quote values; escape literal `$` as `$$`; never put comments on the same line as a value. |

### Requests and sessions

| Symptom | Likely cause | Fix |
| --- | --- | --- |
| 502/504 from Caddy | `web` is down, still starting, or cannot reach the database | `docker compose ps`, `docker compose logs web db`, then `curl -v http://127.0.0.1:8000/healthz` inside the host. |
| `400 Bad Request` / `Invalid host header` | Accessing by IP or another hostname | Add the exact hostname to `ALLOWED_HOSTS`; remove `www`/apex mismatches. |
| Login works, then every page logs out | Cookies dropped: HTTP with `COOKIE_SECURE=true`, or proxy not forwarding cookies | Terminate TLS at Caddy, keep `COOKIE_SECURE=true`, do not strip `Cookie`/`Set-Cookie`. |
| `403` on every form post | CSRF token missing/expired, or session cookie not sent | Reload the page so the token is fresh; check that `SESSION_COOKIE_NAME` is not clobbered by another app on the same domain. |
| Immediate `429 Too many requests` | In-app throttle; often a shared proxy IP or a polling loop | Wait `Retry-After` seconds. Behind a proxy set `TRUST_PROXY_HEADERS=true` so clients are not all seen as the proxy IP. Tune `RATE_LIMIT_*` only if legitimate. |
| Everyone shares one rate-limit bucket | `TRUST_PROXY_HEADERS=false` behind Caddy | Enable it **only** when Caddy is the sole entry point and port 8000 is not published. |
| Random `429` on API calls | Client polls faster than the general limit | Poll at most once every 2–3 seconds; the UI already backs off. |

### Jobs, schedules and crawls

| Symptom | Likely cause | Fix |
| --- | --- | --- |
| Runs stay `pending` | No worker, wrong queue, or Redis unreachable | `docker compose logs worker`; `redis-cli LLEN rq:queue:backlinks`; confirm `REDIS_URL`. |
| `worker` restarts in a loop | Database not migrated or unreachable | `docker compose logs migrate`; run `docker compose run --rm migrate alembic upgrade head`. |
| Schedules never fire | Scheduler container down, clock skewed, or `next_run_at` in the past with no lock | Check `scheduler` logs; ensure only the scheduler process sets `next_run_at`; sync the host clock. |
| Duplicate scans after scaling | Two schedulers running without Redis | The tick lock prevents this when Redis is configured — never run `JOB_MODE=inline` in production. |
| Checks return 403/429 everywhere | Target bot protection | Lower `HTTP_MAX_CONCURRENCY`, raise the per-host delay, set a descriptive `USER_AGENT`, and treat 401/403/429 as access-restricted rather than broken. |
| Crawl finds nothing | Wrong start URL, robots.txt blocking, or JS-only navigation | Use the site's canonical home URL; confirm `robots.txt`; the crawler does not execute JavaScript. |
| Exports are empty or 404 | The run id belongs to a backlink run rather than a crawl, or the run was deleted | Open the run from **Site crawler → Run history** and export from there. |
| Import rejected as duplicate | The file checksum was already committed | Review the existing batch, then use the explicit re-import option. |
| Import rejected as “expands to more than 200 MB” | XLSX is a zip bomb or contains huge embedded objects | Re-save as CSV or split the workbook; do not disable the guard. |

### Data and storage

| Symptom | Likely cause | Fix |
| --- | --- | --- |
| Uploads vanish after redeploy | `app_data` volume not mounted or removed | Keep the named volume; `docker compose down` (without `-v`) preserves it. |
| Disk fills up | Old exports/uploads and database WAL | Prune `app_data` exports, run backups off-host, monitor disk; never delete the Postgres volume. |
| Restore fails with role/permission errors | Dumping as a different user than the target | Restore into the same `POSTGRES_USER`/database pair, or create the role first. |
| Search misses typos on PostgreSQL | `pg_trgm` not installed | Expected: PostgreSQL uses plural/synonym/`ILIKE` expansion. Install `pg_trgm` and extend `app/search.py` for fuzzy matching. |


---

## 9. Production checklist

- [ ] Domain DNS points at the server.
- [ ] `.env` created from `.env.production.example`; `chmod 600 .env`.
- [ ] `SECRET_KEY`, Argon2id hash and database password are unique and stored in a password manager.
- [ ] `APP_ENV=production`, `COOKIE_SECURE=true`, `JOB_MODE=rq`, `REDIS_URL` set.
- [ ] `ALLOWED_HOSTS` contains only the real hostname.
- [ ] `APP_BASE_URL` is the public `https://` URL.
- [ ] `TRUST_PROXY_HEADERS=true` only if Caddy is the sole entry point.
- [ ] `SSRF_ALLOW_PRIVATE_NETWORKS=false`.
- [ ] `docker compose up -d` healthy; `/healthz` returns `{"status":"ok"}`.
- [ ] Login works; logout works; failed logins are throttled.
- [ ] Rapid refreshes eventually return `429` with `Retry-After`.
- [ ] The bootstrap admin can create a publisher, assign a project and set a rate.
- [ ] A small backlink submission uploads, verifies and appears in the review queue.
- [ ] Admin approval creates a payout; marking it paid updates the publisher balance.
- [ ] `.\scripts\backup-db.ps1` produces a restorable dump.
- [ ] Off-host backups scheduled and a restore tested.
- [ ] Firewall allows only 22/80/443.
- [ ] Monitoring/alerts on `/healthz`, disk space and container restarts.

---

## 10. What is not included

- No public deployment, DNS or TLS certificate has been created from this
  working copy.
- No SMTP/email alerts.
- No multi-user accounts, roles or SSO.
- No headless browser: JavaScript-only backlinks cannot be verified.
- No managed PostgreSQL/Redis provisioning; Compose runs them on the same host.
