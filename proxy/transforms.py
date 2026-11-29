"""Pluggable request/response transform pipeline.

Users drop small Python modules into ``data/transforms/`` and reference them
by name. Each module exposes one or both of:

    def transform_request(body: dict, ctx: dict) -> dict | None
    def transform_response(body: dict, ctx: dict) -> dict | None

``body`` is the already-translated OpenAI-format payload (a dict); ``ctx``
carries read-only request metadata (harness, provider, request_id, model).
Return a new dict to replace the body, or None to leave it untouched.

Transform selection, in priority order:
  1. Per-request header ``X-Atlas-Transforms: a,b,c``
  2. The ``default'' key in ``data/transforms/pipeline.json``
  3. No transforms (feature off)

Config (``data/transforms/pipeline.json``):
    {
      "default": ["strip_reasoning", "inject_system_prompt"],
      "disabled": ["experimental_transform"]
    }

Hot-reloaded on file change (content-based), like the system prompt
override. Discovered via ``GET /health/transforms``.

Security note: transform files are arbitrary Python and run in-process.
Only load transforms you trust — the directory is operator-controlled,
exactly like ``prompt_override.txt``. Files are never loaded from a path
supplied by a client.
"""

from __future__ import annotations

import importlib.util
import json
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .config import DATA_DIR, get_logger

log = get_logger(__name__)

TRANSFORMS_DIR = Path(DATA_DIR) / "transforms"
PIPELINE_FILE = TRANSFORMS_DIR / "pipeline.json"

_HOOKS = ("transform_request", "transform_response")

# Hot-reload state (content-based, like harness_routing).
_config_mtime: float = 0.0
_config: Dict[str, Any] = {}
# module name -> module object (cache; re-imported when its file changes)
_loaded: Dict[str, Any] = {}
_file_mtimes: Dict[str, float] = {}


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

def _load_config() -> Dict[str, Any]:
    """Load pipeline.json. Never raises."""
    if not PIPELINE_FILE.is_file():
        return {}
    try:
        data = json.loads(PIPELINE_FILE.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            log.warning("transforms/pipeline.json: expected an object, got %s", type(data).__name__)
            return {}
        return data
    except Exception as e:
        log.warning("Failed to load transforms/pipeline.json: %s", e)
        return {}


def reload() -> bool:
    """Reload the pipeline config if it changed. Returns True on change."""
    global _config, _config_mtime
    try:
        mtime = PIPELINE_FILE.stat().st_mtime if PIPELINE_FILE.exists() else 0.0
    except OSError:
        mtime = 0.0
    if mtime == _config_mtime and _config_mtime != 0.0:
        return False
    new = _load_config()
    _config_mtime = mtime
    if new != _config:
        _config = new
        log.info(
            "Transform pipeline config loaded (default=%s, disabled=%s)",
            new.get("default", []), new.get("disabled", []),
        )
        return True
    return False


# ---------------------------------------------------------------------------
# Loading a transform module
# ---------------------------------------------------------------------------

def _module_path(name: str) -> Path:
    """Resolve a transform name to its file, refusing traversal.

    Only ``<name>.py`` inside TRANSFORMS_DIR is loadable.
    """
    safe = name.replace("/", "_").replace("\\", "_").replace("..", "_")
    return TRANSFORMS_DIR / f"{safe}.py"


def _load_module(name: str) -> Optional[Any]:
    """Import (or re-import, when changed) a transform module."""
    path = _module_path(name)
    if not path.is_file():
        log.debug("transform '%s' not found at %s", name, path)
        return None
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return None

    cached = _loaded.get(name)
    if cached is not None and _file_mtimes.get(name) == mtime:
        return cached

    mod_name = f"atlas_transform_{name}"
    try:
        spec = importlib.util.spec_from_file_location(mod_name, path)
        if spec is None or spec.loader is None:
            log.warning("Cannot load transform '%s' from %s", name, path)
            return None
        module = importlib.util.module_from_spec(spec)
        sys.modules[mod_name] = module
        spec.loader.exec_module(module)
    except Exception as e:
        log.warning("Failed to import transform '%s': %s", name, e)
        return None

    _loaded[name] = module
    _file_mtimes[name] = mtime
    return module


# ---------------------------------------------------------------------------
# Pipeline execution
# ---------------------------------------------------------------------------

def _hook(module: Any, hook: str) -> Any:
    fn = getattr(module, hook, None)
    return fn if callable(fn) else None


def apply(
    name: str,
    body: Optional[dict],
    ctx: dict,
) -> Optional[dict]:
    """Run one transform's request/response hook on *body*.

    A transform module is expected to implement ``transform_request`` and/or
    ``transform_response``; the caller passes the hook name here.
    A transform may return None to pass the body through untouched, raise to
    skip itself (logged), or return a dict to replace the body.
    """
    if not isinstance(body, dict):
        return body
    module = _load_module(name)
    if module is None:
        return body
    hook = _hook(module, ctx.get("hook", "transform_request"))
    if hook is None:
        log.debug("transform '%s' has no hook %s", name, ctx.get("hook"))
        return body
    try:
        out = hook(body, ctx)
    except Exception as e:  # noqa: BLE001 - one bad transform must not break the request
        log.warning("transform '%s' raised (%s); passing through", name, e)
        return body
    if out is None:
        return body
    if not isinstance(out, dict):
        log.warning("transform '%s' returned %s (expected dict or None); ignoring", name, type(out).__name__)
        return body
    return out


def apply_pipeline(
    names: List[str],
    body: Optional[dict],
    ctx: dict,
) -> Optional[dict]:
    """Run a list of transforms in order, threading the body through."""
    for name in names:
        body = apply(name, body, ctx)
    return body


def _enabled_names() -> set[str]:
    return set(_config.get("disabled", []) or [])


def resolve_selections(header_value: Optional[str]) -> List[str]:
    """Resolve the effective transform list for a request.

    Priority: X-Atlas-Transforms header → pipeline.json ``default`` key.
    Disabled entries are filtered out. Returns [] when nothing applies.
    """
    raw: Optional[str] = None
    if header_value:
        raw = header_value
    elif _config.get("default"):
        raw = _config["default"]

    if not raw:
        return []
    if isinstance(raw, str):
        parts = [p.strip() for p in raw.split(",") if p.strip()]
    elif isinstance(raw, list):
        parts = [str(p).strip() for p in raw if str(p).strip()]
    else:
        return []

    disabled = _enabled_names()
    return [p for p in parts if p not in disabled]


# ---------------------------------------------------------------------------
# Introspection
# ---------------------------------------------------------------------------

def discover() -> Dict[str, Any]:
    """List available transform files and whether they expose a hook."""
    out: Dict[str, Any] = {"available": [], "configured_default": _config.get("default", []), "disabled": sorted(_enabled_names())}
    if not TRANSFORMS_DIR.is_dir():
        return out
    for path in sorted(TRANSFORMS_DIR.glob("*.py")):
        name = path.stem
        if name.startswith("_"):
            continue
        module = _load_module(name)
        hooks = [h for h in _HOOKS if _hook(module, h)] if module else []
        out["available"].append({"name": name, "hooks": hooks})
    return out


def get_stats() -> Dict[str, Any]:
    return {
        "transforms_dir": str(TRANSFORMS_DIR),
        "pipeline_file": str(PIPELINE_FILE),
        "loaded_modules": sorted(_loaded.keys()),
        "config": _config,
    }