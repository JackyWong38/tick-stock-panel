"""Loopback Chat Completions bridge for the separately installed DSA workspace."""
from __future__ import annotations

import hashlib
import hmac
import json
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from openai import APIConnectionError, APIStatusError
from starlette.background import BackgroundTask

from app import secrets_store
from app.config import _PROJECT_ROOT, settings
from app.extensions import BACKEND_EXTENSION_API_VERSION, BackendExtensionRegistrar
from app.services import ai_provider as ai

EXTENSION_ID = "tsp.daily-stock-analysis-ai"
EXTENSION_API_VERSION = BACKEND_EXTENSION_API_VERSION
CHAT_PATH = "/api/custom/daily-stock-analysis/v1/chat/completions"
_TOKEN_FILE = _PROJECT_ROOT / "data" / "daily-stock-analysis" / ".tsp-ai-bridge-token"
_MAX_BODY_BYTES = 16 * 1024 * 1024
_router = APIRouter()


def setup(registrar: BackendExtensionRegistrar) -> None:
    registrar.include_router(_router)


def _error(status: int, message: str) -> JSONResponse:
    return JSONResponse({"error": {"message": message}}, status_code=status)


def _authorized(request: Request, token_file: Path) -> bool:
    if not request.client or request.client.host not in {"127.0.0.1", "::1"}:
        return False
    if "origin" in request.headers or "sec-fetch-site" in request.headers:
        return False
    scheme, _, supplied = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer":
        return False
    if not supplied.isascii() or len(supplied) != 64:
        return False
    try:
        expected = token_file.read_text(encoding="ascii").strip()
    except (OSError, UnicodeError):
        return False
    return len(expected) == 64 and hmac.compare_digest(expected, supplied)


async def _chat_payload(request: Request) -> dict[str, Any]:
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > _MAX_BODY_BYTES:
            raise OverflowError("DSA 请求体超过 16 MiB")
        body.extend(chunk)
    payload = json.loads(body)
    if not isinstance(payload, dict):
        raise ValueError("请求体必须为 JSON 对象")
    messages = payload.get("messages")
    if not isinstance(messages, list) or not messages or not all(isinstance(item, dict) for item in messages):
        raise ValueError("messages 必须为非空消息列表")
    if not isinstance(payload.get("stream", False), bool):
        raise ValueError("stream 必须为布尔值")
    return payload


@_router.post(CHAT_PATH, include_in_schema=False)
async def chat_completions(request: Request) -> Response:
    if not _authorized(request, _TOKEN_FILE):
        return _error(401, "DSA 本机共享凭据无效")
    if ai.current_ai_provider() not in {ai.OPENAI_COMPAT_PROVIDER, ai.OPENAI_PROVIDER} or ai.is_responses_protocol():
        return _error(400, "DSA 共享当前支持 TSP 的 Chat Completions 接入")
    key = secrets_store.get_ai_key()
    model = ai.current_openai_model()
    base_url = secrets_store.get_ai_config("ai_base_url", settings.ai_base_url)
    if not key or not model or not base_url:
        return _error(503, "请先完成 TSP 的 AI 设置")
    try:
        payload = await _chat_payload(request)
        messages = payload.pop("messages")
        stream = payload.pop("stream", False)
        payload.pop("model", None)
        max_tokens = None
        for field in ("max_tokens", "max_completion_tokens"):
            if payload.get(field) is not None:
                limit = payload[field]
                if type(limit) is not int or limit < 1:
                    raise ValueError(f"{field} 必须为正整数")
                max_tokens = ai._resolve_max_tokens(limit)
                payload[field] = max_tokens
        ai._check_input_budget(messages, max_tokens=max_tokens)
    except OverflowError as exc:
        return _error(413, str(exc))
    except (ValueError, RuntimeError) as exc:
        return _error(400, str(exc))

    messages = ai.prepare_tool_messages(messages, model=model, base_url=base_url)
    response_format = payload.get("response_format")
    prefer_json_answer = (
        not stream
        and isinstance(response_format, dict)
        and response_format.get("type") == "json_object"
        and "thinking" not in payload
        and "reasoning_effort" not in payload
        and model.strip().lower() == "deepseek-v4.1-flash"
        and ai._is_opencode_go_url(base_url)
    )
    # This model can spend the entire completion budget on reasoning before
    # emitting any JSON. Use its supported final-answer mode for JSON requests.
    upstream_payload = {**payload, "thinking": {"type": "disabled"}} if prefer_json_answer else payload
    # Tool calls append history. Keep the routing ID stable across those requests.
    first_user = next((message.get("content") for message in messages if message.get("role") == "user"), None)
    digest = hashlib.sha256(json.dumps(first_user, sort_keys=True).encode()).hexdigest()
    client_stack = AsyncExitStack()
    try:
        with ai.ai_request_session(f"dsa:{digest}"):
            client = await client_stack.enter_async_context(ai._openai_client(key, 180.0))
            create = client.with_streaming_response.chat.completions.create
            try:
                upstream = await client_stack.enter_async_context(
                    create(model=model, messages=messages, stream=stream, extra_body=upstream_payload)
                )
            except APIStatusError as exc:
                if not prefer_json_answer or not ai._is_thinking_body_rejected(exc):
                    raise
                upstream = await client_stack.enter_async_context(
                    create(model=model, messages=messages, stream=stream, extra_body=payload)
                )
        if not stream:
            content = await upstream.read()
            await client_stack.aclose()
            return Response(content, media_type="application/json")
    except APIStatusError as exc:
        await client_stack.aclose()
        return _error(exc.status_code, f"TSP 上游 AI 服务返回 HTTP {exc.status_code}")
    except APIConnectionError:
        await client_stack.aclose()
        return _error(502, "无法连接 TSP 配置的 AI 服务")
    except BaseException:
        await client_stack.aclose()
        raise

    async def events():
        try:
            async for chunk in upstream.iter_bytes():
                yield chunk
        finally:
            await client_stack.aclose()

    return StreamingResponse(
        events(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"},
        background=BackgroundTask(client_stack.aclose),
    )
