"""AI 草稿连通性测试端点 (POST /api/settings/ai/test) 的契约测试。

核心契约: 测试只读表单值, 与保存完全解耦 —— 测试失败不得写任何配置,
状态栏也不得把未验证的草稿展示为已生效。失败以 200 + ok=false 回报,
由前端内联展示, 不触发全局 toast。
"""
from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest

from app import secrets_store
from app.api import settings as settings_api
from app.services import ai_provider


@pytest.mark.parametrize("failure", [None, "Codex CLI 不可用", "Codex CLI 调用失败: 405 Method Not Allowed"])
def test_registered_codex_probe_route_returns_json_before_static_fallback(monkeypatch, failure):
    from unittest.mock import AsyncMock

    from fastapi.testclient import TestClient

    from app.main import app

    monkeypatch.setattr("app.services.auth.is_configured", lambda: False)
    monkeypatch.setattr("app.api.auth._is_local_network", lambda ip: True)
    monkeypatch.setattr(secrets_store, "get_ai_key", lambda: "")
    probe = AsyncMock(return_value="OK", side_effect=RuntimeError(failure) if failure else None)
    monkeypatch.setattr(ai_provider, "_probe_codex_cli", probe)
    response = TestClient(app).post("/api/settings/ai/test", json={"provider": "codex_cli", "model": ""})
    assert response.status_code == 200
    probe.assert_awaited_once_with(model="")
    assert response.json()["ok"] is (failure is None)
    if failure:
        assert response.json()["error"] == failure
    else:
        assert response.json()["response"] == "OK"


def test_probe_requires_base_url_model_and_key(monkeypatch):
    monkeypatch.setattr(secrets_store, "get_ai_key", lambda: "")

    with pytest.raises(ValueError, match="API 地址"):
        import asyncio
        asyncio.run(ai_provider.probe_ai_config(
            provider="openai_compat", api_key="sk-x", base_url="", model="m",
        ))
    with pytest.raises(ValueError, match="模型"):
        import asyncio
        asyncio.run(ai_provider.probe_ai_config(
            provider="openai_compat", api_key="sk-x", base_url="https://x.example/v1", model="",
        ))
    with pytest.raises(RuntimeError, match="API Key"):
        import asyncio
        asyncio.run(ai_provider.probe_ai_config(
            provider="openai_compat", api_key="", base_url="https://x.example/v1", model="m",
        ))


def test_probe_codex_unavailable_raises(monkeypatch):
    import asyncio

    monkeypatch.setattr(ai_provider, "codex_cli_available", lambda: False)
    with pytest.raises(RuntimeError, match="Codex CLI 不可用"):
        asyncio.run(ai_provider.probe_ai_config(
            provider="codex_cli", api_key="", base_url="", model="",
        ))


@pytest.mark.asyncio
async def test_probe_chat_protocol_uses_given_key_and_base(monkeypatch):
    calls: list[dict] = []

    class _Completions:
        async def create(self, **kwargs):
            calls.append(kwargs)
            message = SimpleNamespace(content="OK")
            return SimpleNamespace(choices=[SimpleNamespace(message=message)])

    class _Chat:
        completions = _Completions()

    captured_client: dict = {}

    class _Client:
        def __init__(self, **kwargs):
            captured_client.update(kwargs)
            self.chat = _Chat()

    import openai
    monkeypatch.setattr(openai, "AsyncOpenAI", _Client)

    text = await ai_provider.probe_ai_config(
        provider="openai_compat",
        api_key="sk-draft",
        base_url="https://draft.example/v1",
        model="draft-model",
    )

    assert text == "OK"
    assert captured_client["api_key"] == "sk-draft"
    assert "draft.example" in captured_client["base_url"]
    assert calls == [{
        "model": "draft-model",
        "messages": [{"role": "user", "content": "Reply exactly: OK"}],
    }]


@pytest.mark.asyncio
async def test_probe_responses_protocol_calls_responses(monkeypatch):
    calls: list[dict] = []

    class _Responses:
        async def create(self, **kwargs):
            calls.append(kwargs)
            return SimpleNamespace(output_text="ok")

    class _Client:
        def __init__(self, **kwargs):
            self.responses = _Responses()

    import openai
    monkeypatch.setattr(openai, "AsyncOpenAI", _Client)

    text = await ai_provider.probe_ai_config(
        provider="openai_compat",
        api_key="sk-draft",
        base_url="https://draft.example/v1",
        model="draft-model",
        protocol="responses",
    )

    assert text == "ok"
    assert calls[0]["model"] == "draft-model"
    assert calls[0]["input"] == [{"role": "user", "content": "Reply exactly: OK"}]


@pytest.mark.asyncio
@pytest.mark.parametrize("base", [
    "https://opencode.ai/inference/go",
    "https://opencode.ai/inference/go/openai/v1/chat/completions",
    "https://opencode.ai/zen/go/v1",
])
async def test_opencode_go_probe_sends_session_and_own_user_agent(monkeypatch, base):
    import openai

    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(200, json={"choices": [{"message": {"content": "OK"}}]})

    sdk = openai.AsyncOpenAI
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as transport:
        monkeypatch.setattr(openai, "AsyncOpenAI", lambda **kwargs: sdk(http_client=transport, **kwargs))
        text = await ai_provider.probe_ai_config(
            provider="openai_compat", api_key="test-key", base_url=base, model="test-model",
        )

    req, = requests
    expected = "/zen/go/v1" if "/zen/go" in base else "/inference/go/openai/v1"
    assert req.url.path == f"{expected}/chat/completions"
    assert req.headers["User-Agent"].startswith("TickStockPanel/")
    assert len(req.headers["x-opencode-session"]) == 32
    assert text == "OK"


