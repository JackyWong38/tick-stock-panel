"""Optional, read-only Futu OpenD research data for the investment review."""
from __future__ import annotations

import copy
import importlib.util
import json
import math
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
from collections import OrderedDict
from collections.abc import Mapping
from contextlib import suppress
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

_OPEND_HOST = "127.0.0.1"
_DEFAULT_OPEND_PORT = 11111
_CONNECT_TIMEOUT_SECONDS = 0.35
_WORKER_TIMEOUT_SECONDS = 20
_CACHE_TTL_SECONDS = 300
_ERROR_CACHE_TTL_SECONDS = 15
_CACHE_MAX_SYMBOLS = 64

_ANALYST_CONSENSUS_DOC = (
    "https://openapi.futunn.com/futu-api-doc/en/quote/"
    "get-research-analyst-consensus.html"
)
_ANALYST_RATINGS_DOC = (
    "https://openapi.futunn.com/futu-api-doc/en/quote/"
    "get-research-rating-summary.html"
)
_MORNINGSTAR_DOC = (
    "https://openapi.futunn.com/futu-api-doc/en/quote/"
    "get-research-morningstar-report.html"
)

_A_SHARE = re.compile(r"^(\d{6})\.(SH|SZ|BJ)$")
_FUTU_A_SHARE = re.compile(r"^(SH|SZ|BJ)\.(\d{6})$")
_US_SYMBOL = re.compile(r"^US\.[A-Z][A-Z0-9.-]{0,14}$")
_HK_SYMBOL = re.compile(r"^HK\.\d{5}$")

_CACHE: OrderedDict[str, tuple[float, dict[str, Any]]] = OrderedDict()
_CACHE_LOCK = threading.Lock()
_FETCH_LOCK = threading.Lock()


def normalize_symbol(value: str) -> tuple[str, str, str]:
    """Return (display symbol, Futu code, market), validating supported forms."""
    normalized = value.strip().upper()
    match = _A_SHARE.fullmatch(normalized)
    if match:
        code, market = match.groups()
        return normalized, f"{market}.{code}", market
    match = _FUTU_A_SHARE.fullmatch(normalized)
    if match:
        market, code = match.groups()
        return f"{code}.{market}", normalized, market
    if _US_SYMBOL.fullmatch(normalized):
        return normalized, normalized, "US"
    if _HK_SYMBOL.fullmatch(normalized):
        return normalized, normalized, "HK"
    raise ValueError("symbol 必须是 6 位 .SH/.SZ/.BJ、US.TICKER 或 HK.五位代码")


def _base_section(status: str, documentation_url: str, *, error: str | None = None) -> dict[str, Any]:
    return {
        "provider": "futu_opend",
        "status": status,
        "provider_time": None,
        "source_url": None,
        "documentation_url": documentation_url,
        "data": None,
        **({"error": error} if error else {}),
    }


def _empty_result(symbol: str, status: str, error: str | None = None) -> dict[str, Any]:
    research = {
        "analyst_consensus": _base_section(status, _ANALYST_CONSENSUS_DOC, error=error),
        "analyst_ratings": _base_section(status, _ANALYST_RATINGS_DOC, error=error),
        "morningstar_report": _base_section(status, _MORNINGSTAR_DOC, error=error),
    }
    research["analyst_ratings"]["data"] = []
    return {"symbol": symbol, "research": research}


def _error_status(message: object) -> str:
    text = str(message).lower()
    if any(term in text for term in (
        "permission", "entitlement", "authority", "no right", "no permission",
        "权限", "无权", "没有权限", "未开通",
    )):
        return "entitlement_missing"
    if any(term in text for term in (
        "unsupported market", "not support market", "market not support",
        "unsupported security", "market not supported", "不支持该市场", "市场不支持",
    )):
        return "unsupported_market"
    return "provider_error"


def _safe_day(value: Any) -> str | None:
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return None
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        return None


