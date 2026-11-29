# NSE Index Screener — Production Web App on AWS (Design)

**Date:** 2026-11-29
**Status:** Approved in brainstorming, pending spec review

## 1. Goal

Turn the current FastAPI prototype (`web/server.py`, deployed on Render) into a secure, production web app on an
AWS subdomain of an existing domain:

- **Viewers (public, 500–700 concurrent):** see live index returns for 130 indices during the trading day.
- **Admin (1–3 people, non-technical):** logs in once per morning, connects Zerodha with one click, and can view the
  3 largest ETFs and 3 largest index funds (with ₹ AUM) for each index. Admin uploads the monthly AUM sheet.

Success criteria:

1. Admin's daily routine is: open `/admin` → sign in → "Connect Zerodha" → Zerodha ID/password/TOTP → back on
   `/admin` showing "Connected". No copy-pasting.
2. A server restart or redeploy during the day reconnects the live feed automatically (no admin action).
3. 1,000 simultaneous WebSocket viewers on one `t4g.small` with p95 update delay < 1 s.
4. No unauthenticated path can change the Kite session or see fund/AUM data.
5. Fund data comes from the admin-uploaded `ETF_Index_Shortlist.xlsx` (tab "Index Returns").

## 2. Current state (what we keep / fix)

Keep:
- `screener/core` (universe, returns maths, `BarStore` SQLite, `KiteClient`, `LiveFeed`, AMFI client,
  `ScreenerService`). It is shared with the desktop app and stays unchanged.
- The single shared Kite feed fanned out to all browsers over WebSockets (Kite caps connections per API key).
- The auto-connect-on-redirect idea from commits `b5edce8`, `6b09c3d`, `e317267`.

Fix:
- `/api/auth/connect` is unauthenticated — anyone can replace the Kite session.
- CORS `allow_origins=["*"]`.
- Token cache and `screener.db` live on ephemeral container disk.
- Fund names are sent to every visitor; must become admin-only.
- Tailwind Play CDN (`cdn.tailwindcss.com`) is not for production.
- `requirements.txt` pulls PySide6/PyInstaller into the server image.
- `web/server.py` keeps all state in module globals.

Verified facts: the "Index Returns" sheet has 130 index rows (header on row 4, data from row 5) and every
`Index` value matches a `display_name` in `screener/core/universe.json`. Categories: Broad Market, Sector,
Thematic, Strategy / Factor, Debt.

## 3. Architecture

```
 Viewers (≤1,000)                Admin
     │ HTTPS/WSS                   │
     ▼                             ▼
┌──────────── EC2 t4g.small, ap-south-1, Elastic IP ───────────┐
│ Caddy: TLS (Let's Encrypt), HSTS/CSP headers, gzip,          │
│        rate limit on POST /api/admin/login                   │
│   │                                                          │
│ FastAPI app (1 uvicorn process, non-root, read-only rootfs)  │
│   ├─ routes_public : GET /, /api/rows, /api/status, /healthz, │
│   │                  WS /ws                                  │
│   ├─ routes_admin  : /admin, login/logout, kite start/       │
│   │                  callback, funds, upload, audit          │
│   ├─ KiteSession   : token lifecycle + the one LiveFeed      │
│   ├─ Broadcaster   : coalesced 1 Hz snapshot to all sockets  │
│   ├─ FundsStore    : parsed AUM sheet                        │
│   └─ Jobs          : AMFI refresh 08:00, alerts, cleanup     │
│   │                                                          │
│ /data (EBS gp3 20 GB, encrypted, daily snapshots ×7)         │
│   screener.db  (existing bars store)                         │
│   app.db       (admins, sessions, kite_token, funds, audit)  │
└──────────────────────────────────────────────────────────────┘
```

Single process by design: exactly one Kite LiveFeed may exist. Horizontal scaling later = move Broadcaster to
Redis pub/sub and run the feed as a separate worker; module boundaries below make that a contained change.

### 3.1 Modules

