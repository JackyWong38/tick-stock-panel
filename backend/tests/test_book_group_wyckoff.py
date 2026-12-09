from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal

import polars as pl
import pytest

from app.backtest.matrix import build_market_data_matrix
from app.strategy.book_groups.wyckoff import GROUP_NAME, STRATEGIES, resources
from app.strategy.book_groups.wyckoff_order_flow import (
    FootprintBar,
    TradeDataError,
    build_footprint,
    build_session_profiles,
    build_volume_profile,
    calculate_vwap,
    compare_value_profiles,
    control_test_sequence,
    diagonal_imbalance_clusters,
    evaluate_order_flow,
    evaluate_order_flow_batch,
    find_naked_vpocs,
    find_untested_developing_vpocs,
    footprint_evidence,
)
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
    assert len(bundle) == 31  # 30 strategy modules and one OHLCV-safe helper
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
    for variant in ("w17", "w18", "w19", "w20", "w21", "w22", "w23", "w24", "w25", "w26", "w29"):
        signals = WyckoffMatrixStrategy(variant).compute_signals(matrix, {})
        assert not signals.entry.any(), variant
        assert not signals.exit.any(), variant


def _trades(day: date, levels: list[tuple[str, int, int, str | None]]):
    return [
        {
            "symbol": "600000.SH",
            "timestamp": datetime.fromisoformat(f"{day.isoformat()}T{clock}"),
            "price": price,
            "volume": shares,
            "aggressor_side": side,
        }
        for clock, price, shares, side in levels
    ]


def test_volume_profile_uses_real_trade_prices_and_68_2_percent_value_area():
    tape = _trades(
        date(2026, 2, 2),
        [
            ("09:30:00", 10.00, 50, None),
            ("09:31:00", 10.01, 30, None),
            ("09:32:00", 10.02, 20, None),
            ("09:33:00", 10.03, 10, None),
            ("09:34:00", 10.04, 5, None),
        ],
    )
    profile = build_volume_profile(tape, tick_size="0.01")
    assert profile.total_volume_shares == 115
    assert profile.poc == Decimal("10.00")
    assert profile.val == Decimal("10.00")
    assert profile.vah == Decimal("10.01")
    assert profile.price_volume_shares == {1000: 50, 1001: 30, 1002: 20, 1003: 10, 1004: 5}


def test_profile_fails_closed_on_non_tick_price_or_non_session_timestamp():
    off_tick = _trades(date(2026, 2, 2), [("09:30:00", 10.005, 100, None)])
    with pytest.raises(TradeDataError, match="not aligned"):
        build_volume_profile(off_tick, tick_size="0.01")

    lunch = _trades(date(2026, 2, 2), [("12:00:00", 10.00, 100, None)])
    with pytest.raises(TradeDataError, match="outside A-share continuous sessions"):
        build_volume_profile(lunch, tick_size="0.01")


def test_vwap_is_trade_price_weighted_and_not_typical_bar_price():
    tape = _trades(
        date(2026, 2, 2),
        [("09:30:00", 10.00, 100, None), ("09:31:00", 10.10, 300, None)],
    )
    vwap = calculate_vwap(tape)[0]
    assert vwap.volume_shares == 400
    assert vwap.vwap == Decimal("10.075")


def test_footprint_uses_ask_bid_trade_sides_and_diagonal_imbalance():
    tape = _trades(
        date(2026, 2, 2),
        [
            ("09:30:00", 10.00, 100, "buy"),
            ("09:31:00", 10.01, 120, "buy"),
            ("09:32:00", 10.02, 200, "buy"),
            ("09:33:00", 10.00, 300, "sell"),
        ],
    )
    footprint = build_footprint(tape, tick_size="0.01", interval_minutes=5)[0]
    assert footprint.delta_shares == 120
    clusters = diagonal_imbalance_clusters(footprint, ratio=2)
    assert [(item.direction, item.ticks) for item in clusters] == [("sell", (1000,))]
    evidence = footprint_evidence(footprint, ratio=2, high_volume=True)
    assert evidence.sell_initiative_candidate
    assert not evidence.buy_initiative_candidate


