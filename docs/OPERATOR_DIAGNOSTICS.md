# Atlas Operator Diagnostics

Read-only diagnostic tools for the Atlas proxy and dashboard. These tools inspect local services without modifying any state, starting processes, or contacting external providers.

## Requirements

- Existing project virtual environment (`.venv/`)
- No additional runtime dependencies — uses only Python standard library
- Run from the repository root: `python -m tools.atlas_ops ...`

## Commands

### Health Snapshot

```bash
python -m tools.atlas_ops health [--proxy-port 8788] [--dashboard-port 8080] [--timeout 1.5] [--json]
```

Queries the unauthenticated `/health` endpoints on `127.0.0.1` and returns a compact summary.

**Options:**
- `--proxy-port` — proxy port (default: 8788)
- `--dashboard-port` — dashboard port (default: 8080)
- `--timeout` — request timeout in seconds (default: 1.5)
- `--json` — output machine-readable JSON (default: human-readable)

**Exit codes:**
- `0` — both services healthy
- `1` — one or both services degraded/unreachable
- `2` — invalid arguments

**Example human output:**
```
proxy:   healthy (HTTP 200)
dashboard: healthy (HTTP 200)
keys:     2/3 healthy
providers: 2
```

**Example JSON output:**
```json
{
  "schema_version": 1,
  "ok": true,
  "proxy": {
    "state": "healthy",
    "http_status": 200,
    "status": "ok",
    "keys_total": 3,
    "keys_healthy": 2,
    "provider_count": 2
  },
  "dashboard": {
    "state": "healthy",
    "http_status": 200,
    "status": "ok"
  }
}
```

### Request Log Report

```bash
python -m tools.atlas_ops request-log [--file PATH] [--json] [--strict]
```

Aggregates a newline-delimited JSON request log (selected by `REQUEST_LOG` environment variable or `--file`).

**Options:**
- `--file` — path to JSONL log file (falls back to `REQUEST_LOG` env var)
- `--json` — output machine-readable JSON (default: human-readable)
- `--strict` — exit 2 if any malformed lines exist

**Exit codes:**
- `0` — file readable, no malformed lines (or `--strict` not used)
- `2` — file missing/unreadable, or `--strict` with malformed lines

**Example human output:**
```
valid lines:   127
malformed:     3
by provider:   {'openrouter': 89, 'nvidia': 38}
by status:     {'200': 115, '502': 8, '429': 4}
latency (ms):  {'count': 127, 'avg': 42.3, 'p50': 18.0, 'p95': 156.0}
```

**Example JSON output:**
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

## Safety Guarantees

- **Loopback only** — health probes target `127.0.0.1` exclusively; no host/URL override accepted
- **Single request** — one HTTP GET per service; no retries, no polling, no service modification
- **Read-only log aggregation** — streams the JSONL file once, never writes or modifies it
- **No sensitive data in output** — request/response bodies, client IPs, request IDs, keys, absolute paths, and raw exception messages are never serialized
- **Provider allowlist** — only `openrouter`, `huggingface`, `nvidia` are reported by name; all others map to `other`
- **Status allowlist** — only HTTP 100–599 are reported by code; all others map to `unknown`
- **Latency filtering** — only finite, non-negative numeric `latency_ms` values are aggregated

## Design Notes

- Health snapshot constructs URLs strictly as `http://127.0.0.1:<port>/health` and `http://127.0.0.1:<port>/api/health` — no redirects followed
- Request log parser uses streaming (one line at a time) to avoid memory pressure on large logs
- Invalid JSON lines and non-object JSON values are counted as malformed but do not halt processing
- All outputs are deterministic and reproducible with identical inputs