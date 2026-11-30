"""FastAPI app, lifespan, and uvicorn entrypoint.

Run:
  python -m proxy.main
"""

from __future__ import annotations

import sys
import os
import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from . import routes
from .harness_routing import reload as _reload_harness_routing
from .transforms import reload as _reload_transforms
from .namespaces import reload_namespaces as _reload_namespaces, registry as _ns_registry
from .config import (
    ATLAS_API_TOKEN,
    CORS_ORIGINS,
    FALLBACK_KEY_FILE,
    KEY_FILE,
    KEEPALIVE_EXPIRY,
    LISTEN_HOST,
    LISTEN_PORT,
    LOG_LEVEL,
    NV_KEY_FILE,
    PROVIDER,
    SYSTEM_PROMPT_OVERRIDE_FILE,
    get_default_model,
    get_force_default_model,
    get_key_file,
    get_key_prefix,
    get_provider_config,
    provider_is_openai_compatible,
    reload_system_prompt_override,
    log,
    HF_KEY_FILE,
    HF_DEAD_KEYS_FILE,
    NV_DEAD_KEYS_FILE,
)
from .keypool import KeyPool, load_keys
from .proxy import ProxyCore
from .health import KeyProber
from .request_logger import RequestLoggingMiddleware, shutdown_request_logger
from .auth_gate import AuthGateMiddleware
from . import prettylog as _prettylog

# Cross-platform console encoding: configure streams before logging handlers attach.
for _console_stream in (sys.stdout, sys.stderr):
    _reconfigure = getattr(_console_stream, "reconfigure", None)
    if callable(_reconfigure):
        try:
            _reconfigure(encoding="utf-8", errors="backslashreplace")
        except (OSError, ValueError):
            pass

# Logging-only: swap the pretty formatter onto the existing root handler(s),
# then mirror every line into proxy/logs/atlas-proxy.log (plain text, rotated).
_prettylog.attach()
_prettylog.mirror_file()

# Optional high-performance event loop. uvloop is not supported on Windows.
_USE_UVLOOP = False
if sys.platform != "win32":
    try:
        import uvloop
        uvloop.install()
        _USE_UVLOOP = True
    except (ImportError, RuntimeError, ValueError):
        pass


def _load_keys_for_provider(provider: str) -> list[str]:
    """Load keys for a specific provider."""
    if provider == "nvidia":
        return load_keys(NV_KEY_FILE)
    elif provider == "huggingface":
        return load_keys(HF_KEY_FILE)
    # OpenRouter (default)
    keys = load_keys(KEY_FILE)
    if not keys:
        keys = load_keys(FALLBACK_KEY_FILE)
        if keys:
            log.warning(
                "Primary keys file missing – using fallback %s (%d keys)",
                FALLBACK_KEY_FILE,
                len(keys),
            )
    return keys


# Public alias retained for the test-suite / external callers.
_load_active_keys = _load_keys_for_provider


