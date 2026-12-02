"""Harness routing service — the per-harness force/override toggles.

Reads and writes ``data/harness_config.json`` — the file the PROXY hot-reloads
every 10 seconds (``proxy/harness_routing.py``). The dashboard therefore never
touches the proxy process: a write here is picked up by the data plane on its
next reload. No proxy restart, no .env edit.

This replaces the old coupled "Godmode" toggle, which rewrote the GLOBAL
``FORCE_DEFAULT_MODEL`` + ``SYSTEM_PROMPT_OVERRIDE_ENABLED`` pair in .env
(restart required, all harnesses at once). A per-harness entry applies only to
the named harness; every other client keeps the global flags exactly as they
are. Verified live: an entry with ``false``/``false`` lets Hermes through
untouched while generic clients are still forced + overridden.

State semantics (mirroring proxy/harness_routing.py::get_route):
  entry absent                      -> global flags apply
  field present (true/false)        -> that field overrides the global flag
  field absent in an existing entry -> that field falls back to global
So the toggle's "effective" state is the per-harness value when set, else the
live global flag (read from the proxy's /health).
"""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import proxy_client

# Harness names detect_harness() can produce (proxy/system_prompt.py).
# generic is the fallback; entries for it are honoured the same way.
KNOWN_HARNESSES = ("claude_code", "codex", "hermes", "cursor", "generic")

# Toggleable fields. model/reasoning_mode exist in the schema but are not
# operator toggles — they stay editable in the JSON only.
_BOOL_FIELDS = ("force_default", "system_prompt_override_enabled")


def _proxy_routing_path() -> Optional[Path]:
    """The path the PROXY actually reads — reuse its own resolver if importable."""
    try:
        from proxy.harness_routing import _config_path
        return Path(_config_path())
    except Exception:
        return None


def _config_path() -> Path:
    """Resolve the harness_config.json path; never raises."""
    p = _proxy_routing_path()
    if p is not None:
        return p
    # Fallback: mirror proxy.config.DATA_DIR resolution without proxy.config
    # (keeps this service importable in a dashboard-only checkout).
    data = os.environ.get("ATLAS_DATA_DIR") or os.environ.get("DATA_DIR")
    if data:
        return Path(data) / "harness_config.json"
    return Path(__file__).resolve().parents[3] / "data" / "harness_config.json"


def _load_raw() -> Dict[str, Any]:
    """Read the file; a missing or broken file is an empty config."""
    try:
        p = _config_path()
        if not p.is_file():
            return {}
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _write_raw(cfg: Dict[str, Any]) -> None:
    """Atomic write (tmp + os.replace in the same dir) — the proxy hot-reload
    is content-based, so replace-in-place keeps it from ever seeing a torn file."""
    p = _config_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".harness_config.", dir=str(p.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
            f.write("\n")
        os.replace(tmp, p)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _known_names() -> List[str]:
    names = list(KNOWN_HARNESSES)
    for name in _load_raw():
        if name not in names:
            names.append(name)
    return names


def get_state() -> Dict[str, Any]:
    """Per-harness entry state + the live global flags (from proxy /health)."""
    raw = _load_raw()
    health = proxy_client.health() or {}
    global_force = bool(health.get("force_default_model"))
    global_override = bool(health.get("system_prompt_override_enabled"))
    harnesses = []
    for name in _known_names():
        entry = raw.get(name) if isinstance(raw.get(name), dict) else {}
        force = entry.get("force_default")
        override = entry.get("system_prompt_override_enabled")
        harnesses.append({
            "name": name,
            "configured": bool(entry),
            "model": entry.get("model"),
            "reasoning_mode": entry.get("reasoning_mode"),
            "force_default": force if isinstance(force, bool) else None,
            "system_prompt_override_enabled":
                override if isinstance(override, bool) else None,
            "effective_force_default":
                force if isinstance(force, bool) else global_force,
            "effective_override":
                override if isinstance(override, bool) else global_override,
        })
    return {
        "path": str(_config_path()),
        "global": {
            "force_default_model": global_force,
            "system_prompt_override_enabled": global_override,
            "reachable": health != {},
        },
        "harnesses": harnesses,
    }


_UNSET = object()


def update(harness: str, *, force_default: Any = _UNSET,
           system_prompt_override_enabled: Any = _UNSET) -> Dict[str, Any]:
    """Set/clear the per-harness toggles for one harness. Returns get_state().

    Three-valued per field: ``_UNSET`` (argument not passed) leaves the field
    untouched, ``None`` clears it (falls back to the global flag), a bool sets
    it. The route maps absent JSON keys to ``_UNSET`` and explicit JSON nulls
    to ``None`` (pydantic ``model_fields_set``), so "don't touch" and "wipe"
    stay distinguishable over the API. An entry that ends up empty is removed
    entirely.
    Raises ValueError for unknown harness names or non-bool values — a typo
    must never silently rewrite routing for every client.
    """
    if harness not in KNOWN_HARNESSES:
        raise ValueError(f"Unknown harness: {harness!r}")
    fields = {
        "force_default": force_default,
        "system_prompt_override_enabled": system_prompt_override_enabled,
    }
    for k, v in fields.items():
        if v is not _UNSET and v is not None and not isinstance(v, bool):
            raise ValueError(f"{k} must be a boolean, null, or absent")

    cfg = _load_raw()
    current = cfg.get(harness)
    entry = dict(current) if isinstance(current, dict) else {}
    for k, v in fields.items():
        if v is _UNSET:
            continue
        if v is None:
            entry.pop(k, None)
        else:
            entry[k] = v
    if entry:
        cfg[harness] = entry
    else:
        cfg.pop(harness, None)
    _write_raw(cfg)
    return get_state()


def reset(harness: str) -> Dict[str, Any]:
    """Drop the whole entry — the harness returns to the global flags."""
    if harness not in KNOWN_HARNESSES:
        raise ValueError(f"Unknown harness: {harness!r}")
    cfg = _load_raw()
    cfg.pop(harness, None)
    if cfg:
        _write_raw(cfg)
    else:
        try:
            _config_path().unlink()
        except OSError:
            pass
    return get_state()