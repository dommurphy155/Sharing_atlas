# Architecture

This document describes the request flow, components, optional features, and state files of Sharing_atlas.

## High-level request flow

```mermaid
flowchart LR
    Client[Local client\n(Hermes plugin, Codex, CLI)] -->|HTTP\nloopback| Proxy[Atlas Proxy\n:8788]
    Proxy -->|Upstream HTTP| Provider[(Provider API\nOpenRouter / HF / NVIDIA)]
    Dashboard[Dashboard\n:8080] -->|HTTP\nloopback| Proxy
    Dashboard -->|Session cookie| User[Browser]
    Proxy -.->|Key pool\nhealth/circuit| Provider
    Dashboard -.->|Health/inspector\nAPI| Proxy
```

## Components

| Component | Path | Responsibility |
|-----------|------|----------------|
| **Proxy** | `proxy/main.py` + `proxy/routes.py` | FastAPI server; translates client requests to provider format, manages key pools, enforces limits, logs analytics. |
| **Key pools** | `proxy/keypool.py` | Per-provider key files; health states (healthy/cooling/suspended); hot reload (10 s). |
| **Dashboard** | `dashboard/api/main.py` | FastAPI admin UI; session auth, system info, key management, inspector, analytics. |
| **Dashboard DB** | `data/dashboard/atlas.db` | SQLite: admin hash, sessions, audit log, TOTP secrets. |
| **Launcher** | `setup/startup_launcher.py` | Starts proxy + dashboard child processes; verifies loopback health; opens browser. |
| **CLI** | `atlas/bin/atlas` | Repo-agnostic commands: install, start/stop/restart, status, logs, keys, config, doctor, dashboard subcommands. |
| **Runtime layer** | `atlas/bin/runtime.py` | Detects OS/supervisor (systemd-user, tmux, nohup); installs/starts/stops proxy and dashboard. |

## Data and state files

| File | Purpose | Written by |
|------|---------|------------|
| `data/openrouter_data/openroute_keys.txt` | OpenRouter keys (one per line) | `atlas import-key / import-key-file`, installer |
| `data/huggingface_data/hf_keys.txt` | HuggingFace keys | `atlas import-key / import-key-file` |
| `data/huggingface_data/dead_hf_keys.txt` | Permanently retired HF keys | Health probe / manual |
| `data/nvda_data/keys.txt` | NVIDIA keys | `atlas import-key / import-key-file` |
| `data/nvda_data/dead_keys.txt` | Permanently retired NVIDIA keys | Health probe / manual |
| `data/proxy_data/runtime_provider.json` | Selected provider + model | `atlas restart --...`, CLI wizard |
| `data/proxy_data/prompt_override.txt` | System prompt override file | Manual / admin |
| `data/proxy_data/requests.jsonl` | Request analytics log (when `REQUEST_LOG` set) | `RequestLoggingMiddleware` |
| `data/proxy_data/requests.db` | Request inspector SQLite (optional) | Inspector middleware |
| `data/dashboard/atlas.db` | Admin hash, sessions, audit, TOTP | Dashboard |
| `data/dashboard/backups/` | DB backups (password change, migrations) | Dashboard |
| `data/runtime.json` | Detected supervisor + unit info | `atlas bin/runtime.py` |
| `data/run.log` | Launcher + proxy stdout/stderr | Launcher |
| `data/dashboard.log` | Dashboard stdout/stderr | Dashboard |
| `data/startup.log` | Launcher diagnostic log | Launcher |
| `proxy/logs/atlas-proxy.log` | Proxy stdout/stderr (systemd fallback) | Proxy |

## Optional features (feature flags)

