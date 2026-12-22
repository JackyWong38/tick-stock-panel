from __future__ import annotations

import hashlib
import hmac
import json
import logging
import ssl

import pytest

from app.services import email_adapter, webhook_adapter


def test_custom_webhook_posts_stable_signed_json(monkeypatch):
    captured = {}

    class Response:
        status_code = 204
        text = ""

    def fake_post(url, *, content, headers, timeout):
        captured.update(url=url, content=content, headers=headers, timeout=timeout)
        return Response()

    monkeypatch.setattr("httpx.post", fake_post)
    monkeypatch.setattr(webhook_adapter.time, "time", lambda: 1_700_000_000)

    assert webhook_adapter.send_custom(
        "https://example.com/tickflow",
        "价格预警",
        "600000.SH 触发",
        "monitor_alert",
        {"symbol": "600000.SH"},
        "shared-secret",
    )
    payload = json.loads(captured["content"])
    assert payload == {
        "event": "monitor_alert",
        "timestamp": 1_700_000_000,
        "title": "价格预警",
        "body": "600000.SH 触发",
        "data": {"symbol": "600000.SH"},
    }
    expected = hmac.new(b"shared-secret", captured["content"], hashlib.sha256).hexdigest()
    assert captured["headers"]["X-TickFlow-Signature"] == f"sha256={expected}"
    assert captured["headers"]["X-TickFlow-Timestamp"] == "1700000000"


def test_custom_webhook_rejects_non_http_urls(monkeypatch):
    monkeypatch.setattr("httpx.post", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError))
    assert not webhook_adapter.send_custom("file:///tmp/hook", "title", "body", "test")


@pytest.mark.parametrize("security,port", [("ssl", 465), ("starttls", 587), ("none", 25)])
def test_email_adapter_uses_configured_transport_and_multiple_recipients(monkeypatch, security, port):
    instances = []

    class FakeSmtp:
        def __init__(self, host, port, timeout, *, context=None):
            self.host = host
            self.port = port
            self.timeout = timeout
            self.context = context
            self.calls = []
            instances.append(self)

        def ehlo(self):
            self.calls.append(("ehlo",))

        def starttls(self, *, context=None):
            self.context = context
            self.calls.append(("starttls",))

        def login(self, username, password):
            self.calls.append(("login", username, password))

        def send_message(self, message):
            self.calls.append(("send", message))

        def quit(self):
            self.calls.append(("quit",))

        def close(self):
            self.calls.append(("close",))

    monkeypatch.setattr(email_adapter.smtplib, "SMTP", FakeSmtp if security != "ssl" else _unreachable)
    monkeypatch.setattr(email_adapter.smtplib, "SMTP_SSL", FakeSmtp if security == "ssl" else _unreachable)
    config = {
        "host": "smtp.example.com",
        "port": port,
        "security": security,
        "username": "bot@example.com",
        "from_address": "bot@example.com",
        "to_addresses": ["one@example.com", "two@example.com"],
    }

    assert email_adapter.send_email(config, "smtp-password", "监控告警", "正文")
    smtp = instances[0]
    expected_login = [("login", "bot@example.com", "smtp-password")]
    expected_calls = [
        ("ehlo",),
        ("starttls",),
        ("ehlo",),
    ] if security == "starttls" else []
    assert smtp.calls[:-2] == expected_calls + expected_login
    assert (smtp.host, smtp.port, smtp.timeout) == ("smtp.example.com", port, 10)
    if security == "none":
        assert smtp.context is None
    else:
        assert isinstance(smtp.context, ssl.SSLContext)
        assert smtp.context.verify_mode == ssl.CERT_REQUIRED
        assert smtp.context.check_hostname is True
    message = next(call[1] for call in smtp.calls if call[0] == "send")
    assert message["To"] == "one@example.com, two@example.com"
    assert message["Subject"] == "监控告警"
    assert smtp.calls[-1] == ("quit",)


