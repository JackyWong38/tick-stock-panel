"""Date-pinned market context for the WJ01 live screener.

Mainline and instrument membership dimensions are current snapshots. Enriched,
regime and mainline observations are filtered to the requested signal date.
Historical runs must disclose that current membership can drift.
"""
from __future__ import annotations

import json
import logging
import math
from collections import defaultdict
from datetime import date
from pathlib import Path
from typing import Any

import polars as pl

logger = logging.getLogger(__name__)

_NUMERIC_FIELDS = (
    "wj_data_ready", "wj_env_ok", "wj_env_coef", "wj_listed_days", "wj_is_st",
    "wj_float_cap", "wj_theme_rank", "wj_theme_limit_up_count", "wj_theme_ge2_count",
    "wj_theme_max_boards", "wj_theme_rungs_filled", "wj_theme_persistence", "wj_theme_age",
    "wj_theme_novelty", "wj_theme_score", "wj_theme_member_count", "wj_leader_rank_in_theme",
    "wj_amount_rank_in_theme", "wj_is_theme_head", "wj_max_board_60d", "wj_hot_rank",
    "wj_lhb_light", "wj_lhb_available",
)
_THEME_FIELDS = ("rank", "limit_up_count", "ge2_count", "max_boards", "rungs_filled", "score")
_EMPTY_NOTE = "WJ01 目标日全市场上下文缺失，相关候选按数据未就绪处理"