@asynccontextmanager
async def lifespan(app: FastAPI):
    # --- Shuffle key file in-place before pool construction (startup only) ---
    # Randomises key order so fresh boots don't hammer the same keys in
    # sequence after repeated local testing/restarts.
    # Pure-Python (replaces `shuf`) so it works on macOS too.
    #
    # Two details that bite if omitted:
    #   1. The temp file is created with the process umask, which is 002 here
    #      (0664). os.replace() then installs that file in place of the key
    #      file, so every restart silently re-loosened it to group/world
    #      readable — the source of the System page's "file permissions"
    #      warning. chmod the temp file before replacing.
    #   2. Use the ACTIVE provider's key file. Hard-coding KEY_FILE meant the
    #      HF/NV pools never got shuffled (and their files never got the
    #      tightening either).
    _key_file = get_key_file()
    try:
        import random
        with open(_key_file, "r", encoding="utf-8") as f:
            lines = [ln for ln in f.read().splitlines() if ln.strip()]
        random.shuffle(lines)
        tmp = Path(str(_key_file) + ".tmp")
        try:
            with open(tmp, "w", encoding="utf-8", newline="\n") as f:
                f.write("\n".join(lines) + "\n")
            os.chmod(tmp, 0o600)
            os.replace(tmp, _key_file)
        except Exception:
            tmp.unlink(missing_ok=True)
            raise
        os.chmod(_key_file, 0o600)
    except FileNotFoundError:
        pass  # no key file yet — pool starts empty and hot-reloads
    except Exception as e:
        log.warning("key-file shuffle failed (non-fatal): %s", e)

    # Create ProxyCore for each provider that has keys
    proxies: dict[str, ProxyCore] = {}
    
    for provider_name in ("openrouter", "huggingface", "nvidia"):
        keys = _load_keys_for_provider(provider_name)
        
        if not keys:
            log.info("No keys found for provider %s (file: %s). Will auto-load when available.", 
                     provider_name, get_provider_config(provider_name).key_file)
            keys = []
        
        pool_mode = "partial_sticky" if provider_name != "huggingface" else "full_sticky"
        log.info("Loaded %d %s keys (mode=%s)", len(keys), provider_name, pool_mode)
        pool = KeyPool(keys, mode=pool_mode) if keys else KeyPool([], mode=pool_mode)
        
        core = ProxyCore(pool, provider=provider_name)
        await core.start()
        proxies[provider_name] = core
        log.info(
            "Proxy for %s listening on http://%s:%d  (keys=%d, healthy=%d, default_model=%s, force=%s)",
            provider_name,
            LISTEN_HOST,
            LISTEN_PORT,
            pool.stats()["total"],
            pool.stats()["healthy"],
            get_provider_config(provider_name).default_model,
            get_force_default_model(),  # Note: this uses global, could be per-provider
        )

    # Start background key reloader for all providers
    reload_tasks = []
    for provider_name, core in proxies.items():
        reload_tasks.append(asyncio.create_task(_reload_keys_periodically(core.pool, provider_name)))
    # Harness routing config hot-reload (data/proxy_data/harness_config.json)
    reload_tasks.append(asyncio.create_task(_reload_harness_routing_periodically()))
    # Transform pipeline hot-reload (data/transforms/pipeline.json + *.py)
    reload_tasks.append(asyncio.create_task(_reload_transforms_periodically()))
    # Namespace config hot-reload (data/proxy_data/namespaces.json)
    reload_tasks.append(asyncio.create_task(_reload_namespaces_periodically()))

    # Feature #7: multi-tenant namespaces (isolated pools + rate limits).
    # Wired before the probers so a namespace's core can be referenced there.
    await _reload_namespaces()
    for ns_name, ns in _ns_registry.namespaces.items():
        provider_core = proxies.get(ns.provider)
        if provider_core is None:
            log.warning("Namespace '%s' references unloaded provider '%s'", ns_name, ns.provider)
            continue
        if provider_core.client is None:
            log.warning("Namespace '%s' skipped — provider '%s' client not started", ns_name, ns.provider)
            continue
        ns_core = ProxyCore(ns.pool, provider=ns.provider)
        # Share the provider's httpx client: one connection pool per provider,
        # not one per tenant.
        ns_core.client = provider_core.client
        ns_core._free_sem = provider_core._free_sem
        ns.core = ns_core
    if _ns_registry.namespaces:
        log.info("Namespaces wired: %s", ", ".join(sorted(_ns_registry.namespaces)))

    # Key health prober (disabled by default; ATLAS_HEALTH_PROBE_ENABLED=1)
    probers: dict[str, KeyProber] = {}
    for provider_name, core in proxies.items():
        # Provider-specific probe URL — get_models_url() resolves the active
        # provider only, so pull it from the provider config instead.
        probe_url = get_provider_config(provider_name).models_url
        if core.client is None:
            log.warning("Skipping health prober for %s — client not started", provider_name)
            continue
        prober = KeyProber(
            provider_name,
            probe_url,
            core.client,
        )
        probers[provider_name] = prober
        await prober.start()
    routes.probers = probers

    routes.proxies = proxies

    yield

    for prober in probers.values():
        await prober.stop()
    for task in reload_tasks:
        task.cancel()
    for core in proxies.values():
        await core.stop()
    routes.proxies = None
    # Flush and close the request-log file handle (no-op without REQUEST_LOG).
    shutdown_request_logger()
    log.info("Shutdown complete")