| Module | Responsibility | Depends on |
|---|---|---|
| `web/settings.py` | Frozen `Settings` dataclass loaded from env: `KITE_API_KEY`, `KITE_API_SECRET`, `KITE_ALLOWED_USER_IDS` (comma list), `SESSION_SECRET`, `TOKEN_ENC_KEY` (Fernet), `DATA_DIR` (default `/data`), `PUBLIC_ORIGIN` (e.g. `https://indices.example.com`), `ALERT_SNS_TOPIC_ARN` (optional), `ENV` (`prod`/`dev`). Fails fast at boot if a required value is missing in prod. | — |
| `web/db.py` | Opens `app.db` (SQLite, WAL), creates tables, tiny helpers. | settings |
| `web/auth.py` | Admin users (scrypt hashes), login with lockout, server-side sessions, CSRF tokens, `require_admin` FastAPI dependency. | db |
| `web/kite_session.py` | `KiteSessionManager`: issue/verify OAuth `state`, exchange request token, check user ID, encrypt+persist token, restore on boot, expiry at 06:00 IST, start/stop `LiveFeed`, expose status. | settings, db, `screener.core.kite_client`, `ScreenerService`, Broadcaster |
| `web/broadcaster.py` | `Broadcaster`: registry of sockets, per-client bounded queue (size 8), coalesces changed row IDs and flushes once per second; drops clients whose queue is full. Holds the latest public snapshot used by `/api/rows`. | — |
| `web/funds.py` | `parse_sheet(bytes) -> FundSnapshot` (validation), `FundsStore` (save/load current + previous version, rollback). | db, universe |
| `web/jobs.py` | asyncio background loops: AMFI refresh 08:00 IST, close capture after 15:30, session cleanup, alerts. | all above |
| `web/alerts.py` | `notify(subject, body)` via SNS if configured, else log. De-duplicated per event per day. | settings |
| `web/routes_public.py` / `web/routes_admin.py` | Thin HTTP/WS handlers. | all above |
| `web/app.py` | `create_app(settings)` factory: wiring, middleware, lifespan. `web/server.py` becomes `app = create_app(Settings.from_env())` so `uvicorn web.server:app` still works. | all |
| `web/manage.py` | CLI: `create-admin`, `reset-password`, `list-admins`, `gen-keys`. | auth, db |

### 3.2 Data model (`app.db`)

```
admins(id, username UNIQUE, pw_hash, failed_count, locked_until, created_at)
sessions(id TEXT PK (random 32B urlsafe), admin_id, csrf TEXT, created_at, last_seen, ip, user_agent)
kite_state(state TEXT PK, admin_id, created_at)                 -- OAuth state, 10 min TTL, single use
kite_token(id=1 PK, enc_token BLOB, kite_user_id, trading_day DATE, created_at)
fund_snapshots(id, as_of TEXT, uploaded_by, uploaded_at, payload_json, is_current BOOL)
audit_log(id, ts, actor, ip, event, detail)
```

`fund_snapshots.payload_json` shape:
```json
{"as_of": "31 Oct 2026",
 "indices": {"<universe id>": {
    "etfs":        [{"rank": 1, "name": "SBI Nifty 50 ETF", "aum_cr": 203017}],
    "index_funds": [{"rank": 1, "name": "UTI Nifty 50 Index Fund", "aum_cr": 28985}],
    "proxy_note":  "Proxy: SBI Nifty 10yr Benchmark G-Sec ETF NAV" }}}
```
Only the current and one previous snapshot are kept.

## 4. Security

### 4.1 Admin authentication
- Accounts created only via `python -m web.manage create-admin <user>` (prompts twice; min 12 chars). No sign-up.
- Password hash: `hashlib.scrypt` (n=2^14, r=8, p=1, 16-byte salt), constant-time compare.
- Lockout: 5 consecutive failures → locked 15 min. Generic error message ("Invalid username or password").
  Caddy additionally rate-limits `POST /api/admin/login` to 10/min per IP.
- Session cookie `__Host-sid`: `HttpOnly; Secure; SameSite=Lax; Path=/`. (`Lax`, not `Strict`: with `Strict` the
  browser drops the cookie on the redirect chain coming back from kite.zerodha.com, so the admin would land on
  `/admin` looking logged out. CSRF protection comes from the header token below, which `Lax` does not weaken.) Absolute lifetime 12 h, idle 2 h.
  Logout deletes the server row. Session ID rotated on login.
