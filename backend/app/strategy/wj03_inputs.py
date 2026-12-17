"""Point-in-time WJ03 recent-listing context for the TSP screener."""
from __future__ import annotations

import re
from bisect import bisect_left
from collections import defaultdict
from datetime import date

import polars as pl

from app.price_limits import is_risk_warning_name
from app.strategy.wj01_context import _as_date, _finite, _symbol, _valid_stock_symbol

_TECH_TERMS = re.compile(
    r"半导体|芯片|集成电路|存储|dram|晶圆|封装|光刻|算力|人工智能|(?:^|[^a-z])ai(?:$|[^a-z])|"
    r"光模块|cpo|pcb|电子|通信|软件|计算机|机器人|高端装备|航空|军工|创新药|生物医药|医疗器械|新能源|新材料",
    re.IGNORECASE,
)
_FIELDS = (
    "wj03_listed_days", "wj03_data_ready", "wj03_tech_tag", "wj03_tech_grade",
    "wj03_high_close_since_listing", "wj03_ipo_heat_score", "wj03_ipo_heat_ok", "wj03_float_cap",
)


def _members(repo, kind: str) -> dict[str, set[str]]:
    from app.services.rps_rotation import _load_concept_map_df

    frame, _ = _load_concept_map_df(repo, kind)
    column = "concept" if kind == "concept" else "industry"
    result: dict[str, set[str]] = defaultdict(set)
    if frame.is_empty() or not {"_sym_up", column} <= set(frame.columns):
        return result
    for row in frame.select("_sym_up", column).iter_rows(named=True):
        symbol, label = _symbol(row["_sym_up"]), str(row[column] or "").strip()
        if _valid_stock_symbol(symbol) and label:
            result[symbol].add(label)
    return result


