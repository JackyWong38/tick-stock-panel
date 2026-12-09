from datetime import date, datetime
from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile

import polars as pl
import pytest

from app.backtest.matrix import build_market_data_matrix
from app.config import settings
from app.services.resource_bundle import apply_resources, inspect_resources
from app.strategy.book_groups.leader_confirmation import STRATEGY_ID as CONFIRMATION_ID
from app.strategy.book_groups.sentiment import GROUP_NAME, STRATEGY_IDS, resources
from app.strategy.book_groups.sentiment_rules import (
    SentimentMatrixStrategy,
    classify_sentiment,
    count_ice_occurrences,
    effective_10pct_boards,
    effective_boards_from_limits,
    exit_plan,
    filter_e10_observation,
    index_state_from_moving_averages,
    retreat_trigger,
    score_leader,
    score_market_sentiment,
    score_theme,
    stop_loss_for_limit_pct,
    target_position_pct,
)
from app.strategy.engine import StrategyEngine


def test_group_resources_are_python_sources_and_import_through_resource_api(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    files = resources()
    assert len(STRATEGY_IDS) == 11
    all_ids = (*STRATEGY_IDS, CONFIRMATION_ID)
    assert set(files) == {
        "_book_sentiment_rules.py",
        *(f"{strategy_id}.py" for strategy_id in all_ids),
    }
    for source in files.values():
        compile(source, "resource.py", "exec")

    buffer = BytesIO()
    with ZipFile(buffer, "w", ZIP_DEFLATED) as archive:
        for name, source in files.items():
            archive.writestr(f"strategies/custom/{name}", source.encode("utf-8"))
    uploads = [("sentiment.zip", buffer.getvalue())]
    preview = inspect_resources(uploads)
    assert all(not entry["issues"] for entry in preview["entries"])

    engine = StrategyEngine([tmp_path / "strategies" / "custom"])
    imported = apply_resources(
        uploads,
        engine=engine,
        selected=[f"strategy:{strategy_id}" for strategy_id in all_ids],
        overwrite=[],
        revision=preview["revision"],
    )
    assert imported["counts"]["strategy"] == 12
    assert not engine.load_errors()
    for strategy_id in all_ids:
        assert GROUP_NAME in engine.get(strategy_id).meta["tags"]
    assert engine.get("book_sentiment_e10").meta["timeframes"] == ["1m"]
    assert engine.get("book_sentiment_e10").filter_minute_history_fn is not None


def test_market_sentiment_score_requires_complete_inputs_and_matches_bins():
    full_heat = {
        "limit_up_count": 100,
        "limit_down_count": 2,
        "seal_rate": 0.80,
        "yesterday_limit_up_premium_pct": 3.0,
        "highest_board_equiv": 6,
        "consecutive_limit_up_count": 20,
        "advance_decline_ratio": 2.0,
        "turnover_vs_20d": 1.15,
    }
    assert score_market_sentiment(full_heat) == 100
    assert score_market_sentiment({**full_heat, "limit_down_count": 5}) == 97
    assert (
        score_market_sentiment(
            {key: value for key, value in full_heat.items() if key != "seal_rate"}
        )
        is None
    )
    assert classify_sentiment(25, 0) is None
    assert classify_sentiment(25, 0, ice_occurrences=1) == "首冰"
    assert classify_sentiment(25, 0, ice_occurrences=2) == "再冰"
    assert classify_sentiment(75, 1, orange_alert=True) == "亢奋"
    assert classify_sentiment(50, 1, orange_alert=True) == "退潮"
    assert classify_sentiment(None, None, red_alert=True) == "退潮"
    assert classify_sentiment(60, 1) == "升温"
    assert classify_sentiment(50, 0, three_day_change=8) == "复苏"
    assert count_ice_occurrences([20, 26, 25, 25, 40, 25]) == 3
    assert count_ice_occurrences([20, None]) is None


def test_index_state_and_retreat_triggers_are_fail_closed():
    indices = [
        {"close": 80, "ma20": 90, "ma60": 100},
        {"close": 80, "ma20": 90, "ma60": 100},
        {"close": 80, "ma20": 90, "ma60": 100},
    ]
    assert index_state_from_moving_averages(indices) == -1
    assert (
        index_state_from_moving_averages([{"close": 101, "ma20": 100, "ma60": 100}, *indices[1:]])
        == 0
    )
    assert (
        index_state_from_moving_averages(
            [
                {"close": 101, "ma20": 100, "ma60": 99},
                {"close": 101, "ma20": 100, "ma60": 102},
                indices[2],
            ]
        )
        == 1
    )
    assert (
        index_state_from_moving_averages(
            [
                {"close": 101, "ma20": 100, "ma60": 99},
                {"close": 101, "ma20": 100, "ma60": 99},
                indices[2],
            ]
        )
        == 2
    )
    assert index_state_from_moving_averages([indices[0]]) is None

    args = {
        "score": 55,
        "peak_score_3d": 72,
        "score_hit_86_this_cycle": False,
        "market_leader_down": False,
        "theme_limit_up_count": 5,
    }
    assert retreat_trigger(**args) is True
    assert retreat_trigger(**{**args, "score": 61}) is False
    assert retreat_trigger(**{**args, "score": None}) is None
    assert (
        retreat_trigger(
            score=None,
            peak_score_3d=None,
            score_hit_86_this_cycle=None,
            market_leader_down=None,
            theme_limit_up_count=None,
            red_alert=True,
        )
        is True
    )


def test_theme_and_leader_scores_apply_documented_caps():
    theme_score = score_theme(
        novelty_points=25,
        level_points=18,
        imagination_points=20,
        limit_up_count=5,
        index_above_ma20=True,
        turnover_vs_20d=1.3,
    )
    assert theme_score == 93
    assert (
        score_theme(
            novelty_points=25,
            level_points=25,
            imagination_points=20,
            limit_up_count=2,
            index_above_ma20=True,
            turnover_vs_20d=1.3,
        )
        == 55
    )
    assert (
        score_theme(
            novelty_points=25,
            level_points=25,
            imagination_points=20,
            limit_up_count=0,
            index_above_ma20=True,
            turnover_vs_20d=1.3,
        )
        == 40
    )

    leader_inputs = {
        "position_rank": 1,
        "lead_to_second_equiv": 1.2,
        "first_seal_rank": 1,
        "theme_limit_up_count": 5,
        "index_down_day": True,
        "stock_change": 0.10,
        "index_change": -0.02,
        "stock_limit_up": True,
        "turnover_pct": 12,
        "theme_purity_points": 10,
        "one_word_or_seconds_board": False,
    }
    assert score_leader(**leader_inputs) == 100
    assert score_leader(**{**leader_inputs, "lead_to_second_equiv": 0.0}) == 75
    assert score_leader(**{**leader_inputs, "theme_purity_points": 2}) == 0
    assert score_leader(**{**leader_inputs, "first_seal_rank": None}) is None


def test_board_equivalence_position_limits_and_t_plus_one_exit_plan():
    assert effective_10pct_boards(0.728) == pytest.approx(5.7, abs=0.05)
    assert effective_boards_from_limits([0.20, 0.20, 0.20]) == pytest.approx(5.7, abs=0.05)
    assert effective_boards_from_limits([0.30, 0.30]) == pytest.approx(5.5, abs=0.03)
    assert stop_loss_for_limit_pct(0.10) == -0.05
    assert stop_loss_for_limit_pct(0.20) == -0.10
    assert target_position_pct(
        setup="E1", phase="再冰", theme="A", leader_score=80, limit_pct=0.10
    ) == pytest.approx(0.06)
    assert target_position_pct(
        setup="E2", phase="升温", theme="A", leader_score=80, limit_pct=0.20
    ) == pytest.approx(0.10)
    assert exit_plan({"X4": True, "X5": True}, sellable_today=False) == {
        "triggered": ("X4", "X5"),
        "primary": "X4",
        "sell_today": False,
        "deferred_by_t_plus_one": True,
    }


def _panel(*, include_score_fields=True, risk_alert=0.0, retreat=0.0):
    fields = {
        "symbol": ["600000.SH"],
        "date": [date(2026, 4, 9)],
        "open": [10.0],
        "high": [11.0],
        "low": [10.0],
        "close": [11.0],
        "volume": [1_000_000.0],
        "signal_limit_up": [True],
        "turnover_rate": [12.0],
        "ext_tsp_concept_mainline_leaders_rank": [1.0],
        "ext_tsp_concept_mainline_leaders_limit_up_count": [3.0],
    }
    if include_score_fields:
        fields.update(
            {
                "ext_tsp_book_sentiment_market_score": [60.0],
                "ext_tsp_book_sentiment_theme_score": [75.0],
                "ext_tsp_book_sentiment_leader_score": [90.0],
                "ext_tsp_book_sentiment_index_state": [1.0],
                "ext_tsp_book_sentiment_risk_alert_level": [risk_alert],
                "ext_tsp_book_sentiment_retreat": [retreat],
            }
        )
    return pl.DataFrame(fields)


def test_daily_matrix_needs_explicit_context_and_never_fakes_auction_signals():
    fields = SentimentMatrixStrategy("E02").required_fields()
    complete = build_market_data_matrix(_panel(), field_columns=fields)
    assert SentimentMatrixStrategy("E02").compute_signals(complete, {}).entry[:, 0].tolist() == [
        True
    ]
    assert SentimentMatrixStrategy("E10").compute_signals(complete, {}).entry.sum() == 0
    red_alert = build_market_data_matrix(_panel(risk_alert=1.0), field_columns=fields)
    red_signals = SentimentMatrixStrategy("E02").compute_signals(red_alert, {})
    assert red_signals.entry.sum() == 1
    assert red_signals.entry_signal_code[0, 0] == 0

    missing_context = build_market_data_matrix(
        _panel(include_score_fields=False), field_columns=fields
    )
    missing_signals = SentimentMatrixStrategy("E02").compute_signals(missing_context, {})
    assert missing_signals.entry.sum() == 1
    assert missing_signals.entry_signal_code[0, 0] == 0


@pytest.mark.parametrize(("score", "risk_alert", "expected"), [
    (60.0, 3.0, "signal_book_sentiment_x4_black_swan"),
    (86.0, 0.0, "signal_book_sentiment_x5_climax"),
    (86.0, 3.0, "signal_book_sentiment_x4_black_swan"),
])
def test_matrix_exit_reports_the_triggered_risk_in_priority_order(score, risk_alert, expected):
    strategy = SentimentMatrixStrategy("E02")
    panel = _panel(risk_alert=risk_alert).with_columns(
        pl.lit(score).alias("ext_tsp_book_sentiment_market_score"),
    )
    signals = strategy.compute_signals(
        build_market_data_matrix(panel, field_columns=strategy.required_fields()), {},
    )
    assert signals.exit[0, 0]
    assert signals.exit_signal_ids[signals.exit_signal_code[0, 0]] == expected


def test_twenty_percent_board_second_board_only_and_third_board_blocked():
    panel = pl.DataFrame(
        {
            "symbol": ["300001.SZ"] * 3,
            "date": [date(2026, 4, 7), date(2026, 4, 8), date(2026, 4, 9)],
            "open": [10.0, 12.0, 14.4],
            "high": [12.0, 14.4, 17.28],
            "low": [10.0, 12.0, 14.4],
            "close": [12.0, 14.4, 17.28],
            "volume": [1_000_000.0] * 3,
            "signal_limit_up": [True] * 3,
            "turnover_rate": [12.0] * 3,
            "ext_tsp_concept_mainline_leaders_rank": [1.0] * 3,
            "ext_tsp_concept_mainline_leaders_limit_up_count": [3.0] * 3,
        }
    )
    fields = SentimentMatrixStrategy("E04").required_fields()
    market = build_market_data_matrix(panel, field_columns=fields)
    signals = SentimentMatrixStrategy("E04").compute_signals(market, {})
    assert signals.entry[:, 0].tolist() == [0, 1, 0]
    assert signals.entry_signal_code[:, 0].tolist() == [-1, 0, -1]


def test_e10_emits_only_an_after_opening_minute_observation():
    bars = pl.DataFrame(
        {
            "symbol": ["600000.SH"] * 11,
            "datetime": [datetime(2026, 4, 9, 9, minute) for minute in range(31, 42)],
            "open": [9.9] * 10 + [10.0],
            "high": [10.0] * 10 + [10.2],
            "low": [9.8] * 10 + [10.0],
            "close": [9.9] * 10 + [10.1],
            "volume": [100.0] * 10 + [200.0],
            "amount": [99_000.0] * 10 + [202_000.0],
        }
    )
    result = filter_e10_observation(bars, {})
    assert result["symbol"].to_list() == ["600000.SH"]
    assert result["last_datetime"].item() == datetime(2026, 4, 9, 9, 41)
    assert result["amount"].item() == pytest.approx(1_192_000.0)
    assert "竞价" in result["observation_status"].item()


def test_e6_requires_daily_bullish_engulfing_after_a_recent_board():
    panel = pl.DataFrame(
        {
            "symbol": ["600000.SH"] * 5,
            "date": [date(2026, 4, day) for day in range(1, 6)],
            "open": [9.0, 9.8, 10.0, 10.5, 10.1],
            "high": [10.0, 10.1, 10.3, 10.6, 11.0],
            "low": [9.0, 9.7, 9.9, 9.8, 10.0],
            "close": [10.0, 9.9, 10.2, 10.0, 11.0],
            "volume": [1_000.0] * 5,
            "signal_limit_up": [True, False, False, False, True],
            "turnover_rate": [12.0] * 5,
        }
    )
    strategy = SentimentMatrixStrategy("E06")
    market = build_market_data_matrix(panel, field_columns=strategy.required_fields())
    signals = strategy.compute_signals(market, {})
    assert signals.entry[:, 0].tolist() == [0, 0, 0, 0, 1]
    assert signals.entry_signal_code[-1, 0] == 0

    failed_engulf = panel.with_columns(pl.Series("close", [10.0, 9.9, 10.2, 10.0, 10.5]))
    failed_market = build_market_data_matrix(
        failed_engulf, field_columns=strategy.required_fields()
    )
    assert strategy.compute_signals(failed_market, {}).entry[-1, 0] == 0
