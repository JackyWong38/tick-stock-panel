"""Combine date-safe heat lists from Fuyao and Eastmoney."""
from __future__ import annotations

import logging
import re
from datetime import date, datetime, timedelta
from typing import Any

import httpx

from app.market_time import CN_TZ, cn_now

logger = logging.getLogger(__name__)

_FUYAO_HISTORY_PATH = "/api/a-share/special-data/hot-stock-list-history"
_FUYAO_CURRENT_PATH = "/api/a-share/special-data/hot-stock-list"
_FUYAO_TIMEOUT = httpx.Timeout(3.0, connect=1.0)
_EASTMONEY_URL = "https://emappdata.eastmoney.com/stockrank/getAllCurrentList"
_EASTMONEY_TIMEOUT = httpx.Timeout(3.0, connect=1.0)
_SOURCES = ("同花顺", "东方财富")


def _market_for_code(code: str) -> str | None:
    if code.startswith("92"):
        return "BJ"
    if code[0] in "69":
        return "SH"
    if code[0] in "0123":
        return "SZ"
    if code[0] in "48":
        return "BJ"
    return None


def _normalise_symbol(value: Any) -> str | None:
    text = str(value or "").strip().upper()
    match = re.fullmatch(r"(?:(SH|SZ|BJ))?(\d{6})(?:\.(SH|SZ|BJ))?", text)
    if not match:
        return None
    prefix, ticker, suffix = match.groups()
    if prefix and suffix and prefix != suffix:
        return None
    market = prefix or suffix or _market_for_code(ticker)
    return f"{ticker}.{market}" if market else None


def _rank(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        result = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if result > 0 else None


def _normalise_items(items: Any, *, code_keys: tuple[str, ...]) -> list[dict]:
    if not isinstance(items, list):
        return []
    best_by_symbol: dict[str, dict] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        symbol = next(
            (normalized for key in code_keys
             if (normalized := _normalise_symbol(item.get(key))) is not None),
            None,
        )
        rank = _rank(item.get("rank", item.get("rk")))
        if symbol is None or rank is None:
            continue
        name = str(item.get("name") or item.get("股票名称") or "").strip()
        existing = best_by_symbol.get(symbol)
        if existing is None or rank < existing["rank"]:
            best_by_symbol[symbol] = {"symbol": symbol, "name": name, "rank": rank}
        elif name and not existing["name"]:
            existing["name"] = name
    return list(best_by_symbol.values())


def _fuyao_client_data(path: str, params: dict) -> dict | None:
    """Use the configured Fuyao key and existing envelope handling with a short timeout."""
    client = None
    try:
        from app.plugins.fuyao.client import FuyaoClient
        from app.plugins.fuyao.provider import get_api_key

        api_key = get_api_key()
        if not api_key:
            return None
        client = FuyaoClient(api_key=api_key, timeout=_FUYAO_TIMEOUT)
        payload = client._get(path, params)
        return payload if isinstance(payload, dict) else None
    except Exception:  # noqa: BLE001
        logger.debug("Fuyao hot list request failed", exc_info=True)
        return None
    finally:
        if client is not None:
            client.close()


def _fetch_fuyao_history(as_of: date) -> list[dict] | None:
    if as_of > cn_now().date() or cn_now().date() - as_of > timedelta(days=365):
        return None
    payload = _fuyao_client_data(_FUYAO_HISTORY_PATH, {"date": as_of.isoformat()})
    if payload is None or payload.get("date") != as_of.isoformat():
        return None
    items = payload.get("item")
    if not isinstance(items, list):
        return None
    return _normalise_items(items[:30], code_keys=("thscode", "ticker", "code"))


def _snapshot_date(timestamp: Any) -> date | None:
    try:
        value = int(timestamp)
    except (TypeError, ValueError, OverflowError):
        return None
    # Fuyao documents milliseconds. Reject second-scale or implausible timestamps.
    if value < 100_000_000_000:
        return None
    try:
        return datetime.fromtimestamp(value / 1000, tz=CN_TZ).date()
    except (OSError, OverflowError, ValueError):
        return None


def _fetch_fuyao_current(as_of: date) -> list[dict] | None:
    payload = _fuyao_client_data(
        _FUYAO_CURRENT_PATH, {"period": "day", "limit": 30}
    )
    if payload is None or _snapshot_date(payload.get("timestamp")) != as_of:
        return None
    items = payload.get("item")
    if not isinstance(items, list):
        return None
    return _normalise_items(items[:30], code_keys=("thscode", "ticker", "code"))


def _fetch_eastmoney_current() -> list[dict] | None:
    try:
        response = httpx.post(
            _EASTMONEY_URL,
            json={
                "appId": "appId01",
                "globalId": "786e4c21-70dc-435a-93bb-38",
                "marketType": "",
                "pageNo": 1,
                "pageSize": 100,
            },
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131 Safari/537.36",
                "Referer": "https://guba.eastmoney.com/rank/",
            },
            timeout=_EASTMONEY_TIMEOUT,
        )
        response.raise_for_status()
        payload = response.json()
        items = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(items, list):
            return None
        top30 = [
            item for item in _normalise_items(items, code_keys=("sc", "code", "symbol"))
            if item["rank"] <= 30
        ]
        return sorted(top30, key=lambda item: (item["rank"], item["symbol"]))
    except Exception:  # noqa: BLE001
        logger.debug("Eastmoney hot list request failed", exc_info=True)
        return None