def attach_wj03_features(repo, current: pl.DataFrame | None, history: pl.DataFrame | None, as_of: date):
    """Join listing age, high since listing, tech proxy and the full-market IPO heat."""
    if current is None or history is None or current.is_empty() or history.is_empty():
        return current, history, ["WJ03 缺少当日快照或历史日线，候选按数据未就绪处理"]
    if not {"symbol", "date", "close"} <= set(current.columns) or not {"symbol", "date", "close"} <= set(history.columns):
        return current, history, ["WJ03 日线字段缺失，候选按数据未就绪处理"]
    history = history.filter(pl.col("date") <= as_of)
    day = current.filter(pl.col("date") == as_of).unique(subset=["symbol"], keep="last")
    if day.is_empty():
        return current, history, [f"WJ03 快照未覆盖目标日 {as_of.isoformat()}"]
    trading_dates = [d for raw in history["date"].unique().sort().to_list() if (d := _as_date(raw)) is not None]
    if not trading_dates or trading_dates[-1] != as_of:
        return current, history, [f"WJ03 历史日线未覆盖目标日 {as_of.isoformat()}"]

    labels: dict[str, set[str]] = defaultdict(set)
    for kind in ("concept", "industry"):
        try:
            for symbol, values in _members(repo, kind).items():
                labels[symbol].update(values)
        except (OSError, RuntimeError, ValueError):
            continue
    instruments = repo.get_instruments()
    if instruments is None or not {"symbol", "listing_date"} <= set(instruments.columns):
        return current, history, ["WJ03 缺少证券上市日期"]
    reference = {
        _symbol(row["symbol"]): row
        for row in instruments.unique(subset=["symbol"], keep="last").iter_rows(named=True)
    }
    cohort = {}
    for row in day.iter_rows(named=True):
        symbol = _symbol(row["symbol"])
        instrument = reference.get(symbol, {})
        name = str(row.get("name") or instrument.get("name") or "")
        listed = _as_date(instrument.get("listing_date"))
        if not _valid_stock_symbol(symbol) or not name or is_risk_warning_name(name):
            continue
        if listed is None or not trading_dates[0] <= listed <= as_of:
            continue
        age = len(trading_dates) - bisect_left(trading_dates, listed)
        if 6 <= age <= 60:
            raw_close = _finite(row.get("raw_close"))
            shares = _finite(row.get("float_shares")) or _finite(instrument.get("float_shares"))
            cohort[symbol] = {"listed": listed, "age": age, "cap": raw_close * shares if raw_close and shares else None}

    if not cohort:
        return current, history, ["WJ03 当日上市6至60交易日的股票样本缺失"]
    listing = pl.DataFrame({"symbol": list(cohort), "_ipo_listing": [item["listed"] for item in cohort.values()]})
    summaries = (
        history.select("symbol", "date", "close").join(listing, on="symbol", how="inner")
        .filter((pl.col("date") >= pl.col("_ipo_listing")) & pl.col("close").is_finite() & (pl.col("close") > 0))
        .sort(["symbol", "date"])
        .group_by("symbol")
        .agg(
            pl.col("date").last().alias("last_date"), pl.col("close").max().alias("high"),
            pl.col("close").tail(6).alias("prices"),
        )
    )
    stocks = {}
    for row in summaries.iter_rows(named=True):
        prices = row["prices"]
        if row["last_date"] != as_of or len(prices) < 6:
            continue
        stocks[row["symbol"]] = {
            "high": row["high"], "change": prices[-1] / prices[-2] - 1,
            "return_5": prices[-1] / prices[0] - 1,
        }
    five_day_returns = [item["return_5"] for item in stocks.values()]
    heat = None
    sample_ready = bool(stocks) and len(stocks) == len(cohort)
    if sample_ready:
        def clip(value: float) -> float:
            return min(max(value, 0.0), 1.0)

        breadth = sum(value > 0 for value in five_day_returns) / len(five_day_returns)
        strong = sum(item["change"] >= 0.09 for item in stocks.values())
        mean_return = sum(five_day_returns) / len(five_day_returns)
        heat = 100 * (0.4 * clip(mean_return / 0.1) + 0.3 * clip((breadth - 0.4) / 0.4) + 0.3 * clip(strong / 5))

    output = []
    for symbol, item in stocks.items():
        tag = float(any(_TECH_TERMS.search(label) for label in labels.get(symbol, set())))
        output.append({
            "symbol": symbol, "date": as_of, "wj03_listed_days": float(cohort[symbol]["age"]),
            "wj03_data_ready": float(sample_ready), "wj03_tech_tag": tag,
            "wj03_tech_grade": tag,
            "wj03_float_cap": cohort[symbol]["cap"],
            "wj03_high_close_since_listing": float(item["high"]),
            "wj03_ipo_heat_score": float(heat) if heat is not None else float("nan"),
            "wj03_ipo_heat_ok": float(heat >= 50) if heat is not None else float("nan"),
        })
    if not output:
        return current, history, ["WJ03 没有完整的目标日股票窗口"]
    features = pl.DataFrame(output, strict=False).with_columns(pl.col("date").cast(day.schema["date"]))
    joined_current = current.drop(*[col for col in _FIELDS if col in current.columns]).join(
        features, on=["symbol", "date"], how="left",
    )
    joined_history = history.drop(*[col for col in _FIELDS if col in history.columns]).join(
        features, on=["symbol", "date"], how="left",
    )
    notes = []
    if not sample_ready:
        notes.append("WJ03 当日上市6至60交易日的完整股票样本缺失，IPO赚钱效应热度不可计算，策略按数据未就绪处理")
    elif heat is not None and heat < 50:
        notes.append(f"WJ03 当日次新赚钱效应得分 {heat:.1f}，低于 50 分")
    notes.append("WJ03 科技含量使用当前同花顺概念/行业关键词代理；未配置人工 T0/T1 池，不代表官方评级")
    notes.append("WJ03 使用当前维度快照回看历史，题材归属可能漂移；该候选扫描尚未回测，不作无未来回测输入")
    return joined_current, joined_history, notes