- CSRF: every admin `POST/PUT/DELETE` must send header `X-CSRF-Token` equal to the session's `csrf`
  (fetched from `GET /api/admin/me`). Mismatch → 403.

### 4.2 Zerodha connect flow
1. `POST /api/admin/kite/start` (admin + CSRF) → creates `kite_state`, returns
   `https://kite.zerodha.com/connect/login?api_key=…&v=3&redirect_params=<urlencoded "state=<state>">`.
   Front-end sets `window.location` to it (same tab).
2. Kite redirect URL (developer console) = `https://<sub>.<domain>/admin/kite/callback`.
3. `GET /admin/kite/callback?request_token=…&status=success&state=…`:
   - requires a valid admin session (the `Lax` cookie is sent on this top-level GET) **and** a `state` that is
     single-use, ≤10 min old and bound to that same `admin_id`; otherwise nothing is exchanged;
   - deletes the state row (single use), calls `generate_session`, rejects if `user_id ∉ KITE_ALLOWED_USER_IDS`
     (token discarded, audit `kite_connect_rejected`);
   - validates with `KiteClient.validate()`, encrypts and stores the token, starts the feed;
   - redirects (303) to `/admin?kite=connected` or `/admin?kite=error&reason=<code>`.
4. Status `error` / missing state / expired state → redirect with a human-readable reason; nothing stored.

A manual "paste token" fallback remains on `/admin` (admin + CSRF), same validation + allowlist checks.

### 4.3 Token at rest
- Fernet-encrypted with `TOKEN_ENC_KEY`; never returned by any API, never logged (log filter redacts
  32-char alnum strings after `access_token`/`request_token`).
- `trading_day` = the IST date of the 06:00 IST boundary it belongs to; restored on boot only if still the same
  trading day, then validated with Kite before starting the feed. 403 from Kite at any time → row deleted.

### 4.4 Hardening
- CORS: no CORS middleware (same origin only). WebSocket handshake rejects `Origin` ≠ `PUBLIC_ORIGIN` in prod.
- Caddy headers: `Strict-Transport-Security: max-age=31536000`, `Content-Security-Policy: default-src 'self';
  connect-src 'self' wss://<host>; img-src 'self' data:; style-src 'self'; script-src 'self'; frame-ancestors 'none'`,
  `X-Content-Type-Options: nosniff`, `Referrer-Policy: strict-origin-when-cross-origin`.
  Inline scripts/styles are removed from the HTML so CSP needs no `unsafe-inline`.
- FastAPI `docs_url`, `redoc_url`, `openapi_url` = None in prod. `/admin` responses send `X-Robots-Tag: noindex`.
- Container: non-root UID 10001, `read_only: true`, writable `/data` and `/tmp` only, `no-new-privileges`,
  all capabilities dropped.
- EC2: security group 80/443 only; no SSH (Session Manager); `unattended-upgrades` on; IMDSv2 required.
- Secrets in `/opt/indices/.env` (root:root 600), loaded by Compose; never in git or the image.
- Upload: ≤5 MB, `.xlsx` only (checked by zip signature, not extension), parsed with `openpyxl`
  (`read_only=True, data_only=True`), no macros executed.
- Audit events: `login_ok`, `login_fail`, `logout`, `kite_connect_ok`, `kite_connect_rejected`,
  `kite_token_expired`, `funds_upload`, `funds_rollback`.

## 5. Behaviour

### 5.1 Public page `/`
- Same returns table as today: tabs, search, sort, live updates, light/dark theme.
- `/api/rows` and WS payloads contain **no** `etfs` / `index_funds` fields.
- No admin button.
- Status banner when not live: "Live prices resume after the daily login" (showing last close values).
- WebSocket reconnect: exponential back-off 1 s → 30 s with ±30 % jitter.

### 5.2 Broadcasting
- Kite ticks → `ScreenerService.apply_quotes` → changed IDs added to a pending set.
- Every 1 s, if the pending set is non-empty: build the changed rows once, update the snapshot, enqueue one
  `{"type":"quotes","rows":[…],"updated_at":…}` message per client. Status changes are sent immediately.