def _safe_url(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    parsed = urlparse(value.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.netloc or parsed.username or parsed.password:
        return None
    return value.strip()


def _json_safe(value: Any) -> Any:
    if isinstance(value, float) and not math.isfinite(value):
        return None
    native_value = getattr(value, "item", None)
    if callable(native_value):
        return _json_safe(native_value())
    if isinstance(value, Mapping):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    return value


def _sdk_available() -> bool:
    if sys.modules.get("futu") is not None:
        return True
    try:
        return importlib.util.find_spec("futu") is not None
    except (ImportError, ValueError):
        return False


def _provider_call(context: Any, method: str, *args: Any, ret_ok: Any, **kwargs: Any) -> tuple[str, Any, str | None]:
    try:
        ret, payload = getattr(context, method)(*args, **kwargs)
    except (ConnectionError, OSError, TimeoutError) as exc:
        return "opend_unavailable", None, str(exc)
    except Exception as exc:  # noqa: BLE001 - contain optional SDK/provider failures.
        return "provider_error", None, str(exc)
    if ret != ret_ok:
        message = str(payload)
        return _error_status(message), None, message
    if payload is None or payload == {} or payload == []:
        return "empty", payload, None
    return "available", payload, None


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _consensus(context: Any, code: str, ret_ok: Any) -> dict[str, Any]:
    status, payload, error = _provider_call(
        context, "get_research_analyst_consensus", code, ret_ok=ret_ok
    )
    data = _mapping(payload)
    if status == "available" and not data:
        status = "empty"
    selected = {
        key: data.get(key)
        for key in (
            "highest", "average", "lowest", "rating", "total", "update_time",
            "update_time_str", "buy", "hold", "sell", "strong_buy", "underperform",
        )
    } if data else None
    if selected is not None:
        selected["update_time_str"] = _safe_day(selected["update_time_str"])
        selected = _json_safe(selected)
    return {
        **_base_section(status, _ANALYST_CONSENSUS_DOC, error=error),
        "provider_time": _safe_day(data.get("update_time_str")) if data else None,
        "data": selected,
    }


def _analyst_ratings(context: Any, code: str, ret_ok: Any) -> dict[str, Any]:
    status, payload, error = _provider_call(
        context,
        "get_research_rating_summary",
        code,
        rating_dimension_type=2,
        num=20,
        ret_ok=ret_ok,
    )
    summary = _mapping(payload)
    flattened: list[dict[str, Any]] = []
    latest_update: str | None = None
    for row in summary.get("analyst_rating_summary_list", []) or []:
        row = _mapping(row)
        analyst = _mapping(row.get("analyst_info"))
        institution = _mapping(analyst.get("institution_info"))
        for rating in row.get("rating_item_list", []) or []:
            rating = _mapping(rating)
            updated = _safe_day(rating.get("update_time_str"))
            if updated and (latest_update is None or updated > latest_update):
                latest_update = updated
            flattened.append({
                "institution": institution.get("institution_name"),
                "analyst": analyst.get("analyst_name"),
                "rating": rating.get("rating"),
                "target_price": rating.get("target_price"),
                "recommendation_date_str": _safe_day(rating.get("recommendation_date_str")),
                "update_time_str": updated,
                "rating_url": _safe_url(rating.get("rating_url")),
            })
    if status == "available" and not flattened:
        status = "empty"
    return {
        **_base_section(status, _ANALYST_RATINGS_DOC, error=error),
        "provider_time": latest_update,
        "data": _json_safe(flattened),
    }


def _morningstar(context: Any, code: str, ret_ok: Any) -> dict[str, Any]:
    status, payload, error = _provider_call(
        context, "get_research_morningstar_report", code, ret_ok=ret_ok
    )
    report = _mapping(payload)
    # Omit all report prose/content fields; retain provider labels, timestamps, and links.
    keys = (
        "rating_type", "star_rating", "star_update_time", "star_update_time_str",
        "fair_value", "economic_moat_label", "uncertainty_label",
        "financial_health_label", "capital_allocation_label", "analyst_report_by_line",
        "analyst_report_update_time", "analyst_report_update_time_str", "pdf_url",
    )
    selected = {key: report.get(key) for key in keys} if report else None
    if status == "available" and not report:
        status = "empty"
    provider_time = (
        _safe_day(report.get("analyst_report_update_time_str"))
        or _safe_day(report.get("star_update_time_str"))
    ) if report else None
    if selected is not None:
        selected["star_update_time_str"] = _safe_day(selected["star_update_time_str"])
        selected["analyst_report_update_time_str"] = _safe_day(selected["analyst_report_update_time_str"])
        selected["pdf_url"] = _safe_url(selected["pdf_url"])
        selected = _json_safe(selected)
    return {
        **_base_section(status, _MORNINGSTAR_DOC, error=error),
        "provider_time": provider_time,
        "source_url": _safe_url(report.get("pdf_url")) if report else None,
        "data": selected,
    }


def _query_with_opend(symbol: str, port: int) -> dict[str, Any]:
    normalized, code, market = normalize_symbol(symbol)
    if market == "BJ":
        result = _empty_result(normalized, "available")
        for section in result["research"].values():
            section["status"] = "unsupported_market"
            section["error"] = "Futu OpenD 官方报价市场列表未包含北交所"
        return result

    try:
        import futu  # type: ignore[import-not-found]  # optional Futu SDK
    except ImportError:
        return _empty_result(normalized, "sdk_missing", "未安装可选 futu SDK")

    context = None
    try:
        context = futu.OpenQuoteContext(host=_OPEND_HOST, port=port)
        research: dict[str, Any] = {
            "analyst_consensus": _consensus(context, code, futu.RET_OK),
            "analyst_ratings": (
                _analyst_ratings(context, code, futu.RET_OK)
                if market == "US"
                else {
                    **_base_section("unsupported_market", _ANALYST_RATINGS_DOC),
                    "data": [],
                    "error": "Futu 文档说明该接口仅支持美国股票和 REITs",
                }
            ),
            "morningstar_report": _morningstar(context, code, futu.RET_OK),
        }
        return {"symbol": normalized, "research": research}
    except (ConnectionError, OSError, TimeoutError) as exc:
        return _empty_result(normalized, "opend_unavailable", str(exc))
    except Exception as exc:  # noqa: BLE001 - contain optional SDK/provider failures.
        return _empty_result(normalized, "provider_error", str(exc))
    finally:
        if context is not None:
            with suppress(Exception):
                context.close()


def _worker_environment(scratch: str) -> dict[str, str]:
    # Keep app/API credentials and unrelated user environment out of the SDK worker.
    allowed = ("PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP")
    child_env = {key: os.environ[key] for key in allowed if os.environ.get(key)}
    # The SDK always initializes its file logger, including before the first RPC.
    child_env["APPDATA"] = child_env["HOME"] = scratch
    child_env["PYTHONDONTWRITEBYTECODE"] = "1"
    return child_env


def _fetch_uncached(symbol: str, code: str, market: str) -> dict[str, Any]:
    if market == "BJ":
        return _query_with_opend(symbol, _DEFAULT_OPEND_PORT)
    if not _sdk_available():
        return _empty_result(symbol, "sdk_missing", "未安装可选 futu SDK")

    port_text = os.environ.get("TSP_FUTU_OPEND_PORT", str(_DEFAULT_OPEND_PORT))
    try:
        port = int(port_text)
        if not 1 <= port <= 65535:
            raise ValueError
    except ValueError:
        return _empty_result(symbol, "opend_unavailable", "TSP_FUTU_OPEND_PORT 不是有效端口")
    try:
        # Fail fast when OpenD is not listening; the worker adds a hard overall deadline.
        with socket.create_connection((_OPEND_HOST, port), timeout=_CONNECT_TIMEOUT_SECONDS):
            pass
    except OSError:
        return _empty_result(symbol, "opend_unavailable", "本机 Futu OpenD 未在配置端口响应")

    if getattr(sys, "frozen", False):
        return _empty_result(symbol, "sdk_missing", "此桌面打包版本需通过源码后端运行富途 SDK")
    command = [sys.executable, "-m", "app.custom.investment_review.futu_research_worker"]
    try:
        with tempfile.TemporaryDirectory(prefix="tsp-futu-") as scratch:
            completed = subprocess.run(
                command,
                input=json.dumps({"symbol": symbol, "port": port}),
                text=True,
                encoding="utf-8",
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=_WORKER_TIMEOUT_SECONDS,
                cwd=Path(__file__).resolve().parents[3],
                env=_worker_environment(scratch),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
                check=False,
            )
    except subprocess.TimeoutExpired:
        return _empty_result(symbol, "opend_timeout", "本机 Futu OpenD 查询超过 20 秒")
    except OSError:
        return _empty_result(symbol, "provider_error", "Futu OpenD 研究子进程无法启动")

    if completed.returncode != 0:
        return _empty_result(symbol, "provider_error", "Futu OpenD 研究子进程未能返回数据")
    try:
        result = json.loads(completed.stdout)
    except (TypeError, json.JSONDecodeError):
        return _empty_result(symbol, "provider_error", "Futu OpenD 返回了无效研究结果")
    if (
        not isinstance(result, dict)
        or result.get("symbol") != symbol
        or not isinstance(result.get("research"), dict)
    ):
        return _empty_result(symbol, "provider_error", "Futu OpenD 返回了无效研究结果")
    return result


def get_research(symbol: str) -> dict[str, Any]:
    normalized, code, market = normalize_symbol(symbol)
    now = time.monotonic()
    with _CACHE_LOCK:
        cached = _CACHE.get(normalized)
        if cached is not None and now < cached[0]:
            _CACHE.move_to_end(normalized)
            return copy.deepcopy(cached[1])

    if not _FETCH_LOCK.acquire(timeout=0.5):
        return _empty_result(normalized, "provider_error", "富途正在查询另一标的，请稍后重试")
    try:
        now = time.monotonic()
        with _CACHE_LOCK:
            cached = _CACHE.get(normalized)
            if cached is not None and now < cached[0]:
                _CACHE.move_to_end(normalized)
                return copy.deepcopy(cached[1])
        result = _fetch_uncached(normalized, code, market)
        has_provider_error = any(
            section["status"] in {"provider_error", "opend_unavailable", "opend_timeout"}
            for section in result["research"].values()
        )
        ttl = _ERROR_CACHE_TTL_SECONDS if has_provider_error else _CACHE_TTL_SECONDS
        with _CACHE_LOCK:
            _CACHE[normalized] = (time.monotonic() + ttl, copy.deepcopy(result))
            _CACHE.move_to_end(normalized)
            while len(_CACHE) > _CACHE_MAX_SYMBOLS:
                _CACHE.popitem(last=False)
        return result
    finally:
        _FETCH_LOCK.release()


def _clear_cache_for_tests() -> None:
    with _CACHE_LOCK:
        _CACHE.clear()
