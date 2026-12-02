"""Harness-aware request routing.

Maps detected harnesses (claude_code, codex, hermes, cursor, generic) to
per-harness settings read from ``data/harness_config.json``
(config.DATA_DIR — the proxy_data/ path in the old docstring was wrong and
nothing ever read it). Hot-reloads on file change, like the system prompt
override.

Config shape (all fields optional):
{
  "claude_code": {
    "model": "claude-opus-5",
    "force_default": true,
    "reasoning_mode": "dedupe",
    "system_prompt_override_enabled": true
  },
  "codex": {
    "model": "gpt-6-sol",
    "force_default": true,
    "reasoning_mode": "strip"
  }
}

Any harness absent from the file behaves exactly as before (feature off).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Optional

from .config import get_logger

log = get_logger(__name__)

DEFAULT_CONFIG_PATH = "data/proxy_data/harness_config.json"

# Hot-reload state (content-based, like the system prompt override)
_config_mtime: float = 0.0
_config: Dict[str, Any] = {}


@dataclass
class HarnessRoute:
    """Per-harness routing settings (all optional)."""

    model: Optional[str] = None
    force_default: Optional[bool] = None
    reasoning_mode: Optional[str] = None
    system_prompt_override_enabled: Optional[bool] = None
    raw: Dict[str, Any] = field(default_factory=dict)


def _config_path() -> Path:
    from .config import DATA_DIR
    return Path(DATA_DIR) / "harness_config.json"


def _load() -> Dict[str, Any]:
    """Load the harness config from disk. Never raises."""
    p = _config_path()
    if not p.is_file():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            log.warning("harness_config.json: expected a top-level object, got %s", type(data).__name__)
            return {}
        return data
    except Exception as e:
        log.warning("Failed to load harness_config.json: %s", e)
        return {}


def reload() -> bool:
    """Reload the harness config if the file changed.

    Returns True when the config was reloaded. Content-based detection:
    we compare parsed content, not mtime, so rapid writes are not missed.
    """
    global _config, _config_mtime
    p = _config_path()
    try:
        mtime = p.stat().st_mtime if p.exists() else 0.0
    except OSError:
        mtime = 0.0
    if mtime == _config_mtime and _config_mtime != 0.0:
        return False
    new = _load()
    _config_mtime = mtime
    if new != _config:
        _config = new
        log.info("Harness routing config loaded (%d harness entries)", len(_config))
        return True
    return False


def get_route(harness_name: str) -> Optional[HarnessRoute]:
    """Return the routing settings for a harness, or None when not configured."""
    if not _config:
        return None
    entry = _config.get(harness_name)
    if not isinstance(entry, dict):
        return None
    return HarnessRoute(
        model=entry.get("model"),
        force_default=entry.get("force_default"),
        reasoning_mode=entry.get("reasoning_mode"),
        system_prompt_override_enabled=entry.get("system_prompt_override_enabled"),
        raw=entry,
    )


def all_harnesses() -> list[str]:
    """Harness names present in the config (for status endpoints)."""
    return sorted(_config.keys())