def _instrument_names(repo, symbols: list[str]) -> dict[str, str]:
    try:
        names = repo.get_name_map(symbols)
        return {
            str(symbol): str(name)
            for symbol, name in names.items()
            if name and str(name).strip()
        }
    except Exception:  # noqa: BLE001
        logger.debug("local hot-stock names unavailable", exc_info=True)
        return {}


def _date_text(value: Any) -> str | None:
    if isinstance(value, (date, datetime)):
        return value.date().isoformat() if isinstance(value, datetime) else value.isoformat()
    if value is None:
        return None
    text = str(value)
    return text[:10] if len(text) >= 10 else text


def _local_day_changes(repo, symbols: list[str], as_of: date) -> dict[str, float]:
    """Read at most two local daily closes per selected symbol, pinned to as_of."""
    if not symbols or not callable(getattr(repo, "execute_all", None)):
        return {}
    placeholders = ", ".join("?" for _ in symbols)
    sql = f"""
        WITH ranked AS (
            SELECT symbol, date, close,
                   row_number() OVER (PARTITION BY symbol ORDER BY date DESC) AS rn
            FROM kline_daily
            WHERE symbol IN ({placeholders}) AND date <= ?
        )
        SELECT symbol, date, close, rn
        FROM ranked WHERE rn <= 2
        ORDER BY symbol, rn
    """
    try:
        rows = repo.execute_all(sql, [*symbols, as_of])
    except Exception:  # noqa: BLE001
        logger.debug("local hot-stock daily changes unavailable", exc_info=True)
        return {}

    grouped: dict[str, list[tuple]] = {}
    for row in rows:
        grouped.setdefault(str(row[0]), []).append(row)
    changes: dict[str, float] = {}
    for symbol, bars in grouped.items():
        if len(bars) < 2 or _date_text(bars[0][1]) != as_of.isoformat():
            continue
        latest = _finite(bars[0][2])
        previous = _finite(bars[1][2])
        if latest is not None and previous not in (None, 0):
            changes[symbol] = (latest / previous - 1) * 100
    return changes


def _finite(value: Any) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if result == result and abs(result) != float("inf") else None


def _format_pct(value: float | None) -> str:
    return "—" if value is None else f"{value:+.2f}%"


def _merge_boards(boards: dict[str, list[dict]], names: dict[str, str]) -> list[dict]:
    merged: dict[str, dict] = {}
    for source, items in boards.items():
        for item in items:
            symbol = item["symbol"]
            current = merged.setdefault(symbol, {"symbol": symbol, "name": "", "ranks": {}})
            if item.get("name") and not current["name"]:
                current["name"] = item["name"]
            rank = item["rank"]
            current["ranks"][source] = min(current["ranks"].get(source, rank), rank)

    result = list(merged.values())
    for item in result:
        item["name"] = item["name"] or names.get(item["symbol"], "")
    result.sort(key=lambda item: (
        -len(item["ranks"]),
        sum(item["ranks"].values()) / len(item["ranks"]),
        item["symbol"],
    ))
    return result[:10]


