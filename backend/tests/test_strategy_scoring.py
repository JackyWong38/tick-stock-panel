import math
from dataclasses import replace
from datetime import date, timedelta
from types import SimpleNamespace

import polars as pl
import pytest

from app.backtest.matrix import MatrixComputeCache, build_market_data_matrix, matrix_feature
from app.backtest.strategy import StrategyBacktestService
from app.strategy.engine import StrategyEngine, _sizing_scores_for_strategy
from app.strategy.scoring import (
    effective_scoring,
    materialize_scoring_columns,
    scoring_dependencies,
)


def _candidates() -> pl.DataFrame:
    return pl.DataFrame({
        "symbol": ["A", "B"],
        "date": [date(2024, 1, 2)] * 2,
        "close": [11.0, 12.0],
        "ma20": [10.0, 10.0],
        "vol_ratio_5d": [2.0, 1.0],
    })


@pytest.mark.parametrize(("factor", "expected", "fallback"), [
    ("vwap_bias", 0.0, -0.5),
    ("log_float_mv", 2.302585093, 1.609437912),
])
def test_quote_factors_match_across_frame_matrix_and_cache(factor, expected, fallback):
    frame = _candidates().with_columns(
        pl.lit(5.0).alias("close"), pl.lit(5.0).alias("open"),
        pl.lit(5.0).alias("high"), pl.lit(5.0).alias("low"),
        pl.Series("raw_close", [10.0, None]),
        pl.lit(1.0).alias("volume"), pl.lit(1000.0).alias("amount"),
        pl.lit(1.0).alias("turnover_rate"),
    )
    fields = {"raw_close", "amount", "turnover_rate"}
    market = build_market_data_matrix(frame, field_columns=fields)
    legacy = build_market_data_matrix(frame.drop("raw_close"), field_columns=fields - {"raw_close"})
    revised = replace(market, fields={**market.fields, "raw_close": market.field("raw_close") * 2})
    cache = MatrixComputeCache(max_bytes=1024 * 1024)

    results = materialize_scoring_columns(frame, {factor})[factor].to_list()
    assert results[0] == pytest.approx(expected)
    assert results[1] is None
    with cache.activate(market):
        values = matrix_feature(market, factor)
        assert values[0, 0] == pytest.approx(expected)
        assert math.isnan(values[0, 1])
        assert matrix_feature(market, factor) is values
        assert matrix_feature(revised, factor)[0, 0] != pytest.approx(expected)
    assert matrix_feature(legacy, factor)[0, 0] == pytest.approx(fallback)
    assert "raw_close" in scoring_dependencies({factor: 1.0})
    assert "raw_close" not in scoring_dependencies({"rsi_14": 1.0})


def test_virtual_scoring_is_shared_and_does_not_add_virtual_column():
    weights = {"ma20_bias": 0.6, "vol_ratio_5d": 0.4}
    realtime = StrategyEngine._apply_scoring(_candidates(), weights)
    strategy = SimpleNamespace(meta={"scoring": weights, "order_by": "score"})
    backtest = StrategyBacktestService._apply_score(_candidates(), strategy, None)

    assert realtime["score"].to_list() == pytest.approx([40.0, 60.0])
    assert backtest["score"].to_list() == pytest.approx([40.0, 60.0])
    assert "ma20_bias" not in realtime.columns
    assert "ma20_bias" not in backtest.columns


def test_scoring_reweights_only_available_fields():
    scored = StrategyEngine._apply_scoring(
        _candidates().drop("ma20"),
        {"ma20_bias": 0.6, "vol_ratio_5d": 0.4},
    )

    assert scored["score"].to_list() == pytest.approx([100.0, 0.0])


def test_scoring_can_prefer_lower_factor_values():
    scored = StrategyEngine._apply_scoring(
        _candidates(),
        {"ma20_bias": 0.6, "vol_ratio_5d": 0.4},
        {"ma20_bias": "low"},
    )

    assert scored["score"].to_list() == pytest.approx([100.0, 0.0])


def test_scoring_uses_average_percentile_ranks_and_keeps_missing_values_unscored():
    frame = pl.DataFrame({
        "symbol": list("ABCDEFGH"),
        "date": [date(2024, 1, 2)] * 6 + [date(2024, 1, 3)] * 2,
        "vol_ratio_5d": [1.0, 2.0, 2.0, 100.0, None, float("nan"), 3.0, None],
    })

    high = StrategyEngine._apply_scoring(frame, {"vol_ratio_5d": 1.0})
    low = StrategyEngine._apply_scoring(
        frame, {"vol_ratio_5d": 1.0}, {"vol_ratio_5d": "low"}
    )

    assert high["score"].to_list() == [0.0, 50.0, 50.0, 100.0, None, None, 50.0, None]
    assert low["score"].to_list() == [100.0, 50.0, 50.0, 0.0, None, None, 50.0, None]


def test_invalid_scoring_weights_fail_closed():
    with pytest.raises(ValueError, match="非负有限数值"):
        StrategyEngine._apply_scoring(_candidates(), {"vol_ratio_5d": float("nan")})

    with pytest.raises(ValueError, match="非负有限数值"):
        StrategyEngine._apply_scoring(_candidates(), {"vol_ratio_5d": -1.0})


