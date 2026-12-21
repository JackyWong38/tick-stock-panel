"""Pure daily lifecycle transitions for strategy review picks.

Bar and displayed threshold prices use raw execution quotes. An optional
``price_scale`` converts each day's raw prices into entry-day units for risk
checks and return calculation. Returns are gross (fees and slippage excluded).
"""

from __future__ import annotations

import math
from copy import deepcopy
from datetime import date
from typing import Any


def advance(
    pick: dict,
    day: str,
    bar: dict | None,
    signal_exit: bool | None,
) -> tuple[dict, dict | None]:
    """Advance one pick through one actual market day without mutating inputs.

    Entries fill at the next session's open. A close-based signal or time exit
    becomes a serialized sell intent for a later session, where it fills at the
    first valid open that is not locked at the lower price limit.
    """
    state = deepcopy(pick)
    current_day = _day(day)
    status = state.get("status")
    if status in {"closed", "unfilled"}:
        return state, None
    if status not in {"pending", "observing"}:
        raise ValueError(f"unsupported strategy review pick status: {status!r}")

    signal_day = _optional_day(state.get("signal_date"))
    if signal_day is not None and current_day <= signal_day:
        return state, None
    last_day = _optional_day(state.get("last_date"))
    if last_day is not None and current_day <= last_day:
        return state, None

    if (state.get("rules") or {}).get("observation_only") is True:
        return _advance_observation(state, day, bar)

    if status == "pending":
        if isinstance(bar, dict) and bar.get("suspended") is True:
            state.update(
                status="unfilled",
                exit_reason="entry_unavailable",
                issue=f"{day} 停牌，次日开盘未入场",
            )
            return state, None
        prices = _valid_bar(bar)
        if prices is None:
            state.update(
                status="unfilled",
                exit_reason="entry_unavailable",
                issue=f"{day} 日线缺失或无效，无法确认开盘入场",
            )
            return state, None
        if _at_or_above_limit(prices["open"], _price(bar.get("limit_up_price"))):
            state.update(
                status="unfilled",
                exit_reason="entry_unavailable",
                issue=f"{day} 开盘涨停，按未入场处理",
            )
            return state, None

        scale = prices["scale"]
        entry = prices["open"]
        state.update(
            status="observing",
            entry_date=day,
            entry_price=entry,
            last_date=day,
            last_price=prices["close"],
            hold_days=1,
            entry_scale=scale,
            peak_price=max(entry, prices["high"]) * scale,
            issue=None,
        )
        state["return_pct"] = prices["close"] / entry - 1
        state["stop_price"] = _stop_price(state, state["peak_price"], scale)
        state["target_price"] = _target_price(state, scale)
        observation = _observation(day, prices, state["return_pct"], state, "entry")
        _queue_close_exit(state, day, signal_exit, observation)
        return state, observation

    prices = _valid_bar(bar)
    if prices is None:
        if isinstance(bar, dict) and bar.get("suspended") is True:
            if not (state.get("data_gap") or state.get("signal_gap")):
                state["issue"] = f"{day} 停牌，未计入持有天数"
            if _uses_exit_signal(state) and signal_exit is True and not state.get("pending_exit"):
                _schedule(state, day, "signal_exit")
            return state, {"date": day, "event": "suspended"}
        state["data_gap"] = True
        state["signal_gap"] = True
        state["issue"] = f"{day} 持有期日线缺失或无效，该样本不计入胜率"
        return state, {"date": day, "event": "missing_bar"}

    entry_basis = _entry_basis_price(state)
    if entry_basis is None:
        state["issue"] = f"{day} 无有效入场价，无法更新复盘"
        return state, None

    hold_days = int(state.get("hold_days") or 0) + 1
    state["hold_days"] = hold_days
    state["last_date"] = day
    state["last_price"] = prices["close"]
    if not (state.get("data_gap") or state.get("signal_gap")):
        state["issue"] = None

    pending = state.get("pending_exit")
    if pending:
        scale = prices["scale"]
        down_limit = _price(bar.get("limit_down_price"))
        locked_down = _at_or_below_limit(prices["open"], down_limit)
        if locked_down:
            if not (state.get("data_gap") or state.get("signal_gap")):
                state["issue"] = f"{day} 开盘跌停，出场延后"
            state["peak_price"] = max(
                _price(state.get("peak_price")) or entry_basis, prices["high"] * scale
            )
            _set_live_prices(state, scale)
            state["return_pct"] = (prices["close"] * scale) / entry_basis - 1
            return state, _observation(
                day,
                prices,
                state["return_pct"],
                state,
                "pending_exit_blocked_limit_down",
            )

        reason = _pending_reason(pending)
        _close(state, day, prices["open"], reason, prices["scale"])
        return state, _observation(day, prices, state["return_pct"], state, reason)

    scale = prices["scale"]
    peak_before = _price(state.get("peak_price")) or entry_basis
    basis_bar = {name: prices[name] * scale for name in ("open", "high", "low", "close")}
    triggered = _price_exit(state, basis_bar, peak_before)
    if triggered is not None:
        price_basis, reason, stop_threshold = triggered
        if _at_or_below_limit(price_basis / scale, _price(bar.get("limit_down_price"))):
            _schedule(state, day, reason)
            state["peak_price"] = max(peak_before, basis_bar["high"])
            state["return_pct"] = basis_bar["close"] / entry_basis - 1
            if not (state.get("data_gap") or state.get("signal_gap")):
                state["issue"] = f"{day} 触发价处于跌停，出场延后"
            _set_live_prices(state, scale)
            return state, _observation(
                day, prices, state["return_pct"], state, "pending_exit_blocked_limit_down"
            )
        _close(state, day, price_basis / scale, reason, scale)
        state["stop_price"] = (
            stop_threshold / scale
            if stop_threshold is not None
            else _stop_price(state, peak_before, scale)
        )
        state["target_price"] = _target_price(state, scale)
        return state, _observation(day, prices, state["return_pct"], state, reason)

    peak_after = max(peak_before, basis_bar["high"])
    state["peak_price"] = peak_after
    state["return_pct"] = basis_bar["close"] / entry_basis - 1
    _set_live_prices(state, scale)
    observation = _observation(day, prices, state["return_pct"], state, "hold")
    _queue_close_exit(state, day, signal_exit, observation)
    return state, observation


