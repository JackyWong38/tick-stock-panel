from datetime import date, datetime, time, timedelta
from types import SimpleNamespace

import polars as pl
import pytest

from app.market_time import CN_TZ
from app.services import data_integrity
from app.services.screener import ScreenerService
from app.strategy import leader_board, leader_board_flow_inputs
from app.strategy.engine import StrategyEngine
from app.strategy.leader_board_flow_inputs import aggressor_minutes, historical_volume, read_tape
from app.strategy.leader_board_flow_rules import screen_flow
from app.strategy.leader_board_install import strategy_group
from app.strategy.leader_board_optimize import flow_parameter_grid, propose

DAY = date(2026, 12, 11)
PREV = date(2026, 12, 10)
HISTORY = [date(2026, 12, day) for day in (7, 8, 9, 10)]
SYMBOL = "600000.SH"


def _minutes(day=DAY, *, lots=1500, prices=None, boards=1):
    closes = prices or [10.45, 10.52, 10.63, 10.72, 10.83, 11.0]
    last_close = 10.4
    rows = []
    for index, close in enumerate(closes):
        stamp = datetime.combine(day, time(9, 31)) + timedelta(minutes=index)
        bar_lots = lots if isinstance(lots, int) else lots[index]
        rows.append({
            "symbol": SYMBOL, "datetime": stamp, "open": last_close, "low": min(last_close, close),
            "high": max(last_close, close), "close": close, "volume": float(bar_lots),
            "amount": (last_close + close) * 50 * bar_lots,
        })
        last_close = close
    return pl.DataFrame(rows).with_columns(
        pl.lit(boards).alias("prior_boards"), pl.lit(4.0).alias("auction_gap_pct"),
        pl.lit(4.0).alias("auction_amount_ratio_pct"), pl.lit(10.4).alias("auction_price"),
        pl.lit(datetime.combine(day, time(9, 26))).alias("auction_at"), pl.lit(200_000_000.).alias("prior_amount"),
        pl.lit(11.).alias("entry_limit_price"), pl.lit(1).alias("rank"), pl.lit("题材").alias("member"),
        (pl.col("datetime").cum_count() * 800.).alias("historical_cum_lots"),
    )


def test_first_seal_is_prefix_based_and_unverified_flow_is_never_imputed():
    bars = _minutes()
    assert screen_flow(bars.head(5), {}, boards=1).is_empty()
    row = screen_flow(bars, {}, boards=1).row(0, named=True)
    assert row["entry_path"] == "首封" and row["same_time_volume_ratio"] == 1.875
    assert "逐笔方向待核验" in row["observation"]
    assert screen_flow(bars, {"require_orderflow": True}, boards=1).is_empty()
    assert screen_flow(bars.with_columns(pl.lit(20.).alias("active_delta_pct")), {"require_orderflow": True}, boards=1).height == 1
    assert screen_flow(bars.with_columns(pl.lit(-11.).alias("active_delta_pct")), {}, boards=1).is_empty()
    assert screen_flow(_minutes(lots=800), {}, boards=1).is_empty()
    assert screen_flow(_minutes(prices=[10.45, 10.8, 10.3, 10.7, 10.82, 11]), {}, boards=1).is_empty()
    assert screen_flow(bars.with_columns((pl.col("amount") * 100).alias("amount")), {}, boards=1).is_empty()


def test_reseal_needs_an_observed_open_and_reclaim_volume():
    first_seal = [10.65, 10.78, 10.89, 11.0, 11.0]
    bars = _minutes(prices=[*first_seal, 10.87, 11.0], lots=[1500] * 5 + [800, 1800])
    match = screen_flow(bars, {}, boards=1).row(0, named=True)
    assert match["entry_path"] == "回封" and match["reclaim_volume_ratio"] == 2.25
    recovery = bars.with_columns(pl.lit(-20.0).alias("active_delta_pct"), pl.lit(27.0).alias("active_last_minute_delta_pct"))
    assert screen_flow(recovery, {"require_orderflow": True}, boards=1)["sell_pressure_recovery"].to_list() == [True]
    assert screen_flow(recovery.with_columns(pl.lit(-12.0).alias("active_last_minute_delta_pct")), {}, boards=1).is_empty()
    assert screen_flow(_minutes(prices=[*first_seal, 11.0, 11.0]), {}, boards=1).is_empty()
    assert screen_flow(_minutes(prices=[*first_seal, 10.87, 11.0], lots=[1500] * 5 + [1500, 1200]), {}, boards=1).is_empty()
    slow = _minutes(prices=[*first_seal, 10.87, 10.86, 11.0], lots=[1500] * 5 + [800, 800, 1800])
    assert screen_flow(slow, {"max_reseal_minutes": 1}, boards=1).is_empty()


def test_historical_baseline_excludes_current_day_and_drops_incomplete_prefix():
    frames = [_minutes(day, lots=800 + index * 100) for index, day in enumerate(HISTORY)]
    frames[-1] = frames[-1].gather_every(2)
    source = pl.concat([*frames, _minutes(DAY, lots=99999)])
    baseline = historical_volume(source, HISTORY)
    last = baseline.filter(pl.col("clock") == time(9, 36)).row(0, named=True)
    assert last["historical_cum_lots"] == 5400 and last["history_sessions"] == 3
    assert historical_volume(source, HISTORY[-2:]).is_empty()


