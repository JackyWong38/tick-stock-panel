"""冻结执行输入；拒绝回测会静默纠正或当前模拟仓无法表达的配置。"""

from __future__ import annotations

import hashlib
import json
import math
import re
from copy import deepcopy
from dataclasses import fields
from pathlib import Path
from types import CodeType

from app import definitions
from app.backtest.strategy import StrategyBacktestConfig
from app.services.resource_bundle import collect_resources
from app.strategy import config as strategy_config
from app.strategy import leader_board, wj_ids
from app.strategy.engine import StrategyEngine
from app.strategy.paper import MAX_POSITION_SYMBOLS
from app.strategy.scoring import effective_scoring, effective_scoring_directions

from .sizing import MODE_LABELS, normalize_sizing

LEADER_BOARD_COUNTS = {**leader_board.STRATEGIES, **leader_board.FLOW_STRATEGIES}
LEADER_BOARD_STRATEGY_IDS = frozenset(leader_board.STRATEGY_IDS)
LEADER_BOARD_POSITION_PCT = {1: 0.02, 2: 0.01}
LEADER_BOARD_MAX_EXPOSURE_PCT = 0.05
WJ_STRATEGY_LIMITS = {
    wj_ids.WJ01: {"mode": "close", "max_positions": 2, "max_exposure_pct": 0.40,
                  "paper_max_position_pct": 0.20, "stop_loss": 0.05, "max_hold_days": 4},
    wj_ids.WJ02: {"mode": "close", "max_positions": 1, "max_exposure_pct": 0.25,
                  "paper_max_position_pct": 0.24, "stop_loss": 0.07, "take_profit": 0.08, "max_hold_days": 4},
    wj_ids.WJ03: {"mode": "close", "max_positions": 2, "max_exposure_pct": 0.40,
                  "paper_max_position_pct": 0.20, "stop_loss": 0.07, "max_hold_days": 3},
    wj_ids.WJ04: {"mode": "close", "max_positions": 1, "max_exposure_pct": 0.20,
                  "paper_max_position_pct": 0.18, "stop_loss": 0.07, "max_hold_days": 3},
    # The WJ05 research spec leaves portfolio sizing open. Paper execution defaults to
    # one position, 20% maximum exposure, 20% per order, and a two-day cooldown.
    wj_ids.WJ05: {"mode": "intraday", "max_positions": 1, "max_exposure_pct": 0.20,
                  "paper_max_position_pct": 0.20, "entry_pct_equity": 20.0, "cooldown_days": 2},
}
WJ_STRATEGY_IDS = frozenset(WJ_STRATEGY_LIMITS)
DIFFERENCES = [
    "日线买卖点在收盘数据确认后评估，委托交给原模拟仓按次日开盘撮合；不回填历史信号。",
    "模拟仓佣金最低 5 元，回测无此下限；同费率不保证同成本、同收益。",
    "仓位按委托时权益与参考价确定，次日跳空、可卖资金、涨跌停和顺延会造成成交及仓位差异。",
    "保护性风控按新鲜实时快照检查，无法重放两次快照之间的价格路径；次日开盘单沿用原模拟仓盘后记账。",
    "回测期末强制平仓不用于持续运行的模拟仓。历史报告未保存代码版本时，只能核对当前策略定义。",
]
INTRADAY_DIFFERENCES = [
    "盘中使用新鲜行情形成的当日日线评估候选与买卖点，模拟成交以可用快照为准。",
    "每笔按委托时权益比例估算买入金额，费用、可用资金和涨跌停会改变实际数量与成交。",
    "冷却按自然日计算，最大持有期限按标的实际交易日计算。",
    "保护性风控仅使用新鲜行情，盘中两次报价之间的走势无法回放。卖出遵守 T+1。",
    "冻结策略、依赖、仓位比例、冷却及风控。持续模拟仓无回测期末强平。",
]
MINUTE_INTRADAY_DIFFERENCES = [
    "盘中仅评估当日且新鲜的一分钟K窗口；策略结果和委托不回放历史日期或陈旧分钟信号。",
    "命中后使用同一时点的新鲜原始行情提交市价模拟委托；分钟K或报价过期时等待。",
    "每笔按委托时权益比例估算买入金额，费用、可用资金、涨跌停和实际数量可能变化。",
    "冷却按自然日计算，最大持有期限按标的实际交易日计算；卖出遵守 T+1。",
    "冻结策略、依赖、仓位比例、冷却及风控。持续模拟仓无回测期末强平。",
]
RISK_FIELDS = (
    "stop_loss",
    "take_profit",
    "trailing_stop",
    "trailing_take_profit_activate",
    "trailing_take_profit_drawdown",
    "max_hold_days",
)