| Feature | Env var | Default | Description |
|---------|---------|---------|-------------|
| Per-request provider override | `ATLAS_PER_REQUEST_PROVIDER_ENABLED` | `0` | Honour `X-Atlas-Provider` header. |
| Per-request model override | `ATLAS_PER_REQUEST_MODEL_ENABLED` | `0` | Honour `X-Atlas-Model` header (needs provider match). |
| Key affinity (sticky session) | `ATLAS_KEY_AFFINITY_ENABLED` | `0` | `X-Atlas-Key-Affinity` header → sticky key index. |
| Health probe & self-healing | `ATLAS_HEALTH_PROBE_ENABLED` | `0` | Proactive `/models` probes; reserve pool promotion. |
| Streaming response cache | `ATLAS_CACHE_ENABLED` | `0` | Semantic deduplication of identical SSE frames. |
| Pluggable transforms | `X-Atlas-Transforms` header / `data/transforms/pipeline.json` | Off | Per-request or default pipeline: `transform_request/response`. |
| System prompt override | `SYSTEM_PROMPT_OVERRIDE_ENABLED` | `0` | `prompt_override.txt` replaces client system prompt. |
| Request inspector response bodies | `ATLAS_INSPECTOR_KEEP_RESPONSES` | `0` | Store response bodies (truncated). |
| Circuit breaker | `ATLAS_CB_FAILURE_THRESHOLD` | Disabled | Per-provider CLOSED/OPEN/HALF_OPEN. |

All optional features are off by default. They require explicit opt-in via environment variables or runtime config.

## Health endpoints

| Endpoint | Auth | Purpose |
|----------|------|---------|
| `GET /health` | None (rate-limited) | Aggregate key counts, provider status, rate-limit remaining. |
| `GET /health/keys` | None | Per-provider, per-key stats (no secrets). |
| `GET /health/circuit` | None | Circuit breaker states. |
| `GET /health/affinity` | None | Key affinity stats. |
| `GET /health/probe` | None | Health probe status. |
| `GET /health/transforms` | None | Transform pipeline status. |
| `GET /health/namespaces` | None | Namespace stats. |
| `GET /health/cache` | None | Response cache stats. |
| `GET /metrics` | None | Prometheus metrics. |
| `GET /api/health` | None (dashboard) | Dashboard health for load balancers. |

## Proxy internals

### Request processing pipeline

1. **Rate limiting** (per-IP sliding window; 429 on `/health` abuse).
2. **Auth gate** (if `ATLAS_API_TOKEN` set; non-loopback clients must present token).
3. **Request logging** (analytics JSONL; no-op unless `REQUEST_LOG` set).
4. **Inspector** (records metadata + request body; keys as index only; no response bodies unless `ATLAS_INSPECTOR_KEEP_RESPONSES=1`).
5. **Transform pipeline** (if enabled via header or `pipeline.json` default).
6. **Harness-aware routing** (detects `claude_code`, `codex`, etc.; applies per-harness model/reasoning_mode).
7. **Key selection** (pool round-robin with health, cooling, suspension; sticky affinity if enabled).
8. **Provider translation** (OpenAI-compatible → provider-specific format).
9. **Upstream request** (HTTPX client; retry/timeout/circuit breaker).
10. **Response translation** (provider → OpenAI-compatible).
11. **Streaming response cache** (if enabled; semantic deduplication).
12. **Response logging** (analytics + inspector).

### Key pool lifecycle

