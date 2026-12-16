from datetime import date, datetime, time, timedelta
from types import SimpleNamespace

import polars as pl
import pytest

from app.market_time import CN_TZ
from app.services import data_integrity
from app.services.screener import ScreenerService
from app.strategy import leader_board
from app.strategy.engine import StrategyEngine
from app.strategy.leader_board import auction_features, exit_reason, prior_pool
from app.strategy.leader_board_install import strategy_group
from app.strategy.leader_board_optimize import parameter_grid, propose
from app.strategy.leader_board_queue import QueueEvent, strict_queue_fills
from app.strategy.leader_board_rules import screen

DAY = date(2026, 12, 11)
PRIOR = date(2026, 12, 10)
SYMBOL = "600000.SH"


def _daily():
    return pl.DataFrame([
        {"date": d, "symbol": SYMBOL, "name": "样例", "consecutive_limit_ups": boards,
         "raw_high": 10.0, "raw_low": 9.0, "raw_close": 10.0, "amount": 200_000_000.0,
         "turnover_rate": 8.0, "limit_up_price": 9.995, "limit_down_price": 8.19}
        for d, boards in ((PRIOR, 1), (DAY, 2))
    ])

def _themes():
    return pl.DataFrame({"symbol": [SYMBOL], "rank": [1], "limit_up_count": [2], "member": ["题材"],
                         "trade_date": [str(PRIOR)]})


def _pool():
    return prior_pool(_daily(), _themes(), PRIOR)


def _auction(stamp=time(9, 26), received=time(9, 26, 1), previous=10.0):
    return {"trade_date": str(DAY), "items": [{
        "auction_phase": "closed", "data_status": "final",
        "timestamp": int(datetime.combine(DAY, stamp, CN_TZ).timestamp() * 1000),
        "received_at": datetime.combine(DAY, received, CN_TZ).isoformat(),
        "item": {"thscode": SYMBOL, "name": "样例", "pre_close_price": previous,
                 "auction_price": 10.4, "auction_amount": 5_000_000},
    }]}


def test_auction_uses_only_premarket_received_terminal_and_matching_reference():
    cutoff = datetime.combine(DAY, time(15))
    pool = _pool()
    assert pool["prior_boards"].to_list() == [1]
    assert auction_features(pool, _auction(), DAY, cutoff)["entry_limit_price"].to_list() == [11.0]
    assert auction_features(pool, _auction(received=time(9, 30)), DAY, cutoff).is_empty()
    assert auction_features(pool, _auction(stamp=time(9, 24)), DAY, cutoff).is_empty()
    assert auction_features(pool, _auction(previous=9.98), DAY, cutoff).is_empty()
    assert auction_features(pool, _auction(), DAY, datetime.combine(DAY, time(9, 26))).is_empty()


def test_only_first_complete_seal_with_continuous_prefix_and_no_one_word_open():
    auction = auction_features(_pool(), _auction(), DAY, datetime.combine(DAY, time(15)))
    start = datetime.combine(DAY, time(9, 31))
    minute = pl.DataFrame({"symbol": [SYMBOL] * 3,
                         "datetime": [start + timedelta(minutes=i) for i in range(3)],
                         "open": [10.4, 10.9, 11.0], "high": [11.0, 11.0, 11.0],
                         "low": [10.35, 10.85, 11.0], "close": [10.9, 11.0, 11.0]}).join(auction, on="symbol")
    assert screen(minute.head(1), {}, boards=1).is_empty()
    assert screen(minute, {}, boards=1)["last_datetime"].to_list() == [start + timedelta(minutes=1)]
    assert screen(minute, {}, boards=2).is_empty()
    assert screen(minute.tail(2), {}, boards=1).is_empty()
    assert screen(minute.filter(pl.col("datetime") != start + timedelta(minutes=1)), {}, boards=1).is_empty()


def test_exit_intents_are_t1_and_preserve_unfilled_latched_exit():
    kwargs = dict(first_sell_day=DAY, sellable_qty=100, forced_exit_pending=True, mark=10.5, entry_price=11.0,
                  peak_since_sellable=10.6, prior_close=11.0, entry_day_sealed=True, session_age=1, current_limit=12.1)
    assert exit_reason(as_of=datetime.combine(PRIOR, time(10)), **kwargs) is None
    assert exit_reason(as_of=datetime.combine(DAY, time(9, 25)), **kwargs) is None
    assert exit_reason(as_of=datetime.combine(DAY, time(10)), **kwargs) == "续报未完成退出"
    assert exit_reason(as_of=datetime.combine(DAY, time(10)), **{**kwargs, "forced_exit_pending": False}) == "保护止损"


