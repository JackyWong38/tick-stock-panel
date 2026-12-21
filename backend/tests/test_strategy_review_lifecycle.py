from __future__ import annotations

from copy import deepcopy

import pytest

from app.custom.strategy_review.lifecycle import advance


def _pick(*, status="pending", rules=None, **values):
    return {
        "status": status,
        "rules": rules or {},
        "signal_date": "2026-12-01",
        "entry_date": None,
        "entry_price": None,
        "last_date": None,
        "last_price": None,
        "hold_days": 0,
        "exit_date": None,
        "exit_price": None,
        "exit_reason": None,
        "return_pct": None,
        "issue": None,
        "stop_price": None,
        "target_price": None,
        "peak_price": None,
        "pending_exit": None,
        **values,
    }


def _bar(open_, high, low, close, *, up=None, down=None, suspended=False, scale=None):
    result = {
        "open": open_,
        "high": high,
        "low": low,
        "close": close,
        "limit_up_price": up,
        "limit_down_price": down,
    }
    if suspended:
        result["suspended"] = True
    if scale is not None:
        result["price_scale"] = scale
    return result


def _entered(rules=None, **values):
    pick = _pick(
        status="observing",
        rules=rules,
        signal_date="2026-12-01",
        entry_date="2026-12-02",
        entry_price=10.0,
        last_date="2026-12-02",
        last_price=10.0,
        hold_days=1,
        peak_price=10.0,
    )
    pick.update(values)
    return pick


def test_pending_entry_fills_next_open_and_does_not_mutate_input():
    pick = _pick(rules={"take_profit": 0.1})
    original = deepcopy(pick)

    updated, observation = advance(pick, "2026-12-02", _bar(10, 11, 9.8, 10.5), signal_exit=False)

    assert pick == original
    assert updated["status"] == "observing"
    assert updated["entry_date"] == "2026-12-02"
    assert updated["entry_price"] == 10
    assert updated["hold_days"] == 1
    assert updated["return_pct"] == pytest.approx(0.05)
    assert observation == {
        "date": "2026-12-02",
        "open": 10.0,
        "high": 11.0,
        "low": 9.8,
        "close": 10.5,
        "return_pct": pytest.approx(0.05),
        "stop_price": None,
        "target_price": 11.0,
        "event": "entry",
    }


def test_observation_only_uses_signal_close_and_closes_after_requested_window():
    pick = _pick(status="observing", rules={"observation_only": True, "observation_days": 2},
                 signal_date="2026-12-01", entry_date="2026-12-01", entry_price=10.0,
                 last_date="2026-12-01", last_price=10.0, hold_days=0)
    first, obs1 = advance(pick, "2026-12-02", _bar(10.1, 10.4, 10.0, 10.2, up=10.2), signal_exit=True)
    assert first["status"] == "observing"
    assert first["hold_days"] == 1
    assert first["return_pct"] == pytest.approx(.02)
    assert first["exit_date"] is None
    assert obs1["event"] == "observation"
    assert obs1["stop_price"] is None and obs1["target_price"] is None

    closed, obs2 = advance(first, "2026-12-03", _bar(10.2, 10.5, 10.1, 10.4), signal_exit=True)
    assert closed["status"] == "closed"
    assert closed["hold_days"] == 2
    assert closed["exit_reason"] == "observation_complete"
    assert closed["exit_price"] == 10.4
    assert closed["return_pct"] == pytest.approx(.04)
    assert obs2["event"] == "observation_complete"


@pytest.mark.parametrize(
    ("bar", "reason"),
    [
        (None, "日线缺失或无效"),
        ({"open": 10, "high": 11, "low": 9, "close": None}, "日线缺失或无效"),
        (_bar(10, 10, 10, 10, up=10), "开盘涨停"),
    ],
)
def test_next_session_entry_failure_is_explicitly_unfilled(bar, reason):
    updated, observation = advance(_pick(), "2026-12-02", bar, signal_exit=None)

    assert updated["status"] == "unfilled"
    assert reason in updated["issue"]
    assert observation is None


def test_t_plus_one_skips_entry_day_price_exit_then_applies_fixed_stop():
    pick = _pick(rules={"stop_loss": 0.05, "take_profit": 0.1})
    entered, entry_obs = advance(pick, "2026-12-02", _bar(10, 12, 8, 10), signal_exit=False)
    assert entered["status"] == "observing"
    assert entry_obs["event"] == "entry"

    closed, observation = advance(
        entered, "2026-12-03", _bar(9.8, 10.0, 9.2, 9.4), signal_exit=False
    )
    assert closed["status"] == "closed"
    assert closed["exit_reason"] == "stop_loss"
    assert closed["exit_price"] == pytest.approx(9.5)
    assert closed["return_pct"] == pytest.approx(-0.05)
    assert observation["event"] == "stop_loss"


