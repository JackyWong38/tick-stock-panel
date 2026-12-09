"""Deliver a stored market recap image using the panel's existing Webhooks."""
from __future__ import annotations

import base64
import hashlib
from io import BytesIO

import httpx
from PIL import Image

from app import secrets_store
from app.services import preferences, webhook_adapter

CHANNELS = ("feishu", "wecom", "custom")
_FEISHU_APP_ID = "long_review_feishu_app_id"
_FEISHU_APP_SECRET = "long_review_feishu_app_secret"
_FEISHU_MAX_EDGE = 12_000
_FEISHU_UPLOAD_TIMEOUT = httpx.Timeout(20.0, connect=5.0)
_WECOM_IMAGE_MAX = 2 * 1024 * 1024


def _feishu_credentials() -> tuple[str, str]:
    return (
        secrets_store.get_env_backed_secret(_FEISHU_APP_ID, "LONG_REVIEW_FEISHU_APP_ID"),
        secrets_store.get_env_backed_secret(_FEISHU_APP_SECRET, "LONG_REVIEW_FEISHU_APP_SECRET"),
    )


def feishu_app_status() -> dict:
    app_id, secret = _feishu_credentials()
    return {"app_id": app_id, "secret_configured": bool(secret)}


def set_feishu_app(app_id: str, app_secret: str | None) -> dict:
    secrets_store.save({
        _FEISHU_APP_ID: app_id.strip(),
        _FEISHU_APP_SECRET: app_secret.strip() if app_secret is not None else None,
    })
    return feishu_app_status()


def channels_status() -> list[dict]:
    app_id, secret = _feishu_credentials()
    feishu = webhook_adapter.is_valid_feishu_url(preferences.get_feishu_webhook_url())
    wecom = webhook_adapter.is_valid_wecom_url(preferences.get_wecom_webhook_url())
    custom = webhook_adapter.is_valid_custom_url(preferences.get_custom_webhook_url())
    return [
        {"id": "feishu", "label": "飞书", "available": feishu and bool(app_id and secret), "mode": "image",
         "description": "复用飞书群 Webhook，图片上传需要自建应用及 im:resource 权限。"},
        {"id": "wecom", "label": "企业微信", "available": wecom, "mode": "image",
         "description": "通过已配置的企业微信群机器人直接发送图片。"},
        {"id": "custom", "label": "通用 Webhook", "available": custom, "mode": "image",
         "description": "沿用通用 Webhook 签名，JSON 中携带 Base64 PNG。"},
    ]


def _feishu_image(image: bytes, filename: str) -> bool:
    app_id, secret = _feishu_credentials()
    url = preferences.get_feishu_webhook_url()
    if not app_id or not secret or not webhook_adapter.is_valid_feishu_url(url):
        return False
    # Use a scaled copy only for delivery. The report archive keeps the original PNG.
    with Image.open(BytesIO(image)) as png:
        if max(png.size) > _FEISHU_MAX_EDGE:
            png.thumbnail((_FEISHU_MAX_EDGE, _FEISHU_MAX_EDGE), Image.Resampling.LANCZOS)
            output = BytesIO()
            png.save(output, "PNG", optimize=True)
            image = output.getvalue()
    with httpx.Client(base_url="https://open.feishu.cn", timeout=12.0) as client:
        token_response = client.post(
            "/open-apis/auth/v3/tenant_access_token/internal",
            json={"app_id": app_id, "app_secret": secret},
        )
        token_response.raise_for_status()
        token = token_response.json().get("tenant_access_token")
        if not token:
            raise ValueError("飞书应用鉴权失败，请核对 App ID 和 App Secret")
        try:
            for attempt in range(2):
                try:
                    upload_response = client.post(
                        "/open-apis/im/v1/images",
                        headers={"Authorization": f"Bearer {token}"},
                        data={"image_type": "message"},
                        files={"image": (filename, image, "image/png")},
                        timeout=_FEISHU_UPLOAD_TIMEOUT,
                    )
                    upload_response.raise_for_status()
                except httpx.TransportError:
                    # Upload retries cannot duplicate group messages.
                    if attempt == 1:
                        raise
                else:
                    break
        except httpx.TransportError:
            raise ValueError("飞书图片上传连接失败，已重试一次，可在复盘页手动重试") from None
        except httpx.HTTPStatusError as exc:
            raise ValueError(f"飞书图片上传失败（HTTP {exc.response.status_code}）") from None
        image_key = (upload_response.json().get("data") or {}).get("image_key")
        if not image_key:
            raise ValueError("飞书图片上传失败，请核对应用的 im:resource 权限")
    return webhook_adapter._post_feishu(
        url, {"msg_type": "image", "content": {"image_key": image_key}},
        preferences.get_feishu_webhook_secret(), max_attempts=1,
    )


def _wecom_image(image: bytes) -> bool:
    url = preferences.get_wecom_webhook_url()
    if not webhook_adapter.is_valid_wecom_url(url):
        return False
    if len(image) > _WECOM_IMAGE_MAX:
        with Image.open(BytesIO(image)) as source:
            converted = source.convert("RGB")
            for quality in (90, 76, 62):
                buffer = BytesIO()
                converted.save(buffer, format="JPEG", quality=quality, optimize=True)
                image = buffer.getvalue()
                if len(image) <= _WECOM_IMAGE_MAX:
                    break
            else:
                raise ValueError("长图压缩后仍超过企业微信 2 MB 图片上限")
    return webhook_adapter._post_wecom(
        webhook_adapter.normalize_wecom_url(url),
        {"msgtype": "image", "image": {
            "base64": base64.b64encode(image).decode("ascii"),
            "md5": hashlib.md5(image, usedforsecurity=False).hexdigest(),
        }},
    )


def send_image(channel: str, report: dict, image: bytes) -> dict:
    if not any(item["id"] == channel and item["available"] for item in channels_status()):
        return {"status": "failed", "message": "推送渠道未完成配置"}
    day = report["as_of"]
    filename = f"market-review-{day}.png"
    try:
        if channel == "feishu":
            sent = _feishu_image(image, filename)
        elif channel == "wecom":
            sent = _wecom_image(image)
        else:
            sent = webhook_adapter.send_custom(
                preferences.get_custom_webhook_url(), f"盘后资金复盘 {day}", report.get("summary", ""),
                "market_review_long_image", {
                    "as_of": day, "filename": filename, "content_type": "image/png",
                    "image_base64": base64.b64encode(image).decode("ascii"),
                }, secrets_store.get_custom_webhook_secret(), max_attempts=1,
            )
    except ValueError as exc:
        return {"status": "failed", "message": str(exc)}
    except (httpx.HTTPError, OSError, AttributeError, TypeError):
        return {"status": "failed", "message": "图片上传或 Webhook 请求失败，请检查网络和渠道配置"}
    return {"status": "sent"} if sent else {"status": "failed", "message": "Webhook 未确认送达，请检查渠道配置"}
