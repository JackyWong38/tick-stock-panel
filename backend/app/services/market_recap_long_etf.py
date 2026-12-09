"""Representative ETF sample data and long-form recap sections."""
from __future__ import annotations

import logging
import math
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from typing import Any

import polars as pl

from app.services import market_catalog

logger = logging.getLogger(__name__)

# Fixed representative coverage keeps source requests and the report bounded.
_ETF_SAMPLE = (
    ("510050.SH", "上证50ETF", "宽基"),
    ("510300.SH", "沪深300ETF", "宽基"),
    ("510500.SH", "中证500ETF", "宽基"),
    ("512100.SH", "中证1000ETF", "宽基"),
    ("563880.SH", "A500ETF", "宽基"),
    ("588000.SH", "科创50ETF", "宽基"),
    ("159915.SZ", "创业板ETF", "宽基"),
    ("159819.SZ", "人工智能ETF", "行业/主题"),
    ("159995.SZ", "芯片ETF", "行业/主题"),
    ("562500.SH", "机器人ETF", "行业/主题"),
    ("512660.SH", "军工ETF", "行业/主题"),
    ("512010.SH", "医药ETF", "行业/主题"),
    ("159516.SZ", "半导体设备ETF", "行业/主题"),
    ("159928.SZ", "消费ETF", "行业/主题"),
    ("512690.SH", "酒ETF", "行业/主题"),
    ("563230.SH", "卫星ETF", "行业/主题"),
    ("515790.SH", "光伏ETF", "行业/主题"),
    ("512400.SH", "有色金属ETF", "行业/主题"),
    ("512800.SH", "银行ETF", "行业/主题"),
    ("516160.SH", "新能源ETF", "行业/主题"),
)
_SAMPLE_BY_SYMBOL = {symbol: (name, bucket) for symbol, name, bucket in _ETF_SAMPLE}
_WIDE_COUNT = sum(bucket == "宽基" for _, _, bucket in _ETF_SAMPLE)
_THEME_COUNT = sum(bucket == "行业/主题" for _, _, bucket in _ETF_SAMPLE)
_LOOKBACK_DAYS = 75
_AMOUNT_WINDOW_BARS = 20
_MAX_SOURCE_WORKERS = 4


