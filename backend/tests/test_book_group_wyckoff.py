from __future__ import annotations

from datetime import date, timedelta

import polars as pl

from app.backtest.matrix import build_market_data_matrix
from app.strategy.book_groups.wyckoff import GROUP_NAME, STRATEGIES, resources
from app.strategy.book_groups.wyckoff_rules import WyckoffMatrixStrategy
from app.strategy.engine import StrategyEngine


def _matrix(
    last: tuple[float, float, float, float, float] | None = None,
    *,
    tail: list[tuple[float, float, float, float, float]] | None = None,
):
    start = date(2026, 1, 5)
    rows = [
        {
            "symbol": "600000.SH",
            "date": start + timedelta(days=i),
            "open": 10.0,
            "high": 10.2,
            "low": 9.8,
            "close": 10.0,
            "volume": 1_000.0,
        }
        for i in range(24)
    ]
    trailing = tail if tail is not None else ([last] if last is not None else [])
    for offset, bar in enumerate(trailing):
        open_, high, low, close, volume = bar
        rows.append(
            {
                "symbol": "600000.SH",
                "date": start + timedelta(days=24 + offset),
                "open": open_,
                "high": high,
                "low": low,
                "close": close,
                "volume": volume,
            }
        )
    return build_market_data_matrix(pl.DataFrame(rows))


def test_resource_contract_has_all_thirty_w_rules_and_loads(tmp_path):
    bundle = resources()
    assert GROUP_NAME == "威科夫 2.0"
    assert len(STRATEGIES) == 30
    assert len(bundle) == 31  # 30 strategy modules and one shared helper
    assert set(bundle) == {"_book_wyckoff_rules.py", *(f"{item.id}.py" for item in STRATEGIES)}
    for filename, source in bundle.items():
        assert "\\" not in filename and "/" not in filename
        compile(source, filename, "exec")
        (tmp_path / filename).write_text(source, encoding="utf-8")

    engine = StrategyEngine([tmp_path])
    assert not engine.load_errors()
    assert len(engine._strategies) == 30
    assert all(engine.get(spec.id).meta["tags"][0] == GROUP_NAME for spec in STRATEGIES)
    assert all(engine.get(spec.id).execution_backend == "matrix_native" for spec in STRATEGIES)


def test_spring_needs_reclaim_and_strong_close():
    spring = WyckoffMatrixStrategy("w07").compute_signals(
        _matrix((9.9, 10.1, 9.6, 10.0, 2_000.0)), {}
    )
    rejected_undercut = WyckoffMatrixStrategy("w07").compute_signals(
        _matrix((9.8, 9.9, 9.5, 9.7, 2_000.0)), {}
    )
    assert spring.entry[-1, 0] == 1
    assert rejected_undercut.entry[-1, 0] == 0


def test_sos_breakout_requires_wide_high_volume_close():
    matrix = _matrix((10.1, 10.6, 10.0, 10.55, 2_000.0))
    signals = WyckoffMatrixStrategy("w09").compute_signals(matrix, {})
    assert signals.entry[-1, 0] == 1


def test_future_bar_does_not_rewrite_prior_sos_signal():
    breakout = (10.1, 10.6, 10.0, 10.55, 2_000.0)
    single = WyckoffMatrixStrategy("w09").compute_signals(_matrix(breakout), {})
    extended = WyckoffMatrixStrategy("w09").compute_signals(
        _matrix(tail=[breakout, (10.5, 12.0, 9.0, 11.5, 50_000.0)]), {}
    )
    assert single.entry[-1, 0] == extended.entry[-2, 0] == 1


def test_low_volume_retest_and_failed_breakout_are_separate_actions():
    retest = _matrix(
        tail=[
            (10.1, 10.4, 10.0, 10.3, 2_000.0),
            (10.25, 10.3, 10.15, 10.2, 1_000.0),
            (10.2, 10.3, 10.18, 10.25, 700.0),
        ]
    )
    retest_signals = WyckoffMatrixStrategy("w08").compute_signals(retest, {})
    assert retest_signals.entry[-1, 0] == 1

    failure = _matrix(
        tail=[
            (10.2, 10.5, 10.1, 10.4, 2_000.0),
            (10.25, 10.3, 10.0, 10.1, 1_500.0),
        ]
    )
    failure_signals = WyckoffMatrixStrategy("w10").compute_signals(failure, {})
    assert failure_signals.entry[-1, 0] == 0
    assert failure_signals.exit[-1, 0] == 1


def test_no_chase_filter_rejects_large_gap_and_accepts_small_gap():
    small_gap = WyckoffMatrixStrategy("w30").compute_signals(
        _matrix((10.1, 10.6, 10.0, 10.55, 2_000.0)), {}
    )
    large_gap = WyckoffMatrixStrategy("w30").compute_signals(
        _matrix((10.3, 10.7, 10.2, 10.6, 2_000.0)), {}
    )
    assert small_gap.entry[-1, 0] == 1
    assert large_gap.entry[-1, 0] == 0


def test_profile_and_order_flow_rules_stay_disabled_without_source_data():
    matrix = _matrix((10.2, 10.6, 9.5, 10.5, 10_000.0))
    for variant in ("w17", "w18", "w19", "w21", "w22", "w23", "w24", "w25", "w29"):
        signals = WyckoffMatrixStrategy(variant).compute_signals(matrix, {})
        assert not signals.entry.any(), variant
        assert not signals.exit.any(), variant