@pytest.mark.parametrize(
    ("bar", "reason", "price"),
    [
        (_bar(8.9, 9.1, 8.8, 9.0), "stop_loss", 8.9),
        (_bar(10.2, 11.2, 10.1, 11.0), "take_profit", 11.0),
    ],
)
def test_fixed_risk_open_gap_and_intraday_target(bar, reason, price):
    rules = {"stop_loss": -0.05, "take_profit": 0.1}
    updated, _ = advance(_entered(rules), "2026-12-03", bar, signal_exit=False)
    assert updated["status"] == "closed"
    assert updated["exit_reason"] == reason
    assert updated["exit_price"] == pytest.approx(price)


def test_trailing_stop_uses_prior_peak_and_today_open_for_gap():
    pick = _entered({"trailing_stop": 0.1}, peak_price=12.0)
    updated, observation = advance(
        pick, "2026-12-03", _bar(10.6, 10.9, 10.4, 10.5), signal_exit=False
    )
    assert updated["exit_reason"] == "trailing_stop"
    assert updated["exit_price"] == pytest.approx(10.6)
    assert observation["event"] == "trailing_stop"


def test_trailing_take_profit_activates_and_close_confirms_new_intraday_line():
    pick = _entered({"trailing_take_profit_activate": 0.1, "trailing_take_profit_drawdown": 0.05})
    updated, observation = advance(
        pick, "2026-12-03", _bar(10.0, 12.0, 9.8, 11.2), signal_exit=False
    )
    assert updated["exit_reason"] == "trailing_take_profit"
    assert updated["exit_price"] == pytest.approx(11.4)
    assert observation["event"] == "trailing_take_profit"


def test_confirmed_trailing_stop_precedes_same_day_take_profit_touch():
    pick = _entered({"trailing_stop": 0.1, "take_profit": 0.1})
    updated, _ = advance(pick, "2026-12-03", _bar(10.5, 12.0, 10.0, 10.5), signal_exit=False)
    assert updated["exit_reason"] == "trailing_stop"
    assert updated["exit_price"] == pytest.approx(10.8)


def test_same_day_high_does_not_make_ambiguous_low_a_trailing_exit():
    pick = _entered({"trailing_stop": 0.1})
    updated, observation = advance(
        pick, "2026-12-03", _bar(10.0, 12.0, 9.8, 11.5), signal_exit=False
    )
    assert updated["status"] == "observing"
    assert updated["peak_price"] == 12.0
    assert updated["stop_price"] == pytest.approx(10.8)
    assert observation["event"] == "hold"


def test_price_scale_preserves_entry_basis_returns_and_raw_quote_fields():
    pick = _pick(rules={"stop_loss": 0.1, "take_profit": 0.1})
    entered, _ = advance(pick, "2026-12-02", _bar(20, 20.5, 19.8, 20.2), signal_exit=False)
    observed, observation = advance(
        entered,
        "2026-12-03",
        _bar(10.0, 10.3, 9.7, 10.2, scale=2.0),
        signal_exit=False,
    )
    assert observed["status"] == "observing"
    assert observed["peak_price"] == pytest.approx(20.6)
    assert observed["return_pct"] == pytest.approx(0.02)
    assert observation["open"] == 10.0
    assert observation["stop_price"] == pytest.approx(9.0)
    assert observation["target_price"] == pytest.approx(11.0)

    closed, observation = advance(
        observed,
        "2026-12-04",
        _bar(10.8, 11.0, 10.5, 10.9, scale=2.0),
        signal_exit=False,
    )
    assert closed["status"] == "closed"
    assert closed["exit_price"] == pytest.approx(11.0)
    assert closed["return_pct"] == pytest.approx(0.1)
    assert observation["close"] == 10.9


def test_signal_and_max_hold_schedule_sell_then_retry_through_limit_down():
    pick = _entered(
        {"exit_signals": ["exit"], "max_hold_days": 2},
    )
    scheduled, first = advance(pick, "2026-12-03", _bar(10, 10.2, 9.9, 10), signal_exit=True)
    assert scheduled["pending_exit"] == {
        "reason": "signal_exit",
        "requested_date": "2026-12-03",
    }
    assert first["event"] == "signal_exit_scheduled"

    blocked, blocked_obs = advance(
        scheduled,
        "2026-12-04",
        _bar(9.0, 9.0, 9.0, 9.0, down=9.0),
        signal_exit=False,
    )
    assert blocked["status"] == "observing"
    assert blocked["pending_exit"] == scheduled["pending_exit"]
    assert blocked["hold_days"] == 3
    assert "跌停" in blocked["issue"]
    assert blocked_obs["event"] == "pending_exit_blocked_limit_down"

    closed, exit_obs = advance(
        blocked, "2026-12-07", _bar(9.2, 9.5, 9.1, 9.3, down=9.0), signal_exit=False
    )
    assert closed["status"] == "closed"
    assert closed["exit_reason"] == "signal_exit"
    assert closed["exit_price"] == pytest.approx(9.2)
    assert exit_obs["event"] == "signal_exit"


