"""Compare frozen, date-aligned portfolio results and propose a shadow challenger."""
from __future__ import annotations

import argparse
import json
from datetime import date
from pathlib import Path

import numpy as np

from app.strategy.leader_board_flow_rules import FLOW_DEFAULTS
from app.strategy.leader_board_rules import DEFAULTS, Setup

TRAIN, VALIDATE, HOLDOUT = 120, 30, 60


def parameter_grid(boards: int) -> dict[str, Setup]:
    base = DEFAULTS[boards]
    return {
        "default": base,
        "higher_gap": Setup(base.gap_min + 0.5, base.gap_max, base.amount_ratio_min),
        "lower_gap_ceiling": Setup(base.gap_min, base.gap_max - 0.5, base.amount_ratio_min),
        "more_auction_amount": Setup(base.gap_min, base.gap_max, base.amount_ratio_min + 1),
        "less_auction_amount": Setup(base.gap_min, base.gap_max, base.amount_ratio_min - 0.5),
    }


def flow_parameter_grid(boards: int) -> dict[str, dict]:
    flow = FLOW_DEFAULTS[boards]
    base = {"same_time_volume_min": flow.same_time_volume_min, "above_vwap_pct": flow.above_vwap_pct,
            "max_reseal_minutes": flow.max_reseal_minutes, "require_orderflow": False}
    return {
        "default": base,
        "more_same_time_volume": {**base, "same_time_volume_min": flow.same_time_volume_min + 0.20},
        "more_vwap_support": {**base, "above_vwap_pct": flow.above_vwap_pct + 10},
        "faster_reseal": {**base, "max_reseal_minutes": flow.max_reseal_minutes - 1},
        "require_verified_orderflow": {**base, "require_orderflow": True},
    }