def _advance_observation(state: dict, day: str, bar: dict | None) -> tuple[dict, dict | None]:
    """Track a signal-day close reference through a finite close-to-close window."""
    if state.get("status") != "observing":
        return state, None
    prices = _valid_bar(bar)
    if prices is None:
        if isinstance(bar, dict) and bar.get("suspended") is True:
            state["issue"] = f"{day} 停牌，未计入观察天数"
            return state, {"date": day, "event": "observation_suspended"}
        state["data_gap"] = True
        state["issue"] = f"{day} 观察期日线缺失或无效，该样本不计入交易胜率"
        return state, {"date": day, "event": "observation_missing_bar"}
    reference = _price(state.get("entry_price"))
    signal_date = _optional_day(state.get("signal_date"))
    window = _positive_int((state.get("rules") or {}).get("observation_days"))
    if reference is None or signal_date is None or window is None:
        state["issue"] = f"{day} 观察样本缺少收盘参考价、信号日期或有效观察期限"
        return state, None

    state["hold_days"] = int(state.get("hold_days") or 0) + 1
    state["last_date"] = day
    state["last_price"] = prices["close"]
    state["return_pct"] = (prices["close"] * prices["scale"]) / reference - 1
    state["issue"] = None
    event = "observation"
    if state["hold_days"] >= window:
        state.update(status="closed", exit_date=day, exit_price=prices["close"],
                     exit_reason="observation_complete")
        event = "observation_complete"
    return state, {
        "date": day, "open": prices["open"], "high": prices["high"],
        "low": prices["low"], "close": prices["close"],
        "return_pct": state["return_pct"], "stop_price": None,
        "target_price": None, "event": event,
    }


