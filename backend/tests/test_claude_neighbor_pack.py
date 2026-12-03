from datetime import date, datetime, timedelta
from types import SimpleNamespace

import polars as pl
import pytest

from app.backtest.matrix import build_market_data_matrix
from app.backtest.minute_replay import MinuteSignalReplayer, minute_replay_feature_plan
from app.backtest.position_policies import render_policy_file, validate_policy_code
from app.config import settings
from app.services.resource_bundle import apply_resources, inspect_resources
from app.strategy.claude_neighbor import _claude_neighbor_context as context
from app.strategy.claude_neighbor._claude_neighbor_intraday import (
    filter_board_reclaim,
    filter_tail_volume,
)
from app.strategy.claude_neighbor._claude_neighbor_leaders import (
    THEME_BREADTH_FIELD,
    THEME_RANK_FIELD,
    NeighborLeaderMatrixStrategy,
)
from app.strategy.claude_neighbor.catalog import GROUP_NAME, STRATEGIES
from app.strategy.claude_neighbor.install import POSITION_POLICY, build_pack
from app.strategy.engine import StrategyDataContext, StrategyEngine


def test_pack_round_trips_into_native_strategy_engine(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    engine = StrategyEngine([tmp_path / "strategies" / "custom"])
    uploads = [("claude-neighbor.zip", build_pack())]
    selected = [f"strategy:{spec.id}" for spec in STRATEGIES]
    preview = inspect_resources(uploads)
    assert all(not item["issues"] for item in preview["entries"])
    result = apply_resources(
        uploads, engine=engine, selected=selected, overwrite=[], revision=preview["revision"]
    )
    assert result["counts"]["strategy"] == len(STRATEGIES)
    assert not engine.load_errors()
    for spec in STRATEGIES:
        resolved = engine.get(spec.id)
        assert GROUP_NAME in resolved.meta["tags"]
        assert resolved.meta["timeframes"] == (["1m"] if spec.daily_bars else ["1d"])
        assert resolved.stop_loss == spec.stop
    other_day = date(2026, 4, 8)
    stale = _frame([_minute(other_day, 14, 50, 10, 10, 10)])
    result = engine.run(
        "claude_neighbor_tail_volume",
        StrategyDataContext("stock", "1m", other_day + timedelta(days=1), history=stale),
    )
    assert result.total == 0
    repeat = inspect_resources(uploads)
    assert (
        apply_resources(
            uploads, engine=engine, selected=selected, overwrite=[], revision=repeat["revision"]
        )["imported"]
        == 0
    )


def _minute(day, hh, mm, low, high, close, amount=1_000_000):
    return (
        "600000.SH",
        datetime.combine(day, datetime.min.time()).replace(hour=hh, minute=mm),
        close,
        high,
        low,
        close,
        1_000.0,
        float(amount),
    )


def _frame(rows):
    return pl.DataFrame(
        rows,
        schema=["symbol", "datetime", "open", "high", "low", "close", "volume", "amount"],
        orient="row",
    )


def test_reseal_requires_raw_board_then_actual_open_and_reseal():
    day = date(2026, 4, 9)
    daily = pl.DataFrame(
        {
            "symbol": ["600000.SH"],
            "date": [day],
            "close": [5.5],
            "raw_close": [11.0],
            "limit_up_price": [10.995],
        }
    )
    start = _minute(day, 9, 42, 10.9, 11, 11)
    reopened = _minute(day, 9, 43, 10.7, 10.9, 10.8)
    reseal = [_minute(day, 9, 44, 10.9, 11, 11), _minute(day, 9, 45, 11, 11, 11)]
    result = filter_board_reclaim(_frame([start, reopened, *reseal]), {}, daily=daily)
    assert result["symbol"].to_list() == ["600000.SH"]
    assert result["last_datetime"].item().minute == 45
    assert filter_board_reclaim(_frame([start, *reseal]), {}, daily=daily).is_empty()
    assert filter_board_reclaim(
        _frame([start, reopened, *reseal]), {}, daily=daily.drop("limit_up_price")
    ).is_empty()


def test_tail_filter_uses_only_past_daily_trend_and_trading_minutes():
    day = date(2026, 4, 9)
    daily = pl.DataFrame(
        {
            "symbol": ["600000.SH", "600000.SH"],
            "date": [day - timedelta(days=1), day],
            "open": [5.0, 1.0],
            "close": [5.0, 1.0],
            "raw_close": [10.0, 1.0],
            "ma20": [4.8, 1.0],
            "ma60": [4.0, 4.0],
            "amount": [1e8, 1e8],
        }
    )
    morning = [_minute(day, 9, 40, 10, 10.2, 10.1)]
    tail = [_minute(day, 14, 30, 10.2, 10.4, 10.3), _minute(day, 14, 45, 10.35, 10.45, 10.4, 5e6)]
    after_market = _minute(day, 15, 15, 20, 20, 20, 9e7)
    result = filter_tail_volume(_frame([*morning, *tail, after_market]), {}, daily=daily)
    assert result["last_datetime"].item().minute == 45
    assert result["score"].item() == pytest.approx(6 / 7)
    assert filter_tail_volume(_frame([*morning, tail[0]]), {}, daily=daily).is_empty()


def test_leader_confirmation_is_optional_and_same_day():
    start = date(2026, 4, 7)
    panel = pl.DataFrame(
        {
            "symbol": ["600000.SH"] * 4,
            "date": [start + timedelta(days=i) for i in range(4)],
            "open": [10.0, 10.2, 11.1, 12.0],
            "high": [10.0, 11.0, 12.1, 12.2],
            "low": [10.0, 10.2, 11.1, 12.0],
            "close": [10.0, 11.0, 12.1, 12.0],
            "volume": [1e6] * 4,
            "turnover_rate": [12.0] * 4,
            "signal_limit_up": [False, True, True, False],
            THEME_RANK_FIELD: [None, 1.0, 2.0, None],
            THEME_BREADTH_FIELD: [None, 3.0, 4.0, None],
        }
    )
    strategy = NeighborLeaderMatrixStrategy("one_to_two")
    fields = strategy.required_fields_for_params({"require_theme_confirmation": True})
    market = build_market_data_matrix(panel, field_columns=fields)
    signal = strategy.compute_signals(market, {"require_theme_confirmation": True})
    assert signal.entry[:, 0].tolist() == [0, 0, 1, 0]
    assert signal.entry_signal_code[2, 0] == 1
    missing = build_market_data_matrix(
        panel.drop(THEME_RANK_FIELD, THEME_BREADTH_FIELD), field_columns=strategy.required_fields()
    )
    assert strategy.compute_signals(missing, {"require_theme_confirmation": True}).entry.sum() == 0
    assert strategy.compute_signals(missing, {}).entry_signal_code[2, 0] == 0


def test_market_risk_rule_emits_exit_only_and_uses_matching_date(monkeypatch):
    start = date(2026, 3, 1)
    days = [start + timedelta(days=i) for i in range(25)]
    index = pl.DataFrame(
        {"date": days[:-1], "open": [100.0] * 24, "close": [100.0] * 21 + [97.0, 95.0, 94.0]}
    )
    monkeypatch.setattr(context, "get_index_daily", lambda *_args: index)
    market = build_market_data_matrix(
        pl.DataFrame(
            {
                "symbol": ["600000.SH"] * 25,
                "date": days,
                "open": [10.0] * 25,
                "high": [10.0] * 25,
                "low": [10.0] * 25,
                "close": [10.0] * 25,
                "volume": [1e4] * 25,
            }
        )
    )
    signal = context.NeighborContextMatrixStrategy("market_risk").compute_signals(market, {})
    assert signal.entry.sum() == 0
    assert signal.exit[-2:, 0].tolist() == [1, 0]


def test_position_policy_passes_existing_runtime_validation():
    result = validate_policy_code(render_policy_file(POSITION_POLICY, POSITION_POLICY["code"]))
    assert result["ok"]
    assert result["smoke"]["budget_scale"] == 0.5


def test_exact_minute_replay_only_projects_same_day_limit_thresholds():
    day = date(2026, 4, 9)
    panel = pl.DataFrame(
        {
            "symbol": ["600000.SH"] * 2,
            "date": [day - timedelta(days=1), day],
            "close": [10.0, 11.0],
            "raw_close": [10.0, 11.0],
            "amount": [1e7, 2e7],
            "limit_up_price": [10.995, 10.995],
            "limit_down_price": [8.985, 9.005],
        }
    )
    history = _frame([_minute(day, 9, 42, 10.9, 11, 11)])
    repo = SimpleNamespace(
        list_minute_dates=lambda *_: [day], get_minute_by_dates=lambda *_: history
    )

    def check_run(_sid, strategy_context, *_args):
        daily = strategy_context.daily_history
        known_today = daily.filter(pl.col("date") == day).row(0, named=True)
        assert known_today["limit_up_price"] == 10.995
        assert known_today["close"] is None and known_today["amount"] is None
        assert strategy_context.current["date"].item() == day - timedelta(days=1)
        return SimpleNamespace(rows=[])

    strategy = SimpleNamespace(
        minute_daily_bars=8, meta={"id": "claude_neighbor_board_reclaim", "exact_minute_date": True}
    )
    replay = MinuteSignalReplayer(SimpleNamespace(repo=repo), SimpleNamespace(run=check_run))
    assert (
        replay.replay(
            strategy, panel=panel, start=day, end=day, params={}, overrides={}
        ).replayed_days
        == 1
    )
    assert "limit_up_price" in minute_replay_feature_plan(8, exact_session=True).signal_columns
    assert "limit_up_price" not in minute_replay_feature_plan(8).signal_columns