def test_aggressor_requires_time_available_and_reconciled_unique_tape(tmp_path):
    bars = _minutes(lots=1500).tail(3)
    start = datetime.combine(DAY, time(9, 33))
    trades = [{"symbol": SYMBOL, "trade_id": str(index), "timestamp": start + timedelta(seconds=10 * index + 1),
               "received_at": start + timedelta(seconds=10 * index + 2), "price": 10.7, "volume": 30_000,
               "aggressor_side": "buy" if index < 10 else "sell", "aggressor_method": "exchange_flag"} for index in range(15)]
    tape = pl.DataFrame(trades)
    path = tmp_path / "l2_trades" / f"date={DAY}"
    path.mkdir(parents=True)
    tape.write_parquet(path / "part.parquet")
    matched = read_tape(tmp_path, [SYMBOL], DAY, datetime.combine(DAY, time(9, 36)))
    result = aggressor_minutes(bars, matched).row(0, named=True)
    assert result["active_delta_pct"] == pytest.approx(100 / 3)
    delayed = tape.with_columns((pl.col("received_at") + timedelta(minutes=1)).alias("received_at"))
    assert aggressor_minutes(bars, delayed).is_empty()
    assert aggressor_minutes(bars, tape.with_columns(pl.lit("unknown").alias("aggressor_side"))).is_empty()
    assert aggressor_minutes(bars, tape.with_columns(pl.lit("same-id").alias("trade_id"))).is_empty()
    assert aggressor_minutes(bars, tape.with_columns(pl.lit("tick_rule").alias("aggressor_method"))).is_empty()


@pytest.mark.parametrize("boards", [1, 2])
def test_tsp_loads_and_runs_enhanced_observation_with_real_context_path(tmp_path, monkeypatch, boards):
    resources = strategy_group()
    for name, content in resources.files.items():
        (tmp_path / name).write_text(content, encoding="utf8")
    path = tmp_path / "ext_data" / leader_board.THEMES / "timeseries" / f"date={PREV}"
    path.mkdir(parents=True)
    pl.DataFrame({"symbol": [SYMBOL], "trade_date": [str(PREV)], "rank": [1], "limit_up_count": [3],
                  "member": ["题材"]}).write_parquet(path / "part.parquet")
    daily = pl.DataFrame([{"date": PREV, "symbol": SYMBOL, "name": "样例", "consecutive_limit_ups": boards,
                           "raw_high": 10.0, "raw_low": 9.0, "raw_close": 10.0, "amount": 200_000_000.,
                           "turnover_rate": 8.0, "limit_up_price": 9.995, "limit_down_price": 8.19}])
    available = datetime.combine(DAY, time(9, 26), CN_TZ)
    auction = {"trade_date": str(DAY), "items": [{"auction_phase": "final", "data_status": "ready",
               "timestamp": int(available.timestamp() * 1000), "received_at": available.isoformat(),
               "item": {"thscode": SYMBOL, "name": "样例", "auction_price": 10.4, "pre_close_price": 10.,
                        "auction_amount": 8_000_000}}]}
    mock_now = [datetime.combine(DAY, time(9, 36, 5), CN_TZ)]
    monkeypatch.setattr(leader_board, "cn_now", lambda: mock_now[0])
    monkeypatch.setattr(leader_board_flow_inputs, "cn_now", lambda: mock_now[0])
    monkeypatch.setattr(leader_board, "minute_basis_is_raw", lambda _: True)
    monkeypatch.setattr(leader_board, "load_auction_snapshot", lambda *_args, **_kwargs: auction)
    monkeypatch.setattr(data_integrity, "_trading_calendar", lambda: {*HISTORY, DAY})

    def load_minute(symbols, dates):
        assert symbols == [SYMBOL]
        return pl.concat([_minutes(day, lots=2000 if day == DAY else 800, boards=boards) for day in dates]).select(
            "symbol", "datetime", "open", "high", "low", "close", "volume", "amount",
        )

    svc = ScreenerService(SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path), get_minute_for_backtest=load_minute))
    monkeypatch.setattr(svc, "_assert_integrity", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(svc, "_load_enriched_history", lambda *_args: daily)
    engine = StrategyEngine([tmp_path])
    ids = list(leader_board.FLOW_STRATEGIES)
    partial = svc.build_strategy_context(engine, DAY, ids, timeframe="1m", current=pl.DataFrame())
    assert engine.run(ids[boards - 1], partial).total == 0
    mock_now[0] += timedelta(minutes=1)
    context = svc.build_strategy_context(engine, DAY, ids, timeframe="1m", current=pl.DataFrame())
    result = engine.run(ids[boards - 1], context)
    assert result.total == 1 and "同时段量 2.50 倍" in result.rows[0]["observation"]
    assert not result.entry_signal_hits
    assert engine.run(ids[boards - 1], context, params={"require_orderflow": True}).total == 0


def test_flow_optimizer_has_its_own_registered_grid():
    grid = flow_parameter_grid(2)
    assert grid["require_verified_orderflow"]["require_orderflow"] is True
    args = {"prior_boards": 2, "champion": "default", "variants": {name: [] for name in grid}, "study_version": "flow_v2",
            "data_version": "fixture", "replay_version": "fixture", "rule_version": "fixture",
            "execution_evidence": "queue_replay"}
    assert propose(args)["status"] == "retain"
    with pytest.raises(ValueError, match="全部预注册参数"):
        propose({**args, "study_version": "base_v1"})
