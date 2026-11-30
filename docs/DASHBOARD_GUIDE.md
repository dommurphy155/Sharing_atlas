# Dashboard Guide

This guide covers the first setup token, login/session lifecycle, dashboard pages, and health probes. It is derived from the dashboard API routes, frontend pages, and CLI commands.

## First setup token

On a fresh dashboard database, no administrator exists. The setup token creates the first admin account.

```sh
./atlas/bin/atlas dashboard setup-token
```

The command prints a single-use token valid for 15 minutes to the local terminal.

1. Open the dashboard at `http://127.0.0.1:8080` (or the configured public URL).
2. Paste the token into the **Setup token** field.
3. Choose and confirm an administrator password (minimum 12 characters).
4. Submit to create the admin account and log in.

**Token rules:**
- Single-use only.
- Expires after 15 minutes.
- Printed only to the local terminal; never logged or retrievable later.
- Keep it private — do not paste into chat, documentation, shell history, or a ticket.

If the dashboard already has an administrator, the setup-token command reports that and does not create a new token.

## Login and session lifecycle

- Login uses the administrator password hashed with Argon2.
- Session cookie: `atlas_session` (HttpOnly, Secure when TLS, SameSite=Lax).
- Idle timeout: 30 minutes (`DASHBOARD_SESSION_IDLE`).
- Absolute max age: 12 hours (`DASHBOARD_SESSION_ABS`).
- Max concurrent sessions per admin: 5 (`DASHBOARD_MAX_SESSIONS`). Oldest is revoked on excess.
- Password history: last 5 passwords rejected on change (`DASHBOARD_PASSWORD_HISTORY`).
- Failed login lockout (exponential):
  - 5 fails → 15 min (`DASHBOARD_LOCKOUT_1`)
  - 10 fails → 1 hr (`DASHBOARD_LOCKOUT_2`)
  - 20 fails → 24 hr (`DASHBOARD_LOCKOUT_3`)
- Rate limits:
  - Login: 5/min/IP (`DASHBOARD_RATE_LOGIN`)
  - API: 120/min/IP (`DASHBOARD_RATE_API`)

Changing the password (`atlas dashboard change-password`) revokes all other active sessions.

## Dashboard pages

The authenticated dashboard includes these pages (routes under `/` with session required):

| Page | Route | Purpose |
|------|-------|---------|
| Overview | `/` | Proxy health summary, key counts, provider status, live proxy status. |
| System | `/system` | Detailed health checks, process info, live proxy status, key health, environment. |
| Keys | `/keys` | View, add, rotate provider keys. Shows key health and pool stats. |
| Config | `/config` | View and edit runtime configuration (`.env` values). |
| Live | `/live` | Live request streaming with provider, model, latency, status. |
| Inspector | `/inspector` | Request inspector: search, filter, replay recorded requests. Includes analytics log tab. |
| Analytics | `/analytics` | Aggregated request analytics (provider, model, latency, status distributions). |
| Models | `/models` | Browse and select models for the active provider. |
| Security | `/security` | Audit chain verification, session management, TOTP setup. |
| Logs | `/logs` | Tail proxy and dashboard logs. |

## Health probes

- **Dashboard public health:** `GET /api/health` — unauthenticated, suitable for load balancer probes. Returns `{"status":"ok","service":"atlas-dashboard"}`.
- **Proxy health (via dashboard):** The System page calls the proxy's `GET /health` and `GET /health/keys` over HTTP. The proxy must be reachable from the dashboard process.
- **Proxy unauthenticated health:** `GET /health` — rate-limited (returns 429 on abuse). Returns aggregate key counts, provider status, and rate-limit remaining.
- **Proxy detailed keys:** `GET /health/keys` — per-provider, per-key stats (no secret material). Nested under `providers.<name>.keys`.
- **Circuit breaker:** `GET /health/circuit` — CLOSED/OPEN/HALF_OPEN states per provider.
- **Key affinity:** `GET /health/affinity` — affinity statistics per provider.
- **Health probe:** `GET /health/probe` — proactive key health probe status (Feature #4).
- **Transform pipeline:** `GET /health/transforms` — pluggable transform status (Feature #5).
- **Namespaces:** `GET /health/namespaces` — multi-tenant namespace stats (Feature #7).
- **Cache:** `GET /health/cache` — streaming response cache stats (Feature #8).

## Dashboard dependency on proxy

The dashboard's management APIs and System page require the proxy to be reachable over HTTP. If the proxy is down, the dashboard stays up but reports the proxy as unreachable and shows degraded status for proxy-dependent features (keys, live requests, inspector). The dashboard health probe is unauthenticated and independent of the proxy.

## Host header allowlist

In production, set `DASHBOARD_ALLOWED_HOSTS` to a comma-separated list of allowed Host headers. Empty (default) allows all hosts. This prevents Host header injection in reverse-proxy deployments.

## Trusted proxies

The dashboard trusts `X-Forwarded-For` from CIDRs in `DASHBOARD_TRUSTED_PROXIES` (default: `127.0.0.1/32,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16`). This is used for client IP extraction in logs and rate limiting.

## Session cookie security

- Cookie name: `atlas_session`
- HttpOnly: yes
- Secure: yes (when TLS terminated at reverse proxy)
- SameSite: Lax
- Path: `/`

## Log locations

- Dashboard application log: `data/dashboard.log` (or systemd journal when supervised)
- Proxy log: `proxy/logs/atlas-proxy.log` (or systemd journal when supervised)
- Runtime launcher log: `data/run.log`

## First-time setup recap

1. `./atlas/bin/atlas dashboard setup-token` → get one-time token.
2. Open dashboard → enter token → set admin password.
3. Log in → configure provider keys on Keys page if needed.
4. Verify System page shows healthy proxy and key pools.

## Safety reminders

- The setup token is single-use, expires after 15 minutes, printed only to the local terminal. Keep it private.
- Admin password is hashed with Argon2; history prevents reuse of last 5 passwords.
- Changing password revokes all other active sessions.
- Dashboard database and backups are in `data/dashboard/` — back them up securely.
- Request analytics may contain client IP and usage metadata. Review retention settings.
- Use provider credentials you are authorized to use; never paste keys or tokens into chat, documentation, or tickets.