def test_footprint_requires_aggressor_side_and_refuses_lunch_break_buckets():
    unknown = _trades(date(2026, 2, 2), [("09:30:00", 10.00, 100, None)])
    with pytest.raises(TradeDataError, match="aggressor_side is required"):
        build_footprint(unknown, tick_size="0.01")

    lunch_cross = _trades(date(2026, 2, 2), [("12:30:00", 10.00, 100, "buy")])
    with pytest.raises(TradeDataError, match="outside A-share continuous sessions"):
        build_footprint(lunch_cross, tick_size="0.01", interval_minutes=60)

    closing_auction = _trades(date(2026, 2, 2), [("14:57:00", 10.00, 100, "buy")])
    with pytest.raises(TradeDataError, match="outside A-share continuous sessions"):
        build_footprint(closing_auction, tick_size="0.01")


def test_control_test_sequence_requires_volume_regime_and_later_initiative():
    day = date(2026, 2, 2)
    start = datetime(2026, 2, 2, 9, 30)
    control = FootprintBar(
        "600000.SH",
        day,
        0,
        start,
        Decimal("0.01"),
        1000,
        1002,
        1000,
        1002,
        {1000: 50},
        {1001: 100, 1002: 100},
    )
    test = FootprintBar(
        "600000.SH",
        day,
        1,
        start.replace(minute=35),
        Decimal("0.01"),
        1001,
        1002,
        1001,
        1001,
        {1001: 10},
        {1002: 10},
    )
    trigger = FootprintBar(
        "600000.SH",
        day,
        2,
        start.replace(minute=40),
        Decimal("0.01"),
        1000,
        1002,
        1000,
        1002,
        {1000: 50},
        {1001: 120, 1002: 100},
    )
    qualified = control_test_sequence(
        control,
        test,
        trigger,
        direction="buy",
        control_high_volume=True,
        test_low_volume=True,
        ratio=2,
    )
    assert qualified.control_confirmed
    assert qualified.test_touches_control_zone
    assert qualified.initiative_confirmed
    assert qualified.qualified


def test_developing_vpoc_candidates_drop_after_a_later_trade_retests_level():
    tape = _trades(
        date(2026, 2, 2),
        [
            ("09:30:00", 10.00, 100, None),
            ("09:31:00", 10.01, 200, None),
            ("09:32:00", 10.02, 300, None),
            ("09:33:00", 10.01, 1, None),
        ],
    )
    levels = find_untested_developing_vpocs(tape, tick_size="0.01")
    assert [item.price for item in levels] == [Decimal("10.00")]


def test_session_value_migration_and_naked_vpoc_use_later_trade_tape():
    first = _trades(
        date(2026, 2, 2),
        [("09:30:00", 10.00, 100, None), ("09:31:00", 10.01, 30, None)],
    )
    second = _trades(
        date(2026, 2, 3),
        [("09:30:00", 10.02, 100, None), ("09:31:00", 10.03, 30, None)],
    )
    profiles = build_session_profiles(first + second, tick_size="0.01")
    old, new = profiles.values()
    assert compare_value_profiles(old, new).direction == "higher"
    untested = find_naked_vpocs(profiles, second)
    assert [item.source_date for item in untested] == [date(2026, 2, 2), date(2026, 2, 3)]

    later_touch = _trades(date(2026, 2, 4), [("09:30:00", 10.00, 1, None)])
    untested = find_naked_vpocs(profiles, later_touch)
    assert [item.source_date for item in untested] == [date(2026, 2, 3)]


