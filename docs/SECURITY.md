# Security Guide

This guide covers the threat boundary, the unauthenticated proxy API, dashboard authentication, credential handling, request-log privacy, and incident procedure.

## Threat boundary

The security boundary is the **bind address** of the proxy API:

- **Loopback (`127.0.0.1`) — trusted local admin plane.** The Hermes plugin, the dashboard, and the `atlas` CLI talk to the proxy over loopback without credentials. This is the intended and default deployment.
- **Non-loopback (LAN / `0.0.0.0`) — untrusted network.** The proxy is unauthenticated and hands out pooled upstream API keys. If you deliberately bind wider for client harnesses on the LAN, you **must** set `ATLAS_API_TOKEN` to require a shared secret from every non-loopback client.

The startup launcher enforces loopback-only binds and refuses to start if `LISTEN_HOST` or `DASHBOARD_HOST` is not `127.0.0.1`. For persistent deployments, the systemd unit inherits `.env` via `EnvironmentFile`; the code default for `LISTEN_HOST` is `127.0.0.1`.

## Unauthenticated proxy API and the LAN auth gate

The proxy deliberately ships without general-purpose user authentication. It exists to hand out pooled upstream keys, and local tooling talks to it over loopback without credentials.

When an operator binds the proxy wider (`LISTEN_HOST=0.0.0.0` or a LAN IP), they should set `ATLAS_API_TOKEN` in `.env`:

```env
ATLAS_API_TOKEN=generate-a-long-random-secret
```

The middleware (`proxy/auth_gate.py`) then requires that token from every **non-loopback** client, while loopback clients keep working untouched.

### Token formats accepted

1. `Authorization: Bearer <token>` — OpenAI-standard form used by Codex, Claude Code, OpenWebUI, etc. The proxy ignores the client key itself; there is no clash with the pooled keys.
2. `X-Atlas-Token: <token>` — Custom header.
3. `?access_token=<token>` — Query fallback for clients that cannot set headers (discouraged; URLs may be logged).

### Token behavior

- When `ATLAS_API_TOKEN` is unset/empty, the gate is a no-op; the operator relies on the bind address alone.
- Loopback clients (`127.0.0.1`, `::1`, `localhost`) never need the token.
- Non-loopback clients without the token receive HTTP 401 with a JSON error and `WWW-Authenticate: Bearer realm="atlas-proxy"`.
- Token comparison uses `hmac.compare_digest` (constant-time).

**Do not expose the unauthenticated proxy API to the public internet.** Use a reverse proxy with TLS, authentication, and rate limiting in front of the dashboard; the proxy itself should remain loopback-only or LAN-only with `ATLAS_API_TOKEN`.

## Dashboard authentication

- **Password hashing:** Argon2id with automatic rehash detection.
- **TOTP:** pyotp TOTP with AES-GCM envelope encryption at rest (`DASHBOARD_TOTP_KEY`). If unset, secrets are stored plaintext (warn at startup).
- **Session cookie:** `atlas_session` (HttpOnly, Secure when TLS, SameSite=Lax).
- **Idle timeout:** 30 min (`DASHBOARD_SESSION_IDLE`).
- **Absolute max age:** 12 h (`DASHBOARD_SESSION_ABS`).
- **Max concurrent sessions:** 5 (`DASHBOARD_MAX_SESSIONS`); oldest revoked on excess.
- **Password history:** last 5 rejected on change (`DASHBOARD_PASSWORD_HISTORY`).
- **Exponential lockout:**
  - 5 fails → 15 min (`DASHBOARD_LOCKOUT_1`)
  - 10 fails → 1 hr (`DASHBOARD_LOCKOUT_2`)
  - 20 fails → 24 hr (`DASHBOARD_LOCKOUT_3`)
- **Rate limits:** Login 5/min/IP, API 120/min/IP.
- **Setup token:** One-time, 15 min TTL, printed only to local terminal.
- **Audit log:** HMAC-chained; key in `DASHBOARD_AUDIT_HMAC_KEY` (empty = forgeable without this key).
- **Security headers:** CSP, Permissions-Policy, COOP/CORP/COEP, HSTS preload.

## Credential handling

| Credential | Storage | Access | Rotation |
|------------|---------|--------|----------|
| Provider API keys | Files under `data/*_data/` (0600) | Proxy reads at startup + hot reload (10 s) | `atlas import-key / import-key-file` (append+dedupe) |
| Dashboard admin password | Argon2 hash in SQLite | Dashboard only | `atlas dashboard change-password` (revokes sessions) |
| TOTP secrets | AES-GCM encrypted in SQLite | Dashboard only | `atlas dashboard setup-token` + TOTP page |
| Setup token | In-memory + SQLite (single-use) | Dashboard setup page only | Auto-expire 15 min |
| `ATLAS_API_TOKEN` | `.env` (plaintext) | Proxy auth gate middleware | Regenerate in `.env` and restart proxy |
| `DASHBOARD_AUDIT_HMAC_KEY` | `.env` (plaintext) | Dashboard audit log | Rotate and restart dashboard |
| `DASHBOARD_TOTP_KEY` | `.env` (plaintext) | Dashboard TOTP encryption | Rotate and restart dashboard |

