"""Date-pinned market breadth, intraday tape, and limit-up ladder for long recaps."""
from __future__ import annotations

import logging
import math
from datetime import date, datetime
from typing import Any

from app.services.market_overview_builder import build_market_overview

logger = logging.getLogger(__name__)

_HISTORY_SQL = """
    WITH recent_dates AS (
        SELECT date
        FROM kline_daily
        WHERE date <= ?
        GROUP BY date
        ORDER BY date DESC
        LIMIT 7
    ), ranked_dates AS (
        SELECT date, row_number() OVER (ORDER BY date DESC) AS day_rank
        FROM recent_dates
    ), bars AS (
        SELECT d.symbol, d.date, d.close, d.amount, d.volume, r.day_rank,
               lag(d.close) OVER (PARTITION BY d.symbol ORDER BY d.date) AS previous_close,
               lag(r.day_rank) OVER (PARTITION BY d.symbol ORDER BY d.date) AS previous_rank
        FROM kline_daily d
        JOIN ranked_dates r ON r.date = d.date
    ), returns AS (
        SELECT *, CASE
            WHEN previous_rank = day_rank + 1 AND previous_close > 0
                 AND close IS NOT NULL
            THEN close / previous_close - 1
            ELSE NULL
        END AS change_ratio
        FROM bars
    ), active AS (
        SELECT *, (coalesce(volume, 0) > 0 OR coalesce(change_ratio, 0) <> 0) AS is_active
        FROM returns
    )
    SELECT date,
           count(*) FILTER (WHERE is_active) AS total,
           count(*) FILTER (WHERE is_active AND change_ratio > 0) AS up,
           count(*) FILTER (WHERE is_active AND change_ratio < 0) AS down,
           count(*) FILTER (WHERE is_active AND coalesce(change_ratio, 0) = 0) AS flat,
           sum(amount) FILTER (WHERE is_active) AS amount,
           count(amount) FILTER (WHERE is_active) AS amount_rows,
           count(*) FILTER (WHERE is_active) AS active_rows
    FROM active
    WHERE day_rank <= 6
    GROUP BY date, day_rank
    ORDER BY day_rank
"""

_MINUTE_SQL = """
    WITH filtered AS (
        SELECT symbol, datetime, open, close, amount,
               CASE
                   WHEN CAST(datetime AS TIME) >= TIME '09:30:00'
                    AND CAST(datetime AS TIME) < TIME '10:31:00' THEN '09:30–10:30'
                   WHEN CAST(datetime AS TIME) >= TIME '10:31:00'
                    AND CAST(datetime AS TIME) < TIME '11:31:00' THEN '10:31–11:30'
                   WHEN CAST(datetime AS TIME) >= TIME '13:00:00'
                    AND CAST(datetime AS TIME) < TIME '14:01:00' THEN '13:00–14:00'
                   WHEN CAST(datetime AS TIME) >= TIME '14:01:00'
                    AND CAST(datetime AS TIME) < TIME '15:01:00' THEN '14:01–15:00'
                   ELSE NULL
               END AS period
        FROM kline_minute
        WHERE CAST(datetime AS DATE) = ?
          AND CAST(datetime AS TIME) >= TIME '09:30:00'
          AND CAST(datetime AS TIME) < TIME '15:01:00'
    ), coverage AS (
        SELECT period, count(DISTINCT datetime) AS minutes
        FROM filtered
        WHERE period IS NOT NULL
        GROUP BY period
    ), stocks AS (
        SELECT period, symbol,
               arg_min(open, datetime) AS first_open,
               arg_max(close, datetime) AS last_close,
               sum(amount) AS amount,
               count(amount) AS amount_rows,
               count(*) AS bar_rows
        FROM filtered
        WHERE period IS NOT NULL
        GROUP BY period, symbol
    ), returns AS (
        SELECT *, CASE WHEN first_open > 0 AND last_close > 0
                       THEN last_close / first_open - 1 ELSE NULL END AS change_ratio
        FROM stocks
    )
    SELECT r.period,
           count(*) FILTER (WHERE change_ratio IS NOT NULL) AS symbols,
           count(*) FILTER (WHERE change_ratio > 0) AS up,
           count(*) FILTER (WHERE change_ratio < 0) AS down,
           count(*) FILTER (WHERE change_ratio = 0) AS flat,
           avg(change_ratio) FILTER (WHERE change_ratio IS NOT NULL) AS avg_change_ratio,
           sum(amount) AS amount,
           sum(amount_rows) AS amount_rows,
           sum(bar_rows) AS bar_rows,
           coalesce(c.minutes, 0) AS minutes
    FROM returns r
    LEFT JOIN coverage c USING (period)
    GROUP BY r.period, c.minutes
"""