def _finite(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _as_date(value: Any) -> date | None:
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


def _symbol(value: Any) -> str:
    return str(value or "").strip().upper()


def _is_limit_up(value: Any, consecutive: Any) -> bool:
    if isinstance(value, bool):
        return value
    parsed = _finite(value)
    if parsed is not None:
        return parsed > 0
    boards = _finite(consecutive)
    return boards is not None and boards >= 1


def _valid_stock_symbol(symbol: str) -> bool:
    code, separator, exchange = symbol.partition(".")
    return bool(separator and len(code) == 6 and code.isdigit() and exchange in {"SH", "SZ"})


def _missing_row(symbol: str, as_of: date, env_ok: float, env_coef: float, *, is_st: float = 0.0) -> dict:
    row = {name: float("nan") for name in _NUMERIC_FIELDS}
    row.update({
        "symbol": symbol,
        "date": as_of,
        "wj_data_ready": 0.0,
        "wj_env_ok": env_ok,
        "wj_env_coef": env_coef,
        "wj_is_st": is_st,
        "wj_is_theme_head": 0.0,
        "wj_hot_rank": float("nan"),
        "wj_lhb_light": 50.0,
        "wj_lhb_available": 0.0,
        "wj_theme_kind": None,
        "wj_theme_name": None,
    })
    return row


def _member_map(repo, kind: str) -> dict[str, set[str]]:
    from app.services.rps_rotation import _load_concept_map_df

    frame, _count = _load_concept_map_df(repo, kind)
    column = "concept" if kind == "concept" else "industry"
    if frame.is_empty() or not {"_sym_up", column} <= set(frame.columns):
        return {}
    output: dict[str, set[str]] = defaultdict(set)
    for row in frame.select("_sym_up", column).iter_rows(named=True):
        symbol = _symbol(row["_sym_up"])
        member = str(row[column] or "").strip()
        if not _valid_stock_symbol(symbol) or not member:
            continue
        if kind == "industry":
            member = "-".join(member.split("-")[:2])
        output[symbol].add(member)
    return dict(output)


def _mainline(data_dir: Path, as_of: date) -> dict[str, pl.DataFrame]:
    from app.services.market_mainline import load_mainline_history

    output = {}
    for kind in ("concept", "industry"):
        frame = load_mainline_history(data_dir, kind)
        if frame.is_empty() or not {"date", "member", *_THEME_FIELDS} <= set(frame.columns):
            output[kind] = pl.DataFrame()
        else:
            output[kind] = frame.filter(pl.col("date") <= as_of)
    return output


def _regime(data_dir: Path, as_of: date) -> tuple[dict | None, str | None]:
    from app.services.regime_builder import load_regime_history

    frame = load_regime_history(data_dir)
    required = {"date", "phase", "score", "seal_rate", "limit_down"}
    if frame.is_empty() or not required <= set(frame.columns):
        return None, "WJ01 市场环境历史不可用"
    target = frame.filter(pl.col("date") == as_of).tail(1)
    if target.is_empty():
        return None, f"WJ01 缺少 {as_of.isoformat()} 环境记录"
    return target.row(0, named=True), None


def _environment(row: dict | None) -> tuple[float, float]:
    if row is None:
        return 0.0, 0.0
    phase = str(row.get("phase") or "").lower()
    score = _finite(row.get("score"))
    seal_rate = _finite(row.get("seal_rate"))
    limit_down = _finite(row.get("limit_down"))
    retreat = _finite(row.get("retreat"))
    risk_level = _finite(row.get("risk_alert_level"))
    black_swan = _finite(row.get("black_swan"))
    blocked = (
        score is None or seal_rate is None or limit_down is None
        or phase in {"ebb", "ice"}
        or score < 30 or seal_rate < 0.55 or limit_down > 40
        or retreat == 1 or (risk_level is not None and risk_level >= 2) or black_swan == 1
    )
    if blocked:
        return 0.0, 0.0
    coefficient = 1.0 if score >= 80 else 0.8 if score >= 65 else 0.5 if score >= 50 else 0.3
    if phase == "climax":
        coefficient = min(coefficient, 0.5)
    return 1.0, coefficient


def _theme_maps(mainlines: dict[str, pl.DataFrame], as_of: date) -> dict[str, dict[str, dict]]:
    output = {"concept": {}, "industry": {}}
    for kind, history in mainlines.items():
        if history.is_empty():
            continue
        current = history.filter(pl.col("date") == as_of).sort(["rank", "score"], descending=[False, True])
        for row in current.iter_rows(named=True):
            member = str(row.get("member") or "")
            if member and (_finite(row.get("limit_up_count")) or 0.0) >= 3:
                output[kind].setdefault(member, row)
    return output


def _select_theme(symbol: str, memberships: dict[str, dict[str, set[str]]], themes: dict[str, dict[str, dict]]) -> tuple[str, str, dict] | None:
    for kind in ("concept", "industry"):
        candidates = [
            themes[kind][member]
            for member in memberships[kind].get(symbol, ())
            if member in themes[kind]
        ]
        if candidates:
            chosen = min(
                candidates,
                key=lambda row: (
                    _finite(row.get("rank")) if _finite(row.get("rank")) is not None else 999,
                    -(_finite(row.get("score")) or 0.0),
                    str(row.get("member") or ""),
                ),
            )
            return kind, str(chosen["member"]), chosen
    return None


def _theme_history(frame: pl.DataFrame, member: str, trading_dates: list[date], as_of: date) -> tuple[int, float, float]:
    if frame.is_empty() or not trading_dates:
        return 20, 0.0, 0.15
    matches = frame.filter(pl.col("member") == member).select("date", "rank", "limit_up_count")
    per_day = {
        _as_date(row["date"]): row
        for row in matches.iter_rows(named=True)
    }
    index = {value: offset for offset, value in enumerate(trading_dates)}
    persistence = sum(
        1 for value in trading_dates[-10:]
        if value in per_day
        and (_finite(per_day[value].get("rank")) or 999.0) <= 10
        and (_finite(per_day[value].get("limit_up_count")) or 0.0) >= 3
    ) / 10.0
    occurred = [value for value in trading_dates[-20:] if value in per_day]
    age = min(20, index[as_of] - index[occurred[0]]) if occurred else 20
    novelty = 1.0 if age <= 2 else 0.7 if age <= 5 else 0.4 if age <= 10 else 0.15
    return age, persistence, novelty


def _theme_score(row: dict, age: int, persistence: float, novelty: float) -> dict[str, float]:
    breadth = _finite(row.get("limit_up_count")) or 0.0
    height = _finite(row.get("max_boards")) or 0.0
    rungs = _finite(row.get("rungs_filled")) or 0.0
    return {
        "wj_theme_rank": _finite(row.get("rank")) or 99.0,
        "wj_theme_limit_up_count": breadth,
        "wj_theme_ge2_count": _finite(row.get("ge2_count")) or 0.0,
        "wj_theme_max_boards": height,
        "wj_theme_rungs_filled": rungs,
        "wj_theme_persistence": persistence,
        "wj_theme_age": float(age),
        "wj_theme_novelty": novelty,
        "wj_theme_score": 100.0 * (
            0.25 * min(breadth / 12.0, 1.0)
            + 0.20 * min(height / 5.0, 1.0)
            + 0.15 * min(rungs / 3.0, 1.0)
            + 0.20 * persistence
            + 0.20 * novelty
        ),
    }


def _local_lhb(data_dir: Path, as_of: date, amounts: dict[str, float | None]) -> dict[str, float]:
    path = data_dir / "dragon_tiger" / f"date={as_of.isoformat()}.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if payload.get("state") != "ok" or _as_date(payload.get("trade_date")) != as_of:
        return {}
    board = payload.get("all")
    if not isinstance(board, dict) or _as_date(board.get("trade_date")) != as_of:
        return {}
    output = {}
    for row in board.get("stock_items") or ():
        if not isinstance(row, dict):
            continue
        symbol = _symbol(row.get("thscode"))
        amount = amounts.get(symbol)
        net, buy, sell = (
            _finite(row.get("net_value")),
            _finite(row.get("buy_value")),
            _finite(row.get("sell_value")),
        )
        if not symbol or amount is None or amount <= 0 or net is None or buy is None or sell is None:
            continue
        net_rate = net / amount
        board_turnover = (buy + sell) / amount
        output[symbol] = (
            100.0 if net_rate >= 0 and board_turnover <= 0.25
            else 80.0 if net_rate >= 0
            else 60.0 if net_rate >= -0.05
            else 30.0
        )
    return output


def attach_wj01_features(
    repo,
    current: pl.DataFrame | None,
    history: pl.DataFrame | None,
    as_of: date,
) -> tuple[pl.DataFrame | None, pl.DataFrame | None, list[str]]:
    """Join T-day WJ01 context into current and its matching dated history rows."""
    if current is None or current.is_empty() or not {"symbol", "date"} <= set(current.columns):
        return current, history, [_EMPTY_NOTE]
    day = current.filter(pl.col("date") == as_of).unique(subset=["symbol"], keep="last")
    if day.is_empty():
        return current, history, [f"WJ01 当前行情不含目标日 {as_of.isoformat()}"]
    if history is None or history.is_empty() or not {"symbol", "date", "close"} <= set(history.columns):
        return current, history, ["WJ01 缺少历史行情，主题成员名次无法计算"]

    history = history.filter(pl.col("date") <= as_of)
    trading_dates = [
        value for raw in history.select("date").unique().sort("date")["date"].to_list()
        if (value := _as_date(raw)) is not None
    ]
    if not trading_dates or trading_dates[-1] != as_of:
        return current, history, [f"WJ01 历史行情未覆盖目标日 {as_of.isoformat()}"]
    last_60 = set(trading_dates[-60:])
    notes = []
    if len(last_60) < 60:
        notes.append(f"WJ01 可用交易日只有 {len(last_60)} 天，60 日形态特征不足时会过滤候选")

    data_dir = repo.store.data_dir
    regime, regime_note = _regime(data_dir, as_of)
    if regime_note:
        notes.append(regime_note)
    regime_ready = regime is not None
    env_ok, env_coef = _environment(regime)
    mainlines = _mainline(data_dir, as_of)
    themes = _theme_maps(mainlines, as_of)

    memberships = {}
    for kind in ("concept", "industry"):
        memberships[kind] = _member_map(repo, kind)
        if not memberships[kind]:
            notes.append(f"WJ01 {kind} 成分映射为空")
        elif not themes[kind]:
            notes.append(f"WJ01 {kind} 主线没有目标日数据")
    instruments = repo.get_instruments()
    instrument_cols = set(instruments.columns) if instruments is not None else set()
    if instruments is None or instruments.is_empty() or not {"symbol", "name"} <= instrument_cols:
        name_map: dict[str, str] = {}
        st_symbols: set[str] = set()
        notes.append("WJ01 股票名称维表缺失，ST 过滤将 fail-closed")
    else:
        from app.price_limits import is_risk_warning_name

        name_map = {
            _symbol(row["symbol"]): str(row["name"] or "")
            for row in instruments.select("symbol", "name")
            .unique(subset=["symbol"], keep="last")
            .iter_rows(named=True)
        }
        st_symbols = {symbol for symbol, name in name_map.items() if is_risk_warning_name(name)}

    if "name" not in day.columns and name_map:
        day = day.with_columns(pl.col("symbol").replace_strict(name_map, default=None).alias("name"))
    if "float_shares" not in day.columns and instrument_cols and "float_shares" in instrument_cols:
        float_shares = {
            _symbol(row["symbol"]): _finite(row["float_shares"])
            for row in instruments.select("symbol", "float_shares")
            .unique(subset=["symbol"], keep="last")
            .iter_rows(named=True)
        }
        day = day.with_columns(
            pl.col("symbol").replace_strict(float_shares, default=None)
            .cast(pl.Float64, strict=False).alias("float_shares")
        )

    current_by_symbol = {
        _symbol(row.get("symbol")): row
        for row in day.unique(subset=["symbol"], keep="last").to_dicts()
        if _valid_stock_symbol(_symbol(row.get("symbol")))
    }
    bars_by_symbol: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in history.filter(pl.col("date").is_in(list(last_60))).to_dicts():
        symbol = _symbol(row.get("symbol"))
        if _valid_stock_symbol(symbol):
            bars_by_symbol[symbol].append(row)
    for bars in bars_by_symbol.values():
        bars.sort(key=lambda row: _as_date(row.get("date")) or date.min)

    all_symbols = set(current_by_symbol)
    listed_days: dict[str, int] = {}
    eligible: dict[str, dict] = {}
    max_boards: dict[str, float] = {}
    day_amounts: dict[str, float | None] = {}
    for symbol, row in current_by_symbol.items():
        bars = bars_by_symbol.get(symbol, [])
        listed_days[symbol] = len({_as_date(item.get("date")) for item in bars if _as_date(item.get("date"))})
        board = _finite(row.get("consecutive_limit_ups"))
        amounts = _finite(row.get("amount"))
        day_amounts[symbol] = amounts
        close = _finite(row.get("close"))
        turnover = _finite(row.get("turnover_rate"))
        raw_close = _finite(row.get("raw_close"))
        float_shares = _finite(row.get("float_shares"))
        name = str(row.get("name") or name_map.get(symbol) or "")
        st = not name or symbol in st_symbols
        if (
            not symbol.endswith(".BJ") and not st and listed_days[symbol] >= 20
            and board is not None and amounts is not None and amounts >= 0
            and close is not None and close > 0 and turnover is not None
            and raw_close is not None and raw_close > 0
            and _finite(row.get("high")) is not None and _finite(row.get("low")) is not None
            and _finite(row.get("raw_high")) is not None and _finite(row.get("raw_low")) is not None
            and float_shares is not None and float_shares > 0
        ):
            eligible[symbol] = row
        values = [
            _finite(item.get("consecutive_limit_ups"))
            for item in bars
            if _finite(item.get("consecutive_limit_ups")) is not None
        ]
        if values:
            max_boards[symbol] = max(values)
    if len(eligible) < 50:
        notes.append(f"WJ01 目标日有 {len(eligible)} 个基础合格成员，当前截面不足 50 个有效标的")

    selected_theme: dict[str, tuple[str, str, dict]] = {}
    for symbol in eligible:
        theme = _select_theme(symbol, memberships, themes)
        if theme is not None:
            selected_theme[symbol] = theme

    # Calculate ranks once per distinct theme, using the whole point-in-time
    # theme member pool, including symbols whose primary theme is different.
    theme_ranks: dict[tuple[str, str, str], tuple[int, int, int]] = {}
    pools: dict[tuple[str, str], list[str]] = {}
    unique_themes = {(value[0], value[1]) for value in selected_theme.values()}
    for kind, member in unique_themes:
        pool = sorted(
            symbol for symbol, topics in memberships[kind].items()
            if member in topics and symbol in eligible
        )
        pool.sort(key=lambda symbol: (
            -(_finite(eligible[symbol].get("consecutive_limit_ups")) or 0.0),
            -float(_is_limit_up(
                eligible[symbol].get("signal_limit_up"),
                eligible[symbol].get("consecutive_limit_ups"),
            )),
            -(_finite(eligible[symbol].get("amount")) or 0.0),
            symbol,
        ))
        amount_sorted = sorted(
            pool,
            key=lambda symbol: (-(_finite(eligible[symbol].get("amount")) or 0.0), symbol),
        )
        leader_rank = {symbol: rank for rank, symbol in enumerate(pool, start=1)}
        amount_rank = {symbol: rank for rank, symbol in enumerate(amount_sorted, start=1)}
        pools[(kind, member)] = pool
        for symbol in pool:
            theme_ranks[(kind, member, symbol)] = (leader_rank[symbol], amount_rank[symbol], len(pool))

    lhb_scores = _local_lhb(data_dir, as_of, day_amounts)
    rows = []
    for symbol in sorted(all_symbols):
        base = _missing_row(
            symbol, as_of, env_ok, env_coef,
            is_st=float(symbol in st_symbols),
        )
        row = eligible.get(symbol)
        chosen = selected_theme.get(symbol)
        bars = bars_by_symbol.get(symbol, [])
        if row is None or chosen is None or len(bars) < 60 or symbol not in max_boards:
            rows.append(base)
            continue
        kind, member, mainline_row = chosen
        rank = theme_ranks.get((kind, member, symbol))
        if rank is None:
            rows.append(base)
            continue
        age, persistence, novelty = _theme_history(
            mainlines[kind].filter(pl.col("member") == member),
            member, trading_dates, as_of,
        )
        theme_values = _theme_score(mainline_row, age, persistence, novelty)
        raw_close = _finite(row.get("raw_close"))
        float_shares = _finite(row.get("float_shares"))
        is_theme_head = _symbol(mainline_row.get("leader_symbol")) == symbol
        base.update(theme_values)
        base.update({
            "wj_data_ready": float(regime_ready and bool(themes[kind])),
            "wj_listed_days": float(listed_days[symbol]),
            "wj_float_cap": float(raw_close * float_shares) if raw_close is not None and float_shares is not None else float("nan"),
            "wj_theme_member_count": float(rank[2]),
            "wj_leader_rank_in_theme": float(rank[0]),
            "wj_amount_rank_in_theme": float(rank[1]),
            "wj_is_theme_head": float(is_theme_head),
            "wj_max_board_60d": float(max_boards[symbol]),
            "wj_hot_rank": float("nan"),
            "wj_lhb_light": float(lhb_scores.get(symbol, 50.0)),
            "wj_lhb_available": float(symbol in lhb_scores),
            "wj_theme_kind": kind,
            "wj_theme_name": member,
        })
        rows.append(base)
    features = pl.DataFrame(
        rows,
        schema_overrides={
            "symbol": pl.String,
            "date": pl.Date,
            **{field: pl.Float32 for field in _NUMERIC_FIELDS},
            "wj_theme_kind": pl.String,
            "wj_theme_name": pl.String,
        },
        strict=False,
    )
    if features["wj_data_ready"].sum() == 0:
        notes.append("WJ01 目标日环境未通过或主线/成员映射不可用，候选按数据未就绪处理")
    notes.append(
        "题材成员来自当前维度快照并回看历史，早期主线归属有漂移。历史龙虎榜只使用 T 日本地缓存，"
        "缺失按中性分处理；历史热榜未落盘，Attention 使用成交额百分位代理。结果仅用于当日筛选，不作无未来回测输入。"
    )
    from app.strategy.book_groups.scan_inputs import join_dated

    return join_dated(current, features), join_dated(history, features), notes
