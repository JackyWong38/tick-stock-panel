"""Pure WJ01–WJ05 paper execution policy.

This module describes only the strategy's documented entry/exit rules. Callers
persist trigger intents and manage orders using the existing paper ledger.
"""
from __future__ import annotations

import math

from app.strategy import wj_ids

_RATING_MULTIPLIER = {"S": 1.2, "A": 1.0, "B": 0.6}
_STRATEGY_POSITION_CAP = {
    wj_ids.WJ01: 0.20,
    wj_ids.WJ02: 0.25,
    wj_ids.WJ03: 0.20,
    wj_ids.WJ04: 0.20,
    wj_ids.WJ05: 0.20,
}

_AUCTION_RULES = {
    wj_ids.WJ01: {
        "gap_min": 0.0, "gap_max": 0.05, "amount_ratio_min": 0.03, "amount_ratio_max": 0.15,
        "max_new_per_day": 2, "max_per_theme": 1,
    },
    wj_ids.WJ02: {
        "gap_min": -0.05, "gap_max": 0.06, "amount_ratio_min": 0.02, "amount_ratio_max": 0.20,
        "max_new_per_day": 1, "max_per_theme": 1,
    },
    wj_ids.WJ03: {
        "gap_min": 0.0, "gap_max": 0.08, "amount_ratio_min": 0.02, "amount_ratio_max": 0.20,
        "max_new_per_day": 2, "max_per_theme": 1,
    },
    # TSP currently cannot place WJ04's specified 14:56 close-auction entry.
    # Use the source's documented next-open-confirm fallback.
    wj_ids.WJ04: {
        "gap_min": 0.0, "gap_max": 0.06, "amount_ratio_min": 0.03, "amount_ratio_max": 0.20,
        "max_new_per_day": 1, "max_per_theme": 1,
    },
}

_EXIT_LABELS = {
    "stop_loss": "固定止损",
    "panic_low": "跌破恐慌日低点",
    "fold_low": "跌破折叠日低点",
    "limit_down_defer": "一字跌停无法成交，顺延",
    "limit_down_manual": "一字跌停顺延已满，转人工处理",
    "max_hold": "达到最长持有期",
    "take_profit": "达到固定止盈",
    "t2_no_limit_up": "T+2 收盘未涨停退出",
    "weak_close": "收盘未达到续持条件",
    "limit_up_lock": "收盘涨停锁仓",
    "t1_unavailable": "T+1 买入日不可卖",
    "hold": "按策略继续持有",
    "minute_protection": "分钟突破保护位失守",
    "minute_next_session": "分钟策略次日收盘评估",
}


def _finite(value: float | None) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return float(value)


def _decision(action: str, reason: str, threshold: float | int | None = None, *, defer_max_days: int = 5) -> dict:
    return {
        "action": action,
        "reason": reason,
        "label": _EXIT_LABELS[reason],
        "threshold": threshold,
        "defer_max_days": defer_max_days,
    }


def auction_rule(strategy_id: str) -> dict | None:
    """Return the strategy's auction-confirmation bounds. WJ05 has no auction gate."""
    if strategy_id == wj_ids.WJ05:
        return None
    rule = _AUCTION_RULES.get(strategy_id)
    if rule is None:
        raise ValueError(f"未知的乌江望月策略：{strategy_id}")
    return dict(rule)


def strategy_position_cap(strategy_id: str, rating: str, env_coef: float = 1.0) -> float:
    """Per-stock notional cap as a fraction of account equity."""
    cap = _STRATEGY_POSITION_CAP.get(strategy_id)
    if strategy_id == wj_ids.WJ05:
        return cap or 0.0
    multiplier = _RATING_MULTIPLIER.get(str(rating).upper())
    if cap is None or multiplier is None:
        return 0.0
    if strategy_id == wj_ids.WJ01:
        coef = _finite(env_coef)
        return min(cap, cap * multiplier * min(max(coef or 0, 0), 1))
    if strategy_id == wj_ids.WJ02:
        return min(cap, 0.20 * multiplier)
    if strategy_id == wj_ids.WJ03:
        return min(cap, 0.15 * multiplier)
    if strategy_id == wj_ids.WJ04:
        return min(cap, 0.15 * multiplier)
    # The document does not specify WJ05 sizing, so use a conservative cap.
    return cap


