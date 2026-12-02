"""Tests for the per-harness routing toggles (harness_config.json).

Covers what the dashboard endpoints are a thin wrapper around: the atomic
write, the three-state semantics (entry absent / field set / field cleared),
the effective-value resolution against the live global flags, and the
validation that keeps a typo from silently re-routing a harness.

The proxy-side consumption of these fields is pinned separately in
tests/test_harness_hermes_workaround.py.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

_ROOT = str(Path(__file__).resolve().parents[1] / "dashboard")
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import pytest  # noqa: E402

from api.services import harness_routing_service as svc  # noqa: E402


@pytest.fixture
def cfg_path(tmp_path, monkeypatch):
    p = tmp_path / "harness_config.json"
    monkeypatch.setattr(svc, "_config_path", lambda: p)
    return p


@pytest.fixture
def live_global(monkeypatch):
    """The running proxy reports both global flags ON (the 1/1 posture)."""
    monkeypatch.setattr(svc.proxy_client, "health", lambda: {
        "force_default_model": True,
        "system_prompt_override_enabled": True,
    })


def test_known_names_always_present(cfg_path):
    names = {h["name"] for h in svc.get_state()["harnesses"]}
    assert {"claude_code", "codex", "hermes", "cursor", "generic"} <= names


def test_update_writes_entry_and_effective_state(cfg_path, live_global):
    state = svc.update("hermes", force_default=False,
                       system_prompt_override_enabled=False)
    row = next(h for h in state["harnesses"] if h["name"] == "hermes")
    assert row["configured"] is True
    assert row["force_default"] is False
    assert row["system_prompt_override_enabled"] is False
    assert row["effective_force_default"] is False   # entry beats global ON
    assert row["effective_override"] is False
    raw = json.loads(cfg_path.read_text())
    assert raw == {"hermes": {"force_default": False,
                              "system_prompt_override_enabled": False}}


def test_absent_entry_falls_back_to_global(cfg_path, live_global):
    state = svc.get_state()
    row = next(h for h in state["harnesses"] if h["name"] == "codex")
    assert row["configured"] is False
    assert row["force_default"] is None
    assert row["effective_force_default"] is True    # global ON shows through


def test_partial_update_keeps_other_field(cfg_path, live_global):
    svc.update("codex", force_default=False)
    state = svc.update("codex", system_prompt_override_enabled=False)
    row = next(h for h in state["harnesses"] if h["name"] == "codex")
    assert row["force_default"] is False
    assert row["system_prompt_override_enabled"] is False


def test_field_none_clears_only_that_field(cfg_path, live_global):
    svc.update("cursor", force_default=True, system_prompt_override_enabled=True)
    svc.update("cursor", force_default=None)
    row = next(h for h in svc.get_state()["harnesses"] if h["name"] == "cursor")
    assert row["force_default"] is None                  # cleared -> global
    assert row["effective_force_default"] is True
    assert row["effective_override"] is True            # other field kept its True


def test_both_none_removes_entry(cfg_path, live_global):
    svc.update("hermes", force_default=False, system_prompt_override_enabled=False)
    state = svc.update("hermes", force_default=None,
                       system_prompt_override_enabled=None)
    row = next(h for h in state["harnesses"] if h["name"] == "hermes")
    assert row["configured"] is False
    assert "hermes" not in json.loads(cfg_path.read_text())


def test_absent_field_is_noop(cfg_path, live_global):
    svc.update("codex", force_default=False)
    state = svc.update("codex")  # nothing sent -> nothing changes
    row = next(h for h in state["harnesses"] if h["name"] == "codex")
    assert row["configured"] is True
    assert row["force_default"] is False
    assert row["effective_override"] is True        # still global for override


def test_reset_drops_entry_and_empty_file(cfg_path, live_global):
    svc.update("hermes", force_default=False)
    state = svc.reset("hermes")
    assert not cfg_path.exists()          # empty config -> no file at all
    row = next(h for h in state["harnesses"] if h["name"] == "hermes")
    assert row["effective_force_default"] is True       # back to global


def test_reset_keeps_other_entries(cfg_path, live_global):
    svc.update("hermes", force_default=False)
    svc.update("codex", force_default=True)
    svc.reset("hermes")
    raw = json.loads(cfg_path.read_text())
    assert raw == {"codex": {"force_default": True}}


def test_unknown_harness_rejected(cfg_path, live_global):
    with pytest.raises(ValueError):
        svc.update("not-a-harness", force_default=False)
    with pytest.raises(ValueError):
        svc.reset("not-a-harness")


def test_non_bool_rejected(cfg_path, live_global):
    with pytest.raises(ValueError):
        svc.update("hermes", force_default="false")  # type: ignore[arg-type]


def test_proxy_unreachable_degrades(cfg_path, monkeypatch):
    monkeypatch.setattr(svc.proxy_client, "health", lambda: None)
    state = svc.get_state()
    assert state["global"]["reachable"] is False
    row = next(h for h in state["harnesses"] if h["name"] == "hermes")
    assert row["effective_force_default"] is False     # global unknown -> off
    assert state["path"].endswith("harness_config.json")


def test_extra_entries_surface_in_state(cfg_path, live_global):
    cfg_path.write_text(json.dumps({"future_harness": {"force_default": True}}))
    names = {h["name"] for h in svc.get_state()["harnesses"]}
    assert "future_harness" in names
