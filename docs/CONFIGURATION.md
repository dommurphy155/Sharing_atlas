# Configuration Reference

This is the variable-by-variable reference for Sharing_atlas. Each entry notes the source of the default, whether the value is sensitive, and whether a change requires a service restart or is hot-reloaded.

The exhaustive list of every variable lives in `proxy/.env.example` and `dashboard/api/config.py`. This guide documents the operator-critical variables, their effective defaults, and reload behavior.

## Precedence and reload model

| Layer | Overrides | Reload |
|-------|-----------|--------|
| Process environment | `.env` values, code defaults | Restart (read at import/process start) |
| `.env` file | Code defaults | Restart (launcher reads once at startup) |
| Runtime provider config (`data/proxy_data/runtime_provider.json`) | Environment defaults for provider and model | Hot-reloaded by proxy (10 s interval) |

The startup launcher reads `.env` as simple `KEY=VALUE` data; it never sources or executes the file. Existing process environment variables override `.env` values.

## Listener settings

| Variable | Source/default | Meaning | Sensitive? | Restart/reload |
|----------|----------------|---------|------------|----------------|
| `LISTEN_HOST` | Code default `127.0.0.1` (was `0.0.0.0` in older `.env.example`) | Proxy bind address. **Loopback is the safe default**; a bare `python -m proxy.main` is then reachable only from this machine. | No | Restart |
| `LISTEN_PORT` | Code default `8788` | Proxy listen port. | No | Restart |
| `DASHBOARD_HOST` | Code default `127.0.0.1` | Dashboard bind address (internal). | No | Restart |
| `DASHBOARD_PORT` | Code default `8080` | Dashboard internal port. | No | Restart |
| `DASHBOARD_PUBLIC_HOST` | Code default `0.0.0.0` | Dashboard public-facing TLS listener (reverse proxy target). | No | Restart |
| `DASHBOARD_PUBLIC_PORT` | Code default `8080` | Dashboard public-facing TLS port. | No | Restart |
| `DASHBOARD_PUBLIC_TLS` | Code default `0` | Enable TLS on the public listener. | No | Restart |
| `TLS_CERT` | Empty | Path to TLS cert for public listener. | No | Restart |
| `TLS_KEY` | Empty | Path to TLS key for public listener. | No | Restart |
| `ATLAS_PROXY_URL` | Code default `http://127.0.0.1:8788` | Proxy base URL used by the CLI and dashboard for health checks. | No | Restart |

**Important:** The sample `proxy/.env.example` formerly used `LISTEN_HOST=0.0.0.0`. The launcher and code default both use `127.0.0.1` because the proxy API has no built-in authentication. If you deliberately bind wider for LAN client harnesses, you must also set `ATLAS_API_TOKEN` (see [Security guide](SECURITY.md)).

## Provider selection and key files

| Variable | Source/default | Meaning | Sensitive? | Restart/reload |
|----------|----------------|---------|------------|----------------|
| `ATLAS_PROVIDER` | Code default `openrouter` | Default provider if no runtime config exists. | No | Hot (10 s) |
| `ATLAS_OPENROUTER_KEYS_FILE` | Code default `data/openrouter_data/openroute_keys.txt` | OpenRouter key file (one key per line, `sk-...`). | **Yes** (keys) | Hot (10 s) |
| `ATLAS_HF_KEYS_FILE` | Code default `data/huggingface_data/hf_keys.txt` | HuggingFace key file (one key per line, `hf_...`). | **Yes** (keys) | Hot (10 s) |
| `ATLAS_HF_DEAD_KEYS_FILE` | Code default `data/huggingface_data/dead_hf_keys.txt` | Permanently retired HF keys. | **Yes** (keys) | Hot (10 s) |
| `ATLAS_NV_KEYS_FILE` | Code default `data/nvda_data/keys.txt` | NVIDIA key file (one key per line, `nvapi-...`). | **Yes** (keys) | Hot (10 s) |
| `ATLAS_NV_DEAD_KEYS_FILE` | Code default `data/nvda_data/dead_keys.txt` | Permanently retired NVIDIA keys. | **Yes** (keys) | Hot (10 s) |
| `FALLBACK_KEY_FILE` | Code default `data/openrouter_data/openroute_keys.txt` | Fallback when primary OpenRouter file is empty. | **Yes** (keys) | Hot (10 s) |

