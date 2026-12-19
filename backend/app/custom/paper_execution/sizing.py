"""Entry sizing using the account's current equity and confirmed strategy scores."""

from __future__ import annotations

import math
from datetime import date, datetime
from itertools import pairwise

import polars as pl

from app.market_time import CN_TZ
from app.services.market_position import position_signal

MODES = {"fixed", "score_tier", "score_weight", "risk_adjusted"}
DEFAULT_TIERS = [
    {"min_score": 0, "multiplier": 0.2},
    {"min_score": 60, "multiplier": 0.4},
    {"min_score": 70, "multiplier": 0.6},
    {"min_score": 80, "multiplier": 0.8},
    {"min_score": 90, "multiplier": 1.0},
]
MODE_LABELS = {
    "fixed": "固定仓位",
    "score_tier": "评分分档",
    "score_weight": "评分加权",
    "risk_adjusted": "风险调整",
}


def _finite(value):
    return (
        float(value)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
        else None
    )


def _bounded(value, label, low, high):
    value = _finite(value)
    if value is None or not low <= value <= high:
        raise ValueError(f"{label}必须在 {low:g}–{high:g} 范围内")
    return value


def normalize_sizing(mode: str, config: dict | None = None) -> dict:
    if mode not in MODES:
        raise ValueError("未知仓位分配模式")
    config = {} if config is None else config
    if not isinstance(config, dict) or set(config) - {
        "tiers",
        "missing_score",
        "risk_budget_pct",
        "max_position_pct",
    }:
        raise ValueError("仓位配置包含不支持的字段")
    tiers = config.get("tiers", DEFAULT_TIERS)
    if not isinstance(tiers, list) or not 1 <= len(tiers) <= 20:
        raise ValueError("评分档位必须包含 1–20 档")
    normalized = []
    for tier in tiers:
        if not isinstance(tier, dict) or set(tier) != {"min_score", "multiplier"}:
            raise ValueError("评分档位必须指定最低分和仓位系数")
        normalized.append(
            {
                "min_score": _bounded(tier["min_score"], "最低评分", 0, 100),
                "multiplier": _bounded(tier["multiplier"], "仓位系数", 0, 1),
            }
        )
    normalized.sort(key=lambda tier: tier["min_score"])
    if len({tier["min_score"] for tier in normalized}) != len(normalized):
        raise ValueError("评分档位最低分不能重复")
    if any(a["multiplier"] > b["multiplier"] for a, b in pairwise(normalized)):
        raise ValueError("评分越高，仓位系数不能降低")
    missing = config.get("missing_score", "skip")
    if missing not in {"fixed", "skip"}:
        raise ValueError("缺少评分时必须选择固定仓位或跳过")
    max_pct = config.get("max_position_pct")
    return {
        "tiers": normalized,
        "missing_score": missing,
        "risk_budget_pct": _bounded(
            config.get("risk_budget_pct", 1), "单笔风险预算百分比", 0.01, 10
        ),
        "max_position_pct": _bounded(max_pct, "单票最高仓位百分比", 0.01, 100)
        if max_pct is not None
        else None,
    }


def score_value(value) -> float | None:
    """Only scores on the documented 0–100 scale are usable for sizing."""
    value = _finite(value)
    return value if value is not None and 0 <= value <= 100 else None


def market_multiplier(
    frame: pl.DataFrame, day: str | date, quote_status: dict, *, intraday: bool
) -> float | None:
    """Use the same market breadth/MA20 stance as the overview, from an existing frame."""
    required = {"symbol", "date", "change_pct", "close", "ma20"}
    if not required <= set(frame.columns):
        return None
    day = date.fromisoformat(day) if isinstance(day, str) else day
    if frame["date"].min() != day or frame["date"].max() != day:
        return None
    if intraday and (
        quote_status.get("mode") != "full_market"
        or not quote_status.get("running")
        or quote_status.get("paused")
        or quote_status.get("quote_age_ms") is None
        or not 0 <= quote_status["quote_age_ms"] <= 120_000
    ):
        return None
    if not intraday and not quote_status.get("final_sync_done"):
        return None
    valid = (
        frame.select(*sorted(required))
        .unique("symbol")
        .filter(
            pl.col("change_pct").is_finite()
            & pl.col("close").is_finite()
            & pl.col("ma20").is_finite()
            & (pl.col("ma20") > 0)
        )
    )
    if valid.height < 1000:
        return None
    values = valid.select(
        (pl.col("change_pct") > 0).sum().alias("up"),
        (pl.col("change_pct") < 0).sum().alias("down"),
        pl.col("change_pct").median().alias("median_pct"),
        (pl.col("close") > pl.col("ma20")).mean().alias("above_ma20"),
    ).row(0, named=True)
    overview = {
        "as_of": day.isoformat(),
        "quote_status": quote_status,
        "breadth": {
            "total": valid.height,
            "up": values["up"],
            "down": values["down"],
            "median_pct": values["median_pct"],
        },
        "trend": {"above_ma20_pct": values["above_ma20"] * 100},
    }
    signal = position_signal(
        overview, datetime.combine(day, datetime.min.time(), tzinfo=CN_TZ), historical=True
    )
    return {"attack": 1.0, "neutral": 0.8, "defense": 0.5}.get(signal.get("stance"))