def test_exit_decisions_expose_the_same_frozen_rule_thresholds():
    base = dict(first_sell_day=DAY, sellable_qty=100, forced_exit_pending=False,
                entry_price=11.0, peak_since_sellable=11.0, prior_close=11.0,
                entry_day_sealed=True, session_age=1, current_limit=12.1)
    stop = leader_board.exit_decision(
        as_of=datetime.combine(DAY, time(10), CN_TZ), mark=10.5, **base,
    )
    assert stop["reason"] == exit_reason(
        as_of=datetime.combine(DAY, time(10), CN_TZ), mark=10.5, **base,
    )
    assert stop["threshold"]["price"] == pytest.approx(10.56)

    unsealed = leader_board.exit_decision(
        as_of=datetime.combine(DAY, time(10), CN_TZ), mark=10.8,
        **{**base, "entry_day_sealed": False}, entry_day_close=10.9, entry_limit=11.0,
    )
    assert unsealed["reason"] == "买入日炸板或次日转弱"
    assert unsealed["threshold"]["entry_day_close"] == 10.9
    assert unsealed["threshold"]["entry_limit"] == 11.0

    weak = leader_board.exit_decision(
        as_of=datetime.combine(DAY, time(10), CN_TZ), mark=10.6, **base,
    )
    assert weak["reason"] == "买入日炸板或次日转弱"
    assert weak["threshold"]["weak_open_price"] == pytest.approx(10.67)

    unpromoted = leader_board.exit_decision(
        as_of=datetime.combine(DAY, time(10, 30), CN_TZ), mark=11.0,
        **{**base, "session_age": 2},
    )
    assert unpromoted["reason"] == "未晋级到时退出"
    assert unpromoted["threshold"]["price"] == 12.1
    assert unpromoted["threshold"]["time"] == "10:30:00"

    expired = leader_board.exit_decision(
        as_of=datetime.combine(DAY, time(14, 50), CN_TZ), mark=11.0,
        **{**base, "session_age": 2},
    )
    assert expired["reason"] == "持有到期"
    assert expired["threshold"]["time"] == "14:50:00"


def test_optimizer_uses_aligned_holdout_and_only_proposes_shadow():
    groups = parameter_grid(1)
    variants = {}
    for name in groups:
        good = name == "higher_gap"
        variants[name] = [{"date": str(DAY + timedelta(days=i)), "net": 0.003 if good else 0.001,
                           "stress_net": 0.002 if good else 0.0, "wins": 2 if good else 1, "closed": 2,
                           "orders": 3, "filled_orders": 2} for i in range(210)]
    payload = {"prior_boards": 1, "champion": "default", "variants": variants,
               "execution_evidence": "queue_replay", "data_version": "fixture", "replay_version": "fixture",
               "rule_version": "fixture"}
    report = propose(payload)
    assert report["status"] == "shadow_candidate"
    assert report["candidate"] == "higher_gap"
    assert propose({**payload, "last_examined_holdout_end": report["holdout_end"]})["status"] == "retain"
    assert propose({**payload, "execution_evidence": "daily_prices"})["status"] == "retain"
    for row in variants["higher_gap"][-60:]:
        row["stress_net"] = -0.002
    assert propose(payload)["status"] == "retain"


def test_queue_only_fills_after_arrival_and_ahead_consumption():
    arrival = datetime.combine(DAY, time(9, 33))
    events = [QueueEvent(10, arrival, "trade_at_limit", 300),
              QueueEvent(11, arrival + timedelta(seconds=1), "cancel_ahead", 60),
              QueueEvent(12, arrival + timedelta(seconds=2), "trade_at_limit", 180),
              QueueEvent(13, arrival + timedelta(seconds=3), "cancel_effective", 0),
              QueueEvent(14, arrival + timedelta(seconds=4), "trade_at_limit", 500)]
    opts = {"arrival_sequence": 10, "exchange_arrival_at": arrival, "expires_at": arrival + timedelta(seconds=30),
            "shares": 200, "known_ahead_shares": 200, "complete_ordered_feed": True}
    assert strict_queue_fills(events, **opts) == [(events[2].exchange_time, 40)]
    assert strict_queue_fills(events, **{**opts, "known_ahead_shares": None}) == []
    assert strict_queue_fills(events, **{**opts, "complete_ordered_feed": False}) == []
    with pytest.raises(ValueError, match="顺序"):
        strict_queue_fills([events[2], events[1]], **opts)