def digest(value) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, default=str).encode()
    ).hexdigest()


def number(value, name: str, low: float, high: float) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or not low <= value <= high
    ):
        raise ValueError(f"{name} 必须在 {low} 至 {high} 之间")
    return float(value)


def _paper_open_gap_bounds(value) -> list[float] | None:
    if value is None:
        return None
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise ValueError("paper_open_gap_bounds 必须是 [最小涨幅, 最大涨幅]")
    low = number(value[0], "paper_open_gap_bounds 最小值", 0, 1)
    high = number(value[1], "paper_open_gap_bounds 最大值", 0, 1)
    if low > high:
        raise ValueError("paper_open_gap_bounds 最小值不能大于最大值")
    return [low, high]


def _params(strategy, raw: dict) -> dict:
    definitions = {p["id"]: p for p in strategy.meta.get("params", [])}
    unknown = set(raw) - definitions.keys()
    if unknown:
        raise ValueError("未知策略参数: " + ", ".join(sorted(unknown)))
    result = StrategyEngine.resolve_params(strategy, raw)
    for key, value in result.items():
        spec = definitions[key]
        kind = spec.get("type")
        if kind in {"float", "int"}:
            num = number(value, key, float(spec.get("min", -1e100)), float(spec.get("max", 1e100)))
            if kind == "int" and num != int(num):
                raise ValueError(f"{key} 必须是整数")
            result[key] = int(num) if kind == "int" else num
        elif kind == "bool" and not isinstance(value, bool):
            raise ValueError(f"{key} 必须是布尔值")
        elif kind == "select" and value not in spec.get("options", []):
            raise ValueError(f"{key} 不在可选值中")
        elif kind in {"string", "date"} and not isinstance(value, str):
            raise ValueError(f"{key} 必须是字符串")
    return result


def _code_signature(value):
    # 不使用 marshal 的对象引用标记：同一代码在重启/不同 hash seed 下也必须同指纹。
    if isinstance(value, CodeType):
        return {
            "code": value.co_code.hex(),
            "names": value.co_names,
            "vars": value.co_varnames,
            "free": value.co_freevars,
            "cells": value.co_cellvars,
            "consts": [_code_signature(c) for c in value.co_consts],
        }
    if isinstance(value, (tuple, frozenset)):
        values = [_code_signature(c) for c in value]
        return sorted(values, key=digest) if isinstance(value, frozenset) else values
    if isinstance(value, (str, int, float, bool, type(None))):
        return str(value) if isinstance(value, float) and not math.isfinite(value) else value
    return repr(value)


def definition_revision(strategy) -> str:
    # 同时检查内存定义与磁盘代码；热重载/删除都使旧快照停用。
    return digest(
        {
            "meta": strategy.meta,
            "basic_filter": strategy.basic_filter,
            "signals": [strategy.entry_signals, strategy.exit_signals],
            "risk": [getattr(strategy, k, None) for k in RISK_FIELDS],
            "backend": strategy.execution_backend,
            "functions": [
                digest(_code_signature(fn.__code__))
                for fn in (
                    strategy.filter_fn,
                    strategy.filter_history_fn,
                    getattr(strategy.matrix_strategy, "compute_signals", None),
                )
                if fn is not None and hasattr(fn, "__code__")
            ],
        }
    )