The proxy reads key files with restrictive permissions and never overwrites them on import (`atlas import-key / import-key-file` appends and deduplicates).

## Model defaults and override flags

| Variable | Source/default | Meaning | Sensitive? | Restart/reload |
|----------|----------------|---------|------------|----------------|
| `ATLAS_OPENROUTER_MODEL` | Code default `openrouter/qwen-qwen2-5-32b-instruct` | Default OpenRouter model when client omits `model`. | No | Hot (10 s) |
| `ATLAS_HF_MODEL` | Code default `deepseek-ai/DeepSeek-V4-Flash:deepinfra` | Default HF model when client omits `model` and runtime has no model. | No | Hot (10 s) |
| `ATLAS_NV_MODEL` | Code default `nvidia/llama-3.3-70b-instruct` | Default NVIDIA model when client omits `model` and runtime has no model. | No | Hot (10 s) |
| `FORCE_DEFAULT_MODEL` | Code default `False` | Global override. When `True`, the client's `model` is replaced with the provider's configured default. When `False` (safe default), the client's model passes through. | No | Hot (10 s) |
| `FORCE_DEFAULT_MODEL_OR` | Inherits from `FORCE_DEFAULT_MODEL` when unset | Per-provider override for OpenRouter. | No | Hot (10 s) |
| `FORCE_DEFAULT_MODEL_HF` | Inherits from `FORCE_DEFAULT_MODEL` when unset | Per-provider override for HuggingFace. | No | Hot (10 s) |
| `FORCE_DEFAULT_MODEL_NV` | Inherits from `FORCE_DEFAULT_MODEL` when unset | Per-provider override for NVIDIA. | No | Hot (10 s) |

**Note:** The sample `proxy/.env.example` previously set `FORCE_DEFAULT_MODEL=1` with a comment saying the default was `True`. The code default is `False` (client model passes through); setting it to `1` pins every request to the provider default.

## Request logging (analytics)

| Variable | Source/default | Meaning | Sensitive? | Restart/reload |
|----------|----------------|---------|------------|----------------|
| `REQUEST_LOG` | Unset (off) | Absolute path to JSONL analytics log. When set, one line per HTTP request is appended (status, latency, bytes, provider, model, endpoint, harness, namespace, client IP). | **No** (path only) | Restart |
| `ATLAS_INSPECTOR_KEEP_RESPONSES` | Code default `0` | When `1`, the request inspector also stores response bodies (truncated to `ATLAS_INSPECTOR_MAX_BODY_BYTES`). | No | Hot (10 s) |
| `ATLAS_INSPECTOR_MAX_BODY_BYTES` | Code default `262144` | Per-body truncation limit for inspector storage. | No | Hot (10 s) |
| `ATLAS_INSPECTOR_RING_SIZE` | Code default `1000` | In-process mirror rows for the inspector. | No | Hot (10 s) |

The dashboard exposes the analytics log via the Inspector → "Analytics log" tab or `GET /admin/request-log` (loopback/dashboard only). The offline CLI `python -m tools.atlas_ops request-log` reads the file read-only and aggregates.

## Dashboard data, sessions, and security