def _finite(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _amount_yi(value: Any) -> str:
    number = _finite(value)
    return "—" if number is None else f"{number / 100_000_000:.2f}"


def _number(value: Any, digits: int = 2) -> str:
    number = _finite(value)
    return "—" if number is None else f"{number:.{digits}f}"


def _pct(value: Any) -> str:
    number = _finite(value)
    return "—" if number is None else f"{number:+.2f}%"


def _query_local_bars(repo, symbols: list[str], as_of: date) -> list[tuple]:
    """Read only selected ETF symbols and the latest 21 rows at or before as_of."""
    if not symbols:
        return []
    placeholders = ", ".join("?" for _ in symbols)
    sql = f"""
        WITH ranked AS (
            SELECT symbol, date, close, amount, volume,
                   row_number() OVER (PARTITION BY symbol ORDER BY date DESC) AS rn
            FROM kline_etf_daily
            WHERE symbol IN ({placeholders}) AND date <= ?
        )
        SELECT symbol, date, close, amount, volume, rn
        FROM ranked
        WHERE rn <= 21
        ORDER BY symbol, rn
    """
    try:
        rows = list(repo.execute_all(sql, [*symbols, as_of]))
        if not rows:
            # Older stores may hold ETF daily bars in the index table.
            sql = sql.replace("kline_etf_daily", "kline_index_daily")
            rows = list(repo.execute_all(sql, [*symbols, as_of]))
        return rows
    except Exception:  # noqa: BLE001
        logger.debug("local ETF sample bars unavailable for %s", as_of, exc_info=True)
        return []


def _read_source_bars(symbol: str, as_of: date) -> list[tuple]:
    try:
        frame = market_catalog.read_daily(
            symbol, as_of - timedelta(days=_LOOKBACK_DAYS), as_of, "etf"
        )
        required = {"symbol", "date", "close", "amount"}
        if frame is None or frame.is_empty() or not required.issubset(frame.columns):
            return []
        return (
            frame.filter(pl.col("date") <= as_of)
            .sort("date", descending=True)
            .head(_AMOUNT_WINDOW_BARS + 1)
            .select("symbol", "date", "close", "amount")
            .rows()
        )
    except Exception:  # noqa: BLE001
        logger.debug("source ETF sample bars unavailable for %s", symbol, exc_info=True)
        return []


def _amount_comparison(bars: list[tuple]) -> tuple[float | None, int]:
    """Compare target-day amount with up to 20 preceding valid daily amounts."""
    if not bars:
        return None, 0
    current = _finite(bars[0][3])
    prior = [_finite(bar[3]) for bar in bars[1:_AMOUNT_WINDOW_BARS + 1]]
    prior = [amount for amount in prior if amount is not None and amount > 0]
    if current is None or current <= 0 or not prior:
        return None, len(prior)
    return current / (sum(prior) / len(prior)), len(prior)


def _average_change(etfs: list[dict]) -> float | None:
    changes = [item["change_pct"] for item in etfs if item.get("change_pct") is not None]
    return sum(changes) / len(changes) if changes else None


def _has_close_pair(bars: list[tuple]) -> bool:
    if len(bars) < 2:
        return False
    close = _finite(bars[0][2])
    previous = _finite(bars[1][2])
    return close is not None and previous not in (None, 0)


def _bucket_summary(etfs: list[dict], bucket: str, declared_count: int) -> list[str]:
    rows = [item for item in etfs if item["bucket"] == bucket]
    valid = [item for item in rows if item.get("change_pct") is not None]
    up = sum(item["change_pct"] > 0 for item in valid)
    down = sum(item["change_pct"] < 0 for item in valid)
    return [
        bucket,
        f"{len(valid)}/{declared_count}",
        str(up),
        str(down),
        _pct(_average_change(valid)),
    ]


def _table_rows(etfs: list[dict]) -> list[list[str]]:
    rows = []
    for item in etfs:
        window_days = item.get("amount_window_days", 0)
        ratio = item.get("amount_vs_window")
        ratio_text = f"{ratio:.2f}x（{window_days}日）" if ratio is not None else "—"
        rows.append([
            f"{item['name']}（{item['symbol'].split('.')[0]}）",
            _pct(item.get("change_pct")),
            _number(item.get("close"), 3),
            _amount_yi(item.get("amount")),
            ratio_text,
        ])
    return rows


def _activity_rows(etfs: list[dict]) -> list[list[str]]:
    comparable = [item for item in etfs if item.get("amount_vs_window") is not None]
    comparable.sort(key=lambda item: item["amount_vs_window"], reverse=True)
    leaders = comparable[:5]
    laggards = list(reversed(comparable[-5:]))
    selected: list[dict] = []
    seen: set[str] = set()
    for item in [*leaders, *laggards]:
        if item["symbol"] not in seen:
            seen.add(item["symbol"])
            selected.append(item)
    return [
        [
            f"{item['name']}（{item['symbol'].split('.')[0]}）",
            _amount_yi(item.get("amount")),
            f"{item['amount_vs_window']:.2f}x",
            str(item.get("amount_window_days", 0)),
        ]
        for item in selected
    ]


def _sections(etfs: list[dict], as_of: date, sources: list[str]) -> list[dict]:
    wide = [item for item in etfs if item["bucket"] == "宽基"]
    theme = [item for item in etfs if item["bucket"] == "行业/主题"]
    valid = [item for item in etfs if item.get("change_pct") is not None]
    up = sum(item["change_pct"] > 0 for item in valid)
    down = sum(item["change_pct"] < 0 for item in valid)
    leader = max(valid, key=lambda item: item["change_pct"], default=None)
    laggard = min(valid, key=lambda item: item["change_pct"], default=None)
    source_text = "、".join(sorted(set(sources))) or "无可用数据源"
    ratios_available = sum(item.get("amount_vs_window") is not None for item in etfs)

    overview_paragraphs = [
        f"截至 {as_of.isoformat()}，精选的 {len(_ETF_SAMPLE)} 只代表品种中有 {len(valid)} 只有目标日收盘与前收组合；"
        f"其中上涨 {up} 只、下跌 {down} 只。该样本用于观察宽基与主题分化，不代表全市场 ETF 排名。",
        (
            f"样本涨幅居前为 {leader['name']}（{_pct(leader['change_pct'])}），相对偏弱为 "
            f"{laggard['name']}（{_pct(laggard['change_pct'])}）。"
            if leader and laggard else "部分代表品种缺少目标日行情或前收，无法判断完整的样本涨跌结构。"
        ),
        f"成交额相对前 20 个有效日均额：{ratios_available}/{len(etfs)} 只有可比数据；"
        "比值大于 1 表示成交活跃度高于自身近期均值。成交额反映交易活跃度，不代表 ETF 申购赎回或资金净流入。",
    ]
    amount_note = (
        "成交额单位为亿元。比值以目标日前最多 20 条有效日线的平均成交额为基准，严格排除目标日；"
        "括号内是该标的实际采用的历史日线数，历史不足 20 日时使用可用的完整前序区间。"
    )
    return [
        {
            "title": "ETF 样本概览",
            "paragraphs": overview_paragraphs,
            "column_titles": ["分类", "有效样本", "上涨", "下跌", "等权平均涨跌幅"],
            "rows": [
                _bucket_summary(etfs, "宽基", _WIDE_COUNT),
                _bucket_summary(etfs, "行业/主题", _THEME_COUNT),
            ],
            "note": f"来源：{source_text}；指定数据日 {as_of.isoformat()}。",
        },
        {
            "title": "宽基 ETF 代表样本",
            "paragraphs": [
                f"当前可核验 {len(wide)}/{_WIDE_COUNT} 只宽基样本，等权平均涨跌幅 {_pct(_average_change(wide))}。"
            ],
            "column_titles": ["ETF", "涨跌幅", "收盘价", "成交额（亿元）", "相对近期均额"],
            "rows": _table_rows(wide),
            "note": amount_note,
        },
        {
            "title": "行业/主题 ETF 代表样本",
            "paragraphs": [
                f"当前可核验 {len(theme)}/{_THEME_COUNT} 只行业/主题样本，等权平均涨跌幅 {_pct(_average_change(theme))}。"
            ],
            "column_titles": ["ETF", "涨跌幅", "收盘价", "成交额（亿元）", "相对近期均额"],
            "rows": _table_rows(theme),
            "note": amount_note,
        },
        {
            "title": "ETF 成交额窗口对比",
            "paragraphs": [
                "列出样本内相对近期均额偏高和偏低的品种，衡量当日成交活跃度相对自身历史水平；这不是申赎或净流向数据。"
            ],
            "column_titles": ["ETF", "当日成交额（亿元）", "相对近期均额", "基准日数"],
            "rows": _activity_rows(etfs),
            "note": f"成交额口径与上表一致。来源：{source_text}；指定数据日 {as_of.isoformat()}。",
        },
    ]


def build_etf_review(repo, as_of: date) -> tuple[list[dict], list[dict]]:
    """Return sorted representative ETF rows plus detailed long-form sections.

    Reuses the established recap helpers for exact-date grouping, percentage change,
    instrument names, and the legacy five-day amount field. The wider amount window
    is added separately and explicitly labeled in the generated sections.
    """
    # Import lazily: market_recap_long_data may call this builder while assembling a report.
    from app.services import market_recap_long_data as old_recap

    sample_symbols = [symbol for symbol, _, _ in _ETF_SAMPLE]
    names = {symbol: name for symbol, name, _ in _ETF_SAMPLE}
    names.update({symbol: name for symbol, name in old_recap._instrument_names(repo).items()
                  if symbol in names and name})
    buckets = {symbol: bucket for symbol, _, bucket in _ETF_SAMPLE}

    local_rows = _query_local_bars(repo, sample_symbols, as_of)
    exact_local = old_recap._exact_ranked_rows(local_rows, as_of)
    exact_local = {symbol: bars for symbol, bars in exact_local.items() if _has_close_pair(bars)}
    source_by_symbol = {symbol: "本地 ETF 日线" for symbol in exact_local}

    missing_symbols = [symbol for symbol in sample_symbols if symbol not in exact_local]
    if missing_symbols:
        # The provider uses shared caching; cap concurrent source reads at four symbols.
        with ThreadPoolExecutor(max_workers=_MAX_SOURCE_WORKERS) as executor:
            fetched = list(executor.map(
                lambda symbol: (symbol, _read_source_bars(symbol, as_of)), missing_symbols
            ))
        source_groups: dict[str, list[tuple]] = {}
        for symbol, bars in fetched:
            if bars and old_recap._date_text(bars[0][1]) == as_of.isoformat():
                source_groups[symbol] = bars
                source_by_symbol[symbol] = "扶摇（同花顺 ETF 日线，代表品种样本）"
        exact_source = old_recap._exact_ranked_rows(
            [bar for bars in source_groups.values() for bar in bars], as_of
        )
    else:
        exact_source = {}

    # Do not replace a local exact-date record with a source fallback for that symbol.
    merged = {**exact_source, **exact_local}
    sources = {**source_by_symbol}
    raw = old_recap._etf_values(merged, names, "代表样本 ETF 日线", buckets)
    by_symbol = {item["symbol"]: item for item in raw}
    result: list[dict] = []
    for symbol, item in by_symbol.items():
        bars = merged[symbol]
        if item.get("close") is None or item.get("change_pct") is None:
            continue
        item["source"] = sources.get(symbol, "代表样本 ETF 日线")
        item["amount_vs_window"], item["amount_window_days"] = _amount_comparison(bars)
        result.append(item)
    result.sort(
        key=lambda item: item["change_pct"] if item["change_pct"] is not None else float("-inf"),
        reverse=True,
    )
    return result, _sections(result, as_of, [item["source"] for item in result])