def close_exit_decision(
    strategy_id: str,
    *,
    holding_days: int,
    entry: float,
    close: float,
    limit_up_locked: bool,
    one_word_limit_down: bool,
    signal_low: float | None = None,
    minute_protection: float | None = None,
    defer_days: int = 0,
) -> dict:
    """Return one prioritized close decision; holding_days 0 is the T+1 entry day."""
    if strategy_id not in _STRATEGY_POSITION_CAP:
        raise ValueError(f"未知的乌江望月策略：{strategy_id}")
    if isinstance(holding_days, bool) or not isinstance(holding_days, int) or holding_days < 0:
        raise ValueError("holding_days 必须是非负整数")
    entry_value, close_value = _finite(entry), _finite(close)
    if entry_value is None or close_value is None or entry_value <= 0 or close_value <= 0:
        return _decision("hold", "hold")
    if holding_days < 1:
        return _decision("hold", "t1_unavailable")
    if one_word_limit_down:
        return _decision(
            "manual_review" if defer_days >= 5 else "defer_limit_down",
            "limit_down_manual" if defer_days >= 5 else "limit_down_defer",
            defer_days,
        )

    if strategy_id == wj_ids.WJ05:
        protection = _finite(minute_protection)
        if protection is not None and close_value < protection:
            return _decision("sell_close", "minute_protection", protection)
        return _decision("hold", "hold")

    loss_pct, max_days = {
        wj_ids.WJ01: (0.05, 4),
        wj_ids.WJ02: (0.07, 4),
        wj_ids.WJ03: (0.07, 3),
        wj_ids.WJ04: (0.07, 3),
    }[strategy_id]
    stop_price = entry_value * (1 - loss_pct)
    if strategy_id == wj_ids.WJ01:
        stop_price = round(stop_price + 1e-9, 2)
        close_value = round(close_value, 2)
    if close_value <= stop_price + 1e-9:
        return _decision("sell_close", "stop_loss", stop_price)
    if strategy_id in {wj_ids.WJ02, wj_ids.WJ04}:
        signal_floor = _finite(signal_low)
        if signal_floor is not None and close_value < signal_floor:
            reason = "panic_low" if strategy_id == wj_ids.WJ02 else "fold_low"
            return _decision("sell_close", reason, signal_floor)
    if limit_up_locked and holding_days < max_days:
        return _decision("hold", "limit_up_lock", max_days)
    if holding_days >= max_days:
        return _decision("sell_close", "max_hold", max_days)
    if strategy_id == wj_ids.WJ01:
        return _decision("sell_close", "t2_no_limit_up")
    if strategy_id == wj_ids.WJ02:
        target = entry_value * 1.08
        if close_value >= target:
            return _decision("sell_close", "take_profit", target)
        if close_value < entry_value:
            return _decision("sell_close", "weak_close", entry_value)
        return _decision("hold", "hold")
    if strategy_id == wj_ids.WJ03:
        return _decision("sell_close", "weak_close", entry_value)
    return _decision("sell_close", "weak_close")


