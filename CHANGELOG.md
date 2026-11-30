# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- **Startup Launcher** (`setup/startup_launcher.py`, `start-atlas.sh`, `start-atlas.ps1`)
  - One-command local launcher for the Atlas proxy and dashboard
  - Starts both services in child processes and verifies their loopback health endpoints
  - Opens the dashboard in the browser automatically
  - `--check` flag to validate configuration without starting services
  - `--no-open` flag to start services without opening a browser
  - Ctrl+C stops only the processes started by this launcher
  - Reads `.env` as simple KEY=VALUE data (no shell expansion/execution)
  - Enforces loopback-only binds (`127.0.0.1`) for both proxy and dashboard
  - Hermes-compatible defaults: `FORCE_DEFAULT_MODEL=0`, `SYSTEM_PROMPT_OVERRIDE_ENABLED=0`
  - Dependency preflight: verifies all required Python modules before starting
  - Cross-platform listener verification via `/proc/net/tcp` (Linux), `lsof` (macOS), `netstat` (Windows)
  - Validates existing healthy listeners are loopback-only before starting

- **Startup Launcher Tests** (`tests/test_startup_launcher.py`)
  - 10 unit tests covering environment safety, wrapper existence, and loopback verification
  - Tests for `.env` parser safety (no shell injection)
  - Tests for loopback enforcement on both proxy and dashboard
  - Tests for proc net tcp listener parser
  - Tests for `_require_loopback_listener` function

- **Documentation** (`README.md`)
  - Complete install/start/safety/CLI documentation
  - First-time setup instructions
  - Safety and behavior notes
  - Manual management commands

### Changed
- **Proxy Main** (`proxy/main.py`)
  - Fixed import: `load_keys` now correctly imported from `.keypool` instead of `.config`

### Security
- Loopback-only enforcement for unauthenticated proxy API (port 8788) and dashboard API (port 8080)
- `.env` file parsed as data only — no shell evaluation
- Process environment overrides `.env` values
- Logs appended under `data/` — no credentials written

---

## [0.2.0] - 2026-11-28

### Added
- **Dashboard Request Logging** (`proxy/request_logger.py`)
  - JSONL request log with per-request analytics (provider, model, latency, status)
  - Admin endpoint `/admin/request-log` with filtering and stats
  - RequestLoggingMiddleware for automatic per-request logging

- **Dashboard Admin Endpoints** (`proxy/routes.py`)
  - `/admin/requests/clear` - clear request log
  - `/admin/request-log` - inspect analytics with filtering
  - Improved health endpoint with rate limiting (429 on abuse)

- **Circuit Breaker** (`proxy/circuit.py`)
  - Per-provider circuit breaker with CLOSED/OPEN/HALF_OPEN states
  - Configurable failure threshold, recovery timeout, half-open requests
  - Excluded status codes (4xx client errors don't trip breaker)

- **Dashboard Inspector Pages** (frontend)
  - System page with health checks and live proxy status
  - Request log viewer with filtering
  - Security page with audit chain verification

- **IP Rate Limiting** (`proxy/rate_limit.py`)
  - Per-IP sliding window rate limiter
  - Applied to health endpoint and admin endpoints

### Changed
- **Dashboard Authentication** - Argon2 password hashing, TOTP, session management
- **Proxy Multi-Provider Support** - OpenRouter, HuggingFace, NVIDIA providers with independent key pools
- **Key Management** - Hot-reload of keys from file, content-based change detection

### Security
- Loopback-only defaults for all unauthenticated endpoints
- Argon2 password hashing with rehash detection
- TOTP secrets AES-GCM encrypted at rest
- HMAC-chained audit log
- Exponential lockout on failed logins
- CSP, Permissions-Policy, COOP/CORP/COEP, HSTS preload headers

---

## [0.1.0] - 2026-11-27

### Added
- Initial release of Sharing_atlas proxy
- OpenRouter, HuggingFace, NVIDIA provider support
- Key pool with health checking and automatic failover
- Systemd/user service management via `atlas` CLI
- Dashboard with admin authentication

### Security
- `.env` injection hardening (newline/null byte rejection)
- Pre-auth admin seizure fix (setup token required)
- Key file permissions (0600)