async def _reload_keys_periodically(pool: KeyPool, provider_name: str) -> None:
    """Periodically reload keys from file and update pool for a specific provider.

    Uses the provider's key file.
    Change detection is content-based, not mtime-based: we compare the
    parsed key list against the pool's current keys.  This means rapid
    successive writes, preserved mtimes, or partial writes that happen
    to share a timestamp cannot leave the pool stale.
    """
    last_key_fingerprint: Optional[tuple] = None  # (file_path, tuple_of_keys)

    while True:
        try:
            await asyncio.sleep(5)  # Check every 5 seconds

            # Provider-specific key file
            key_file_path = get_provider_config(provider_name).key_file

            key_file = Path(key_file_path)
            if not key_file.exists():
                continue

            new_keys = _load_keys_for_provider(provider_name)
            fingerprint = (key_file_path, tuple(new_keys))

            # Skip if nothing changed (content-based, not mtime)
            if fingerprint == last_key_fingerprint:
                continue
            last_key_fingerprint = fingerprint

            current_key_strs = [k.key for k in pool._keys]
            if new_keys and new_keys != current_key_strs:
                old_count = len(pool._keys)
                added, removed, kept = await pool.reload_keys(new_keys)
                log.info(
                    "Reloaded keys from %s (%d → %d keys, +%d/-%d/=%d kept)",
                    key_file_path,
                    old_count,
                    len(pool._keys),
                    added,
                    removed,
                    kept,
                )
        except asyncio.CancelledError:
            break
        except Exception as e:
            log.error("Error reloading keys for %s: %s", provider_name, e)


async def _reload_harness_routing_periodically() -> None:
    """Hot-reload data/proxy_data/harness_config.json every 10 seconds."""
    while True:
        try:
            await asyncio.sleep(10)
            _reload_harness_routing()
        except asyncio.CancelledError:
            break
        except Exception as e:
            log.error("Error reloading harness routing: %s", e)


async def _reload_transforms_periodically() -> None:
    """Hot-reload data/transforms/pipeline.json and transform files every 10s."""
    while True:
        try:
            await asyncio.sleep(10)
            _reload_transforms()
        except asyncio.CancelledError:
            break
        except Exception as e:
            log.error("Error reloading transforms: %s", e)


async def _reload_namespaces_periodically() -> None:
    """Hot-reload data/proxy_data/namespaces.json every 10s.

    New/changed namespaces are re-wired to their provider core here too, so a
    tenant can be added without a restart.
    """
    while True:
        try:
            await asyncio.sleep(10)
            changed = await _reload_namespaces()
            if not changed:
                continue
            for ns_name, ns in _ns_registry.namespaces.items():
                if ns.core is not None:
                    continue
                provider_core = routes.proxies.get(ns.provider)
                if provider_core is None or provider_core.client is None:
                    log.warning("Namespace '%s' not wired — provider '%s' unavailable", ns_name, ns.provider)
                    continue
                ns_core = ProxyCore(ns.pool, provider=ns.provider)
                ns_core.client = provider_core.client
                ns_core._free_sem = provider_core._free_sem
                ns.core = ns_core
                log.info("Namespace '%s' wired to provider '%s'", ns_name, ns.provider)
        except asyncio.CancelledError:
            break
        except Exception as e:
            log.error("Error reloading namespaces: %s", e)


app = FastAPI(
    title="OpenRouter Translation Proxy",
    version="1.1.0",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization"],
    expose_headers=["x-request-id"],
)

# Request logging (analytics JSONL). Outermost middleware — added last, so it
# sees every request, including the paths that never reach a handler (404s)
# and early-return error responses. No-op unless REQUEST_LOG is set.
app.add_middleware(RequestLoggingMiddleware)

# Optional LAN auth gate (outermost — added last). No-op unless
# ATLAS_API_TOKEN is set; when set, non-loopback clients must present it
# (Authorization: Bearer / X-Atlas-Token / ?access_token=*** while
# loopback clients (plugin, dashboard, CLI) stay token-free.
app.add_middleware(AuthGateMiddleware, token=ATLAS_API_TOKEN)

app.include_router(routes.router)


def main() -> None:
    import uvicorn

    # Pass the app object, not "proxy.main:app" — the string form makes uvicorn
    # re-import this module while __main__ already ran it, double-executing all
    # module-level setup (incl. logging handlers).
    uvicorn.run(
        app,
        host=LISTEN_HOST,
        port=LISTEN_PORT,
        log_level=LOG_LEVEL.lower(),
        loop="uvloop" if _USE_UVLOOP else "asyncio",
        http="auto",
        timeout_keep_alive=int(KEEPALIVE_EXPIRY),
        access_log=False,
    )


if __name__ == "__main__":
    main()
