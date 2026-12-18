"""Persistent WJ account entry brakes. Exits remain independent of this check."""
from __future__ import annotations

import math
from datetime import date, timedelta

from app.strategy import paper

from .wj_rules import risk_circuit_breaker

_REASONS = {
    "daily_loss_limit": "单日亏损达到 2%",
    "weekly_loss_limit": "单周亏损达到 5%",
    "monthly_loss_limit": "单月亏损达到 10%",
    "drawdown_limit": "账户高点回撤达到 15%",
    "drawdown_recovery_wait": "等待账户高点回撤恢复至 7.5% 以内",
    "consecutive_loss_cooldown": "连续亏损四笔，暂停五个交易日",
}


def entry_pause_reason(service, state, day, account, positions, prices) -> str | None:
    """Mark current equity, keep drawdown/loss-streak latches, and decide new entries."""
    day = date.fromisoformat(day) if isinstance(day, str) else day
    held = {symbol: pos for symbol, pos in positions.items() if pos["qty"] > 0}
    if any(not isinstance(prices.get(symbol), (int, float)) or not math.isfinite(prices[symbol])
           or prices[symbol] <= 0 for symbol in held):
        return "持仓缺少可靠估值，暂停开新仓"
    initial = float(account["initial_cash"])
    equity = float(account["cash"]) + sum(pos["qty"] * prices[symbol] for symbol, pos in held.items())
    if not math.isfinite(equity) or equity <= 0 or initial <= 0:
        return "账户权益不可用，暂停开新仓"
    aid = state["account"]
    nav = sorted(
        (row for row in paper.load_nav(service.data_dir, aid) if str(row.get("date")) < day.isoformat()),
        key=lambda row: row["date"],
    )
    if any(not isinstance(row.get("nav"), (int, float)) or not math.isfinite(row["nav"]) or row["nav"] <= 0 for row in nav):
        return "账户历史净值不可用，暂停开新仓"
    rounds = [row for row in paper.round_trips(service.data_dir, aid) if row["close_date"] <= day.isoformat()]
    if not nav and rounds:
        return "缺少账户历史定版净值，暂停开新仓"

    def loss_since(start: date) -> float:
        previous = next((row["nav"] for row in reversed(nav) if row["date"] < start.isoformat()), initial)
        return max(0.0, 1 - equity / previous)

    risk = state.setdefault("wj_account_risk", {})
    peak = max([initial, equity, float(risk.get("peak_equity", initial)), *(row["nav"] for row in nav)])
    risk["peak_equity"] = peak
    drawdown = max(0.0, 1 - equity / peak)
    if drawdown >= 0.15:
        risk["drawdown_paused"] = True
    elif drawdown <= 0.075:
        risk["drawdown_paused"] = False
    streak = 0
    for trade in reversed(rounds):
        if trade["pnl"] >= 0:
            break
        streak += 1
    if streak >= 4 and len(rounds) > risk.get("loss_streak_recorded", 0):
        until = day
        for _ in range(5):
            following = paper.next_trading_session(until)
            if following is None:
                service._save(state)
                return "交易日历不足，无法确定连亏冷却交易日"
            until = following
        risk["loss_streak_recorded"] = len(rounds)
        risk["loss_pause_until"] = until.isoformat()
    cooldown = 1 if risk.get("loss_pause_until", "") >= day.isoformat() else 0
    decision = risk_circuit_breaker(
        daily_loss=loss_since(day), weekly_loss=loss_since(day - timedelta(days=day.weekday())),
        monthly_loss=loss_since(day.replace(day=1)), consecutive_losses=0,
        loss_pause_remaining=cooldown, drawdown_from_high=drawdown,
        drawdown_pause_active=bool(risk.get("drawdown_paused")),
    )
    service._save(state)
    return _REASONS.get(decision["reason"]) if decision["paused"] else None