@pytest.mark.parametrize("security", ["ssl", "starttls"])
def test_email_adapter_rejects_certificate_failure_before_sending(monkeypatch, caplog, security):
    calls = []

    class FakeSmtp:
        def __init__(self, *_args, context=None, **_kwargs):
            calls.append("connect")
            if security == "ssl":
                self.starttls(context=context)

        def ehlo(self):
            calls.append("ehlo")

        def starttls(self, *, context=None):
            calls.append("tls")
            if context is not None and context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname:
                raise ssl.SSLCertVerificationError("fake-private-certificate-data")

        def login(self, *_args):
            calls.append("login")

        def send_message(self, _message):
            calls.append("send")

        def quit(self):
            calls.append("quit")

        def close(self):
            calls.append("close")

    monkeypatch.setattr(email_adapter.smtplib, "SMTP", FakeSmtp if security == "starttls" else _unreachable)
    monkeypatch.setattr(email_adapter.smtplib, "SMTP_SSL", FakeSmtp if security == "ssl" else _unreachable)
    monkeypatch.setattr(email_adapter.time, "sleep", lambda _seconds: None)
    config = {"host": "smtp.example.com", "port": 465, "security": security,
              "username": "bot@example.com", "to_addresses": ["one@example.com"]}
    with caplog.at_level(logging.WARNING, logger=email_adapter.__name__):
        assert not email_adapter.send_email(config, "smtp-password", "title", "body")
    assert "login" not in calls
    assert "send" not in calls
    assert "fake-private-certificate-data" not in caplog.text
    assert "SSLCertVerificationError" in caplog.text


def test_email_adapter_does_not_log_sensitive_server_response(monkeypatch, caplog):
    def unavailable(*_args, **_kwargs):
        raise email_adapter.smtplib.SMTPAuthenticationError(535, b"fake-private-password")

    monkeypatch.setattr(email_adapter.smtplib, "SMTP_SSL", unavailable)
    config = {"host": "smtp.example.com", "username": "bot@example.com",
              "to_addresses": ["one@example.com"]}
    with caplog.at_level(logging.WARNING, logger=email_adapter.__name__):
        assert not email_adapter.send_email(config, "smtp-password", "title", "body", max_attempts=1)
    assert "fake-private-password" not in caplog.text
    assert "SMTPAuthenticationError" in caplog.text


def _unreachable(*_args, **_kwargs):
    raise ConnectionError("unreachable")


def test_feishu_single_attempt_returns_without_backoff_and_logs_the_real_count(monkeypatch, caplog):
    # 设置页「发送测试消息」传 max_attempts=1: 失败即返回, 不等退避, 日志计数如实。
    sleeps: list[float] = []
    monkeypatch.setattr(webhook_adapter.time, "sleep", lambda seconds: sleeps.append(seconds))
    monkeypatch.setattr("httpx.post", _unreachable)
    with caplog.at_level(logging.WARNING, logger=webhook_adapter.__name__):
        ok = webhook_adapter.send_feishu(
            "https://open.feishu.cn/open-apis/bot/v2/hook/abc", "标题", "正文", max_attempts=1
        )
    assert ok is False
    assert sleeps == []
    assert "已重试 1 次" in caplog.text


def test_feishu_production_retries_keep_backoff(monkeypatch, caplog):
    # 生产路径 (默认 3 次) 的退避与日志不变: 1s、2s 两次退避, 日志写 3 次。
    sleeps: list[float] = []
    calls = {"n": 0}

    def unreachable(*_args, **_kwargs):
        calls["n"] += 1
        raise ConnectionError("unreachable")

    monkeypatch.setattr(webhook_adapter.time, "sleep", lambda seconds: sleeps.append(seconds))
    monkeypatch.setattr("httpx.post", unreachable)
    with caplog.at_level(logging.WARNING, logger=webhook_adapter.__name__):
        ok = webhook_adapter.send_feishu(
            "https://open.feishu.cn/open-apis/bot/v2/hook/abc", "标题", "正文"
        )
    assert ok is False
    assert calls["n"] == 3
    assert sleeps == [1, 2]
    assert "已重试 3 次" in caplog.text