| Variable | Source/default | Meaning | Sensitive? | Restart/reload |
|----------|----------------|---------|------------|----------------|
| `DASHBOARD_DATA_DIR` | Code default `data/dashboard/` | Dashboard data directory (SQLite DB, backups). | No | Restart |
| `DASHBOARD_DB` | Code default `data/dashboard/atlas.db` | SQLite database path. | No | Restart |
| `SESSION_IDLE_SECONDS` | Code default `1800` (30 min) | Session idle timeout. | No | Restart |
| `SESSION_ABSOLUTE_SECONDS` | Code default `43200` (12 h) | Absolute session max age. | No | Restart |
| `SETUP_TOKEN_TTL_SECONDS` | Code default `900` (15 min) | Setup token validity window. | No | Restart |
| `DASHBOARD_AUDIT_HMAC_KEY` | Empty | HMAC key for audit log chain. If unset, the chain is forgeable without this key. | **Yes** (key) | Restart |
| `DASHBOARD_TOTP_KEY` | Empty | Encryption key for TOTP secrets at rest. If unset, secrets are stored plaintext (warn at startup). | **Yes** (key) | Restart |
| `DASHBOARD_MAX_SESSIONS` | Code default `5` | Max concurrent sessions per admin. | No | Restart |
| `DASHBOARD_PASSWORD_HISTORY` | Code default `5` | Number of previous passwords to reject on change. | No | Restart |
| `DASHBOARD_LOCKOUT_1` | Code default `900` (15 min) | Lockout after first threshold. | No | Restart |
| `DASHBOARD_LOCKOUT_2` | Code default `3600` (1 hr) | Lockout after second threshold. | No | Restart |
| `DASHBOARD_LOCKOUT_3` | Code default `86400` (24 hr) | Lockout after third threshold. | No | Restart |
| `DASHBOARD_RATE_LOGIN` | Code default `5` | Login attempts per minute per IP. | No | Restart |
| `DASHBOARD_RATE_API` | Code default `120` | API requests per minute per IP. | No | Restart |
| `DASHBOARD_ALLOWED_HOSTS` | Empty (allow all) | Comma-separated Host header allowlist. | No | Restart |
| `DASHBOARD_SECURITY_CONTACT` | `security@atlas.local` | Contact for security.txt. | No | Restart |

## Proxy runtime features (optional)

| Variable | Source/default | Meaning | Sensitive? | Restart/reload |
|----------|----------------|---------|------------|----------------|
| `ATLAS_PER_REQUEST_PROVIDER_ENABLED` | Code default `0` | Honour `X-Atlas-Provider` header (`openrouter`, `huggingface`, `nvidia`). | No | Restart (unit must export it) |
| `ATLAS_PER_REQUEST_MODEL_ENABLED` | Code default `0` | Honour `X-Atlas-Model` header (requires provider match or `PER_REQUEST_PROVIDER_ENABLED`). | No | Restart |
| `ATLAS_KEY_AFFINITY_ENABLED` | Code default `0` | Sticky session via `X-Atlas-Key-Affinity` header. | No | Hot (10 s) |
| `ATLAS_KEY_AFFINITY_TTL_SECONDS` | Code default `3600` | Affinity TTL in seconds. | No | Hot (10 s) |
| `ATLAS_HEALTH_PROBE_ENABLED` | Code default `0` | Proactive key health probes. | No | Hot (10 s) |
| `ATLAS_HEALTH_PROBE_INTERVAL` | Code default `60.0` | Probe interval seconds. | No | Hot (10 s) |
| `ATLAS_HEALTH_PROBE_TIMEOUT` | Code default `10.0` | Probe timeout seconds. | No | Hot (10 s) |
| `ATLAS_HEALTH_PROBE_CONCURRENCY` | Code default `4` | Probe concurrency. | No | Hot (10 s) |
| `ATLAS_MIN_HEALTHY_KEYS` | Code default `3` | Minimum healthy keys before reserve promotion. | No | Hot (10 s) |
| `ATLAS_RESERVE_KEYS_FILE` | Empty | Reserve pool key file for automatic promotion. | **Yes** (keys) | Hot (10 s) |
| `ATLAS_CACHE_ENABLED` | Code default `0` | Streaming response cache (semantic deduplication). | No | Hot (10 s) |
| `ATLAS_CACHE_TTL_SECONDS` | Code default `3600` | Cache TTL. | No | Hot (10 s) |
| `ATLAS_CACHE_MAX_ENTRIES` | Code default `1000` | Max cache entries. | No | Hot (10 s) |
| `ATLAS_CACHE_REPLAY_SPEED` | Code default `0` | Millisecond delay between replayed frames. | No | Hot (10 s) |
| `ATLAS_CACHE_HASH_FIELDS` | Code default `messages,model,temperature,stream` | Fields to hash for cache key. | No | Hot (10 s) |
| `SYSTEM_PROMPT_OVERRIDE_ENABLED` | Code default `0` | When `1`, the file `prompt_override.txt` replaces the client system prompt. | No | Hot (10 s) |
| `SYSTEM_PROMPT_REINFORCEMENT_ENABLED` | Code default `0` | Reinforce the override on subsequent turns. | No | Hot (10 s) |
| `SYSTEM_PROMPT_STRIP_HARNESS` | Code default `1` | Strip non-billing harness blocks from client prompt. | No | Hot (10 s) |
| `SYSTEM_PROMPT_KEEP_DEVELOPER` | Code default `0` | Keep developer-role messages (Codex state). | No | Hot (10 s) |
| `SYSTEM_PROMPT_KEEP_MIDSYSTEM` | Code default `0` | Keep mid-conversation system messages. | No | Hot (10 s) |