def _queue_close_exit(state: dict, day: str, signal_exit: bool | None, observation: dict) -> None:
    rules = state.get("rules") or {}
    configured = _uses_exit_signal(state)
    if configured and signal_exit is None:
        state["signal_gap"] = True
        state["issue"] = f"{day} 无法验证策略卖出信号，该样本不计入胜率"
        if observation["event"] == "hold":
            observation["event"] = "signal_unavailable"
    elif configured and signal_exit is True:
        _schedule(state, day, "signal_exit")
        observation["event"] = "signal_exit_scheduled"
        return

    max_hold = _positive_int(rules.get("max_hold_days"))
    if max_hold is not None and int(state.get("hold_days") or 0) >= max_hold:
        _schedule(state, day, "max_hold")
        observation["event"] = "max_hold_scheduled"


def _schedule(state: dict, day: str, reason: str) -> None:
    state["pending_exit"] = {"reason": reason, "requested_date": day}


def _uses_exit_signal(state: dict) -> bool:
    rules = state.get("rules") or {}
    return bool(rules.get("exit_signals")) or bool(rules.get("native_exit"))


def _pending_reason(pending: Any) -> str:
    if isinstance(pending, dict):
        reason = pending.get("reason")
        if reason in {
            "signal_exit",
            "max_hold",
            "stop_loss",
            "trailing_stop",
            "trailing_take_profit",
            "take_profit",
        }:
            return str(reason)
    return "scheduled_exit"


def _price_exit(
    state: dict, bar: dict[str, float], peak_before: float
) -> tuple[float, str, float | None] | None:
    entry = _entry_basis_price(state)
    if entry is None:
        return None
    opening_peak = max(peak_before, bar["open"])
    stop_lines = _stop_lines(state, opening_peak)
    stop_threshold, stop_reason = max(
        stop_lines, key=lambda item: item[0], default=(None, "stop_loss")
    )
    target = _target_price(state)

    # The open is the first known point of the session, so gaps fill there.
    if stop_threshold is not None and bar["open"] <= stop_threshold:
        return bar["open"], stop_reason, stop_threshold
    if target is not None and bar["open"] >= target:
        return bar["open"], "take_profit", None

    stop_touched = stop_threshold is not None and bar["low"] <= stop_threshold
    target_touched = target is not None and bar["high"] >= target
    # A new high can ratchet a trailing line intraday. Its low is ambiguous in
    # daily OHLC, so require the close to confirm a post-high drawdown.
    dynamic_stop = None
    if bar["high"] > opening_peak:
        moving_lines = _moving_stop_lines(state, bar["high"])
        confirmed = [(line, reason) for line, reason in moving_lines if bar["close"] <= line]
        if confirmed:
            dynamic_stop = max(confirmed, key=lambda item: item[0])

    if stop_touched:
        return stop_threshold, stop_reason, stop_threshold
    if target_touched and (dynamic_stop is None or target <= dynamic_stop[0]):
        return target, "take_profit", None
    if dynamic_stop is not None:
        line, reason = dynamic_stop
        return line, reason, line

    return None


def _stop_lines(state: dict, peak: float) -> list[tuple[float, str]]:
    rules = state.get("rules") or {}
    entry = _entry_basis_price(state)
    if entry is None:
        return []
    lines: list[tuple[float, str]] = []
    stop_loss = _ratio(rules.get("stop_loss"))
    if stop_loss is not None:
        lines.append((entry * (1 - abs(stop_loss)), "stop_loss"))
    lines.extend(_moving_stop_lines(state, peak))
    return lines