### Credential rules

- **Never pass secrets on the shell command line.** Keys, setup tokens, passwords, and `ATLAS_API_TOKEN` end up in shell history and process arguments. Use the installer's local prompt, `atlas import-key`, or the dashboard UI.
- **Never commit secrets.** The project `.gitignore` excludes `.env`, key files, and runtime state.
- **Back up key files** (`data/*_data/*.txt`) and dashboard database (`data/dashboard/atlas.db`) through a secure method.
- **Use provider credentials you own and are authorized to use.** Do not paste keys, setup tokens, admin passwords, or local absolute paths into chat, documentation, issues, or tickets.
- The `.env` file is parsed as simple `KEY=VALUE` data; it is never sourced or executed as shell code.

## Request-log privacy

The request analytics (`REQUEST_LOG`) and inspector log per-request metadata:

| Field | May contain personal data? |
|-------|---------------------------|
| `client_ip` | Yes (client IP address) |
| `request_id` | Internal correlation ID |
| `provider` / `model` | Usage pattern |
| `endpoint` / `method` | API surface |
| `status` / `latency_ms` / `bytes` | Performance |
| `harness` / `namespace` / `affinity_id` / `key_index` | Internal routing |
| `request_body` | **Only if `ATLAS_INSPECTOR_KEEP_RESPONSES=1`** — may contain user prompts |
| `response_body` | **Only if `ATLAS_INSPECTOR_KEEP_RESPONSES=1`** — may contain model output |

**Privacy notes:**
- The offline CLI `python -m tools.atlas_ops request-log` and the dashboard analytics tab **never output** `client_ip`, `request_id`, `request_body`, `response_body`, absolute paths, or raw exception messages.
- The report aggregates by provider (allowlist: `openrouter`, `huggingface`, `nvidia`; others → `other`) and status code (100–599; others → `unknown`).
- Latency values are filtered: only finite, non-negative numbers are aggregated.
- The request inspector (`ATLAS_INSPECTOR_KEEP_RESPONSES`) can retain request/response bodies; review retention settings before enabling.
- Request logs can contain client IP addresses and usage metadata. Do not state they contain no personal data.
- Rotate or delete `REQUEST_LOG` files per your data retention policy.

## Dashboard data and backups

- SQLite database: `data/dashboard/atlas.db` — contains admin password hash, sessions, audit log, TOTP secrets.
- Backups: `data/dashboard/backups/` — created on password change and schema migrations.
- Back up both through a secure method.
- The audit log chain is HMAC-signed; the key is `DASHBOARD_AUDIT_HMAC_KEY` (empty = chain is forgeable without this key).

## Incident procedure

1. **Compromised `ATLAS_API_TOKEN`:** Regenerate a new long random secret in `.env`, restart the proxy.
2. **Compromised dashboard admin password:** Run `atlas dashboard change-password` (revokes all sessions).
3. **Compromised provider API keys:** Rotate the keys with the provider, then `atlas import-key-file` the new keys. Old keys are automatically marked dead on next health probe or can be manually retired.
4. **Compromised `ATLAS_API_TOKEN` or dashboard HMAC/TOTP keys:** Regenerate in `.env`, restart affected service (proxy or dashboard).
5. **Suspected request-log exposure:** Rotate `REQUEST_LOG` file, review access logs for anomalous IPs, consider disabling analytics temporarily.

## Security hardening checklist

- [ ] Proxy binds to `127.0.0.1` (loopback) unless LAN access is required with `ATLAS_API_TOKEN`.
- [ ] Dashboard binds to `127.0.0.1` (internal); public TLS terminated at reverse proxy.
- [ ] `ATLAS_API_TOKEN` set if proxy binds wider than loopback.
- [ ] `DASHBOARD_AUDIT_HMAC_KEY` and `DASHBOARD_TOTP_KEY` set in `.env`.
- [ ] Reverse proxy terminates TLS, sets `X-Forwarded-For`, and enforces Host header allowlist (`DASHBOARD_ALLOWED_HOSTS`).
- [ ] Provider key files and dashboard database backed up securely.
- [ ] Setup token generated only when needed, never logged or shared.
- [ ] Request-log retention policy defined; `ATLAS_INSPECTOR_KEEP_RESPONSES` reviewed.
- [ ] Provider credentials used only in accordance with provider terms and limits.