_PERIODS = ("09:30–10:30", "10:31–11:30", "13:00–14:00", "14:01–15:00")


def _finite(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _date_text(value: Any) -> str | None:
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return str(value)[:10] if value is not None else None


def _rows(repo, sql: str, params: list[Any]) -> list[tuple]:
    try:
        return list(repo.execute_all(sql, params))
    except Exception:  # noqa: BLE001
        logger.debug("market recap local aggregate unavailable", exc_info=True)
        return []


def _daily_history(repo, as_of: date) -> list[dict]:
    rows = _rows(repo, _HISTORY_SQL, [as_of])
    result = []
    for row in rows:
        try:
            result.append({
                "date": _date_text(row[0]),
                "total": int(row[1] or 0),
                "up": int(row[2] or 0),
                "down": int(row[3] or 0),
                "flat": int(row[4] or 0),
                "amount_rows": int(row[6] or 0),
                "active_rows": int(row[7] or 0),
                "amount": _finite(row[5]) if int(row[6] or 0) == int(row[7] or 0) else None,
            })
        except (IndexError, TypeError, ValueError):
            continue
    return [row for row in result if row["date"] and row["date"] <= as_of.isoformat()]


def _minute_periods(repo, as_of: date) -> tuple[dict[str, dict], bool]:
    rows = _rows(repo, _MINUTE_SQL, [as_of])
    if not rows:
        return {}, False
    result = {}
    for row in rows:
        try:
            item = {
                "symbols": int(row[1] or 0),
                "up": int(row[2] or 0),
                "down": int(row[3] or 0),
                "flat": int(row[4] or 0),
                "avg_change_ratio": _finite(row[5]),
                "amount": _finite(row[6]),
                "amount_rows": int(row[7] or 0),
                "bar_rows": int(row[8] or 0),
                "minutes": int(row[9] or 0),
            }
            result[str(row[0])] = item
        except (IndexError, TypeError, ValueError):
            continue
    return result, True


def _pct(value: Any) -> str:
    number = _finite(value)
    return "—" if number is None else f"{number * 100:+.2f}%"


def _amount_yi(value: Any) -> str:
    number = _finite(value)
    return "—" if number is None else f"{number / 100_000_000:.2f}"


def _overview_breadth(overview: dict) -> dict:
    return overview.get("breadth") or {}


def _daily_row(label: str, breadth: dict, amount: Any) -> list[str]:
    total = _finite(breadth.get("total")) or 0
    up_pct = _finite(breadth.get("up_pct"))
    if up_pct is None and total:
        up_pct = (_finite(breadth.get("up")) or 0) / total * 100
    pct_text = "—" if up_pct is None or not total else f"{up_pct:.1f}%"
    amount_value = _finite(amount)
    return [
        label,
        f"{breadth.get('up', '—')} / {breadth.get('down', '—')} / {breadth.get('flat', '—')}",
        pct_text,
        f"{_amount_yi(amount_value)} 亿元" if amount_value is not None else "—",
    ]


def _date_comparison_section(
    repo, as_of: date, overview: dict, valid_today: bool, history: list[dict],
) -> dict:
    title = "市场宽度、情绪评分与近五日量能"
    if not valid_today:
        return {
            "title": title,
            "paragraphs": [f"市场总览日期与所选日期 {as_of.isoformat()} 不一致，当日比较数据暂不展示。"],
            "column_titles": ["交易日", "上涨/下跌/平盘", "上涨占比", "全A成交额（亿元）"],
            "rows": [],
            "note": f"仅接受 as_of={as_of.isoformat()} 的总览；未用其他日期行情补位。",
        }

    previous_day = next((item["date"] for item in history if item["date"] < as_of.isoformat()), None)
    previous_overview = None
    if previous_day:
        try:
            target = date.fromisoformat(previous_day)
            candidate = build_market_overview(repo, quote_service=None, depth_service=None, as_of=target)
            if _date_text(candidate.get("as_of")) == previous_day:
                previous_overview = candidate
        except Exception:  # noqa: BLE001
            logger.debug("market recap previous-day overview unavailable for %s", previous_day, exc_info=True)

    current_breadth = _overview_breadth(overview)
    current_amount = (overview.get("amount") or {}).get("total")
    rows = [_daily_row(as_of.isoformat(), current_breadth, current_amount)]
    previous = (previous_overview or {}).get("breadth") or {}
    previous_amount = ((previous_overview or {}).get("amount") or {}).get("total")
    previous_five = [item for item in history if item["date"] < as_of.isoformat()][:5]
    for item in previous_five:
        if item["date"] == previous_day and previous_overview:
            rows.append(_daily_row(item["date"], previous, previous_amount))
        else:
            rows.append(_daily_row(item["date"], item, item.get("amount")))
    if previous_five:
        pct_values = [item["up"] / item["total"] * 100 for item in previous_five if item["total"]]
        up_values = [item["up"] for item in previous_five if item["total"]]
        down_values = [item["down"] for item in previous_five if item["total"]]
        flat_values = [item["flat"] for item in previous_five if item["total"]]
        amounts = [item["amount"] for item in previous_five if item["amount"] is not None]
        active_days = sum(1 for item in previous_five if item["total"])
        avg_breadth = {
            "up": round(sum(up_values) / len(up_values), 1) if up_values else "—",
            "down": round(sum(down_values) / len(down_values), 1) if down_values else "—",
            "flat": round(sum(flat_values) / len(flat_values), 1) if flat_values else "—",
            "up_pct": sum(pct_values) / len(pct_values) if pct_values else None,
            "total": active_days,
        }
        avg_amount = sum(amounts) / len(amounts) if amounts else None
        rows.append(_daily_row(f"前5个交易日均值（{len(previous_five)}日）", avg_breadth, avg_amount))

    comparisons = []
    if previous_overview:
        before_up = _finite(previous.get("up_pct"))
        today_up = _finite(current_breadth.get("up_pct"))
        if before_up is not None and today_up is not None:
            comparisons.append(f"上涨占比较前一交易日{'提高' if today_up >= before_up else '回落'} {abs(today_up - before_up):.1f} 个百分点")
        before_amount = _finite(previous_amount)
        today_amount = _finite(current_amount)
        if before_amount is not None and today_amount is not None:
            change = today_amount - before_amount
            comparisons.append(f"全A成交额较前一交易日{'增加' if change >= 0 else '减少'} {_amount_yi(abs(change))} 亿元")
        before_score = _finite((previous_overview.get("emotion") or {}).get("score"))
        today_score = _finite((overview.get("emotion") or {}).get("score"))
        if before_score is not None and today_score is not None:
            comparisons.append(f"情绪评分 {today_score:.0f}，前一交易日 {before_score:.0f}")
    paragraph = "；".join(comparisons) + "。" if comparisons else "前一交易日总览缺失或字段不完整；表格只展示可核验的本地日线对照。"
    return {
        "title": title,
        "paragraphs": [paragraph],
        "column_titles": ["交易日", "上涨/下跌/平盘", "上涨占比", "全A成交额（亿元）"],
        "rows": rows,
        "note": "当日和前一交易日采用日期明确的市场总览；近5日均值由本地 kline_daily 按最近实际交易日聚合。成交额原单位为元，表内换算为亿元；历史仅聚合一次，不逐日重算总览。",
    }


def _intraday_section(repo, as_of: date, overview: dict) -> dict:
    periods, query_ok = _minute_periods(repo, as_of)
    complete_amount = bool(periods) and all(
        (item["bar_rows"] > 0 and item["amount_rows"] == item["bar_rows"] and item["amount"] is not None)
        for item in periods.values()
    ) and all(period in periods for period in _PERIODS)
    amount_total = sum(item["amount"] or 0 for item in periods.values()) if complete_amount else None
    rows = []
    for label in _PERIODS:
        item = periods.get(label)
        if not item:
            rows.append([label, "—", "—", "—", "—", "—", "0/60"])
            continue
        amount = item["amount"] if complete_amount else None
        share = amount / amount_total * 100 if amount is not None and amount_total else None
        rows.append([
            label,
            f"{item['up']} / {item['down']} / {item['flat']}",
            _pct(item["avg_change_ratio"]),
            f"{_amount_yi(amount)} 亿元",
            f"{share:.1f}%" if share is not None else "—",
            str(item["symbols"]),
            f"{item['minutes']}/60",
        ])
    paragraphs = []
    observed = sum(item["minutes"] for item in periods.values())
    if not query_ok or not periods:
        paragraphs.append(f"{as_of.isoformat()} 本地分钟聚合不可读，不能据此判断盘中宽度与成交节奏。")
    else:
        first = periods.get(_PERIODS[0], {})
        last = periods.get(_PERIODS[-1], {})
        first_total = sum(first.get(key, 0) for key in ("up", "down", "flat"))
        last_total = sum(last.get(key, 0) for key in ("up", "down", "flat"))
        if first_total and last_total:
            first_up = first.get("up", 0) / first_total * 100
            last_up = last.get("up", 0) / last_total * 100
            paragraphs.append(
                f"首段上涨家数占比 {first_up:.1f}%，尾段 {last_up:.1f}%；"
                f"本地四段共覆盖 {observed}/240 个预期分钟时间点。"
            )
        else:
            paragraphs.append(f"本地四段共覆盖 {observed}/240 个预期分钟时间点；时段宽度覆盖不足，不作盘中方向判断。")
        daily_amount = _finite((overview.get("amount") or {}).get("total")) if _date_text(overview.get("as_of")) == as_of.isoformat() else None
        if complete_amount and amount_total is not None and daily_amount not in (None, 0):
            paragraphs.append(
                f"四段分钟成交额合计 {_amount_yi(amount_total)} 亿元，约为本日日线成交额的 "
                f"{amount_total / daily_amount * 100:.1f}%；两者均按元求和，分钟成分覆盖可能不及日线。"
            )
    if not complete_amount:
        paragraphs.append("分钟成交额字段缺失或部分为空，表内成交额与份额留空；不以成交量换算或估算成交额。")
    return {
        "title": "盘中四时段成交与涨跌宽度",
        "paragraphs": paragraphs,
        "column_titles": ["本地分钟时段", "上涨/下跌/平盘", "个股区间等权涨跌", "分钟成交额（亿元）", "占四段分钟额", "有有效价格标的", "分钟覆盖"],
        "rows": rows,
        "note": f"只查 kline_minute 的 {as_of.isoformat()} 目标日分区；时间戳按北京时间墙钟划分为四个不重叠时段，表内覆盖显示实际观察的时间点数/预期60个，边界时间点可能导致分段计数不等于60。分钟 amount 合同单位为元且可能为空；份额以四段本地分钟 amount 合计为分母，不等同于日线总成交额占比。覆盖数是观察到的分钟时间点，不代表全市场成分完整。",
    }


def _limit_ladder_section(overview: dict, valid_today: bool, as_of: date) -> dict:
    title = "连板梯队、空间与封板率"
    if not valid_today:
        return {"title": title, "paragraphs": [f"缺少 {as_of.isoformat()} 的匹配总览，连板数据不展示。"],
                "column_titles": ["梯队", "家数", "成交额靠前代表股"], "rows": [],
                "note": "只使用日期与报告一致的市场总览。"}
    limits = overview.get("limit") or {}
    tiers = limits.get("tiers") or []
    rows = []
    for tier in sorted(tiers, key=lambda item: _finite(item.get("boards")) or 0, reverse=True):
        names = [str(stock.get("name") or stock.get("symbol") or "") for stock in tier.get("stocks") or []]
        rows.append([f"{tier.get('boards', '—')} 连板", str(tier.get("count", "—")), "、".join(names) or "—"])
    max_boards = limits.get("max_boards")
    seal_rate = _finite(limits.get("seal_rate"))
    seal_text = f"封板率 {seal_rate:.1f}%" if seal_rate is not None else "封板率不可用"
    paragraph = (
        f"最高连板空间 {max_boards if max_boards is not None else '—'} 板；"
        f"涨停 {limits.get('limit_up', '—')} 家、炸板 {limits.get('broken', '—')} 家、"
        f"跌停 {limits.get('limit_down', '—')} 家，{seal_text}。"
    )
    if limits.get("sealed_ready"):
        paragraph += "涨跌停计数已使用可用的五档封单修正。"
    else:
        paragraph += "计数按日线涨停/炸板信号统计，五档封单修正不可用。"
    if not rows:
        rows = [["无连板", "0", "—"]] if max_boards == 0 else []
    return {
        "title": title,
        "paragraphs": [paragraph],
        "column_titles": ["梯队", "家数", "成交额靠前代表股"],
        "rows": rows,
        "note": f"来自 {as_of.isoformat()} 市场总览的连板层级、涨停、炸板与封板率；代表股按总览提供的成交额排序，最多每层展示5只。",
    }


def build_market_sections(repo, as_of: date, overview: dict) -> list[dict]:
    """Build date-pinned market breadth, intraday and limit-up sections for the long image."""
    overview = overview if isinstance(overview, dict) else {}
    valid_today = _date_text(overview.get("as_of")) == as_of.isoformat()
    history = _daily_history(repo, as_of)
    return [
        _date_comparison_section(repo, as_of, overview, valid_today, history),
        _intraday_section(repo, as_of, overview),
        _limit_ladder_section(overview, valid_today, as_of),
    ]