def _moving_stop_lines(state: dict, peak: float) -> list[tuple[float, str]]:
    rules = state.get("rules") or {}
    entry = _entry_basis_price(state)
    if entry is None:
        return []
    lines: list[tuple[float, str]] = []
    trailing_stop = _ratio(rules.get("trailing_stop"))
    if trailing_stop is not None:
        lines.append((peak * (1 - abs(trailing_stop)), "trailing_stop"))
    activate = _ratio(rules.get("trailing_take_profit_activate"))
    drawdown = _ratio(rules.get("trailing_take_profit_drawdown"))
    if activate is not None and drawdown is not None and peak / entry - 1 >= activate:
        lines.append((peak * (1 - abs(drawdown)), "trailing_take_profit"))
    return lines


def _stop_price(state: dict, peak: float, scale: float = 1.0) -> float | None:
    lines = _stop_lines(state, peak)
    threshold = max(lines, key=lambda item: item[0], default=(None, ""))[0]
    return threshold / scale if threshold is not None else None


def _target_price(state: dict, scale: float = 1.0) -> float | None:
    entry = _entry_basis_price(state)
    target = _ratio((state.get("rules") or {}).get("take_profit"))
    if entry is None or target is None:
        return None
    return entry * (1 + abs(target)) / scale


def _entry_basis_price(state: dict) -> float | None:
    entry = _price(state.get("entry_price"))
    scale = _price(state.get("entry_scale")) or 1.0
    return entry * scale if entry is not None else None


def _set_live_prices(state: dict, scale: float = 1.0) -> None:
    peak = _price(state.get("peak_price")) or _entry_basis_price(state)
    state["stop_price"] = _stop_price(state, peak, scale) if peak is not None else None
    state["target_price"] = _target_price(state, scale)


def _close(state: dict, day: str, price: float, reason: str, scale: float = 1.0) -> None:
    entry = _entry_basis_price(state)
    if entry is None:
        raise ValueError("cannot close a position without a valid entry price")
    state.update(
        status="closed",
        exit_date=day,
        exit_price=price,
        exit_reason=reason,
        return_pct=(price * scale) / entry - 1,
        last_date=day,
        last_price=price,
        pending_exit=None,
        issue=state.get("issue") if (state.get("data_gap") or state.get("signal_gap")) else None,
    )


def _observation(
    day: str,
    bar: dict[str, float],
    return_pct: float,
    state: dict,
    event: str,
) -> dict:
    return {
        "date": day,
        "open": bar["open"],
        "high": bar["high"],
        "low": bar["low"],
        "close": bar["close"],
        "return_pct": return_pct,
        "stop_price": state.get("stop_price"),
        "target_price": state.get("target_price"),
        "event": event,
    }


def _valid_bar(bar: dict | None) -> dict[str, float] | None:
    if not isinstance(bar, dict):
        return None
    prices = {name: _price(bar.get(name)) for name in ("open", "high", "low", "close")}
    prices["scale"] = _price(bar.get("price_scale", 1.0))
    if any(value is None for value in prices.values()):
        return None
    open_price, high, low, close = (float(prices[k]) for k in ("open", "high", "low", "close"))
    if high < max(open_price, close, low) or low > min(open_price, close, high):
        return None
    return {key: float(value) for key, value in prices.items() if value is not None}


def _price(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    parsed = float(value)
    return parsed if math.isfinite(parsed) and parsed > 0 else None


def _ratio(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    parsed = float(value)
    return parsed if math.isfinite(parsed) else None


def _positive_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def _at_or_above_limit(value: float, limit: float | None) -> bool:
    return limit is not None and value >= limit


def _at_or_below_limit(value: float, limit: float | None) -> bool:
    return limit is not None and value <= limit


def _day(value: str) -> date:
    try:
        parsed = date.fromisoformat(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"day must be an ISO date: {value!r}") from exc
    if parsed.isoformat() != value:
        raise ValueError(f"day must be an ISO date: {value!r}")
    return parsed


def _optional_day(value: Any) -> date | None:
    return _day(value) if isinstance(value, str) and value else None
