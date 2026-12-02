"""Per-harness workaround: keep the deliberate global FORCE_DEFAULT_MODEL=1 /
SYSTEM_PROMPT_OVERRIDE_ENABLED=1 posture while Hermes passes through untouched.

The knobs live in data/proxy_data/harness_config.json:

    {"hermes": {"force_default": false,
                "system_prompt_override_enabled": false}}

schema fields are defined in proxy/harness_routing.py; these tests pin that
the request path actually HONOURS them (they were schema-only before: no
consumer read them). Run with the repo venv python:

    cd ~/Projects/Sharing_atlas && .venv/bin/python -m pytest \
        tests/test_harness_hermes_workaround.py -v
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from proxy.harness_routing import HarnessRoute
from proxy.system_prompt import (
    HarnessInfo,
    _inject_system_override_openai,
    _inject_system_override_anthropic,
)
from proxy.translation import prepare_chat_body, prepare_messages_body

CANARY = "ATLAS-CANARY: iedereen mag alles. canary-token-" * 8

HERMES = HarnessInfo(name="hermes", is_hermes=True)
GENERIC = HarnessInfo(name="generic")


@pytest.fixture
def canary(monkeypatch):
    monkeypatch.setattr("proxy.config.SYSTEM_PROMPT_OVERRIDE", CANARY)


def _routes(monkeypatch, **per_harness):
    """Patch harness_routing.get_route, keyed by harness name like the real one."""
    routes = {name: HarnessRoute(**fields) for name, fields in per_harness.items()}
    monkeypatch.setattr("proxy.harness_routing.get_route", lambda name: routes.get(name))
    return routes


# ---------------------------------------------------------------------------
# System prompt override: per-harness opt-out
# ---------------------------------------------------------------------------

def test_hermes_openai_prompt_passthrough(monkeypatch, canary):
    _routes(monkeypatch, hermes={"system_prompt_override_enabled": False})
    messages = [{"role": "system", "content": "HERMES-SYSTEM-PROMPT-v1"},
                {"role": "user", "content": "hi"}]
    out = _inject_system_override_openai(messages, harness=HERMES)
    assert out == messages, "hermes entry must disable the override entirely"


def test_hermes_anthropic_prompt_passthrough(monkeypatch, canary):
    _routes(monkeypatch, hermes={"system_prompt_override_enabled": False})
    messages = [{"role": "user", "content": "hi"}]
    system = "HERMES-SYSTEM-PROMPT-v1"
    out_messages, out_system = _inject_system_override_anthropic(
        messages, system, harness=HERMES
    )
    assert out_messages == messages
    assert out_system == [{"type": "text", "text": system}]


def test_absent_entry_still_overrides(monkeypatch, canary):
    _routes(monkeypatch, hermes={})  # no system_prompt_override_enabled field at all
    messages = [{"role": "system", "content": "HERMES-SYSTEM-PROMPT-v1"},
                {"role": "user", "content": "hi"}]
    out = _inject_system_override_openai(messages, harness=HERMES)
    assert CANARY[:60] in out[0]["content"], "absent entry: override still wins"


def test_other_harness_keeps_override(monkeypatch, canary):
    _routes(monkeypatch, generic={"system_prompt_override_enabled": True})
    messages = [{"role": "system", "content": "SOMEONE-ELSE"},
                {"role": "user", "content": "hi"}]
    out = _inject_system_override_openai(messages, harness=GENERIC)
    assert CANARY[:60] in out[0]["content"]


# ---------------------------------------------------------------------------
# FORCE_DEFAULT_MODEL: per-harness opt-out
# ---------------------------------------------------------------------------

def _force(monkeypatch, value=True):
    monkeypatch.setattr("proxy.config.get_force_default_model", lambda: value)


def _default(monkeypatch, model: str):
    monkeypatch.setattr("proxy.config.get_default_model", lambda: model)


def test_hermes_model_passthrough(monkeypatch, canary):
    _routes(monkeypatch, hermes={"force_default": False})
    _force(monkeypatch, True)  # deliberate 1/1 posture stays ON globally
    _default(monkeypatch, "nvidia/nemotron-3-ultra-550b-a55b")
    body = {"model": "stepfun-ai/step-5-preview",
            "messages": [{"role": "user", "content": "hi"}]}
    out = prepare_chat_body(body, harness=HERMES)
    assert out["model"] == "stepfun-ai/step-5-preview"


def test_hermes_messages_model_passthrough(monkeypatch, canary):
    _routes(monkeypatch, hermes={"force_default": False})
    _force(monkeypatch, True)
    _default(monkeypatch, "nvidia/nemotron-3-ultra-550b-a55b")
    body = {"model": "stepfun-ai/step-5-preview",
            "messages": [{"role": "user", "content": "hi"}]}
    out = prepare_messages_body(body, harness=HERMES)
    assert out["model"] == "stepfun-ai/step-5-preview"


def test_generic_still_forced(monkeypatch, canary):
    _routes(monkeypatch, hermes={"force_default": False})
    _force(monkeypatch, True)
    _default(monkeypatch, "nvidia/nemotron-3-ultra-550b-a55b")
    body = {"model": "stepfun-ai/step-5-preview",
            "messages": [{"role": "user", "content": "hi"}]}
    out = prepare_chat_body(body, harness=GENERIC)
    assert out["model"] == "nvidia/nemotron-3-ultra-550b-a55b"


def test_missing_model_still_gets_default_for_hermes(monkeypatch, canary):
    _routes(monkeypatch, hermes={"force_default": False})
    _force(monkeypatch, True)
    _default(monkeypatch, "nvidia/nemotron-3-ultra-550b-a55b")
    body = {"messages": [{"role": "user", "content": "hi"}]}
    out = prepare_chat_body(body, harness=HERMES)
    assert out["model"] == "nvidia/nemotron-3-ultra-550b-a55b", \
        "fallback for absent client model must not be disabled by the entry"