## Connection pool and timeouts

| Variable | Source/default | Meaning | Sensitive? | Restart/reload |
|----------|----------------|---------|------------|----------------|
| `MAX_CONNECTIONS` | Code default `200` | Max concurrent connections. | No | Restart |
| `MAX_KEEPALIVE_CONNECTIONS` | Code default `100` | Max keep-alive connections. | No | Restart |
| `KEEPALIVE_EXPIRY` | Code default `60.0` | Keep-alive expiry seconds. | No | Hot (10 s) |
| `CONNECT_TIMEOUT` | Code default `15.0` | Upstream connect timeout seconds. | No | Hot (10 s) |
| `READ_TIMEOUT` | Code default `600.0` | Upstream read timeout seconds. | No | Hot (10 s) |
| `WRITE_TIMEOUT` | Code default `300.0` | Upstream write timeout seconds. | No | Hot (10 s) |
| `POOL_TIMEOUT` | Code default `30.0` | Pool acquisition timeout seconds. | No | Hot (10 s) |

## Key health and circuit breaker

| Variable | Source/default | Meaning | Sensitive? | Restart/reload |
|----------|----------------|---------|------------|----------------|
| `ATLAS_PROXY_COOLDOWN_SECONDS` | Code default `45.0` | Initial cooldown after error. | No | Hot (10 s) |
| `COOLDOWN_MAX_SECONDS` | Code default `300.0` | Maximum cooldown cap. | No | Hot (10 s) |
| `ATLAS_PROXY_MAX_ERRORS` | Code default `8` | Errors before suspension. | No | Hot (10 s) |
| `SUSPEND_SECONDS` | Code default `600.0` | Suspension duration seconds. | No | Hot (10 s) |
| `HEALTH_CHECK_INTERVAL` | Code default `60.0` | Pool health check interval. | No | Hot (10 s) |
| `PREWARM_INTERVAL` | Code default `300.0` | Prewarm interval seconds. | No | Hot (10 s) |

## Circuit breaker (disabled by default)

| Variable | Source/default | Meaning | Sensitive? | Restart/reload |
|----------|----------------|---------|------------|----------------|
| `ATLAS_CB_FAILURE_THRESHOLD` | Code default `10` | Failures in window to trip. | No | Hot (10 s) |
| `ATLAS_CB_WINDOW_SECONDS` | Code default `60.0` | Sliding window seconds. | No | Hot (10 s) |
| `ATLAS_CB_RECOVERY_TIMEOUT` | Code default `30.0` | Time in OPEN before HALF_OPEN. | No | Hot (10 s) |
| `ATLAS_CB_HALF_OPEN_REQUESTS` | Code default `3` | Successes in HALF_OPEN to close. | No | Hot (10 s) |

