from __future__ import annotations

import base64
import hashlib
from datetime import date, datetime
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from app.api.auth import require_management
from app.api.market_recap_long import router
from app.market_time import CN_TZ
from app.services import market_recap_long as recap
from app.services import market_recap_long_data, market_recap_long_image
from app.services import market_recap_long_push as push

DAY = date(2026, 12, 8)
IMAGE = b"\x89PNG\r\n\x1a\ntest"


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    pref = {"review_schedule": {"enabled": True, "hour": 15, "minute": 40}}
    monkeypatch.setattr(recap, "cn_now", lambda: datetime(2026, 12, 8, 17, tzinfo=CN_TZ))
    monkeypatch.setattr(recap.preferences, "load", lambda: pref.copy())
    monkeypatch.setattr(recap.preferences, "save", lambda update: pref.update(update))
    repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path), latest_daily_date=lambda: DAY)
    service = recap.MarketRecapLong(repo, lambda: None)
    return service, pref


@pytest.mark.asyncio
async def test_manual_and_scheduled_runs_share_archive_without_duplicate_push(runtime, monkeypatch):
    service, pref = runtime
    pref["long_market_review"] = {
        "enabled": True, "hour": 16, "minute": 10, "auto_push": True, "channels": ["custom"],
    }
    build = AsyncMock(return_value={"as_of": DAY.isoformat(), "summary": "复盘摘要", "ai_status": "generated"})
    render = Mock(return_value=IMAGE)
    deliver = Mock(return_value={"status": "sent"})
    monkeypatch.setattr(market_recap_long_data, "build_report", build)
    monkeypatch.setattr(market_recap_long_image, "render_report", render)
    monkeypatch.setattr(push, "send_image", deliver)

    assert (await service.start(DAY))["status"] == "running"
    await service._task
    assert service.generation["status"] == "succeeded"
    assert service.image_path(DAY).read_bytes() == IMAGE
    assert service._read_content(DAY)["summary"] == "复盘摘要"
    assert service.list_reports()[0]["deliveries"] == {}
    deliver.assert_not_called()

    await service.run_scheduled()
    await service._task
    assert service.list_reports()[0]["deliveries"] == {"custom": {"status": "sent"}}
    service.push(DAY)
    deliver.assert_called_once()
    build.assert_awaited_once()
    render.assert_called_once()


@pytest.mark.asyncio
async def test_scheduled_retries_the_same_day_when_daily_data_arrives_late(runtime, monkeypatch):
    service, pref = runtime
    pref["long_market_review"] = {"enabled": True}
    service.repo.latest_daily_date = Mock(side_effect=[date(2026, 12, 7), DAY])
    monkeypatch.setattr(recap.trading_day, "cached_verdict", lambda _now: True)
    monkeypatch.setattr(market_recap_long_data, "build_report", AsyncMock(return_value={
        "as_of": DAY.isoformat(), "summary": "盘后报告", "ai_status": "generated",
    }))
    monkeypatch.setattr(market_recap_long_image, "render_report", Mock(return_value=IMAGE))

    async def wait_for_daily_data(_seconds):
        assert service.generation["status"] == "waiting"
        assert service.generation["as_of"] == DAY.isoformat()
        assert not service.list_reports()

    wait = AsyncMock(side_effect=wait_for_daily_data)
    monkeypatch.setattr(recap.asyncio, "sleep", wait)
    await service.run_scheduled()
    wait.assert_awaited_once()
    assert service.generation == {"status": "succeeded", "as_of": DAY.isoformat()}
    assert [item["as_of"] for item in service.list_reports()] == [DAY.isoformat()]


@pytest.mark.asyncio
async def test_scheduled_stops_with_a_visible_error_after_retry_window(runtime, monkeypatch):
    service, pref = runtime
    pref["long_market_review"] = {"enabled": True}
    service.repo.latest_daily_date = lambda: date(2026, 12, 7)
    monkeypatch.setattr(recap.trading_day, "cached_verdict", lambda _now: True)
    monkeypatch.setattr(recap, "_RETRY_WINDOW_SECONDS", 0)

    await service.run_scheduled()

    assert service.generation["status"] == "failed"
    assert service.generation["as_of"] == DAY.isoformat()
    assert "日线尚未就绪" in service.generation["error"]
    assert not service.list_reports()


