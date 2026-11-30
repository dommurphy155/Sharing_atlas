# Operations and Monitoring

This guide covers the session launcher vs persistent runtime, safe health checks, logs, request analytics, and key health. It is derived from the launcher script, proxy health endpoints, dashboard CLI, and the read-only operator diagnostics tool.

## Session launcher vs persistent runtime

| Aspect | Launcher (`start-atlas.sh` / `start-atlas.ps1`) | Persistent (`atlas` CLI / systemd) |
|--------|--------------------------------------------------|------------------------------------|
| Lifetime | Current session only; Ctrl+C stops launched processes | Boot/login startup via systemd (Linux) or manual supervision |
| Dependency install | No — assumes `.venv/` and deps exist | `atlas install` handles bootstrap |
| Service registration | No — never registers a boot-time service | `atlas install` installs systemd user unit |
| `.env` handling | Reads as `KEY=VALUE` data; process env overrides | Same; runtime unit inherits `.env` via `EnvironmentFile` |
| Key files / runtime data | Never overwrites or deletes | Same; imports append+dedupe |
| Logs | Appends to `data/run.log`, `data/dashboard.log` | Same; systemd journal when supervised |

**Use the launcher** for ad-hoc sessions, testing, and development.  
**Use `atlas install` + `atlas start/stop/status`** for persistent, supervised services.

## Safe health checks

### Proxy health

```sh
# Human-readable
curl http://127.0.0.1:8788/health

# JSON
curl -s http://127.0.0.1:8788/health | python -m json.tool
```

**Response fields:**
- `status`: `"ok"`, `"degraded"`, or `"rate_limited"`
- `keys`: `{ "total": N, "healthy": M }`
- `providers`: per-provider stats (pool totals, healthy, cooling, suspended)
- `listen`: `"127.0.0.1:8788"` (or configured address)
- `rate_limit_remaining`: requests remaining in current window

**Rate limiting:** The `/health` endpoint returns 429 on abuse (not 200). The retry-after header is 60 seconds.

### Dashboard health

```sh
curl -s http://127.0.0.1:8080/api/health
```

Returns `{"status":"ok","service":"atlas-dashboard"}` — unauthenticated, suitable for load balancer probes.

### Detailed proxy endpoints

