import pytest

from app.custom.paper_execution import wj_rules
from app.strategy import wj_ids


@pytest.mark.parametrize(("sid", "expected"), [
    (wj_ids.WJ01, (0.0, 0.05, 0.03, 0.15, 2, 1)),
    (wj_ids.WJ02, (-0.05, 0.06, 0.02, 0.20, 1, 1)),
    (wj_ids.WJ03, (0.0, 0.08, 0.02, 0.20, 2, 1)),
    (wj_ids.WJ04, (0.0, 0.06, 0.03, 0.20, 1, 1)),
])
def test_auction_bounds_match_each_strategy(sid, expected):
    rule = wj_rules.auction_rule(sid)
    assert (
        rule["gap_min"], rule["gap_max"], rule["amount_ratio_min"], rule["amount_ratio_max"],
        rule["max_new_per_day"], rule["max_per_theme"],
    ) == expected
    assert wj_rules.entry_eligibility(
        sid, rating="A", gap=expected[0], amount_ratio=expected[2],
        auction_closed=True, auction_final=True,
    )["allowed"]


def test_auction_fails_closed_and_enforces_daily_theme_and_holding_caps():
    sid = wj_ids.WJ02
    assert wj_rules.entry_eligibility(sid, rating="A", gap=0, amount_ratio=0.1)["reason"] == "auction_not_final"
    assert wj_rules.entry_eligibility(
        sid, rating="A", gap=0, amount_ratio=0.1, auction_closed=True, auction_final=True, one_word=True,
    )["reason"] == "auction_fields_missing_or_sealed"
    assert not wj_rules.entry_eligibility(
        sid, rating="A", gap=0, amount_ratio=0.1, auction_closed=True, auction_final=True,
        daily_entries=1,
    )["allowed"]
    assert not wj_rules.entry_eligibility(
        sid, rating="A", gap=0, amount_ratio=0.1, auction_closed=True, auction_final=True,
        same_theme_entries=1,
    )["allowed"]
    assert not wj_rules.entry_eligibility(
        sid, rating="A", gap=0, amount_ratio=0.1, auction_closed=True, auction_final=True,
        already_holding=True,
    )["allowed"]


@pytest.mark.parametrize(("sid", "rating", "expected"), [
    (wj_ids.WJ01, "S", 0.20), (wj_ids.WJ01, "A", 0.20), (wj_ids.WJ01, "B", 0.12),
    (wj_ids.WJ02, "S", 0.24), (wj_ids.WJ02, "A", 0.20), (wj_ids.WJ02, "B", 0.12),
    (wj_ids.WJ03, "S", 0.18), (wj_ids.WJ03, "A", 0.15), (wj_ids.WJ03, "B", 0.09),
    (wj_ids.WJ04, "S", 0.18), (wj_ids.WJ04, "A", 0.15), (wj_ids.WJ04, "B", 0.09),
])
def test_rating_position_caps_follow_source_specs(sid, rating, expected):
    assert wj_rules.strategy_position_cap(sid, rating) == expected


def test_wj05_uses_conservative_fixed_position_cap_without_rating():
    assert wj_rules.strategy_position_cap(wj_ids.WJ05, "ungraded") == 0.20
    assert wj_rules.entry_eligibility(
        wj_ids.WJ05, daily_entries=0, same_theme_entries=0,
    )["allowed"]


def test_wj01_close_exit_keeps_t1_stops_t2_exits_and_locks_limit_up():
    sid = wj_ids.WJ01
    assert wj_rules.close_exit_decision(
        sid, holding_days=0, entry=10, close=9, limit_up_locked=False, one_word_limit_down=False,
    )["reason"] == "t1_unavailable"
    stop = wj_rules.close_exit_decision(
        sid, holding_days=1, entry=10, close=9.5, limit_up_locked=False, one_word_limit_down=False,
    )
    assert stop == {
        "action": "sell_close", "reason": "stop_loss", "label": "固定止损",
        "threshold": 9.5, "defer_max_days": 5,
    }
    assert wj_rules.close_exit_decision(
        sid, holding_days=1, entry=10, close=10.1, limit_up_locked=False, one_word_limit_down=False,
    )["reason"] == "t2_no_limit_up"
    assert wj_rules.close_exit_decision(
        sid, holding_days=3, entry=10, close=12, limit_up_locked=True, one_word_limit_down=False,
    )["reason"] == "limit_up_lock"
    assert wj_rules.close_exit_decision(
        sid, holding_days=4, entry=10, close=12, limit_up_locked=True, one_word_limit_down=False,
    )["reason"] == "max_hold"


def test_wj02_wj03_wj04_and_wj05_have_distinct_exits():
    args = dict(holding_days=1, entry=10, close=10.8, limit_up_locked=False, one_word_limit_down=False)
    assert wj_rules.close_exit_decision(wj_ids.WJ02, **args)["reason"] == "take_profit"
    assert wj_rules.close_exit_decision(wj_ids.WJ02, **(args | {"close": 10.5}), signal_low=10.6)["reason"] == "panic_low"
    assert wj_rules.close_exit_decision(wj_ids.WJ03, **args)["reason"] == "weak_close"
    assert wj_rules.close_exit_decision(wj_ids.WJ04, **args)["reason"] == "weak_close"
    assert wj_rules.close_exit_decision(
        wj_ids.WJ05, **(args | {"holding_days": 0, "close": 9.98}), minute_protection=10.0,
    )["reason"] == "t1_unavailable"
    assert wj_rules.close_exit_decision(
        wj_ids.WJ05, **(args | {"close": 9.98}), minute_protection=10.0,
    )["reason"] == "minute_protection"


def test_one_word_limit_down_defers_until_manual_review():
    args = dict(strategy_id=wj_ids.WJ02, holding_days=1, entry=10, close=8, limit_up_locked=False, one_word_limit_down=True)
    assert wj_rules.close_exit_decision(**args, defer_days=4)["action"] == "defer_limit_down"
    assert wj_rules.close_exit_decision(**args, defer_days=5)["action"] == "manual_review"


def test_circuit_breaker_pauses_entries_and_requires_half_drawdown_recovery():
    safe = dict(daily_loss=0, weekly_loss=0, monthly_loss=0, consecutive_losses=0, loss_pause_remaining=0)
    assert wj_rules.risk_circuit_breaker(**(safe | {"drawdown_from_high": 0.02}))["paused"] is False
    assert wj_rules.risk_circuit_breaker(**(safe | {"daily_loss": 0.02, "drawdown_from_high": 0}))["reason"] == "daily_loss_limit"
    assert wj_rules.risk_circuit_breaker(**(safe | {"weekly_loss": 0.05, "drawdown_from_high": 0}))["reason"] == "weekly_loss_limit"
    streak = wj_rules.risk_circuit_breaker(**(safe | {"consecutive_losses": 4, "drawdown_from_high": 0}))
    assert streak["loss_pause_days_remaining"] == 5
    drawdown = wj_rules.risk_circuit_breaker(**(safe | {"drawdown_from_high": 0.15}))
    assert drawdown["reason"] == "drawdown_limit"
    recovery = wj_rules.risk_circuit_breaker(**(safe | {"drawdown_from_high": 0.10, "drawdown_pause_active": True}))
    assert recovery["paused"] is True and recovery["reason"] == "drawdown_recovery_wait"
    cleared = wj_rules.risk_circuit_breaker(**(safe | {"drawdown_from_high": 0.075, "drawdown_pause_active": True}))
    assert cleared["paused"] is False and cleared["clear_drawdown_pause"] is True
