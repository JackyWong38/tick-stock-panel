"""Long-form, date-pinned market recap data assembly and interpretation."""
from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import sqlite3
from datetime import date, datetime, time, timedelta
from typing import Any

from tivelo_contracts.errors import TiveloError

from app.market_time import CN_TZ
from app.services import market_events, sector_rotation
from app.services.index_const import CORE_INDEX_NAMES, CORE_INDEX_SYMBOLS
from app.services.market_overview_builder import build_market_overview

logger = logging.getLogger(__name__)

_BROAD_ETF_WORDS = ("沪深300", "中证A500", "中证500", "中证1000", "中证2000", "上证50", "创业板", "科创50", "宽基")
_THEME_ETF_WORDS = (
    "半导体", "芯片", "人工智能", "算力", "机器人", "软件", "云计算", "通信", "数据", "传媒", "游戏",
    "证券", "银行", "军工", "医药", "医疗", "创新药", "新能源", "光伏", "储能", "电池", "汽车",
    "消费", "白酒", "煤炭", "有色", "黄金", "电力", "地产", "基建", "红利", "价值", "成长",
)
_JSON_START = re.compile(r"\{", re.MULTILINE)
_AI_INTERPRETATION_TITLES = {
    "今日核心结论", "市场宽度、情绪评分与近五日量能", "核心主线、相对偏弱题材与代表股",
    "连板梯队、空间与封板率", "盘中板块轮动时间轴", "多平台热股共识",
    "ETF 样本概览", "下一交易日走势研判与关键观察点",
}