def test_matrix_w20_and_w26_no_longer_emit_ohlcv_proxy_signals():
    matrix = _matrix(tail=[(10.2, 10.6, 9.5, 10.5, 10_000.0)] * 4)
    for variant in ("w20", "w26"):
        signals = WyckoffMatrixStrategy(variant).compute_signals(matrix, {})
        assert not signals.entry.any()
        assert not signals.exit.any()


def test_tick_field_contract_distinguishes_profile_and_aggressor_data():
    tape = _trades(
        date(2026, 2, 2),
        [("09:30:00", 10.00, 100, "buy"), ("09:31:00", 10.01, 100, "sell")],
    )
    profile = build_volume_profile(tape, tick_size="0.01")
    footprints = build_footprint(tape, tick_size="0.01", interval_minutes=1)
    assert profile.total_volume_shares == 200
    assert sum(bar.delta_shares for bar in footprints) == 0
    assert WyckoffMatrixStrategy("w17").required_tick_fields() == frozenset(
        {"symbol", "timestamp", "price", "volume"}
    )
    assert WyckoffMatrixStrategy("w24").required_tick_fields() == frozenset(
        {"symbol", "timestamp", "price", "volume", "aggressor_side"}
    )


def test_evaluate_order_flow_returns_w17_to_w29_rows_with_request_date():
    prior_date = date(2026, 2, 2)
    request_date = date(2026, 2, 3)
    tape = _trades(
        prior_date,
        [("09:30:00", 10.00, 100, "buy"), ("09:31:00", 10.01, 50, "sell")],
    ) + _trades(
        request_date,
        [
            ("09:30:00", 10.01, 200, "buy"),
            ("09:31:00", 10.02, 200, "buy"),
            ("09:32:00", 10.00, 500, "sell"),
            ("09:33:00", 10.01, 100, "sell"),
        ],
    )
    daily = {
        "symbol": "600000.SH",
        "date": request_date.isoformat(),
        "raw_open": 10.01,
        "raw_high": 10.02,
        "raw_low": 10.00,
        "raw_close": 10.01,
    }
    previous = {
        "symbol": "600000.SH",
        "date": prior_date.isoformat(),
        "raw_open": 10.00,
        "raw_high": 10.02,
        "raw_low": 9.99,
        "raw_close": 10.01,
    }
    context = {
        "support_levels": [10.00],
        "resistance_levels": [10.02],
        "high_volume": True,
        "imbalance_ratio": 2,
        "location_preselected": True,
        "trigger_present": True,
        "what": "long",
        "where": "VAL",
        "scenario": "one segment",
        "trigger": "SOS",
        "direction": "long",
        "structure_low": 9.98,
        "structure_high": 10.05,
        "wyckoff_event_present": True,
        "profile_location_confirmed": True,
        "footprint_trigger_present": True,
        "vwap_anchor": "week",
        "vwap_period_complete": True,
        "history_complete": True,
    }
    rows = evaluate_order_flow(
        tape,
        requested_date=request_date,
        tick_size="0.01",
        daily_row=daily,
        previous_daily_row=previous,
        session_complete=True,
        context=context,
    )
    assert len(rows) == 13
    assert {row["strategy_id"] for row in rows} == {f"book_wyckoff_w{i:02d}" for i in range(17, 30)}
    assert {row["date"] for row in rows} == {request_date.isoformat()}
    assert {row["symbol"] for row in rows} == {"600000.SH"}
    by_rule = {row["strategy_id"]: row for row in rows}
    assert by_rule["book_wyckoff_w17"]["evidence"]["profile"]["poc"] == "10.00"
    assert by_rule["book_wyckoff_w20"]["observation_status"] == "computed"
    assert by_rule["book_wyckoff_w23"]["observation_status"] == "computed"
    assert by_rule["book_wyckoff_w26"]["evidence"]["vwap"]
    assert by_rule["book_wyckoff_w26"]["evidence"]["anchor"] == "week"
    assert by_rule["book_wyckoff_w27"]["evidence"]["complete"]
    assert by_rule["book_wyckoff_w28"]["evidence"]["stop_reference"] == "9.98"
    assert by_rule["book_wyckoff_w29"]["evidence"]["qualified"]