def test_resources_declare_only_observation_strategies(monkeypatch):
    import sys

    from app.strategy import leader_board_rules

    monkeypatch.setitem(sys.modules, "_leader_board_rules", leader_board_rules)
    group = strategy_group()
    assert group.name == "打板策略"
    assert group.strategy_ids == list(leader_board.STRATEGY_IDS)
    for sid in leader_board.STRATEGIES:
        namespace = {}
        exec(group.files[f"{sid}.py"], namespace)
        assert namespace["META"]["screener_only"]
        assert namespace["filter_minute_history"](pl.DataFrame(), {}).is_empty()


def test_current_session_can_be_verified_when_provider_calendar_has_not_advanced(monkeypatch):
    monkeypatch.setattr(data_integrity, "_trading_calendar", lambda: {PRIOR})
    sessions = leader_board.trading_sessions(DAY)
    assert DAY in sessions
    assert max(day for day in sessions if day < DAY) == PRIOR


@pytest.mark.parametrize("boards", [1, 2])
def test_host_scans_exact_unadjusted_minutes_with_resources(tmp_path, monkeypatch, boards):
    specs = strategy_group()
    for name, source in specs.files.items():
        (tmp_path / name).write_text(source, encoding="utf-8")
    day_dir = tmp_path / "ext_data" / leader_board.THEMES / "timeseries" / f"date={PRIOR}"
    day_dir.mkdir(parents=True)
    _themes().write_parquet(day_dir / "part.parquet")
    now = datetime.combine(DAY, time(9, 32, 6), CN_TZ)
    monkeypatch.setattr(leader_board, "cn_now", lambda: now)
    monkeypatch.setattr(leader_board, "minute_basis_is_raw", lambda _: True)
    monkeypatch.setattr(data_integrity, "_trading_calendar", lambda: {PRIOR, DAY})
    monk_requests = []

    def auction(_root, **kwargs):
        monk_requests.append(kwargs)
        payload = _auction()
        payload["items"][0]["item"]["auction_amount"] = 8_000_000
        return payload

    monkeypatch.setattr(leader_board, "load_auction_snapshot", auction)

    def get_raw(symbols, dates):
        assert symbols == [SYMBOL] and dates == [DAY]
        return pl.DataFrame({"symbol": [SYMBOL, SYMBOL],
                             "datetime": [datetime.combine(DAY, time(9, 31)), datetime.combine(DAY, time(9, 32))],
                             "open": [10.4, 10.9], "high": [10.9, 11.0], "low": [10.35, 10.85],
                             "close": [10.9, 11.0], "volume": [500.0, 500.0], "amount": [530000.0, 548000.0]})

    repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path), get_minute_for_backtest=get_raw)
    svc = ScreenerService(repo)
    monkeypatch.setattr(svc, "_assert_integrity", lambda *_args, **_kwargs: None)
    daily = _daily().with_columns(pl.lit(boards).alias("consecutive_limit_ups"))
    monkeypatch.setattr(svc, "_load_enriched_history", lambda *_args: daily)
    engine = StrategyEngine([tmp_path])
    context = svc.build_strategy_context(engine, DAY, list(leader_board.STRATEGIES), timeframe="1m", current=pl.DataFrame())
    matched = engine.run(specs.strategy_ids[boards - 1], context)
    other = engine.run(specs.strategy_ids[2 - boards], context)
    assert len(matched.rows) == 1 and matched.rows[0]["symbol"] == SYMBOL
    assert "竞价额占昨额 4.00%" in matched.rows[0]["observation"]
    assert not matched.entry_signal_hits and other.total == 0
    assert monk_requests[0]["allow_request"] is False