def _metrics(values: np.ndarray) -> dict:
    daily, stress, wins, closed, orders, fills = values.T
    wealth = np.cumprod(1 + daily)
    peaks = np.maximum.accumulate(np.r_[1.0, wealth])[1:]
    drawdown = float(np.max(1 - wealth / peaks))
    payoff_floor = float(np.sort(daily)[:max(1, len(daily) // 20)].mean())
    return {
        "daily_net": float(daily.mean()), "daily_stress": float(stress.mean()),
        "drawdown": drawdown, "tail_daily_net": payoff_floor,
        "win_rate": float(wins.sum() / closed.sum()) if closed.sum() else None,
        "closed_trades": int(closed.sum()), "active_days": int(np.count_nonzero(orders)),
        "fill_rate": float(fills.sum() / orders.sum()) if orders.sum() else 0.0,
        "score": float(daily.mean() - 0.03 * drawdown + 0.05 * payoff_floor),
    }


def _paired_interval(candidate: np.ndarray, champion: np.ndarray) -> dict:
    rng = np.random.default_rng(711)
    n = len(candidate)
    block = 5
    starts = rng.integers(0, n - block + 1, size=(2000, (n + block - 1) // block))
    indices = (starts[:, :, None] + np.arange(block)).reshape(2000, -1)[:, :n]
    daily, stress = candidate[indices, 0], candidate[indices, 1]
    closed = candidate[indices, 3].sum(axis=1)
    control_closed = champion[indices, 3].sum(axis=1)
    valid = (closed > 0) & (control_closed > 0)
    win_gain = candidate[indices[valid], 2].sum(axis=1) / closed[valid]
    win_gain -= champion[indices[valid], 2].sum(axis=1) / control_closed[valid]
    return {
        "daily_net_lcb": float(np.quantile(daily.mean(axis=1), 0.05)),
        "daily_stress_lcb": float(np.quantile(stress.mean(axis=1), 0.05)),
        "daily_net_gain_lcb": float(np.quantile((daily - champion[indices, 0]).mean(axis=1), 0.05)),
        "win_rate_gain_lcb": float(np.quantile(win_gain, 0.05)) if valid.mean() >= 0.95 else None,
    }


def _read_series(rows: list[dict]) -> tuple[list[date], np.ndarray]:
    days = [date.fromisoformat(row["date"]) for row in rows]
    if days != sorted(set(days)):
        raise ValueError("每日结果须按唯一交易日升序排列")
    values = np.asarray([
        [row[key] for key in ("net", "stress_net", "wins", "closed", "orders", "filled_orders")]
        for row in rows
    ], dtype=float).reshape(-1, 6)
    if not np.isfinite(values).all() or (values[:, :2] <= -1).any():
        raise ValueError("收益必须为可核验的有限日收益小数")
    counts = values[:, 2:]
    if (counts < 0).any() or not np.equal(counts, np.floor(counts)).all() or (
        (counts[:, 0] > counts[:, 1]) | (counts[:, 3] > counts[:, 2])
    ).any():
        raise ValueError("成交、委托或已平仓胜率计数不一致")
    return days, values


def propose(payload: dict) -> dict:
    boards = payload["prior_boards"]
    variants = payload["variants"]
    champion_id = payload["champion"]
    study = payload.get("study_version", "base_v1")
    if study == "base_v1":
        grid = {name: setup._asdict() for name, setup in parameter_grid(boards).items()}
    elif study == "flow_v2":
        grid = flow_parameter_grid(boards)
    else:
        raise ValueError("未知策略研究版本")
    if set(variants) != set(grid) or champion_id not in grid:
        raise ValueError("请提交同一连板分组的全部预注册参数以及现行版本")
    if not all(payload.get(key) for key in ("data_version", "replay_version", "rule_version")):
        raise ValueError("缺少行情、成交重放或交易规则版本")
    if payload.get("execution_evidence") not in {"queue_replay", "broker_fills"}:
        return {"status": "retain", "reason": "缺少排队重放或券商实际成交证据"}
    days, _ = _read_series(variants[champion_id])
    if len(days) < TRAIN + VALIDATE + HOLDOUT:
        return {"status": "retain", "reason": "有效历史不足 210 个已对账交易日"}
    holdout_start = days[-HOLDOUT]
    last_examined = payload.get("last_examined_holdout_end")
    if last_examined and holdout_start <= date.fromisoformat(last_examined):
        return {"status": "retain", "reason": "封存检验区段与已打开区段重叠"}
    aligned = {}
    for name, rows in variants.items():
        variant_days, values = _read_series(rows)
        if days != variant_days:
            raise ValueError("参数版本须使用同交易日、同初始资本的组合日收益")
        aligned[name] = values[-(TRAIN + VALIDATE + HOLDOUT):]
    first, second = TRAIN, TRAIN + VALIDATE
    # Rank on training only and advance a single challenger. The holdout never selects parameters.
    challenger = max(sorted(set(grid) - {champion_id}), key=lambda name: _metrics(aligned[name][:first])["score"])
    current, candidate = aligned[champion_id], aligned[challenger]
    validation, benchmark = _metrics(candidate[first:second]), _metrics(current[first:second])
    if (validation["closed_trades"] < 15 or validation["active_days"] < 12 or validation["daily_stress"] <= 0
            or validation["score"] <= benchmark["score"]):
        return {"status": "retain", "reason": "训练领先参数未通过验证期", "candidate": challenger}
    out, base = _metrics(candidate[second:]), _metrics(current[second:])
    evidence = _paired_interval(candidate[second:], current[second:])
    passed = (out["active_days"] >= 25 and out["closed_trades"] >= 40 and out["fill_rate"] >= 0.20
              and out["drawdown"] <= 0.03 and out["drawdown"] <= base["drawdown"] + 0.003
              and all(value is not None and value > 0 for value in evidence.values()))
    return {"status": "shadow_candidate" if passed else "retain", "candidate": challenger,
            "params": grid[challenger], "study_version": study, "champion": champion_id, "holdout": out, "benchmark": base,
            "evidence": evidence, "holdout_start": holdout_start.isoformat(), "holdout_end": days[-1].isoformat(),
            "versions": {key: payload[key] for key in ("data_version", "replay_version", "rule_version")}}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("results", type=Path)
    args = parser.parse_args()
    print(json.dumps(propose(json.loads(args.results.read_text(encoding="utf-8"))), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