def entry_eligibility(
    strategy_id: str,
    *,
    rating: str = "A",
    env_coef: float | None = None,
    gap: float | None = None,
    amount_ratio: float | None = None,
    auction_closed: bool = False,
    auction_final: bool = False,
    one_word: bool = False,
    daily_entries: int = 0,
    same_theme_entries: int = 0,
    already_holding: bool = False,
    breaker_paused: bool = False,
    notional_pct: float | None = None,
    prior_notional_pct: float | None = None,
) -> dict:
    """Check one candidate's rating, auction, count and exposure constraints."""
    if strategy_id not in _STRATEGY_POSITION_CAP:
        raise ValueError(f"未知的乌江望月策略：{strategy_id}")
    cap = strategy_position_cap(strategy_id, rating, env_coef=env_coef if env_coef is not None else 1.0)
    if cap <= 0:
        return {"allowed": False, "reason": "score_below_entry_grade", "position_cap": 0.0}
    if breaker_paused:
        return {"allowed": False, "reason": "account_circuit_breaker", "position_cap": cap}
    rule = auction_rule(strategy_id)
    if rule is not None:
        parsed_gap, parsed_ratio = _finite(gap), _finite(amount_ratio)
        if not auction_closed or not auction_final:
            return {"allowed": False, "reason": "auction_not_final", "position_cap": cap}
        if one_word or parsed_gap is None or parsed_ratio is None:
            return {"allowed": False, "reason": "auction_fields_missing_or_sealed", "position_cap": cap}
        if not rule["gap_min"] <= parsed_gap <= rule["gap_max"]:
            return {"allowed": False, "reason": "auction_gap_out_of_range", "position_cap": cap}
        if not rule["amount_ratio_min"] <= parsed_ratio <= rule["amount_ratio_max"]:
            return {"allowed": False, "reason": "auction_amount_ratio_out_of_range", "position_cap": cap}
    elif one_word:
        return {"allowed": False, "reason": "minute_signal_sealed_at_open", "position_cap": cap}
    if daily_entries >= (rule["max_new_per_day"] if rule else 1):
        return {"allowed": False, "reason": "daily_entry_limit", "position_cap": cap}
    if same_theme_entries >= (rule["max_per_theme"] if rule else 1):
        return {"allowed": False, "reason": "theme_position_limit", "position_cap": cap}
    if already_holding:
        return {"allowed": False, "reason": "already_holding", "position_cap": cap}
    if notional_pct is not None:
        requested = _finite(notional_pct)
        if requested is None or requested <= 0:
            return {"allowed": False, "reason": "invalid_notional", "position_cap": cap}
        current = _finite(prior_notional_pct) or 0.0
        if current + requested > cap + 1e-9:
            return {
                "allowed": False, "reason": "strategy_position_cap", "position_cap": cap,
                "available_notional_pct": max(0.0, cap - current),
            }
    return {"allowed": True, "reason": "confirmed_entry", "position_cap": cap}


def risk_circuit_breaker(
    *,
    daily_loss: float,
    weekly_loss: float,
    monthly_loss: float,
    consecutive_losses: int,
    loss_pause_remaining: int,
    drawdown_from_high: float,
    drawdown_pause_active: bool = False,
) -> dict:
    """Apply the WJ account circuit breaker. Loss inputs are positive fractions."""
    for label, value in (
        ("daily_loss", daily_loss), ("weekly_loss", weekly_loss), ("monthly_loss", monthly_loss),
        ("drawdown_from_high", drawdown_from_high),
    ):
        parsed = _finite(value)
        if parsed is None or parsed < 0:
            raise ValueError(f"{label} 必须是非负有限比例")
    if (
        isinstance(consecutive_losses, bool) or not isinstance(consecutive_losses, int)
        or isinstance(loss_pause_remaining, bool) or not isinstance(loss_pause_remaining, int)
        or consecutive_losses < 0 or loss_pause_remaining < 0
    ):
        raise ValueError("连亏次数和暂停剩余交易日必须为非负整数")
    reason = next((
        label for threshold, value, label in (
            (0.02, daily_loss, "daily_loss_limit"),
            (0.05, weekly_loss, "weekly_loss_limit"),
            (0.10, monthly_loss, "monthly_loss_limit"),
            (0.15, drawdown_from_high, "drawdown_limit"),
        ) if value + 1e-12 >= threshold
    ), None)
    if drawdown_pause_active and drawdown_from_high > 0.075:
        reason = reason or "drawdown_recovery_wait"
    if reason:
        return {"paused": True, "reason": reason, "loss_pause_days_remaining": loss_pause_remaining}
    pause = max(loss_pause_remaining, 5 if consecutive_losses >= 4 else 0)
    if pause:
        return {"paused": True, "reason": "consecutive_loss_cooldown", "loss_pause_days_remaining": pause}
    return {
        "paused": False, "reason": None, "loss_pause_days_remaining": 0,
        "clear_drawdown_pause": drawdown_pause_active and drawdown_from_high <= 0.075,
    }