- Each client has a sender task reading its queue (maxsize 8). If full → close that socket (code 1013); the
  browser reconnects and re-fetches `/api/rows`.
- `GET /api/rows` returns the cached snapshot (rebuilt on flush and after backfill), never recomputed per request.

### 5.3 Admin page `/admin`
- Sign-in form when no session.
- **Status card:** Zerodha (Connected as AB1234 · valid until 06:00 IST / Not connected today), feed state,
  last tick time, viewers online, AUM data "as of".
- **Connect Zerodha** button (primary when not connected) + collapsed "Paste token instead" fallback.
- **Returns table** (same component as public).
- **Side panel (funds):** click a row → fixed overlay on the right (420 px; full-screen under 640 px).
  Contents: index name, category, a 3-number returns line (1D/1Y/5Y, updated in place from the snapshot),
  "Largest ETFs" and "Largest Index Funds" lists (rank, name, ₹ AUM cr), "AUM ₹ cr · as of …", proxy note if any,
  empty-state text "No ETF with AUM ≥ ₹10 cr tracks this index". Bound to index ID, not row position.
  Built once on open from fund data fetched once per page load (`GET /api/admin/funds`). Closes on ✕, Esc,
  backdrop click; focus moves into the panel and back to the row on close. The table never reflows.
- **AUM upload:** choose file → `POST /api/admin/funds/preview` returns summary (indices, fund count, as-of,
  differences vs current) → **Confirm** → `POST /api/admin/funds/commit`. "Roll back to previous" button.
- **Activity:** last 50 audit rows.

### 5.4 Sheet parsing rules (`web/funds.py`)
- Sheet named `Index Returns`; locate the header row by finding the row whose cells include `Category`,
  `Index`, `Largest ETFs (AUM)`, `Largest Index Funds (AUM)`, `Data as of` (not by fixed row number).
- Each fund cell: `—` or empty → empty list; else lines matching `^(\d+)\.\s+(.+?)\s+\(₹([\d,]+(?:\.\d+)?)\s*cr\)$`.
  Any non-matching non-empty line → error with row number.
- `Index` must match a universe `display_name` → stored under its universe `id`. Unknown → error. Duplicate → error.
- `Data as of`: first line = as-of date; a second line starting `Proxy:` → `proxy_note`.
- Snapshot `as_of` = the most common first-line date. Missing universe indices → warning (allowed), shown in preview.
- All errors are collected (up to 50) and returned together; nothing is saved unless there are zero errors.
- Initial data: the repo's `data/ETF_Index_Shortlist.xlsx` is loaded on first boot if `fund_snapshots` is empty.

### 5.5 Background jobs (IST)
- 08:00 daily: AMFI NAV refresh (existing `service.refresh_amfi`).
- On connect: Kite history backfill in a thread (existing behaviour), then snapshot rebuild + broadcast.
- Every minute after 15:30 while connected: `service.capture_closes`.
- 09:20 on weekdays: if not connected → alert "Zerodha not connected yet today".
- Market hours (09:15–15:30): feed not `live` for > 10 min → alert (once per incident).
- Hourly: delete expired sessions and `kite_state` rows.
- Every job catches and logs its own exceptions; one failing job never stops the others.
- NSE holidays: no holiday calendar (YAGNI); weekday alerts may fire on holidays, which is acceptable.

### 5.6 Failure handling

| Situation | Viewers see | System does |
|---|---|---|
| Not logged in today | Last closes + banner | 09:20 alert |
| Kite 403 mid-day | Banner | Delete token, status red, alert |
| Kite WS drop | "Reconnecting…" badge | `LiveFeed` retry; alert after 10 min |
| Backfill partial failure | Last stored date in tooltip | Log; retry on next connect |
| AMFI failure | Previous NAV date | Log; retry next day |
| App crash | Brief reconnect | Docker `restart: unless-stopped`; token restored |
| Bad upload | Error list; old data kept | No write |
| Slow viewer | Their page reconnects | Queue dropped |