def _finite(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _date_text(value: Any) -> str | None:
    if isinstance(value, (date, datetime)):
        return value.date().isoformat() if isinstance(value, datetime) else value.isoformat()
    if value is None:
        return None
    text = str(value)
    return text[:10] if len(text) >= 10 else text


def _pct(value: Any) -> str:
    number = _finite(value)
    return "—" if number is None else f"{number:+.2f}%"


def _rate_pct(value: Any) -> str:
    rate = _finite(value)
    return _pct(rate * 100) if rate is not None else "—"


def _amount_yi(value: Any) -> str:
    number = _finite(value)
    return "—" if number is None else f"{number / 100_000_000:.2f}"


def _number_text(value: Any, digits: int = 1) -> str:
    number = _finite(value)
    return "—" if number is None else f"{number:.{digits}f}"


def _query_ranked_daily(repo, table: str, symbols: tuple[str, ...] | list[str], as_of: date) -> list[tuple]:
    """Read only target-day rows and earlier bars for comparison; never relabel a stale close."""
    if not symbols:
        return []
    placeholders = ", ".join("?" for _ in symbols)
    sql = f"""
        WITH ranked AS (
            SELECT symbol, date, close, amount, volume, open, high, low,
                   row_number() OVER (PARTITION BY symbol ORDER BY date DESC) AS rn
            FROM {table}
            WHERE symbol IN ({placeholders}) AND date <= ?
        )
        SELECT symbol, date, close, amount, volume, rn, open, high, low
        FROM ranked
        WHERE rn <= 6
        ORDER BY symbol, rn
    """
    try:
        return list(repo.execute_all(sql, [*symbols, as_of]))
    except Exception:  # noqa: BLE001
        logger.debug("market recap could not read %s for %s", table, as_of, exc_info=True)
        return []


def _exact_ranked_rows(rows: list[tuple], as_of: date) -> dict[str, list[tuple]]:
    grouped: dict[str, list[tuple]] = {}
    for row in rows:
        symbol = str(row[0])
        grouped.setdefault(symbol, []).append(row)
    return {
        symbol: bars
        for symbol, bars in grouped.items()
        if bars and _date_text(bars[0][1]) == as_of.isoformat()
    }


def _read_indices(repo, as_of: date) -> list[dict]:
    bars_by_symbol = _exact_ranked_rows(_query_ranked_daily(repo, "kline_index_daily", CORE_INDEX_SYMBOLS, as_of), as_of)
    result = []
    for symbol in CORE_INDEX_SYMBOLS:
        bars = bars_by_symbol.get(symbol)
        if not bars:
            continue
        latest = bars[0]
        close = _finite(latest[2])
        previous = _finite(bars[1][2]) if len(bars) > 1 else None
        change = (close / previous - 1) * 100 if close is not None and previous not in (None, 0) else None
        prior_highs = [_finite(bar[7]) for bar in bars[1:] if len(bar) > 8]
        prior_lows = [_finite(bar[8]) for bar in bars[1:] if len(bar) > 8]
        prior_amounts = [_finite(bar[3]) for bar in bars[1:]]
        amount = _finite(latest[3])
        result.append({
            "symbol": symbol,
            "name": CORE_INDEX_NAMES.get(symbol, symbol),
            "close": close,
            "open": _finite(latest[6]) if len(latest) > 8 else None,
            "high": _finite(latest[7]) if len(latest) > 8 else None,
            "low": _finite(latest[8]) if len(latest) > 8 else None,
            "previous": previous,
            "prior_high": max(prior_highs) if len(prior_highs) == 5 and all(prior_highs) else None,
            "prior_low": min(prior_lows) if len(prior_lows) == 5 and all(prior_lows) else None,
            "amount": amount,
            "amount_ratio": amount * 5 / sum(prior_amounts)
            if amount is not None and len(prior_amounts) == 5 and all(prior_amounts) else None,
            "change_pct": change,
        })
    return result


def _instrument_names(repo) -> dict[str, str]:
    try:
        frame = repo.get_etf_instruments()
        if frame is None or frame.is_empty():
            return {}
        return {
            str(row["symbol"]): str(row.get("name") or row["symbol"])
            for row in frame.select("symbol", "name").iter_rows(named=True)
        }
    except Exception:  # noqa: BLE001
        logger.debug("ETF instrument names unavailable for market recap", exc_info=True)
        return {}


def _etf_bucket(name: str) -> str:
    if any(word in name for word in _BROAD_ETF_WORDS):
        return "宽基"
    if any(word in name for word in _THEME_ETF_WORDS):
        return "行业/主题"
    return "其他"


def _etf_values(
    bars_by_symbol: dict[str, list[tuple]], names: dict[str, str],
    source: str, buckets: dict[str, str] | None = None,
) -> list[dict]:
    result = []
    for symbol, bars in bars_by_symbol.items():
        latest = bars[0]
        close = _finite(latest[2])
        previous = _finite(bars[1][2]) if len(bars) > 1 else None
        change = (close / previous - 1) * 100 if close is not None and previous not in (None, 0) else None
        prior_amounts = [_finite(bar[3]) for bar in bars[1:6]]
        prior_amounts = [amount for amount in prior_amounts if amount is not None and amount > 0]
        avg_prior_amount = sum(prior_amounts) / 5 if len(prior_amounts) == 5 else None
        amount = _finite(latest[3])
        result.append({
            "symbol": symbol,
            "name": names.get(symbol, symbol),
            "bucket": (buckets or {}).get(symbol) or _etf_bucket(names.get(symbol, symbol)),
            "source": source,
            "close": close,
            "change_pct": change,
            "amount": amount,
            "amount_vs_5d": amount / avg_prior_amount if amount is not None and avg_prior_amount else None,
        })
    result.sort(key=lambda item: item["change_pct"] if item["change_pct"] is not None else float("-inf"), reverse=True)
    return result


def _overview_is_current(overview: dict, as_of: date) -> bool:
    return _date_text(overview.get("as_of")) == as_of.isoformat()


def _sector_rows(overview: dict) -> list[list[str]]:
    rows: list[list[str]] = []
    for label, key in (("概念", "concept_rank"), ("行业", "industry_rank")):
        rank = overview.get(key) or {}
        for direction, field in (("领涨", "leading"), ("相对偏弱", "lagging")):
            groups = [
                item for item in (rank.get(field) or [])
                if (name := str(item.get("name") or "").strip()) and not name.isdecimal()
            ]
            for item in groups[:3]:
                leader = item.get("leader") or {}
                rows.append([
                    f"{label}{direction}",
                    str(item.get("name") or "—"),
                    _rate_pct(item.get("avg_pct")),
                    str(item.get("count") if item.get("count") is not None else "—"),
                    str(leader.get("name") or "—"),
                    _rate_pct(leader.get("change_pct")),
                ])
    return rows


def _overview_summary(overview: dict, indices: list[dict], as_of: date) -> str:
    breadth = overview.get("breadth") or {}
    amount = overview.get("amount") or {}
    emotion = overview.get("emotion") or {}
    usable = _finite(breadth.get("total")) or 0
    if not usable and not indices:
        return f"{as_of.isoformat()} 指定交易日的市场日线数据不完整，报告仅列出可核验的数据项。"
    index_text = "、".join(f"{item['name']}{_pct(item['change_pct'])}" for item in indices) or "指数数据缺失"
    breadth_text = f"上涨 {breadth.get('up', 0)} 家、下跌 {breadth.get('down', 0)} 家" if usable else "全A广度数据缺失"
    score = emotion.get("score")
    label = emotion.get("label")
    emotion_text = f"情绪 {score}（{label}）" if usable and score is not None and label else "情绪数据缺失"
    total_amount = _finite(amount.get("total"))
    amount_text = f"两市成交额 {_amount_yi(total_amount)} 亿元" if usable and total_amount is not None else "两市成交额数据缺失"
    return f"{as_of.isoformat()}：{index_text}；{breadth_text}；{emotion_text}；{amount_text}。"


def _count(value: Any) -> str:
    number = _finite(value)
    return f"{int(number):,}" if number is not None else "—"


def _leading_themes(overview: dict, key: str) -> list[dict]:
    return [
        row for row in (overview.get(key) or {}).get("leading", [])
        if (name := str(row.get("name") or "").strip()) and not name.isdecimal()
    ]


def _top_sections(overview: dict, indices: list[dict], etfs: list[dict], as_of: date) -> list[dict]:
    breadth = overview.get("breadth") or {}
    limits = overview.get("limit") or {}
    amount = _finite((overview.get("amount") or {}).get("total"))
    emotion = overview.get("emotion") or {}
    stock_turnover = overview.get("turnover_leaders") or []
    themes = _leading_themes(overview, "concept_rank")[:3]
    stock_total = sum(_finite(row.get("amount")) or 0 for row in stock_turnover)
    conclusion = []
    if breadth.get("total"):
        conclusion.append(
            f"市场广度｜{_count(breadth.get('total'))} 只纳入统计，{_count(breadth.get('up'))} 涨、"
            f"{_count(breadth.get('down'))} 跌、{_count(breadth.get('flat'))} 平。"
            f"情绪 {emotion.get('score', '—')} 分（{emotion.get('label', '—')}）。"
        )
    if amount is not None and amount > 0:
        concentration = f"成交额前 {len(stock_turnover)} 只合计占 {_number_text(stock_total / amount * 100, 2)}%。" if stock_turnover else ""
        conclusion.append(f"量能结构｜两市合计成交 {_amount_yi(amount)} 亿元。{concentration}")
    if limits.get("limit_up") is not None:
        conclusion.append(
            f"短线接力｜涨停 {_count(limits.get('limit_up'))} 只，炸板 {_count(limits.get('broken'))} 只，"
            f"跌停 {_count(limits.get('limit_down'))} 只，最高 {_count(limits.get('max_boards'))} 板。"
        )
    if themes or etfs:
        detail = "、".join(f"{row['name']}（{_rate_pct(row.get('avg_pct'))}）" for row in themes)
        etf = next((row for row in etfs if row.get("change_pct") is not None), None)
        if etf:
            detail = "。".join(part for part in (f"概念靠前方向为{detail}" if detail else "",
                                                f"ETF样本涨幅居前的是{etf['name']}（{_pct(etf['change_pct'])}）") if part)
        elif detail:
            detail = f"概念靠前方向为{detail}"
        conclusion.append(f"主线与风格｜{detail}。")

    index_rows = []
    for index in indices:
        high, low, previous = index.get("high"), index.get("low"), index.get("previous")
        amplitude = (high - low) / previous * 100 if high is not None and low is not None and previous else None
        index_rows.append([
            index["name"], " / ".join(_number_text(index.get(field), 2) for field in ("open", "high", "low", "close")),
            _pct(index.get("change_pct")), f"{amplitude:.2f}%" if amplitude is not None else "—",
            _amount_yi(index.get("amount")),
            f"{index['amount_ratio']:.2f}x" if index.get("amount_ratio") is not None else "—",
        ])
    traded_rows = [
        [f"{row.get('name') or ''}（{row.get('symbol') or '—'}）", _amount_yi(row.get("amount")),
         _number_text(row.get("close"), 2), _rate_pct(row.get("change_pct"))]
        for row in stock_turnover
    ]
    return [
        {
            "title": "今日核心结论",
            "paragraphs": conclusion or ["当日关键全市场数据覆盖不足，具体缺项见各节。"],
            "note": f"数据基准为 {as_of.isoformat()} 收盘。指数、全A、题材和代表 ETF 口径分别标注。",
        },
        {
            "title": "主要指数收盘与量价对照",
            "column_titles": ["指数", "开 / 高 / 低 / 收", "收盘涨跌", "盘中振幅", "成交额（亿元）", "相对近5日"],
            "rows": index_rows,
            "note": f"来源：{as_of.isoformat()} 指数日线。相对近5日指当日成交额与此前五个有效日均值相比，排除本日。",
        },
        {
            "title": "高成交个股与全A成交结构",
            "paragraphs": [f"全A总成交额为 {_amount_yi(amount)} 亿元，表中个股按当日成交额排序。"] if amount is not None else [],
            "column_titles": ["成交额靠前个股", "成交额（亿元）", "收盘价", "涨跌幅"],
            "rows": traded_rows,
            "note": f"来源：{as_of.isoformat()} 全A日线和市场总览。成交额不用于推算资金净流向。",
        },
    ]


def _breadth_section(overview: dict, as_of: date) -> dict:
    breadth = overview.get("breadth") or {}
    trend = overview.get("trend") or {}
    distribution = overview.get("distribution") or []
    rows = [
        [row["label"], _count(row.get("count")), f"{_number_text(row.get('pct'), 2)}%"]
        for row in distribution if _finite(row.get("pct")) is not None
    ] if breadth.get("total") else []
    paragraphs = []
    if rows:
        paragraphs.append(
            f"中位涨跌幅 {_rate_pct(breadth.get('median_pct'))}，平均涨跌幅 {_rate_pct(breadth.get('avg_pct'))}。"
            f"涨幅至少 3% 的样本 {_count(breadth.get('strong_up'))} 只，跌幅至少 3% 的样本 {_count(breadth.get('strong_down'))} 只。"
        )
        paragraphs.append(
            f"站在 20 日均线上的样本 {_count(trend.get('above_ma20'))} 只，"
            f"站在 60 日均线上的样本 {_count(trend.get('above_ma60'))} 只，"
            f"日线新高 {_count(trend.get('new_high'))} 只、新低 {_count(trend.get('new_low'))} 只。"
        )
    return {
        "title": "全A涨跌分布与趋势扩散",
        "paragraphs": paragraphs,
        "column_titles": ["涨跌区间", "家数", "样本占比"],
        "rows": rows,
        "note": f"来源：{as_of.isoformat()} 市场总览的有效股票样本和日线技术指标。",
    }


def _headlines_section(repo, as_of: date) -> dict:
    try:
        headlines = market_events.recap_headlines(repo.store.data_dir, as_of)
    except (AttributeError, OSError, sqlite3.Error):
        headlines = []
    return {
        "title": "盘中快讯时间轴",
        "paragraphs": ["按连续竞价时段从已归档的新浪、同花顺快讯中选取，优先展示附带 A 股标的的消息。"],
        "column_titles": ["北京时间", "归档来源", "快讯标题"],
        "rows": [[row["published"][11:16], market_events.SOURCE_NAMES[row["source"]], row["title"][:82]]
                 for row in headlines],
        "note": f"来源：{as_of.isoformat()} 事件与消息库。新闻时间代表公开发布时间，板块走势与消息的因果关系仍需核验。",
        "ai_context": False,
    }


def _rotation_section(repo, overview: dict, as_of: date) -> dict:
    names = [str(item["name"]) for item in _leading_themes(overview, "concept_rank")[:12]]
    result = {}
    if names:
        try:
            result = sector_rotation.build_sector_rotation(
                repo, kind="concept", bucket_minutes=15, series_names=names, as_of=as_of,
            )
        except Exception:  # noqa: BLE001 -- independent minute subsection
            logger.debug("long recap rotation series unavailable for %s", as_of, exc_info=True)
    data = (result.get("series") or {}) if _date_text(result.get("date")) == as_of.isoformat() else {}
    market_by_time = {row["time"]: _finite(row.get("market_pct")) for row in result.get("timeline", [])}
    rows = []
    prior_leader = None
    series = list(zip(data.get("sectors") or [], data.get("matrix") or [], strict=False))
    for index, window in enumerate(data.get("buckets") or []):
        if not ("09:30" <= window <= "11:30" or "13:00" <= window <= "15:00"):
            continue
        ranked = sorted(
            ((name, pct) for name, values in series if index < len(values) and (pct := _finite(values[index])) is not None),
            key=lambda entry: entry[1],
            reverse=True,
        )
        if len(ranked) < 2:
            continue
        name, ratio = ranked[0]
        relative = market_by_time.get(window)
        rows.append([
            window, name, _rate_pct(ratio),
            f"{(ratio - relative) * 100:+.2f}" if relative is not None else "—",
            f"{ranked[1][0]} {_rate_pct(ranked[1][1])}",
            f"由{prior_leader}切换" if prior_leader and name != prior_leader else ("延续领先" if prior_leader else "首段"),
        ])
        prior_leader = name
    basis = {"mixed": "部分标的以前收为基准，缺前收时以开盘后首根分钟收价为基准",
             "first_close": "各标的以首根分钟收价为基准",
             "prev_close": "各标的以各自前收为基准"}.get(result.get("basis"), "分钟基准未核验")
    paragraphs = (
        [f"按当日收盘领涨概念选取 {len(series)} 个样本，回看各时段样本领先方向。"]
        if rows else ["所选日期缺少可核对的分钟行情或板块成分，暂未计算板块轮动。"]
    )
    return {
        "title": "盘中板块轮动时间轴",
        "paragraphs": paragraphs,
        "column_titles": ["时段起点", "样本领先题材", "等权涨幅", "相对市场（百分点）", "次强题材", "领先变化"],
        "rows": rows,
        "note": f"来源：{as_of.isoformat()} 分钟K及概念成分。每个十五分钟桶按成分股等权汇总，{basis}。",
    }


def _following_session(as_of: date) -> date | None:
    """Only date the outlook if the installed exchange calendar covers the session."""
    from tivelo_market_cn.calendar import CNCalendar
    from tivelo_market_cn.presets import compile_calendar, installed_calendar_presets

    first = as_of + timedelta(days=1)
    last = min(first + timedelta(days=14), date(first.year, 12, 31))
    known_at = datetime.combine(as_of, time(15), tzinfo=CN_TZ)
    for preset in installed_calendar_presets():
        try:
            version = compile_calendar(preset, venue_id="XSHG", start=first, end=last)
            days = CNCalendar(version).trading_days(first, last, as_of=known_at)
            if days:
                return days[0].trading_date
        except TiveloError:
            continue
    return None


def _outlook_sections(overview: dict, indices: list[dict], etfs: list[dict], as_of: date) -> list[dict]:
    breadth = overview.get("breadth") or {}
    limits = overview.get("limit") or {}
    trend = overview.get("trend") or {}
    amount = (overview.get("amount") or {}).get("total")
    emotion = overview.get("emotion") or {}
    shanghai = next((row for row in indices if row["symbol"] == "000001.SH"), {})
    first_theme = next(iter(_leading_themes(overview, "concept_rank")), {})
    active_etf = next((row for row in etfs if row.get("change_pct") is not None), None)
    next_day = _following_session(as_of)
    price_rows = []
    for label, key, meaning in (
        ("当日高点", "high", "观察再试日内高点时，成交与上涨家数是否同步扩大"),
        ("当日收盘", "close", "核对开盘后相对收盘点位的强弱，结合开盘缺口观察"),
        ("当日低点", "low", "回到当日低点附近时，核对下跌家数与跌停数是否扩散"),
        ("此前5日高点", "prior_high", "用于核对突破前期区间时是否获得宽基与量能确认"),
        ("此前5日低点", "prior_low", "用于比较指数回撤是否扩展到此前区间下沿"),
    ):
        level = _finite(shanghai.get(key))
        if level is not None:
            price_rows.append([label, _number_text(level, 2), meaning])

    score = _finite(emotion.get("score"))
    score_baseline = f"{score:.0f} 分（{emotion.get('label') or '未标注'}）" if score is not None else "—（评分缺失）"
    watch = [
        ["市场广度", f"{_count(breadth.get('up'))} 涨 / {_count(breadth.get('down'))} 跌",
         "若由涨多跌少转为跌多涨少，核对情绪与宽基走势是否同时下行"],
        ["情绪评分", score_baseline,
         "对照次日评分、上涨占比和封板质量；若评分回升但宽度或封板质量转弱，视为信号背离，不据此确认情绪修复"],
        ["全天成交额", f"{_amount_yi(amount)} 亿元", "仅与下一交易日同口径全天成交额比较，盘中使用同一时间段量能"],
        ["短线空间", f"最高 {_count(limits.get('max_boards'))} 板 / {_count(limits.get('limit_down'))} 跌停",
         "核对最高梯队是否扩展，以及跌停数和炸板数是否同步上升"],
        ["封板质量", f"{_number_text(limits.get('seal_rate'), 2)}%（当日）" if _finite(limits.get("seal_rate")) is not None else "—",
         "相对本日封板率转弱时，同步核对涨停及炸板分母变化"],
        ["中期趋势扩散", f"20日线上 {_count(trend.get('above_ma20'))} 只",
         "观察指数走高时，上穿或站稳中期均线的样本是否增加"],
    ]
    if first_theme:
        leader = first_theme.get("leader") or {}
        leader_symbol = str(leader.get("symbol") or "").strip()
        leader_name = str(leader.get("name") or leader_symbol or "代表股未提供").strip()
        if leader_symbol and leader_name != leader_symbol:
            leader_name = f"{leader_name}（{leader_symbol}）"
        watch.append([
            "领涨题材承接",
            f"{first_theme['name']} 均值 {_rate_pct(first_theme.get('avg_pct'))}；代表股 {leader_name} "
            f"{_rate_pct(leader.get('change_pct'))}；全A均值 {_rate_pct(breadth.get('avg_pct'))}",
            "比较次日题材均值与全A均值；题材相对走强且代表股同向，才记为延续观察。若题材转负或落后全A、代表股同步转弱，则承接未获确认",
        ])

    tiers = limits.get("tiers") or []
    max_boards = _finite(limits.get("max_boards"))
    top_tier = next(
        (item for item in tiers if max_boards is not None and _finite(item.get("boards")) == max_boards),
        None,
    )
    if top_tier is None and max_boards is None and tiers:
        top_tier = max(tiers, key=lambda item: _finite(item.get("boards")) or 0)
    top_stock = None
    if top_tier:
        stocks = [item for item in (top_tier.get("stocks") or []) if isinstance(item, dict)]
        top_stock = max(stocks, key=lambda item: _finite(item.get("amount")) or 0, default=None)
    if max_boards is None:
        board_baseline = "—（最高板数缺失）"
    elif max_boards == 0:
        board_baseline = "无连板"
    else:
        board_text = _count(max_boards)
        if top_stock:
            stock_symbol = str(top_stock.get("symbol") or "").strip()
            stock_name = str(top_stock.get("name") or stock_symbol or "代表股未提供").strip()
            if stock_symbol and stock_name != stock_symbol:
                stock_name = f"{stock_name}（{stock_symbol}）"
            board_baseline = f"{board_text} 板；成交额靠前代表股 {stock_name}"
        else:
            board_baseline = f"{board_text} 板；最高梯队代表股未提供"
    watch.append([
        "最高连板代表",
        board_baseline,
        "若该梯队代表股继续封板且最高板数不降，记录空间延续；若代表股断板或炸板，或跌停与炸板数同步增加，视为空间走弱",
    ])
    if active_etf:
        watch.append(["ETF风格确认", f"{active_etf['name']} {_pct(active_etf.get('change_pct'))}",
                      "同时观察代表宽基与主题ETF的涨跌和成交额变化"])

    return [
        {
            "title": "下一交易日指数观察位",
            "paragraphs": ["以下点位来自已发生的指数日线，作为盘中验证的基准。"],
            "column_titles": ["上证参考位置", "点位", "核验动作"],
            "rows": price_rows,
            "note": (
                f"基准日 {as_of.isoformat()}。上交所下一交易日 {next_day.isoformat()}。"
                if next_day else f"基准日 {as_of.isoformat()}。下一交易日日期以交易所日历为准。"
            ),
        },
        {
            "title": "下一交易日走势研判与关键观察点",
            "paragraphs": [
                "情景一｜指数延续强势、量能同向且涨多跌少时，观察活跃度是否由最强方向扩散到更多板块。",
                "情景二｜指数维持但成交活跃度趋弱时，重点核对领涨题材、宽基和高标能否相互确认。",
                "情景三｜指数回落伴随跌停或炸板增多时，检查市场广度是否转弱，再判断分化是否扩大。",
            ],
            "column_titles": ["观察维度", "本日量化基准", "下一交易日核对"],
            "rows": watch,
            "note": f"基准日：{as_of.isoformat()}。情景以实际发生的量价、广度和梯队变化为准。",
        },
    ]


def _report_prompt(as_of: date, summary: str, metrics: list[dict], sections: list[dict]) -> str:
    payload = {
        "as_of": as_of.isoformat(),
        "summary": summary,
        "metrics": metrics,
        "sections": [
            {"title": item["title"], "需要补充解读": item["title"] in _AI_INTERPRETATION_TITLES,
             "baseline": item.get("paragraphs", []),
             "note": item.get("note", ""), "columns": item.get("column_titles", []),
             "rows": item.get("rows", [])[:10]}
            for item in sections if item.get("ai_context", True)
        ],
    }
    return (
        "请基于下列盘后证据，为市场复盘长图撰写详细且可核验的解释。"
        "只输出 JSON 对象：{\"summary\": 字符串, \"sections\": [{\"title\": 原样标题, \"paragraphs\": [字符串]}]}。"
        "只给标记了需要补充解读的标题各写一段，长度四十到一百二十字。优先分析今昨差异、市场宽度和量能背离、主线承接及宽基与主题ETF的分化。"
        "已有基准表格与文字会原样输出，不要重复数字、标题或缺失字段。只解释给定证据，正文不要使用阿拉伯数字。"
        "资金部分分别解释融资、成交和ETF份额的含义，只使用有实际数据的维度。"
        "下一交易日写有明确验证条件的情景，不预测确定方向，不建议买卖、仓位或操作。"
        "不要使用 Markdown 代码围栏，不要补写输入之外的标题、新闻、净流向或未核验市场。\n\n"
        f"数据：{json.dumps(payload, ensure_ascii=False, separators=(',', ':'))}"
    )


def _parse_ai_report(raw: str, sections: list[dict], fallback_summary: str) -> tuple[str, list[dict]] | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    match = _JSON_START.search(raw)
    if not match:
        return None
    try:
        parsed, _ = json.JSONDecoder().raw_decode(raw[match.start():])
    except json.JSONDecodeError:
        return None
    if not isinstance(parsed, dict):
        return None
    generated = parsed.get("sections")
    if not isinstance(generated, list):
        return None
    titles = {section["title"] for section in sections if section["title"] in _AI_INTERPRETATION_TITLES}
    texts: dict[str, list[str]] = {}
    for item in generated:
        if not isinstance(item, dict) or not isinstance(item.get("title"), str) or item["title"] not in titles:
            continue
        paragraphs = item.get("paragraphs")
        if isinstance(paragraphs, list):
            valid = [
                paragraph.strip() for paragraph in paragraphs
                if isinstance(paragraph, str) and 0 < len(paragraph.strip()) <= 240 and not re.search(r"\d", paragraph)
            ]
            if valid:
                texts.setdefault(item["title"], valid[:1])
    model_summary = parsed.get("summary")
    if not isinstance(model_summary, str) or not model_summary.strip() or len(model_summary) > 300 or re.search(r"\d", model_summary):
        model_summary = ""
    if not texts and not model_summary:
        return None
    return model_summary.strip() or fallback_summary, [
        {**section, "paragraphs": [*section.get("paragraphs", []), *texts.get(section["title"], [])]}
        for section in sections
    ]


def _collect_report(repo, target: date, depth_service, archived: dict | None) -> tuple[str, list[dict], list[dict]]:
    from app.services.market_recap_long_etf import build_etf_review
    from app.services.market_recap_long_funds import build_funds_sections
    from app.services.market_recap_long_hot import build_hot_section
    from app.services.market_recap_long_tape import build_market_sections

    overview = build_market_overview(repo, quote_service=None, depth_service=depth_service, as_of=target)
    if not _overview_is_current(overview, target):
        logger.warning("market overview date mismatch: requested=%s actual=%s", target, overview.get("as_of"))
        overview = {"as_of": target.isoformat()}

    indices = _read_indices(repo, target)
    etfs, etf_sections = build_etf_review(repo, target)
    summary = _overview_summary(overview, indices, target)
    sections = [
        *_top_sections(overview, indices, etfs, target),
        *build_market_sections(repo, target, overview),
        _breadth_section(overview, target),
        {
            "title": "核心主线、相对偏弱题材与代表股",
            "column_titles": ["类别", "板块", "平均涨跌幅", "成分数", "代表股", "代表股涨跌幅"],
            "rows": _sector_rows(overview),
            "note": f"来源：{target.isoformat()} 市场总览的已配置行业、概念成分与同日涨跌幅。",
        },
        _rotation_section(repo, overview, target),
        _headlines_section(repo, target),
        build_hot_section(repo, target, archived),
        *etf_sections,
        *build_funds_sections(repo, target),
        *_outlook_sections(overview, indices, etfs, target),
    ]

    breadth = overview.get("breadth") or {}
    emotion = overview.get("emotion") or {}
    amount = overview.get("amount") or {}
    best_etf = etfs[0] if etfs else None
    valid_market_day = (_finite(breadth.get("total")) or 0) > 0
    if not valid_market_day and not indices:
        raise ValueError("所选日期没有可用的当日市场日线，请选择已同步的交易日")
    shanghai = next((index for index in indices if index["symbol"] == "000001.SH"), {})
    shanghai_change = _finite(shanghai.get("change_pct"))
    limits = overview.get("limit") or {}
    metrics = [
        {"label": "上证指数收盘", "value": _number_text(shanghai.get("close"), 2),
         "detail": _pct(shanghai_change), "tone": "up" if (shanghai_change or 0) > 0 else "down" if (shanghai_change or 0) < 0 else "neutral"},
        {"label": "两市成交额", "value": f"{_amount_yi(amount.get('total'))} 亿元" if valid_market_day and _finite(amount.get("total")) is not None else "—",
         "detail": f"{breadth.get('up', '—')} 涨 / {breadth.get('down', '—')} 跌 · 上涨占比 {_number_text(breadth.get('up_pct'))}%"
         if valid_market_day else "全A广度不可用", "tone": "neutral"},
        {"label": "市场情绪", "value": f"{emotion.get('score', '—')} · {emotion.get('label', '—')}" if valid_market_day else "—",
         "detail": f"{limits.get('limit_up', '—')} 涨停 / {limits.get('limit_down', '—')} 跌停", "tone": "neutral"},
        {"label": "ETF 当日领涨", "value": f"{best_etf['name']} {_pct(best_etf['change_pct'])}" if best_etf and best_etf.get("change_pct") is not None else "—",
         "detail": best_etf["source"] if best_etf else f"{target.isoformat()} ETF 收盘数据缺失",
         "tone": "up" if best_etf and (_finite(best_etf.get("change_pct")) or 0) > 0 else "neutral"},
    ]
    return summary, metrics, sections


async def build_report(repo, as_of: date, depth_service=None, *, archived: dict | None = None) -> dict:
    """Build a static long-form recap from the caller-selected Shanghai trading date."""
    target = as_of
    summary, metrics, sections = await asyncio.to_thread(_collect_report, repo, target, depth_service, archived)
    try:
        from app.services.ai_provider import generate_ai_text

        raw = await generate_ai_text(
            [
                {"role": "system", "content": "你是客观的 A 股盘后研究员。仅解读提供的本地数据，不提供投资建议。"},
                {"role": "user", "content": _report_prompt(target, summary, metrics, sections)},
            ],
            temperature=0.25,
            max_tokens=None,
        )
        generated = _parse_ai_report(raw, sections, summary)
        if generated is None:
            raise ValueError("AI 输出不是符合数据边界的报告 JSON")
        summary, sections = generated
        ai_status = "generated"
    except Exception as exc:  # noqa: BLE001
        logger.warning("long market recap AI unavailable for %s: %s", target, type(exc).__name__)
        ai_status = "unavailable"

    return {
        "as_of": target.isoformat(),
        "summary": summary,
        "ai_status": ai_status,
        "metrics": metrics,
        "sections": sections,
    }