def make_snapshot(data_dir: Path, engine, source: dict, account: dict | None = None) -> dict:
    execution_mode = source.get("execution_mode") or "close"
    if execution_mode not in {"close", "intraday"}:
        raise ValueError("执行模式必须是 close 或 intraday")
    if execution_mode == "intraday" and (
        not source.get("strategy_id") or source.get("candidate_id") or source.get("config")
    ):
        raise ValueError("盘中模式仅支持直接选择当前策略")
    raw = source.get("config")
    current = raw is None
    if raw is not None and not isinstance(raw, dict):
        raise ValueError("回测配置必须是对象")
    raw = deepcopy(raw or {})
    if current and account:
        raw.update(
            initial_capital=account["initial_cash"],
            **{k: account[k] for k in ("commission_pct", "stamp_tax_pct", "slippage_bps")},
        )
    sid = raw.get("strategy_id") or source.get("strategy_id")
    if not isinstance(sid, str) or not sid:
        raise ValueError("请选择策略或有效的策略回测配置")
    s = engine.get(sid)
    leader_board_binding = sid in LEADER_BOARD_STRATEGY_IDS
    leader_board_count = LEADER_BOARD_COUNTS.get(sid) if leader_board_binding else None
    wj_strategy = WJ_STRATEGY_LIMITS.get(sid)
    minute_strategy = s.execution_backend == "minute_filter"
    if wj_strategy and (
        execution_mode != wj_strategy["mode"]
        or source.get("strategy_id") != sid
        or source.get("candidate_id") is not None
        or source.get("config") is not None
        or s.meta.get("id") != sid
        or s.meta.get("screener_only") is not True
    ):
        mode = "盘中分钟" if wj_strategy["mode"] == "intraday" else "日线收盘"
        raise ValueError(f"WJ 执行卡仅支持当前策略的{mode}模式")
    if leader_board_binding:
        if execution_mode != "intraday":
            raise ValueError("打板观察卡仅支持直接绑定当前策略的盘中模式")
        if (
            source.get("strategy_id") != sid
            or source.get("candidate_id") is not None
            or source.get("config") is not None
        ):
            raise ValueError("打板观察卡仅支持直接绑定当前策略，不支持回测候选或收盘配置")
        if (
            s.meta.get("id") != sid
            or s.meta.get("screener_only") is not True
            or not minute_strategy
        ):
            raise ValueError("打板策略定义与观察卡执行契约不匹配，不能绑定模拟盘")
    elif s.meta.get("screener_only") and not wj_strategy:
        raise ValueError("该策略仅用于选股观察，不能绑定模拟跟单")
    if s.meta.get("research_only"):
        raise ValueError("暂不支持研究策略跟单")
    if s.execution_backend == "composite":
        raise ValueError("暂不支持叠加策略跟单")
    paper_close_confirmed_only = s.meta.get("paper_close_confirmed_only", False)
    if not isinstance(paper_close_confirmed_only, bool):
        raise ValueError("paper_close_confirmed_only 必须是布尔值")
    if paper_close_confirmed_only and execution_mode != "close":
        raise ValueError("该策略仅支持收盘确认后的日线模拟跟单")
    paper_open_gap_bounds = _paper_open_gap_bounds(s.meta.get("paper_open_gap_bounds"))
    if paper_open_gap_bounds is not None and not paper_close_confirmed_only:
        raise ValueError("paper_open_gap_bounds 仅支持收盘确认策略")
    paper_max_position_pct = s.meta.get("paper_max_position_pct")
    if paper_max_position_pct is not None:
        paper_max_position_pct = number(paper_max_position_pct, "paper_max_position_pct", 0.000001, 1)
    if leader_board_binding:
        strategy_position_cap = LEADER_BOARD_POSITION_PCT[leader_board_count]
        paper_max_position_pct = (
            min(paper_max_position_pct, strategy_position_cap)
            if paper_max_position_pct is not None
            else strategy_position_cap
        )
    if wj_strategy:
        expected_minute = wj_strategy["mode"] == "intraday"
        if minute_strategy != expected_minute:
            raise ValueError("WJ 策略周期与执行模式不匹配")
        paper_close_confirmed_only = False
        paper_open_gap_bounds = None
        paper_max_position_pct = min(
            paper_max_position_pct if paper_max_position_pct is not None else wj_strategy["paper_max_position_pct"],
            wj_strategy["paper_max_position_pct"],
        )
    if minute_strategy and execution_mode != "intraday":
        raise ValueError("分钟策略仅支持盘中执行模式")
    timeframe = "1m" if minute_strategy else "1d"
    if "stock" not in s.meta.get("asset_types", ["stock"]) or timeframe not in s.meta.get(
        "timeframes", ["1d"]
    ):
        raise ValueError("当前跟单仅支持 A 股日线策略或盘中分钟策略")
    valid = {f.name for f in fields(StrategyBacktestConfig)} | {
        "score_min",
        "score_max",
        "timing_mode",
        "timeframe",
    }
    if set(raw) - valid:
        raise ValueError("不支持的回测配置字段: " + ", ".join(sorted(set(raw) - valid)))
    if raw.get("asset_type", "stock") != "stock" or raw.get("timeframe", timeframe) != timeframe:
        raise ValueError("回测配置的资产或周期与所选策略执行模式不匹配")
    if (
        raw.get("mode", "position") != "position"
        or raw.get("minute_fill")
        or raw.get("regime_filter")
    ):
        raise ValueError("暂不支持独立全样本模式、分钟成交或市场环境过滤")
    if raw.get("position_sizing", "equal") not in {"equal", "score_weight"} or raw.get(
        "position_policy"
    ):
        raise ValueError("暂不支持自定义仓位策略")
    matching = raw.get("matching", "open_t+1")
    if any((raw.get(key) or matching) != "open_t+1" for key in ("entry_fill", "exit_fill")):
        raise ValueError("日线确认后无法按已知的当日收盘价成交，请使用买入/卖出次日开盘")
    overrides = deepcopy(
        strategy_config.load_override(data_dir, sid) if current else raw.get("overrides") or {}
    )
    if not isinstance(overrides, dict):
        raise ValueError("策略覆盖参数必须是对象")
    # 回测 run 以 config.params + META 为准；不会读取全局 override.params。
    params = _params(
        s,
        StrategyEngine.resolve_params(s, overrides=overrides)
        if current
        else raw.get("params") or {},
    )
    info = source.get("strategy_info") or {}
    if info.get("id") and info["id"] != sid:
        raise ValueError("报告的策略信息与配置 ID 不一致")
    for key in ("entry_signals", "exit_signals", *RISK_FIELDS):
        value = info[key] if key in info else overrides.get(key, getattr(s, key, None))
        if key.endswith("signals"):
            value = value if isinstance(value, list) else list(getattr(s, key))
            if any(not isinstance(v, str) or not v for v in value):
                raise ValueError("买卖信号必须是名称列表")
        elif value is not None:
            lo, hi = {
                "take_profit": (0.01, 5),
                "trailing_stop": (0.005, 0.5),
                "trailing_take_profit_activate": (0.01, 2),
                "trailing_take_profit_drawdown": (0.005, 0.5),
                "max_hold_days": (1, 10000),
            }.get(key, (-1, 1))
            if key not in {"stop_loss", "max_hold_days"}:
                number(value, key, -hi, hi)
                value = number(abs(value), key, lo, hi)
            else:
                number(value, key, lo, hi)
            if key == "max_hold_days" and int(value) != value:
                raise ValueError("最大持有天数必须是整数")
        overrides[key] = value
    if wj_strategy:
        for key in RISK_FIELDS:
            overrides[key] = wj_strategy.get(key)
    activate = overrides["trailing_take_profit_activate"]
    drawdown = overrides["trailing_take_profit_drawdown"]
    if (activate is None) != (drawdown is None) or (activate and drawdown > activate):
        raise ValueError("移动止盈需同时配置激活与回撤，回撤不能大于激活涨幅")
    overrides["basic_filter"] = {**s.basic_filter, **(overrides.get("basic_filter") or {})}
    overrides["scoring"] = effective_scoring(s.meta.get("scoring"), overrides)
    overrides["scoring_directions"] = effective_scoring_directions(overrides)
    overrides["params"] = params
    overrides["display_limit"] = 0
    for key in ("score_min", "score_max"):
        value = info.get(key, overrides.get(key, raw.get(key)))
        overrides[key] = number(value, key, 0, 100) if value is not None else None
    if (
        overrides["score_min"] is not None
        and overrides["score_max"] is not None
        and overrides["score_min"] > overrides["score_max"]
    ):
        raise ValueError("评分下限不能大于上限")
    max_positions = (
        source.get("max_positions")
        if execution_mode == "intraday"
        else raw.get("max_positions", source.get("max_positions", 10))
    )
    if execution_mode == "intraday" and max_positions is None:
        raise ValueError("盘中模式必须指定最大持仓数")
    if wj_strategy:
        max_positions = min(int(max_positions or wj_strategy["max_positions"]), wj_strategy["max_positions"])
    number(max_positions, "最大持仓数", 1, MAX_POSITION_SYMBOLS)
    if int(max_positions) != max_positions:
        raise ValueError("最大持仓数必须是整数")
    entry_pct_equity = None
    cooldown_days = None
    if execution_mode == "intraday":
        default_entry_pct = wj_strategy.get("entry_pct_equity", 50) if wj_strategy else 50
        entry_pct_equity = number(source.get("entry_pct_equity", default_entry_pct), "每笔权益比例", 0.000001, 100)
        if wj_strategy:
            entry_pct_equity = min(entry_pct_equity, wj_strategy["paper_max_position_pct"] * 100)
        if leader_board_binding:
            entry_pct_equity = min(
                entry_pct_equity,
                LEADER_BOARD_POSITION_PCT[leader_board_count] * 100,
            )
        cooldown_days = source.get("cooldown_days")
        if isinstance(cooldown_days, bool) or not isinstance(cooldown_days, int) or cooldown_days < 0:
            raise ValueError("冷却天数必须是非负自然日整数")
    requested_symbols = source.get("symbols")
    if requested_symbols is not None:
        if not minute_strategy or execution_mode != "intraday":
            raise ValueError("实时股票池仅适用于盘中分钟策略")
        if (
            not isinstance(requested_symbols, list)
            or not requested_symbols
            or len(requested_symbols) > 20
            or any(
                not isinstance(symbol, str)
                or not re.fullmatch(r"\d{6}\.(?:SH|SZ|BJ)", symbol)
                for symbol in requested_symbols
            )
            or len(set(requested_symbols)) != len(requested_symbols)
        ):
            raise ValueError("盘中股票池需为 1–20 个不重复的六位 A 股代码并带 .SH/.SZ/.BJ 后缀")
    symbols = requested_symbols if requested_symbols is not None else raw.get("symbols")
    if symbols is not None and (
        not isinstance(symbols, list)
        or not symbols
        or any(not isinstance(v, str) or not v for v in symbols)
    ):
        raise ValueError("股票池需为空值（全市场）或非空代码列表")
    fees = {
        "commission_pct": raw.get("commission_pct"),
        "stamp_tax_pct": raw.get("stamp_tax_pct"),
        "slippage_bps": raw.get("slippage_bps", 5.0),
    }
    fees["commission_pct"] = (
        fees["commission_pct"]
        if fees["commission_pct"] is not None
        else raw.get("fees_pct", 0.0002)
    )
    fees["stamp_tax_pct"] = fees["stamp_tax_pct"] if fees["stamp_tax_pct"] is not None else 0.0
    for key, value in fees.items():
        number(
            value, key, 0, {"slippage_bps": 200, "commission_pct": 0.01, "stamp_tax_pct": 0.05}[key]
        )
    max_exposure_pct = number(raw.get("max_exposure_pct", 1.0), "最大敞口", 0, 1)
    if leader_board_binding:
        max_exposure_pct = min(max_exposure_pct, LEADER_BOARD_MAX_EXPOSURE_PCT)
    if wj_strategy:
        max_exposure_pct = min(max_exposure_pct, wj_strategy["max_exposure_pct"])
    # 复用资源依赖闭包，不另写策略/因子/信号解析器。额外加入冻结覆盖配置引用。
    roots = [{"kind": "strategy", "id": sid}]
    catalog = definitions.catalog(data_dir)
    refs = set(overrides["entry_signals"] + overrides["exit_signals"] + list(overrides["scoring"]))
    for condition in overrides.get("overlay_filter") or []:
        refs.add(str(condition.get("left", "")))
        refs.add(str(condition.get("right", "")).removeprefix("field:"))
    for item in catalog:
        if item["id"] in refs or f"csg_{item['id']}" in refs or f"signal_{item['id']}" in refs:
            if (
                item.get("enabled") is False
                or item.get("timeframe", "daily") not in ({"daily", "intraday"} if minute_strategy else {"daily"})
                or item.get("error")
            ):
                kind = "分钟" if minute_strategy else "日线"
                raise ValueError(f"引用的因子或信号不可用于{kind}跟单: {item['label']}")
            roots.append({"kind": item["kind"], "id": item["id"]})
    entries, summary = collect_resources(data_dir, engine, roots)
    if summary.warnings:
        raise ValueError("策略依赖尚不可用: " + "; ".join(summary.warnings))
    dependencies = {
        name: hashlib.sha256((data_dir / name).read_bytes()).hexdigest()
        for name, _payload in entries
        if not name.startswith("user_data/strategy_overrides/")
    }
    snapshot = {
        "strategy_id": sid,
        "name": str(s.meta.get("name") or sid),
        "params": params,
        "overrides": overrides,
        "symbols": symbols,
        "asset_type": "stock",
        "timeframe": timeframe,
        "entry_fill": "leader_limit" if leader_board_binding else "market" if execution_mode == "intraday" else "open_t+1",
        "exit_fill": "leader_limit" if leader_board_binding else "market" if execution_mode == "intraday" else "open_t+1",
        "fees": fees,
        "initial_capital": number(raw.get("initial_capital", 1_000_000), "初始资金", 1, 1e12),
        "max_positions": int(max_positions),
        "max_exposure_pct": max_exposure_pct,
        "position_sizing": raw.get("position_sizing", "equal"),
        "paper_close_confirmed_only": paper_close_confirmed_only,
        "paper_open_gap_bounds": paper_open_gap_bounds,
        "paper_max_position_pct": paper_max_position_pct,
        "dependencies": dependencies,
        "definition_revision": definition_revision(s),
        "source": source.get("label") or ("当前策略配置" if current else "回测配置"),
    }
    if execution_mode == "intraday":
        snapshot.update(execution_mode=execution_mode, entry_pct_equity=entry_pct_equity, cooldown_days=cooldown_days)
    if leader_board_binding:
        snapshot["paper_leader_board"] = int(leader_board_count)
    if wj_strategy:
        snapshot["paper_wj_strategy"] = sid
        snapshot["execution_mode"] = execution_mode
        if execution_mode == "intraday":
            snapshot["cooldown_days"] = source.get("cooldown_days", int(wj_strategy.get("cooldown_days", 0)))
        else:
            snapshot["exit_fill"] = "close_t"
    if source.get("sizing_mode") is not None:
        snapshot["sizing_mode"] = source["sizing_mode"]
        snapshot["sizing_config"] = normalize_sizing(source["sizing_mode"], source.get("sizing_config"))
    elif source.get("sizing_config") is not None:
        raise ValueError("请指定仓位模式")
    return {"snapshot": snapshot, "revision": digest(snapshot), "differences": execution_differences(snapshot)}