API errors return `{"detail": "<human message>"}`; never stack traces. Unhandled exceptions → 500 with a
generic message and a logged traceback with request ID.

## 6. Front-end build
- Files: `web/static/index.html`, `admin.html`, `app.js` (shared table, WS client, theme), `admin.js`
  (auth, status, side panel, upload), `input.css` → built `app.css`. No inline `<script>`/`<style>`.
- Tailwind standalone CLI (pinned version) runs in the Docker build stage with `--minify`.
- Static files are served with `Cache-Control: no-cache` + ETag (browser revalidates, gets 304 when unchanged),
  so a deploy is picked up immediately with no file-name hashing step.
- No JS framework. Vanilla JS modules (`<script type="module">`).

## 7. Deployment

### 7.1 Files
- `Dockerfile` (multi-stage: `tailwind` stage → `python:3.12-slim` runtime, `requirements-web.txt`,
  user 10001, `HEALTHCHECK` on `/healthz`).
- `requirements-web.txt` (fastapi, uvicorn[standard], websockets, kiteconnect, pandas, requests, openpyxl,
  cryptography, python-multipart). `requirements.txt` keeps desktop deps.
- `deploy/docker-compose.yml` (services `app`, `caddy`; volumes `/data`, `caddy_data`).
- `deploy/Caddyfile`.
- `deploy/RUNBOOK.md`: AWS one-time setup, DNS check ("which provider hosts my DNS": `dig NS <domain>`),
  A record, first admin creation, Kite redirect URL, backups/restore, rollback.
- `.github/workflows/deploy.yml`: test → build arm64 image → push to ECR (`:sha` and `:latest`) → SSM
  `send-command` running `docker compose pull && docker compose up -d` → poll `/healthz`. AWS auth via GitHub
  OIDC role (no stored keys).
- `render.yaml`, `Procfile` left in place until cut-over, then removed.

### 7.2 AWS resources (ap-south-1)
EC2 `t4g.small` Ubuntu 24.04 ARM, 20 GB gp3 encrypted, Elastic IP, IAM instance role (ECR read,
SSM managed instance, CloudWatch agent, SNS publish), security group 80/443, DLM daily snapshot keep 7,
ECR repo, SNS topic with admin email, CloudWatch alarms (CPU > 80 % 10 min, disk > 80 %, status check failed).
External uptime monitor on `/healthz`. Estimated $12–18/month.

## 8. Testing
- **Unit:** auth (hash, lockout, session expiry, CSRF), kite_session (state single-use/expiry, allowlist reject,
  encryption round-trip, 06:00 IST expiry, restore on boot) with a fake Kite, broadcaster (coalescing, slow-client
  drop), funds parser (real sheet → 130 indices; broken copies: missing column, unknown index, bad AUM line,
  duplicate index), settings (prod fails fast on missing secrets).
- **API:** every `/api/admin/*` → 401 without session, 403 without CSRF; `/api/rows` has no fund fields;
  WS rejects foreign Origin in prod; callback with bad/expired/reused state stores nothing.
- **Load:** `tools/ws_load.py` opens 1,000 WS clients against the local Docker image with a fake feed ticking all
  130 indices every 250 ms; pass = p95 delay < 1 s, RSS < 600 MB, CPU < 70 %.
- **Browser:** Playwright smoke at 1280 px and 390 px: public page loads, sorts; admin logs in, opens panel,
  sorts and searches while panel is open (panel unchanged), closes with Esc; zero console errors.
- **CI:** unit + API tests gate every deploy. Existing tests keep passing.

## 9. Changes made while planning (simplifications)
1. **No Tailwind build.** One hand-written `web/static/app.css`; no CSS build step or binary download.
2. **No `SESSION_SECRET`.** Session IDs are random server-side rows, so nothing needs signing.
3. **Login rate limit lives in the app** (10 attempts/min/IP), because stock Caddy has no rate limiter.
   Caddy still caps request bodies at 6 MB.
4. **Quotes messages carry `ts`** (epoch seconds) so the load test can measure delay.

## 10. Out of scope
Multiple servers / Redis, viewer accounts, email password reset, automated AUM scraping, NSE holiday calendar,
Secrets Manager, CloudFront.