@pytest.mark.asyncio
async def test_retry_can_upgrade_data_only_report_without_losing_delivery_state(runtime, monkeypatch):
    service, _ = runtime
    source = {"as_of": DAY.isoformat(), "summary": "数据版", "ai_status": "unavailable"}
    original = service._archive(DAY, source, IMAGE)
    original["deliveries"]["feishu"] = {"status": "sent"}
    service._write_report(DAY, original)
    build = AsyncMock(return_value={
        "as_of": DAY.isoformat(), "summary": "含模型解读", "ai_status": "generated",
    })
    monkeypatch.setattr(market_recap_long_data, "build_report", build)
    monkeypatch.setattr(market_recap_long_image, "render_report", Mock(return_value=IMAGE))

    await service.start(DAY)
    await service._task

    archived = service.list_reports()[0]
    assert archived["ai_status"] == "generated"
    assert archived["deliveries"] == {"feishu": {"status": "sent"}}
    build.assert_awaited_once_with(service.repo, DAY, None, archived=source)


def test_new_layout_preserves_old_receipt_and_can_be_sent_separately(runtime):
    service, _ = runtime
    archive = service._archive(DAY, {"summary": "初版", "ai_status": "generated"}, IMAGE)
    archive["format_version"] = 1
    archive["deliveries"]["feishu"] = {"status": "sent"}
    service._write_report(DAY, archive)

    updated = service._archive(DAY, {"summary": "完整复盘", "ai_status": "generated"}, IMAGE)
    assert updated["deliveries"] == {}
    assert updated["past_deliveries"] == {"1": {"feishu": {"status": "sent"}}}


def test_routes_keep_legacy_schedule_and_scope_the_archive(runtime, monkeypatch):
    service, pref = runtime
    scheduler = Mock()
    app = FastAPI()
    app.include_router(router, prefix="/api/market-recap")
    app.dependency_overrides[require_management] = lambda: None
    app.state.market_recap_long = service
    app.state.scheduler = scheduler
    monkeypatch.setattr(push, "channels_status", lambda: [])
    monkeypatch.setattr(push, "feishu_app_status", lambda: {"app_id": "", "secret_configured": False})
    feishu = Mock(return_value={"app_id": "cli_test", "secret_configured": True})
    monkeypatch.setattr(push, "set_feishu_app", feishu)
    service._archive(DAY, {"summary": "盘后报告", "ai_status": "unavailable"}, IMAGE)
    base = "/api/market-recap/long-form"
    with TestClient(app) as client:
        assert client.get(base).json()["reports"][0]["as_of"] == DAY.isoformat()
        assert client.get(base).json()["scheduler_ready"] is True
        assert client.get(f"{base}/{DAY}/image").content == IMAGE
        assert client.get(f"{base}/2026-12-07/image").status_code == 404
        assert client.post(f"{base}/generate", json={"as_of": "2026-12-10"}).status_code == 409
        assert client.put(f"{base}/settings", json={
            "enabled": True, "hour": 16, "minute": 10, "auto_push": False, "channels": ["feishu"],
        }).status_code == 200
        assert client.put(f"{base}/feishu-app", json={"app_id": "cli_test", "app_secret": "secret"}).json() == {
            "feishu_app": {"app_id": "cli_test", "secret_configured": True},
        }
        app.state.scheduler = None
        assert client.get(base).json()["scheduler_ready"] is False
        assert client.put(f"{base}/settings", json={"enabled": True}).status_code == 503
    feishu.assert_called_once_with("cli_test", "secret")
    assert pref["review_schedule"] == {"enabled": True, "hour": 15, "minute": 40}
    assert scheduler.add_job.call_args.kwargs["id"] == recap.JOB_ID


def test_feishu_uses_uploaded_image_key_and_existing_signed_webhook(monkeypatch):
    monkeypatch.setattr(push, "_feishu_credentials", lambda: ("cli_test", "secret"))
    prefix = push.webhook_adapter.FEISHU_HOOK_PREFIX
    monkeypatch.setattr(push.preferences, "get_feishu_webhook_url", lambda: f"{prefix}hook")
    monkeypatch.setattr(push.preferences, "get_feishu_webhook_secret", lambda: "bot_signing_secret")
    posted = Mock(return_value=True)
    monkeypatch.setattr(push.webhook_adapter, "_post_feishu", posted)
    seen = []

    def fake_open_api(request):
        seen.append(request)
        if len(seen) == 1:
            return httpx.Response(200, json={"tenant_access_token": "token"})
        return httpx.Response(200, json={"data": {"image_key": "img_test"}})

    client_type = httpx.Client
    monkeypatch.setattr(push.httpx, "Client", lambda **kwargs: client_type(transport=httpx.MockTransport(fake_open_api), **kwargs))
    raw = BytesIO()
    Image.new("RGB", (16, 24), "white").save(raw, "PNG")
    assert push._feishu_image(raw.getvalue(), f"market-review-{DAY}.png")
    assert seen[0].url.path == "/open-apis/auth/v3/tenant_access_token/internal"
    assert seen[1].headers["Authorization"] == "Bearer token"
    assert seen[1].url.path == "/open-apis/im/v1/images"
    assert raw.getvalue() in seen[1].content
    posted.assert_called_once_with(
        f"{prefix}hook", {"msg_type": "image", "content": {"image_key": "img_test"}},
        "bot_signing_secret", max_attempts=1,
    )


