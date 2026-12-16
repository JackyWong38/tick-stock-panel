"""Describe the evidence available when a simulated exit was triggered."""

from __future__ import annotations

import math


def _positive(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value > 0


def price_text(value: float) -> str:
    return f"{value:.4f}".rstrip("0").rstrip(".")


def exit_detail(at: str | None, price, position: dict | None = None, *, basis: str = "触发价", rule: str | None = None) -> str:
    parts = []
    if rule:
        parts.append(rule)
    if at:
        parts.append(f"触发于 {at[:19].replace('T', ' ')}")
    if _positive(price):
        parts.append(f"{basis} {price_text(price)} 元")
    if position:
        if _positive(position.get("qty")):
            parts.append(f"触发时持仓 {position['qty']} 股")
        cost = position.get("avg_cost")
        if _positive(cost):
            parts.append(f"持仓均价 {price_text(cost)} 元")
            if _positive(price):
                parts.append(f"较持仓均价 {price / cost - 1:+.2%}")
    return "，".join(parts)