| Endpoint | Purpose |
|----------|---------|
| `GET /health/keys` | Per-provider, per-key stats (no secret material). Nested under `providers.<name>.keys`. |
| `GET /health/circuit` | Circuit breaker CLOSED/OPEN/HALF_OPEN states per provider. |
| `GET /health/affinity` | Key affinity statistics per provider. |
| `GET /health/probe` | Proactive key health probe status (Feature #4). |
| `GET /health/transforms` | Pluggable transform pipeline status (Feature #5). |
| `GET /health/namespaces` | Multi-tenant namespace statistics (Feature #7). |
| `GET /health/cache` | Streaming response cache statistics (Feature #8). |
| `GET /metrics` | Prometheus metrics (always available). |

### Read-only operator diagnostics (CLI)

```sh
# Health snapshot (exit 0 = both healthy, 1 = degraded, 2 = invalid args)
python -m tools.atlas_ops health --json

# Request log aggregation (exit 0 = readable, 2 = missing/unreadable or --strict with malformed)
python -m tools.atlas_ops request-log --file PATH --json --strict
```

**Health snapshot output:**
```json
{
  "schema_version": 1,
  "ok": true,
  "proxy": {
    "state": "healthy",
    "http_status": 200,
    "status": "ok",
    "keys_total": 6,
    "keys_healthy": 6,
    "provider_count": 3
  },
  "dashboard": {
    "state": "healthy",
    "http_status": 200,
    "status": "ok"
  }
}
```

**Request log output:**
```json
{
  "schema_version": 1,
  "valid_lines": 127,
  "malformed_lines": 3,
  "by_provider": {"openrouter": 89, "nvidia": 38},
  "by_status": {"200": 115, "502": 8, "429": 4},
  "latency_ms": {"count": 127, "avg": 42.3, "p50": 18.0, "p95": 156.0}
}
```

**Safety guarantees:**
- Loopback-only probes (`127.0.0.1`); no host/URL override.
- One HTTP GET per service; no retries, no polling, no service modification.
- Request-log report is read-only; streams JSONL once, never writes or modifies it.
- No sensitive data in output: no request/response bodies, client IPs, request IDs, keys, absolute paths, or raw exception messages.
- Provider allowlist: `openrouter`, `huggingface`, `nvidia` reported by name; all others → `other`.
- Status allowlist: HTTP 100–599 by code; others → `unknown`.
- Latency filtering: only finite, non-negative numeric `latency_ms` values aggregated.

## Logs

| Log | Location | Notes |
|-----|----------|-------|
| Proxy | `proxy/logs/atlas-proxy.log` (or systemd journal) | Written by proxy process |
| Dashboard | `data/dashboard.log` (or systemd journal) | Written by dashboard process |
| Launcher | `data/run.log` | Written by startup launcher |
| Runtime | `data/runtime.json` | Selected provider/model state |

**Tail commands:**
```sh
# Proxy
atlas logs
# or
journalctl -u atlas-proxy.service -n 60 --no-pager

# Dashboard
atlas dashboard logs
# or
journalctl -u atlas-dashboard.service -n 60 --no-pager
```

Avoid printing credentials or request bodies in logs. The request inspector can retain request bodies when `ATLAS_INSPECTOR_KEEP_RESPONSES=1`; review retention before enabling.

## Request analytics

### Enabling

Set `REQUEST_LOG` in `.env` to an absolute path:

```env
REQUEST_LOG=/absolute/path/to/this/repo/data/proxy_data/requests.jsonl
```

The file is appended per line and flushed; rotate with `logrotate` if needed.

### Consuming

- **Dashboard:** Inspector → "Analytics log" tab (filtering by provider/status, stats).
- **CLI:** `GET /admin/request-log` (loopback/dashboard only; filtering, stats, pagination).
- **Offline:** `python -m tools.atlas_ops request-log --file <JSONL> --json [--strict]`

The offline tool streams the file (one line at a time), aggregates, and never modifies the source. `--strict` exits 2 if malformed lines exist.

**Example aggregation:**
```
valid lines:   127
malformed:     3
by provider:   {'openrouter': 89, 'nvidia': 38}
by status:     {'200': 115, '502': 8, '429': 4}
latency (ms):  {'count': 127, 'avg': 42.3, 'p50': 18.0, 'p95': 156.0}
```

## Key health and circuit breakers

### Pool health

The proxy maintains per-provider key pools with states: `healthy`, `cooling`, `suspended`. Aggregate counts are in `/health` and `/health/keys`.

### Circuit breaker

Per-provider circuit breaker with states:
- **CLOSED**: Normal operation.
- **OPEN**: Failure threshold exceeded; requests fail fast.
- **HALF_OPEN**: Recovery test; limited requests allowed.

Configure via `ATLAS_CB_*` variables (disabled by default).

### Health probe (Feature #4)

Proactive probe of every key against the provider `/models` endpoint. Dead keys marked cooling/suspended before a real request hits them. Reserve pool promoted automatically when healthy keys drop below `ATLAS_MIN_HEALTHY_KEYS`. Configure with `ATLAS_HEALTH_PROBE_*` variables.

### Key affinity (sticky session)

`X-Atlas-Key-Affinity` header value hashed to a key index. Same affinity ID always maps to same key while healthy and with capacity. TTL: `ATLAS_KEY_AFFINITY_TTL_SECONDS` (default 3600 s). Configure with `ATLAS_KEY_AFFINITY_ENABLED`.

## Status interpretation

| Tool | Healthy | Degraded/Unreachable | Invalid args |
|------|---------|----------------------|--------------|
| `python -m tools.atlas_ops health` | exit 0 | exit 1 | exit 2 |
| `python -m tools.atlas_ops request-log` | exit 0 (readable) | N/A | exit 2 (missing file or --strict with malformed) |
| `atlas status` | 0 | 1 | 2 |
| `atlas doctor` | 0 | 1 | 2 |

## Safety reminders

- Health probes target `127.0.0.1` only; no host/URL override.
- One request per service; no retries, no polling, no service modification.
- Request-log report is read-only; never writes or modifies the source.
- No sensitive data in output: no request/response bodies, client IPs, request IDs, keys, absolute paths, or raw exception messages.
- A healthy `/health` response does not guarantee an inference key is available. If requests fail, check the configured provider and authorized key pool with `./atlas/bin/atlas doctor`.