def test_feishu_scales_an_overlong_image_without_changing_the_archive(monkeypatch):
    monkeypatch.setattr(push, "_feishu_credentials", lambda: ("cli_test", "secret"))
    prefix = push.webhook_adapter.FEISHU_HOOK_PREFIX
    monkeypatch.setattr(push.preferences, "get_feishu_webhook_url", lambda: f"{prefix}hook")
    monkeypatch.setattr(push.preferences, "get_feishu_webhook_secret", lambda: "")
    monkeypatch.setattr(push.webhook_adapter, "_post_feishu", lambda *_args, **_kw: True)
    original = BytesIO()
    Image.new("RGB", (60, 12_030), "white").save(original, "PNG")

    def handler(request):
        if request.url.path.endswith("/internal"):
            return httpx.Response(200, json={"tenant_access_token": "token"})
        png_contents = request.content.split(b"Content-Type: image/png\r\n\r\n")[1]
        with Image.open(BytesIO(png_contents)) as transmitted:
            assert transmitted.height == 12_000
        return httpx.Response(200, json={"data": {"image_key": "img_test"}})

    client_type = httpx.Client
    monkeypatch.setattr(push.httpx, "Client", lambda **kwargs: client_type(transport=httpx.MockTransport(handler), **kwargs))
    assert push._feishu_image(original.getvalue(), "review.png")
    with Image.open(BytesIO(original.getvalue())) as archived:
        assert archived.height == 12_030


@pytest.mark.parametrize("retry_succeeds", [True, False])
def test_feishu_retries_transport_failure_only_at_image_upload(monkeypatch, retry_succeeds):
    prefix = push.webhook_adapter.FEISHU_HOOK_PREFIX
    monkeypatch.setattr(push, "_feishu_credentials", lambda: ("cli_test", "secret"))
    monkeypatch.setattr(push.preferences, "get_feishu_webhook_url", lambda: f"{prefix}hook")
    monkeypatch.setattr(push.preferences, "get_feishu_webhook_secret", lambda: "")
    posted = Mock(return_value=True)
    monkeypatch.setattr(push.webhook_adapter, "_post_feishu", posted)
    attempts = []

    def handler(request):
        if request.url.path.endswith("/internal"):
            return httpx.Response(200, json={"tenant_access_token": "token"})
        attempts.append(request.content)
        if len(attempts) == 1 or not retry_succeeds:
            raise httpx.ReadTimeout("upload timeout", request=request)
        return httpx.Response(200, json={"data": {"image_key": "img_retry"}})

    client_type = httpx.Client
    monkeypatch.setattr(push.httpx, "Client", lambda **kwargs: client_type(transport=httpx.MockTransport(handler), **kwargs))
    png = BytesIO()
    Image.new("RGB", (16, 24), "white").save(png, "PNG")
    image = png.getvalue()

    if retry_succeeds:
        assert push._feishu_image(image, "review.png")
        posted.assert_called_once()
    else:
        with pytest.raises(ValueError, match="飞书图片上传连接失败，已重试一次"):
            push._feishu_image(image, "review.png")
        posted.assert_not_called()
    assert len(attempts) == 2 and all(image in body for body in attempts)


def test_wecom_and_custom_deliver_real_image_bytes(monkeypatch):
    def ready():
        return [{"id": channel, "available": True} for channel in ("wecom", "custom")]

    monkeypatch.setattr(push, "channels_status", ready)
    monkeypatch.setattr(push.preferences, "get_wecom_webhook_url", lambda: "12345678901234567890123")
    monkeypatch.setattr(push.preferences, "get_custom_webhook_url", lambda: "http://127.0.0.1/receiver")
    monkeypatch.setattr(push.secrets_store, "get_custom_webhook_secret", lambda: "")
    wecom = Mock(return_value=True)
    custom = Mock(return_value=True)
    monkeypatch.setattr(push.webhook_adapter, "_post_wecom", wecom)
    monkeypatch.setattr(push.webhook_adapter, "send_custom", custom)
    report = {"as_of": DAY.isoformat(), "summary": "盘后报告"}
    assert push.send_image("wecom", report, IMAGE) == {"status": "sent"}
    assert push.send_image("custom", report, IMAGE) == {"status": "sent"}
    assert wecom.call_args.args[1] == {"msgtype": "image", "image": {
        "base64": base64.b64encode(IMAGE).decode(),
        "md5": hashlib.md5(IMAGE, usedforsecurity=False).hexdigest(),
    }}
    assert custom.call_args.args[3] == "market_review_long_image"
    assert base64.b64decode(custom.call_args.args[4]["image_base64"]) == IMAGE
