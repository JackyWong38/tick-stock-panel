import json

import httpx
import pytest
from fastapi.testclient import TestClient
from openai import AsyncOpenAI

from app.custom import dsa_ai
from app.main import app

BRIDGE_TOKEN = "x" * 64


@pytest.fixture
def bridge(monkeypatch, tmp_path):
    token_file = tmp_path / "bridge-token"
    token_file.write_text(BRIDGE_TOKEN, encoding="ascii")
    monkeypatch.setattr(dsa_ai, "_TOKEN_FILE", token_file)
    monkeypatch.setattr(dsa_ai.secrets_store, "get_ai_key", lambda: "upstream-key")
    monkeypatch.setattr(dsa_ai.secrets_store, "get_ai_config", lambda key, _: "https://opencode.ai/inference/go")
    monkeypatch.setattr(dsa_ai.ai, "current_ai_provider", lambda: "openai_compat")
    monkeypatch.setattr(dsa_ai.ai, "is_responses_protocol", lambda: False)
    monkeypatch.setattr(dsa_ai.ai, "current_ai_max_output_tokens", lambda: 20)
    monkeypatch.setattr(dsa_ai.ai, "current_ai_context_window", lambda: 2000)
    current = {"model": "model-one"}
    monkeypatch.setattr(dsa_ai.ai, "current_openai_model", lambda: current["model"])
    requests = []

    def upstream(request):
        body = json.loads(request.content)
        requests.append((request, body))
        if current.get("reject_thinking") and "thinking" in body:
            return httpx.Response(400, json={"error": {"message": "unsupported parameter", "param": "thinking"}})
        if body.get("stream"):
            return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=b"data: [DONE]\n\n")
        return httpx.Response(200, json={"choices": [{"message": {"tool_calls": [{"id": "lookup"}]}}]})

    def upstream_client(key, timeout):
        base = dsa_ai.ai.normalize_openai_base_url("https://opencode.ai/inference/go")
        return AsyncOpenAI(
            api_key=key, timeout=timeout, base_url=base,
            default_headers=dsa_ai.ai.openai_request_headers(base),
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(upstream)),
        )

    monkeypatch.setattr(dsa_ai.ai, "_openai_client", upstream_client)
    return requests, current


@pytest.mark.parametrize("client,headers", [
    (("127.0.0.1", 5100), {}),
    (("127.0.0.1", 5100), {"Authorization": BRIDGE_TOKEN}),
    (("192.168.12.22", 5100), {"Authorization": f"Bearer {BRIDGE_TOKEN}"}),
    (("127.0.0.1", 5100), {"Authorization": f"Bearer {BRIDGE_TOKEN}", "Origin": "http://evil.invalid"}),
])
def test_rejects_unauthorized_callers(bridge, client, headers):
    response = TestClient(app, client=client).post(dsa_ai.CHAT_PATH, headers=headers, json={})
    assert response.status_code in {401, 403}
    assert bridge[0] == []


def test_bridge_uses_live_panel_model_and_keeps_streaming_tool_contract(bridge):
    requests, current = bridge
    client = TestClient(app, client=("127.0.0.1", 5100), headers={"Authorization": f"Bearer {BRIDGE_TOKEN}"})
    body = {"model": "tsp-shared", "messages": [{"role": "user", "content": "look up quote"}],
            "max_tokens": 30, "tools": [{"type": "function", "function": {"name": "lookup"}}]}
    response = client.post(dsa_ai.CHAT_PATH, json=body)
    assert response.status_code == 200
    assert response.json()["choices"][0]["message"]["tool_calls"][0]["id"] == "lookup"
    current["model"] = "model-two"
    streamed = client.post(dsa_ai.CHAT_PATH, json={**body, "stream": True})
    assert streamed.headers["content-type"].startswith("text/event-stream")
    assert streamed.text == "data: [DONE]\n\n"
    assert [item["model"] for _, item in requests] == ["model-one", "model-two"]
    assert requests[0][1]["tools"] == body["tools"]
    assert requests[0][1]["max_tokens"] == 20
    assert str(requests[0][0].url) == "https://opencode.ai/inference/go/openai/v1/chat/completions"
    assert requests[0][0].headers["authorization"] == "Bearer upstream-key"
    assert requests[0][0].headers["x-opencode-session"] == requests[1][0].headers["x-opencode-session"]


@pytest.mark.parametrize("reject_thinking", [False, True])
def test_bridge_prefers_json_content_for_deepseek_flash(bridge, reject_thinking):
    requests, current = bridge
    current.update(model="deepseek-v4.1-flash", reject_thinking=reject_thinking)
    client = TestClient(app, client=("127.0.0.1", 5100), headers={"Authorization": f"Bearer {BRIDGE_TOKEN}"})
    body = {
        "messages": [{"role": "user", "content": "Return one JSON ranking"}],
        "response_format": {"type": "json_object"},
        "max_tokens": 10,
    }
    assert client.post(dsa_ai.CHAT_PATH, json=body).status_code == 200
    assert requests[0][1]["thinking"] == {"type": "disabled"}
    assert requests[0][1]["response_format"] == body["response_format"]
    if reject_thinking:
        assert len(requests) == 2
        assert "thinking" not in requests[1][1]
    else:
        assert len(requests) == 1
        assert client.post(dsa_ai.CHAT_PATH, json={**body, "thinking": {"type": "enabled"}}).status_code == 200
        assert requests[1][1]["thinking"] == {"type": "enabled"}