- Keys loaded from file at startup; hot-reloaded every 10 s (content-based change detection).
- States: `healthy` → `cooling` (on error) → `suspended` (after `ATLAS_PROXY_MAX_ERRORS`).
- Cooldown: `ATLAS_PROXY_COOLDOWN_SECONDS` (default 45 s), max `COOLDOWN_MAX_SECONDS` (300 s).
- Suspension duration: `SUSPEND_SECONDS` (600 s).
- Health probe (Feature #4): periodic `/models` probe; dead keys marked cooling/suspended preemptively.
- Reserve pool (`ATLAS_RESERVE_KEYS_FILE`): promoted when healthy keys < `ATLAS_MIN_HEALTHY_KEYS`.

### Circuit breaker (per provider)

- States: `CLOSED` (normal) → `OPEN` (failure threshold) → `HALF_OPEN` (recovery test) → `CLOSED`.
- Threshold: `ATLAS_CB_FAILURE_THRESHOLD` (default 10).
- Window: `ATLAS_CB_WINDOW_SECONDS` (60 s).
- Recovery timeout: `ATLAS_CB_RECOVERY_TIMEOUT` (30 s).
- Half-open successes to close: `ATLAS_CB_HALF_OPEN_REQUESTS` (3).
- 4xx client errors excluded from tripping.

## Dashboard internals

### Session auth

- Argon2id password hash, TOTP (AES-GCM encrypted), session cookie `atlas_session`.
- Idle 30 min, absolute 12 h, max 5 concurrent sessions.
- Password history (5), exponential lockout (5/10/20 fails → 15m/1h/24h).
- Rate limits: login 5/min/IP, API 120/min/IP.
- Setup token: one-time, 15 min, printed to terminal only.
- Audit log: HMAC-chained; key `DASHBOARD_AUDIT_HMAC_KEY` (empty = forgeable).
- TOTP secrets: AES-GCM encrypted; key `DASHBOARD_TOTP_KEY` (empty = plaintext warning).

### Dashboard ↔ proxy integration

- Dashboard calls proxy `GET /health`, `/health/keys`, `/health/*` over HTTP (loopback).
- Inspector page reads proxy inspector API (`/api/inspector/requests`, session required).
- Analytics tab reads proxy admin `/admin/request-log` (loopback only).
- System page shows proxy health, key counts, process info, live summary.
- Config page reads/writes `.env` (runtime config) and `runtime_provider.json`.

## Systemd unit paths

The runtime layer generates user systemd units with home-relative paths:

```systemd
WorkingDirectory=%h/Sharing_atlas
ExecStart=%h/Sharing_atlas/.venv/bin/python -m proxy.main
EnvironmentFile=-%h/Sharing_atlas/.env
ReadWritePaths=%h/Sharing_atlas/data %h/Sharing_atlas/proxy/logs
```

The sample unit files in `dashboard/deploy/` use `%h/Sharing_atlas` as the home-relative example path. Adjust if the repository lives elsewhere.

## Frontend

- React 18 + TypeScript + Vite (`dashboard/web/`).
- Built with `npm run build` → `dashboard/web/dist/`.
- Served by dashboard FastAPI when `DASHBOARD_WEB_DIST` exists (single-process production deploy).
- Dev server: `npm run dev` (proxies API to `http://127.0.0.1:8080`).

## Summary of ports

| Service | Internal | Public (reverse proxy) |
|---------|----------|------------------------|
| Proxy | `LISTEN_HOST:LISTEN_PORT` (default `127.0.0.1:8788`) | Not exposed directly |
| Dashboard | `DASHBOARD_HOST:DASHBOARD_PORT` (default `127.0.0.1:8080`) | `DASHBOARD_PUBLIC_HOST:DASHBOARD_PUBLIC_PORT` (TLS terminated at nginx) |
| Launcher | Ephemeral child processes | N/A |

## Security boundary recap

- **Loopback (`127.0.0.1`)** — trusted; plugin, dashboard, CLI work without credentials.
- **Non-loopback** — requires `ATLAS_API_TOKEN`; proxy hands out pooled keys; no general-purpose user auth.
- **Dashboard** — Argon2 + TOTP + session cookie; admin only via loopback or reverse proxy with TLS.

## Data flow for a typical request

```
Client (Hermes plugin)
    │
    ▼
Proxy :8788 (loopback)
    │
    ├── Rate limit / Auth gate
    ├── Request logger (analytics)
    ├── Inspector (metadata + body)
    ├── Transform pipeline (optional)
    ├── Harness detection
    ├── Key pool selection
    ├── Provider translation
    ├── Upstream HTTPX call
    ├── Response translation
    ├── Response cache (optional)
    └── Response logger
    │
    ▼
Provider API (OpenRouter / HF / NVIDIA)
```