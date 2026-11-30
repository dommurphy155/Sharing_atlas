"""Regression tests für zwei Live-Bugs, die beide 500s gaven im Betrieb.

1. /v1/responses crashte op een plain-string `input` — AttributeError, want de
   loop deed item.get("type") op elk karakter van de string. De meest gangange
   vorm van dat endpoint was dus onbruikbaar.
2. stream=True crashte op _open_upstream_stream — NameError circuit_registry,
   want die naam is een lokaal in forward()/iter_upstream_sse(), niet in die
   methode. Elke streaming-request die een upstream-fout tegenkwam gaf 500 en
   sloeg de breaker-record stil over.

Beide kwamen alleen boven door de endpoints écht aan te roepen: de tests die
bestonden dekten deze paden niet. Een source-check zou de conclusie niet
testen, dus deze tests jagen de echte app en eisen dat er geen 500 uitkomt.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

TOOLS = [{
    "type": "function",
    "function": {"name": "get_weather", "description": "d",
                 "parameters": {"type": "object",
                                "properties": {"city": {"type": "string"}}}},
}]


@pytest.fixture(scope="module")
def client():
    """De echte app. De upstream haakt af op de fake key, dus een 400/401
    bewijst dat de proxy zelf niet is gecrasht."""
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient
    from proxy.main import app
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("tools", [False, True])
def test_chat_completions_no_crash(client, stream, tools):
    """Bug 2: stream x tools — geen enkele combinatie mag 500 geven. Dit is de
    observable van de NameError: de request kwam er wel, maar de proxy gaf
    zelf een 500 terug in plaats van de upstream-antwoord door te geven."""
    body = {"model": "openrouter/qwen-qwen2-5-32b-instruct",
            "messages": [{"role": "user", "content": "hi"}],
            "stream": stream}
    if tools:
        body["tools"] = TOOLS
        body["tool_choice"] = "auto"
    r = client.post("/v1/chat/completions", json=body)
    assert r.status_code != 500, f"proxy gaf zelf 500 (stream={stream} tools={tools})"
    assert "NameError" not in r.text, "de circuit_registry-NameError is terug"


@pytest.mark.parametrize("payload", [
    {"input": "Say 'banana' and nothing else."},
    {"input": [{"type": "message", "role": "user", "content": "hi"}]},
    {"instructions": "be terse", "input": "hi"},
    {"input": None, "messages": []},
    {"input": {"type": "message", "role": "user", "content": "hi"}},
])
def test_responses_api_accepts_every_input_shape(client, payload):
    """Bug 1: plain string, lijst van items, dict, None — géén mag de proxy
    crashen. `input` is polymorphic in de Responses API; de string-vorm is de
    meest gangange en was precies degene die AttributeError gaf."""
    r = client.post("/v1/responses", json=payload)
    assert r.status_code != 500, f"/v1/responses crashte op {payload!r}"
    assert "AttributeError" not in r.text, "de input-normalisatie is weg"


def test_streaming_error_path_uses_the_accessor():
    """Statisch bewijs dat de bug-vorm er niet meer staat. De gedrags-test hier
    boven hangt af van de fake upstream: met een andere provider kan het pad
    slagen zonder dat de fouttak ooit wordt geraakt. Deze check pakt de
    bug-vorm zelf — een verwijzing naar een lokaal uit een andere methode."""
    import inspect
    from proxy import proxy as proxy_mod

    src = inspect.getsource(proxy_mod.ProxyCore._open_upstream_stream)
    assert "circuit_registry.record" not in src, (
        "_open_upstream_stream verwijst nog naar `circuit_registry`, een "
        "lokaal uit forward()/iter_upstream_sse() -> NameError in de "
        "streaming-foutpad"
    )