def test_unknown_aggressor_keeps_profile_and_vwap_but_fails_flow_rules_closed():
    request_date = date(2026, 2, 3)
    tape = _trades(request_date, [("09:30:00", 10.00, 100, "unknown")])
    rows = evaluate_order_flow(
        tape,
        requested_date=request_date,
        tick_size="0.01",
        symbol="600000.SH",
        daily_row={
            "symbol": "600000.SH",
            "date": request_date,
            "raw_close": 10.00,
            "raw_high": 10.00,
            "raw_low": 10.00,
        },
    )
    by_rule = {row["strategy_id"]: row for row in rows}
    assert by_rule["book_wyckoff_w17"]["observation_status"] == "warning"
    assert by_rule["book_wyckoff_w17"]["evidence"]["profile"]["total_volume_shares"] == 100
    assert by_rule["book_wyckoff_w26"]["observation_status"] == "warning"
    assert Decimal(by_rule["book_wyckoff_w26"]["evidence"]["vwap"]) == Decimal("10.00")
    for rule in ("w23", "w24", "w25", "w29"):
        assert by_rule[f"book_wyckoff_{rule}"]["observation_status"] == "missing"


def test_evaluator_does_not_mix_unmarked_adjusted_ohlc_with_raw_trade_prices():
    request_date = date(2026, 2, 3)
    tape = _trades(request_date, [("09:30:00", 10.00, 100, None)])
    rows = evaluate_order_flow(
        tape,
        requested_date=request_date,
        tick_size="0.01",
        symbol="600000.SH",
        daily_row={"symbol": "600000.SH", "date": request_date, "close": 9.50},
    )
    by_rule = {row["strategy_id"]: row for row in rows}
    assert by_rule["book_wyckoff_w17"]["close"] is None
    assert by_rule["book_wyckoff_w17"]["observation_status"] == "warning"
    assert by_rule["book_wyckoff_w26"]["evidence"]["close_above_vwap"] is None


def test_w22_uses_actual_profile_levels_and_detects_poc_rejection():
    prior_date = date(2026, 2, 2)
    request_date = date(2026, 2, 3)
    tape = _trades(
        prior_date,
        [("09:30:00", 10.02, 10, None)],
    ) + _trades(
        request_date,
        [
            ("09:30:00", 10.00, 50, None),
            ("09:31:00", 10.01, 30, None),
            ("09:32:00", 10.02, 20, None),
            ("09:33:00", 10.03, 10, None),
            ("09:34:00", 10.04, 5, None),
        ],
    )
    rows = evaluate_order_flow(
        tape,
        requested_date=request_date,
        tick_size="0.01",
        daily_row={
            "symbol": "600000.SH",
            "date": request_date,
            "raw_high": 10.03,
            "raw_low": 9.99,
            "raw_close": 9.99,
        },
        previous_daily_row={
            "symbol": "600000.SH",
            "date": prior_date,
            "raw_close": 10.02,
        },
        session_complete=True,
    )
    w22 = next(row for row in rows if row["strategy_id"] == "book_wyckoff_w22")
    assert w22["evidence"]["reentered_from_above"]
    assert w22["evidence"]["poc_rejected_down"]
    assert w22["evidence"]["target_opposite_edge"] == "10.00"


def test_batch_evaluator_emits_explicit_missing_rows_without_trade_tape():
    request_date = date(2026, 2, 3)
    rows = evaluate_order_flow_batch(
        [],
        requested_date=request_date,
        tick_sizes={"600000.SH": "0.01"},
        symbols=["600000.SH"],
    )
    assert len(rows) == 13
    assert {row["date"] for row in rows} == {request_date.isoformat()}
    assert all(row["observation_status"] in {"missing", "warning"} for row in rows)