def test_sizing_scores_preserve_native_units_and_leave_unscored_matrix_strategies_empty():
    raw = {"A": 2.0, "B": -1.0, "C": 2.0}

    assert _sizing_scores_for_strategy(
        "book_sentiment_wj01_strongest_core", {}, "matrix_native", raw,
        configured_scoring=False,
    ) == {"A": 2.0, "C": 2.0}
    assert _sizing_scores_for_strategy(
        "future_matrix", {"sizing_score_kind": "absolute"}, "matrix_native",
        {"A": 100.00001, "B": 101.0, "C": float("nan")}, configured_scoring=False,
    ) == {"A": 100.0}
    assert _sizing_scores_for_strategy(
        "leader_board_1_to_2", {}, "minute_filter", raw,
        configured_scoring=False,
    ) == {"A": 2.0, "C": 2.0}
    assert _sizing_scores_for_strategy(
        "mined_factor_example", {}, "matrix_native", raw,
        configured_scoring=False,
    ) == {"A": 2.0, "C": 2.0}
    assert _sizing_scores_for_strategy(
        "book_sentiment_e02_close_confirmation", {}, "matrix_native", raw,
        configured_scoring=False,
    ) == {"A": 75.0, "B": 0.0, "C": 75.0}
    assert _sizing_scores_for_strategy(
        "claude_neighbor_breakout_entry", {}, "matrix_native", raw,
        configured_scoring=False,
    ) == {"A": 75.0, "B": 0.0, "C": 75.0}
    assert _sizing_scores_for_strategy(
        "claude_neighbor_wash_air_pocket", {}, "matrix_native", raw,
        configured_scoring=False,
    ) == {}
    assert _sizing_scores_for_strategy(
        "book_wyckoff_w01", {}, "matrix_native", raw,
        configured_scoring=False,
    ) == {}
    assert _sizing_scores_for_strategy(
        "book_tactics_c1_keypoint_daily", {}, "matrix_native", raw,
        configured_scoring=False,
    ) == {}
    assert _sizing_scores_for_strategy(
        "future_matrix", {"sizing_score_kind": "relative"}, "matrix_native", raw,
        configured_scoring=False,
    ) == {"A": 75.0, "B": 0.0, "C": 75.0}
    assert _sizing_scores_for_strategy(
        "future_matrix", {"sizing_score_kind": "none"}, "matrix_native", raw,
        configured_scoring=True,
    ) == {}
    assert _sizing_scores_for_strategy(
        "book_sentiment_e02_close_confirmation", {}, "matrix_native", {"A": 0.0, "B": 0.0},
        configured_scoring=False,
    ) == {"A": 50.0, "B": 50.0}


def test_backtest_scoring_matches_live_percentile_scores_and_missing_values():
    frame = pl.DataFrame({
        "symbol": list("ABCDEFGH"),
        "date": [date(2024, 1, 2)] * 6 + [date(2024, 1, 3)] * 2,
        "close": [10.0] * 8,
        "vol_ratio_5d": [1.0, 2.0, 2.0, 100.0, None, float("nan"), 3.0, None],
    })
    strategy = SimpleNamespace(meta={
        "scoring": {"vol_ratio_5d": 1.0},
        "order_by": "score",
        "descending": True,
    })

    live = StrategyEngine._apply_scoring(frame, strategy.meta["scoring"])
    backtest = StrategyBacktestService._apply_score(frame, strategy, None)

    assert backtest["score"].to_list() == live["score"].to_list()


def test_backtest_scoring_uses_saved_direction_and_replacement():
    strategy = SimpleNamespace(meta={
        "scoring": {"ma20_bias": 1.0},
        "order_by": "score",
        "descending": True,
    })

    scored = StrategyBacktestService._apply_score(
        _candidates(),
        strategy,
        {
            "scoring": {"vol_ratio_5d": 1.0},
            "scoring_directions": {"vol_ratio_5d": "low"},
            "scoring_replace": True,
        },
    )

    assert scored["score"].to_list() == pytest.approx([0.0, 100.0])


def test_realtime_scoring_materializes_rolling_factor_from_history():
    start = date(2024, 1, 1)
    history = pl.DataFrame({
        "symbol": [symbol for offset in range(11) for symbol in ("A", "B")],
        "date": [start + timedelta(days=offset) for offset in range(11) for _ in range(2)],
        "volume": [
            20.0 if symbol == "A" and offset == 10 else 10.0
            for offset in range(11)
            for symbol in ("A", "B")
        ],
    })
    current = history.filter(pl.col("date") == start + timedelta(days=10))

    scored_current, scored_history = StrategyEngine._materialize_scoring_frames(
        current,
        history,
        {"vol_ratio_10d": 1.0},
    )

    assert scored_current is not None
    assert scored_history is not None
    assert scored_current.sort("symbol")["vol_ratio_10d"].to_list() == pytest.approx([2.0, 1.0])
    assert scored_history["vol_ratio_10d"].drop_nulls().len() == 2


def test_effective_scoring_keeps_legacy_merge_and_supports_full_replace():
    defaults = {"momentum_20d": 0.6, "vol_ratio_5d": 0.4}

    assert effective_scoring(defaults, {"scoring": {"vol_ratio_5d": 0.8}}) == {
        "momentum_20d": 0.6,
        "vol_ratio_5d": 0.8,
    }
    assert effective_scoring(defaults, {
        "scoring": {"rsi_14": 1.0},
        "scoring_replace": True,
    }) == {"rsi_14": 1.0}
    assert effective_scoring(defaults, {
        "scoring": {},
        "scoring_replace": True,
    }) == {}