## Upstream provider base URLs (override only if self-hosting)

| Variable | Source/default | Meaning | Sensitive? | Restart/reload |
|----------|----------------|---------|------------|----------------|
| `ATLAS_OPENROUTER_BASE_URL` | Code default `https://openrouter.ai/api/v1` | OpenRouter base URL. | No | Restart |
| `ATLAS_HF_BASE_URL` | Code default `https://router.huggingface.co/v1` | HuggingFace base URL. | No | Restart |
| `ATLAS_NV_BASE_URL` | Code default `https://integrate.api.nvidia.com/v1` | NVIDIA base URL. | No | Restart |

## CORS and payload saving

| Variable | Source/default | Meaning | Sensitive? | Restart/reload |
|----------|----------------|---------|------------|----------------|
| `CORS_ORIGINS` | Code default `http://127.0.0.1:8080,http://localhost:8080` | Allowed origins (comma-separated). | No | Restart |
| `ATLAS_SAVE_PAYLOAD_FILES` | Code default `0` | When `1`, save request/response payloads to `ATLAS_PAYLOAD_DIR`. | No | Hot (10 s) |
| `ATLAS_PAYLOAD_DIR` | Code default `/tmp/atlas_payloads` | Payload save directory. | No | Hot (10 s) |

## Logging

| Variable | Source/default | Meaning | Sensitive? | Restart/reload |
|----------|----------------|---------|------------|----------------|
| `LOG_LEVEL` | Code default `INFO` | Logging level. | No | Restart |
| `LOG_JSON` | Code default `0` | JSON log format when `1`. | No | Restart |
| `LOG_REQUEST_ID` | Code default `1` | Include request ID in logs. | No | Restart |

## Provider key prefixes (for identification only)

| Provider | Prefix | Variable |
|----------|--------|----------|
| OpenRouter | `sk-` | `ATLAS_OPENROUTER_KEYS_FILE` |
| HuggingFace | `hf_` | `ATLAS_HF_KEYS_FILE` |
| NVIDIA | `nvapi-` | `ATLAS_NV_KEYS_FILE` |

## Quick lookup: restart vs hot reload

- **Restart required** (read at process start or by systemd unit): `LISTEN_HOST`, `LISTEN_PORT`, `DASHBOARD_HOST`, `DASHBOARD_PORT`, `ATLAS_PROXY_URL`, `DASHBOARD_PUBLIC_HOST`, `DASHBOARD_PUBLIC_PORT`, `DASHBOARD_PUBLIC_TLS`, `TLS_CERT`, `TLS_KEY`, `DASHBOARD_DATA_DIR`, `DASHBOARD_DB`, `SESSION_IDLE_SECONDS`, `SESSION_ABSOLUTE_SECONDS`, `SETUP_TOKEN_TTL_SECONDS`, `DASHBOARD_AUDIT_HMAC_KEY`, `DASHBOARD_TOTP_KEY`, `DASHBOARD_MAX_SESSIONS`, `DASHBOARD_PASSWORD_HISTORY`, lockout thresholds, rate limits, `DASHBOARD_ALLOWED_HOSTS`, `CORS_ORIGINS`, `LOG_LEVEL`, `LOG_JSON`, `LOG_REQUEST_ID`, `ATLAS_PER_REQUEST_PROVIDER_ENABLED`, `ATLAS_PER_REQUEST_MODEL_ENABLED`, provider base URLs, connection pool sizes and timeouts.

- **Hot-reloaded** (~10 s interval, no restart): provider selection (`ATLAS_PROVIDER`, `runtime_provider.json`), key files, model defaults, `FORCE_DEFAULT_MODEL*`, request logging, optional runtime features, key health/circuit/probe settings, cache settings, system prompt overrides, `ATLAS_API_TOKEN`, `ATLAS_PER_REQUEST_PROVIDER_ENABLED`/`MODEL_ENABLED` only if the running unit exported them.

Use `atlas config` to see the effective resolved configuration at runtime.