def build_hot_section(repo, as_of: date, archived: dict | None = None) -> dict:
    """Build a date-safe, two-platform hot-stock consensus section."""
    now = cn_now()
    today = now.date()
    same_day = as_of == today
    previous = None
    if archived and archived.get("as_of") == as_of.isoformat():
        previous = next((
            section for section in archived.get("sections") or []
            if section.get("title") == "多平台热股共识" and section.get("rows")
            and section.get("platform_count") in (1, 2)
        ), None)

    def retained_section() -> dict:
        # The first two paragraphs are source/coverage facts. Regenerate any AI commentary.
        return {**previous, "paragraphs": previous["paragraphs"][:2]}

    if not same_day and previous and previous["platform_count"] == len(_SOURCES):
        return retained_section()

    boards: dict[str, list[dict]] = {}
    source_notes: list[str] = []

    if same_day:
        fuyao_rows = _fetch_fuyao_current(as_of)
        if fuyao_rows:
            boards["同花顺"] = fuyao_rows
            source_notes.append(f"同花顺 24 小时热股榜，来源时间戳归属 {as_of.isoformat()} 北京时间")
        else:
            fuyao_rows = _fetch_fuyao_history(as_of)
            if fuyao_rows:
                boards["同花顺"] = fuyao_rows
                source_notes.append(f"同花顺历史热股排行，data.date 与 {as_of.isoformat()} 一致")
            elif fuyao_rows is not None:
                source_notes.append(f"同花顺历史热股排行日期匹配，但榜单为空（{as_of.isoformat()}）")
            elif not source_notes:
                source_notes.append("同花顺当前快照时间戳或历史榜单日期均无法匹配目标日")
    else:
        fuyao_rows = _fetch_fuyao_history(as_of)
        if fuyao_rows:
            boards["同花顺"] = fuyao_rows
            source_notes.append(f"同花顺历史热股排行，data.date 与 {as_of.isoformat()} 一致")
        elif fuyao_rows is not None:
            source_notes.append(f"同花顺历史热股排行日期匹配，但榜单为空（{as_of.isoformat()}）")
        else:
            source_notes.append("同花顺历史热股排行不可用、超出一年查询范围或日期不匹配")

    if same_day:
        eastmoney_rows = _fetch_eastmoney_current()
        captured_at = cn_now()
        if eastmoney_rows and captured_at.date() == as_of:
            boards["东方财富"] = eastmoney_rows
            source_notes.append(
                f"东方财富人气榜，{captured_at.isoformat(timespec='seconds')} 北京时间抓取快照（接口未返回榜单日期）"
            )
        elif eastmoney_rows == []:
            source_notes.append("东方财富人气榜同日抓取成功，但榜单为空")
        else:
            source_notes.append("东方财富人气榜同日抓取不可用或返回时已跨日")
    else:
        source_notes.append("东方财富人气榜仅提供当前榜单，本次历史日期未借用新榜单")

    if previous and previous["platform_count"] > len(boards):
        return retained_section()

    symbols = list({item["symbol"] for rows in boards.values() for item in rows})
    names = _instrument_names(repo, symbols) if symbols else {}
    merged = _merge_boards(boards, names)
    changes = _local_day_changes(repo, [item["symbol"] for item in merged], as_of)
    platform_count = len(boards)
    available = "、".join(boards) if boards else "无"
    if platform_count >= 2:
        coverage_text = (
            "按跨平台上榜数优先、再按各榜名次均值排序；同一平台内重复标的已合并，最多列出十只。"
            "交集标的排在单平台候选之前。"
        )
    elif platform_count == 1:
        coverage_text = (
            "目前只有一个有效平台榜单，表中是单平台候选，不代表跨平台共识；"
            "同一平台内重复标的已合并，最多列出十只。"
        )
    else:
        coverage_text = "当前没有可核验的榜单结果，未用其他日期或行情热度替代。"
    paragraphs = [
        f"目标日期 {as_of.isoformat()}：成功取得 {platform_count}/2 个平台榜单（{available}）；仅统计有明确目标日或同日抓取日期的榜单。",
        coverage_text,
    ]
    rows = []
    for item in merged:
        ranks = item["ranks"]
        present = [source for source in _SOURCES if source in ranks]
        label = item["name"] or item["symbol"]
        rows.append([
            f"{label}（{item['symbol']}）",
            "、".join(present),
            str(len(present)),
            str(ranks.get("同花顺", "—")),
            str(ranks.get("东方财富", "—")),
            _format_pct(changes.get(item["symbol"])),
        ])

    notes = source_notes or ["同花顺历史热股排行不可用或日期不匹配"]
    notes.append("当日涨跌幅来自本地目标日及前收日线，缺少任一日线时标为—。")
    return {
        "title": "多平台热股共识",
        "platform_count": platform_count,
        "paragraphs": paragraphs,
        "column_titles": ["股票", "上榜平台", "上榜平台数", "同花顺名次", "东方财富名次", "当日涨跌幅"],
        "rows": rows,
        "note": "来源与日期：" + "；".join(notes),
    }