def test_scheduled_exit_on_one_price_bar_without_limit_down():
    pick = _entered(pending_exit={"reason": "signal_exit", "requested_date": "2026-12-02"})
    closed, observation = advance(pick, "2026-12-03", _bar(9.5, 9.5, 9.5, 9.5), signal_exit=False)
    assert closed["status"] == "closed"
    assert closed["exit_price"] == pytest.approx(9.5)
    assert observation["event"] == "signal_exit"


def test_price_stop_at_locked_limit_down_is_retried_on_later_open():
    pick = _entered({"stop_loss": 0.05})
    waiting, observation = advance(
        pick, "2026-12-03", _bar(9, 9, 9, 9, down=9.005), signal_exit=False
    )
    assert waiting["status"] == "observing"
    assert waiting["pending_exit"]["reason"] == "stop_loss"
    assert observation["event"] == "pending_exit_blocked_limit_down"
    closed, _ = advance(waiting, "2026-12-04", _bar(8.9, 9.1, 8.8, 9), signal_exit=False)
    assert closed["status"] == "closed"
    assert closed["exit_price"] == pytest.approx(8.9)


def test_max_hold_is_scheduled_at_close_and_fills_at_later_open():
    pick = _entered({"max_hold_days": 2})
    scheduled, observation = advance(
        pick, "2026-12-03", _bar(10, 10.3, 9.8, 10.1), signal_exit=None
    )
    assert scheduled["pending_exit"]["reason"] == "max_hold"
    assert observation["event"] == "max_hold_scheduled"
    closed, _ = advance(scheduled, "2026-12-04", _bar(10.5, 10.8, 10.2, 10.6), signal_exit=None)
    assert closed["exit_price"] == pytest.approx(10.5)
    assert closed["exit_reason"] == "max_hold"


def test_missing_exit_signal_marks_outcome_gap_but_independent_time_exit_runs():
    pick = _entered({"exit_signals": ["exit"], "max_hold_days": 2})
    updated, observation = advance(pick, "2026-12-03", _bar(10, 10.2, 9.9, 10), signal_exit=None)
    assert updated["signal_gap"] is True
    assert "无法验证策略卖出信号" in updated["issue"]
    assert observation["event"] == "max_hold_scheduled"

    closed, _ = advance(updated, "2026-12-04", _bar(10, 10.2, 9.9, 10), signal_exit=False)
    assert closed["status"] == "closed"
    assert closed["exit_reason"] == "max_hold"
    assert closed["signal_gap"] is True


def test_native_exit_dependency_also_marks_unavailable_signal_gap():
    updated, observation = advance(
        _entered({"native_exit": True}),
        "2026-12-03",
        _bar(10, 10.2, 9.9, 10),
        signal_exit=None,
    )
    assert updated["signal_gap"] is True
    assert observation["event"] == "signal_unavailable"


def test_missing_or_invalid_held_bar_is_a_sticky_data_gap_without_phantom_day():
    pick = _entered()
    updated, observation = advance(pick, "2026-12-03", None, signal_exit=False)
    assert updated["data_gap"] is True
    assert updated["signal_gap"] is True
    assert updated["hold_days"] == 1
    assert updated["last_date"] == pick["last_date"]
    assert observation == {"date": "2026-12-03", "event": "missing_bar"}

    later, _ = advance(updated, "2026-12-04", _bar(10, 10.2, 9.9, 10), signal_exit=False)
    assert later["hold_days"] == 2
    assert later["signal_gap"] is True


def test_known_suspension_does_not_count_or_mark_an_unknown_data_gap():
    pick = _entered()
    updated, observation = advance(
        pick,
        "2026-12-03",
        {"suspended": True},
        signal_exit=False,
    )
    assert observation == {"date": "2026-12-03", "event": "suspended"}
    assert updated["hold_days"] == 1
    assert updated["last_date"] == pick["last_date"]
    assert not updated.get("data_gap")
    assert not updated.get("signal_gap")


def test_suspended_day_does_not_require_a_new_tradable_sell_signal():
    updated, observation = advance(
        _entered({"exit_signals": ["exit"]}),
        "2026-12-03",
        {"suspended": True},
        signal_exit=None,
    )
    assert updated["hold_days"] == 1
    assert not updated.get("signal_gap")
    assert "停牌" in updated["issue"]
    assert observation == {"date": "2026-12-03", "event": "suspended"}


def test_duplicate_day_and_terminal_states_are_idempotent():
    pick = _entered()
    duplicate, observation = advance(pick, "2026-12-02", _bar(10, 10.2, 9.9, 10), signal_exit=True)
    assert duplicate == pick
    assert observation is None

    closed = _pick(status="closed", exit_date="2026-12-02")
    unchanged, observation = advance(closed, "2026-12-03", _bar(10, 10, 10, 10), signal_exit=False)
    assert unchanged == closed
    assert observation is None
