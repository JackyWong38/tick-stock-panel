from datetime import date

import polars as pl
import pytest

from app.custom.paper_execution.sizing import allocation_plan, market_multiplier, normalize_sizing


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        ("fixed", (20_000, 20_000)),
        ("score_tier", (20_000, 8_000)),
        ("score_weight", (20_000, 16_000)),
        ("risk_adjusted", (5_000, 4_000)),
    ],
)
def test_four_modes(mode, expected):
    plans = allocation_plan(
        {"sizing_mode": mode},
        [("high", 90), ("low", 60)],
        equity=100_000,
        available=100_000,
        capacity=100_000,
        base_pct=0.2,
        stop_distances={"high": 0.1, "low": 0.05},
        market_multiplier=0.5,
    )
    assert [plan["budget"] for plan in plans.values()] == pytest.approx(expected)


def test_missing_score_and_stop_have_explicit_behavior():
    candidates = [("missing", None), ("nan", float("nan")), ("zero", 0), ("valid", 90)]
    args = dict(equity=100_000, available=100_000, capacity=100_000, base_pct=0.2)
    plans = allocation_plan({"sizing_mode": "score_tier"}, candidates, **args)
    assert plans["missing"]["budget"] == plans["nan"]["budget"] == 0
    assert plans["zero"]["budget"] == pytest.approx(4000)
    plans = allocation_plan(
        {"sizing_mode": "score_tier", "sizing_config": {"missing_score": "fixed"}},
        candidates,
        **args,
    )
    assert plans["missing"]["budget"] == 20_000
    plans = allocation_plan({"sizing_mode": "risk_adjusted"}, [("valid", 90)], **args)
    assert plans["valid"]["budget"] == 0
    assert "止损距离" in plans["valid"]["detail"]


def test_weighted_cap_cash_and_strategy_limit():
    plans = allocation_plan(
        {"sizing_mode": "score_weight", "sizing_config": {"max_position_pct": 40}},
        [("a", 90), ("b", 10)],
        equity=100_000,
        available=40_000,
        capacity=30_000,
        base_pct=0.2,
        hard_caps={"a": 0.21, "b": 0.1},
    )
    assert plans["a"]["budget"] == pytest.approx(21_000)
    assert plans["b"]["budget"] == pytest.approx(3_000)


@pytest.mark.parametrize(
    "config",
    [
        {"missing_score": "unknown"},
        {"max_position_pct": 101},
        {"risk_budget_pct": float("inf")},
        {"tiers": [{"min_score": 0, "multiplier": 1}, {"min_score": 50, "multiplier": 0.5}]},
    ],
)
def test_invalid_configs(config):
    with pytest.raises(ValueError):
        normalize_sizing("score_tier", config)


def test_market_stance_uses_valid_full_market_frame():
    day = date(2026, 12, 18)
    frame = pl.DataFrame(
        {
            "symbol": [str(i) for i in range(1000)],
            "date": [day] * 1000,
            "change_pct": [-0.03] * 1000,
            "close": [9.0] * 1000,
            "ma20": [10.0] * 1000,
        }
    )
    status = {"final_sync_done": True}
    assert market_multiplier(frame, day, status, intraday=False) == 0.5
    assert market_multiplier(frame.head(99), day, status, intraday=False) is None
    assert market_multiplier(frame, day, {}, intraday=True) is None