def allocation_plan(
    snapshot: dict,
    candidates: list[tuple[str, float | None]],
    *,
    equity: float,
    available: float,
    capacity: float,
    base_pct: float,
    hard_caps: dict[str, float] | None = None,
    stop_distances: dict[str, float] | None = None,
    market_multiplier: float | None = None,
) -> dict[str, dict]:
    """Compute order budgets in ranked order. Unallocated cash remains available."""
    mode = snapshot.get("sizing_mode", "fixed")
    config = normalize_sizing(mode, snapshot.get("sizing_config"))
    scores = {symbol: score_value(score) for symbol, score in candidates}
    hard_caps = hard_caps or {}
    stop_distances = stop_distances or {}
    max_pct = config["max_position_pct"]
    limit = max_pct / 100 if max_pct is not None else base_pct
    pool = min(max(0, available), max(0, capacity))
    market = _finite(market_multiplier)
    market = min(1.0, max(0.0, market)) if market is not None else 1.0
    weights = {symbol: score if score is not None else 0.0 for symbol, score in scores.items()}
    weighted_total = sum(weights.values())
    weighted_count = sum(score is not None for score in scores.values())
    plans = {}
    for symbol, score in scores.items():
        cap = min(limit, hard_caps.get(symbol, 1.0), snapshot.get("paper_max_position_pct") or 1.0)
        target = min(base_pct, cap)
        multiplier = 1.0
        reason = ""
        if mode != "fixed":
            if score is None:
                if config["missing_score"] == "skip":
                    target = multiplier = 0.0
                    reason = "缺少有效评分，跳过买入"
                else:
                    reason = "缺少有效评分，按固定基准"
            elif mode == "score_weight":
                multiplier = (
                    weights[symbol] * weighted_count / weighted_total if weighted_total else 0.0
                )
                target = min(cap, base_pct * multiplier)
            else:
                multiplier = next(
                    (
                        tier["multiplier"]
                        for tier in reversed(config["tiers"])
                        if score >= tier["min_score"]
                    ),
                    0.0,
                )
                target = min(cap, base_pct * multiplier)
        if mode == "risk_adjusted" and target > 0:
            stop = _finite(stop_distances.get(symbol))
            if stop is None or not 0 < stop < 1:
                target = 0.0
                reason = "缺少有效初始止损距离，跳过买入"
            else:
                target = min(target, config["risk_budget_pct"] / 100 / stop) * market
                reason = (
                    f"止损距离 {stop:.2%}，风险预算 {config['risk_budget_pct']:g}%，市场系数 {market:g}"
                    + ("（市场数据不足）" if market_multiplier is None else "")
                )
        # Daily equal and weighted allocation share scarce cash across the batch.
        # Intraday fixed keeps its existing first-eligible-order semantics.
        if mode == "score_weight" or (
            mode == "fixed" and snapshot.get("execution_mode") != "intraday"
        ):
            batch_base = min(
                base_pct, max(0, min(available, capacity)) / max(equity, 1e-9) / max(1, len(scores))
            )
            target = min(target, batch_base * multiplier)
        budget = max(0.0, min(pool, equity * target))
        pool -= budget
        score_text = f"{score:.2f}" if score is not None else "无有效评分"
        detail = f"{MODE_LABELS[mode]} · 评分 {score_text} · 仓位系数 {multiplier:.3f} · 目标仓位 {target:.2%} · 预算 {budget:,.2f}元"
        if reason:
            detail += f" · {reason}"
        plans[symbol] = {
            "budget": budget,
            "score": score,
            "multiplier": multiplier,
            "target_pct": target,
            "detail": detail,
        }
    return plans
