import logging

import httpx
import pytest

from app.services import webhook_adapter

_SECRET = "fake-sensitive-webhook-token"


def _send(channel):
    if channel == "feishu":
        return webhook_adapter.send_feishu(webhook_adapter.FEISHU_HOOK_PREFIX + _SECRET, "title", "body")
    if channel == "wecom":
        return webhook_adapter.send_wecom(_SECRET, "title", "body")
    return webhook_adapter.send_custom(f"https://example.test/{_SECRET}", "title", "body", "test")


@pytest.mark.parametrize("channel", ["feishu", "wecom", "custom"])
@pytest.mark.parametrize("status", [403, 503])
def test_http_failure_logs_status_without_response_body(monkeypatch, caplog, channel, status):
    calls = []
    sleeps = []

    def fake_post(*args, **kwargs):
        calls.append(1)
        return httpx.Response(status, text=_SECRET)

    monkeypatch.setattr(httpx, "post", fake_post)
    monkeypatch.setattr(webhook_adapter.time, "sleep", sleeps.append)
    with caplog.at_level(logging.WARNING, logger=webhook_adapter.__name__):
        assert _send(channel) is False
    assert f"HTTP {status}" in caplog.text
    assert _SECRET not in caplog.text
    retry = channel != "wecom" and status >= 500
    assert len(calls) == (3 if retry else 1)
    assert sleeps == ([1, 2] if retry else [])


@pytest.mark.parametrize("channel", ["feishu", "wecom", "custom"])
def test_network_failure_logs_exception_type_without_message(monkeypatch, caplog, channel):
    calls = []
    sleeps = []

    def fake_post(*args, **kwargs):
        calls.append(1)
        raise httpx.ConnectError(f"connection failed: https://example.test/{_SECRET}")

    monkeypatch.setattr(httpx, "post", fake_post)
    monkeypatch.setattr(webhook_adapter.time, "sleep", sleeps.append)
    with caplog.at_level(logging.WARNING, logger=webhook_adapter.__name__):
        assert _send(channel) is False
    assert "ConnectError" in caplog.text
    assert _SECRET not in caplog.text
    assert len(calls) == (1 if channel == "wecom" else 3)
    assert sleeps == ([] if channel == "wecom" else [1, 2])


@pytest.mark.parametrize("channel, code_key", [("feishu", "code"), ("feishu", "StatusCode"), ("wecom", "errcode")])
@pytest.mark.parametrize("code, logged_code", [(45009, "45009"), (_SECRET, "unknown"), (10**25, "unknown")])
def test_business_failure_logs_bounded_numeric_code(monkeypatch, caplog, channel, code_key, code, logged_code):
    calls = []

    def fake_post(*args, **kwargs):
        calls.append(1)
        return httpx.Response(200, json={code_key: code, "message": _SECRET})

    monkeypatch.setattr(httpx, "post", fake_post)
    with caplog.at_level(logging.WARNING, logger=webhook_adapter.__name__):
        assert _send(channel) is False
    assert f"code={logged_code}" in caplog.text
    assert _SECRET not in caplog.text
    assert len(calls) == 1