def test_opencode_go_session_is_shared_by_both_request_adapters(monkeypatch):
    from app.custom.assistant import streaming

    base = "https://opencode.ai/inference/go/openai/v1"
    monkeypatch.setattr(secrets_store, "get_ai_key", lambda: "test-key")
    monkeypatch.setattr(secrets_store, "get_ai_config", lambda key, default: base if key == "ai_base_url" else default)
    with ai_provider.ai_request_session("conversation-a"):
        first = ai_provider._openai_client("test-key", 3).default_headers["x-opencode-session"]
        streamed = streaming._client(3).default_headers["x-opencode-session"]
        assert streamed == first
        assert "x-opencode-session" not in ai_provider.openai_request_headers("https://opencode.ai.example/v1")
        assert "x-opencode-session" not in ai_provider.openai_request_headers("https://api.deepseek.com/v1")
    with ai_provider.ai_request_session("conversation-a"):
        assert ai_provider.openai_request_headers(base)["x-opencode-session"] == first
    with ai_provider.ai_request_session("conversation-b"):
        assert ai_provider.openai_request_headers(base)["x-opencode-session"] != first


@pytest.mark.asyncio
async def test_test_endpoint_failure_reports_error_without_saving(monkeypatch):
    """关键回归: 测试失败 → ok=false 回报, 且不调用任何 secrets 写入。"""
    saved: list = []
    monkeypatch.setattr(settings_api.secrets_store, "save", lambda updates: saved.append(updates))

    async def boom(**kwargs):
        raise RuntimeError("模型或接口地址不存在")

    monkeypatch.setattr(ai_provider, "probe_ai_config", boom)

    result = await settings_api.test_ai_settings(settings_api.AiTestIn(
        provider="openai_compat",
        base_url="https://bad.example/v1",
        api_key="sk-bad",
        model="no-such-model",
    ))

    assert result["ok"] is False
    assert "不存在" in result["error"]
    assert saved == []  # 未写入任何配置


@pytest.mark.asyncio
@pytest.mark.parametrize(("base_url", "expected_key"), [
    ("https://api.example/v2", "sk-saved"),
    ("https://other.example/v1", ""),
])
async def test_test_endpoint_reuses_legacy_key_only_for_same_origin(monkeypatch, base_url, expected_key):
    """旧配置也只能在同源测试中复用已保存密钥。"""
    seen: dict = {}

    async def fake_probe(**kwargs):
        seen.update(kwargs)
        return "OK"

    monkeypatch.setattr(ai_provider, "probe_ai_config", fake_probe)
    monkeypatch.setattr(settings_api.secrets_store, "load", lambda: {
        "ai_base_url": "https://api.example/v1", "ai_api_key": "sk-saved",
    })
    monkeypatch.setattr(settings_api.secrets_store, "get_ai_key", lambda: "sk-saved")

    result = await settings_api.test_ai_settings(settings_api.AiTestIn(
        provider="openai_compat",
        base_url=base_url,
        api_key=None,
        model="m1",
        protocol="responses",
    ))

    assert result["ok"] is True
    assert seen["api_key"] == expected_key
    assert seen["protocol"] == "responses"


@pytest.mark.asyncio
async def test_codex_probe_uses_draft_model_and_default_without_saved_provider(monkeypatch, tmp_path):
    import tomllib
    from pathlib import Path

    calls = []
    monkeypatch.setattr(ai_provider, "codex_cli_available", lambda: True)
    monkeypatch.setattr(ai_provider, "_codex_home", lambda: tmp_path)
    monkeypatch.setattr(ai_provider, "_codex_base_command", lambda: ["codex"])
    monkeypatch.setattr(ai_provider, "current_ai_model", lambda: "saved-other-provider")
    monkeypatch.setattr(ai_provider, "current_codex_reasoning_effort", lambda: "")
    monkeypatch.setattr(ai_provider, "_sweep_stale_codex_run_dirs", lambda: None)
    (tmp_path / "config.toml").write_text('model = "local-default"\n')

    def fake_process(args, prompt, env, timeout):
        config = tomllib.loads((Path(env["CODEX_HOME"]) / "config.toml").read_text())
        calls.append((args, config))
        return 0, b"OK", b""

    monkeypatch.setattr(ai_provider, "_run_codex_process", fake_process)
    for model in ("draft-model", ""):
        assert await ai_provider.probe_ai_config(
            provider="codex_cli", api_key="", base_url="", model=model,
        ) == "OK"
    assert calls[0][0][calls[0][0].index("--model") + 1] == "draft-model"
    assert calls[0][1]["model"] == "draft-model"
    assert "--model" not in calls[1][0]
    assert calls[1][1]["model"] == "local-default"


def test_codex_custom_provider_passes_only_its_configured_environment_key(monkeypatch, tmp_path):
    import tomllib

    monkeypatch.setattr(ai_provider, "_read_codex_config", lambda: {
        "model_provider": "custom",
        "model_providers": {"custom": {"base_url": "https://example.test", "env_key": "CUSTOM_TOKEN"}},
    })
    monkeypatch.setattr(ai_provider, "current_ai_model", lambda: "")
    monkeypatch.setattr(ai_provider, "current_codex_reasoning_effort", lambda: "")
    monkeypatch.setenv("CUSTOM_TOKEN", "test-token")
    monkeypatch.setenv("TICKFLOW_API_KEY", "unrelated-secret")
    path = tmp_path / "config.toml"
    ai_provider._write_compatible_codex_config(path)
    assert tomllib.loads(path.read_text())["model_providers"]["custom"]["env_key"] == "CUSTOM_TOKEN"
    env = ai_provider._codex_process_env(tmp_path)
    assert env["CUSTOM_TOKEN"] == "test-token"
    assert "TICKFLOW_API_KEY" not in env