def execution_differences(snapshot: dict) -> list[str]:
    differences = _execution_differences(snapshot)
    mode = snapshot.get("sizing_mode")
    if mode:
        differences.append(f"新开仓采用{MODE_LABELS[mode]}，受策略专属上限、账户现金、总敞口及最大持仓数约束。")
        if mode != "fixed":
            missing = snapshot["sizing_config"]["missing_score"]
            differences.append("缺少有效评分时" + ("跳过新开仓。" if missing == "skip" else "使用固定基准。"))
        if mode == "risk_adjusted":
            differences.append("风险仓位按有效初始止损距离计算；没有可靠保护位时跳过。可用市场信号用于降低预算。")
    return differences


def _execution_differences(snapshot: dict) -> list[str]:
    if snapshot.get("paper_leader_board") in (1, 2):
        board_count = snapshot["paper_leader_board"]
        per_trade_pct = LEADER_BOARD_POSITION_PCT[board_count] * 100
        return [
            "仅评估当日新鲜分钟信号，买卖按打板策略限价规则撮合；当日新鲜对手盘口深度足够整笔委托数量才计为成交，不回放历史信号。",
            f"单笔权益比例取用户设置与策略上限较小值，当前最多 {per_trade_pct:g}%；账户总敞口最多 5%。",
            "每日新开最多 2 只、同题材最多 1 只；成交数量还受现金、费用、涨跌停与 T+1 约束。",
            "出场保护复用打板策略专属判定，按专属止损、炸板/转弱、盈利回撤和晋级时限处理；不启用通用模拟盘止盈止损。",
            "冻结策略、依赖、买入冷却与执行限制；持续模拟仓无回测期末强平。",
        ]
    if snapshot.get("paper_wj_strategy"):
        strategy_id = snapshot["paper_wj_strategy"]
        if strategy_id == "book_sentiment_wj05_intraday_breakout":
            return [
                "WJ05 仅评估目标交易日的首次分钟信号；在触发后的下一分钟内使用新鲜实时报价模拟成交，错过窗口则取消入场机会。",
                "保护位按开盘区间规则冻结；持仓退出遵守 A 股 T+1。缺少当日分钟或昨收时不回放历史触发。",
                f"每笔权益上限 {snapshot['entry_pct_equity']:g}%，最多持有 1 只、总敞口最多 20%；买入冷却 {snapshot['cooldown_days']} 个自然日。",
                "手动打板、加仓、做 T 由人工处理。保护位失守触发退出；无额外固定止盈或持仓期限。",
                "筛选和执行阈值尚未统计回测，持续模拟仓无回测期末强平。",
            ]
        auction_pct, auction_ratio = {
            "book_sentiment_wj01_strongest_core": ("0–5%", "3–15%"),
            "book_sentiment_wj02_panic_reversal": ("−5–6%", "2–20%"),
            "book_sentiment_wj03_ipo_effect": ("0–8%", "2–20%"),
            "book_sentiment_wj04_fold_reversal": ("0–6%", "3–20%"),
        }[strategy_id]
        details = [
            f"收盘确认候选后于下一交易日 9:25 核验竞价终态和额占昨日成交额；高开范围 {auction_pct}、竞价额比范围 {auction_ratio}，不满足或快照缺失则不新开仓。",
            "买入使用首次次日开盘委托并于盘后按该日开盘成交价记账；卖出依据目标时点新鲜行情判定，并按对应 WJ 持仓规则处理。",
            "手动打板、加仓、做 T 由人工处理。",
            f"每票权益上限 {snapshot['paper_max_position_pct'] * 100:g}%，最大持仓 {snapshot['max_positions']} 只，总敞口上限 {snapshot['max_exposure_pct'] * 100:g}%。",
            "WJ01–WJ04 专属退出判定在 14:56 附近使用当日新鲜行情，收盘确认条件满足时提交模拟收盘委托。",
            "该规格与阈值尚未统计回测；行情/竞价数据不完整时不会用旧数据开仓；持续模拟仓无回测期末强平。",
        ]
        if strategy_id == wj_ids.WJ04:
            details.append("WJ04 使用文档的次日竞价确认入场方案；原尾盘买入版本需独立验证。")
        return details
    if snapshot.get("execution_mode") == "intraday" and snapshot.get("timeframe") == "1m":
        return MINUTE_INTRADAY_DIFFERENCES
    differences = (
        list(INTRADAY_DIFFERENCES)
        if snapshot.get("execution_mode") == "intraday"
        else list(DIFFERENCES)
    )
    if snapshot.get("paper_close_confirmed_only"):
        differences.append("仅在当日行情及市场/题材输入完成同步后评估收盘信号；输入未就绪会等待并重试。")
    bounds = snapshot.get("paper_open_gap_bounds")
    if bounds:
        differences.append(
            f"买入只在次一交易日 raw_open 相对信号日 raw_close 涨幅含端点处于 "
            f"{bounds[0] * 100:g}%–{bounds[1] * 100:g}% 时成交；越界、首个开盘缺少行情或涨停不可成交时取消，不跨后续开盘。"
        )
        differences.append("次一交易日由信号日收盘时已安装的交易日历确定；日历无法确认或错过该日时不成交。")
        differences.append("开盘成交沿用现有盘后结算：按次一交易日 09:30 raw_open 计算，账本盘后写入；滑点、费用、T+1 与涨跌停规则仍生效。")
    if snapshot.get("paper_max_position_pct") is not None:
        differences.append(
            f"单笔买入预算不超过总权益的 {snapshot['paper_max_position_pct'] * 100:g}%，并受账户敞口、现金和持仓数设置进一步限制。"
        )
    return differences


def check_revision(data_dir: Path, engine, snapshot: dict) -> None:
    s = engine.get(snapshot["strategy_id"])
    if definition_revision(s) != snapshot["definition_revision"]:
        raise ValueError("策略定义已变更，请重新预览并绑定")
    for name, expected in snapshot["dependencies"].items():
        path = (data_dir / name).resolve()
        try:
            unchanged = (
                path.is_relative_to(data_dir.resolve())
                and hashlib.sha256(path.read_bytes()).hexdigest() == expected
            )
        except OSError as exc:
            raise ValueError("策略或因子、信号依赖无法读取，请检查后重新绑定") from exc
        if not unchanged:
            raise ValueError("策略或因子、信号依赖已变更，请重新预览并绑定")
