"""Conservative matching for a resting limit order against normalized queue evidence."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Literal


@dataclass(frozen=True)
class QueueEvent:
    exchange_sequence: int
    exchange_time: datetime
    kind: Literal["trade_at_limit", "cancel_ahead", "cancel_effective"]
    shares: int


def strict_queue_fills(
    events: list[QueueEvent], *, arrival_sequence: int, exchange_arrival_at: datetime, expires_at: datetime,
    shares: int, known_ahead_shares: int | None, complete_ordered_feed: bool,
) -> list[tuple[datetime, int]]:
    """Replay partial fills until exchange-confirmed cancellation or expiry."""
    if expires_at <= exchange_arrival_at or shares <= 0 or (known_ahead_shares is not None and known_ahead_shares < 0):
        raise ValueError("委托时间、股数或前方队列不合法")
    if not complete_ordered_feed or known_ahead_shares is None:
        return []
    ahead = known_ahead_shares
    remaining = shares
    fills: list[tuple[datetime, int]] = []
    last_sequence = arrival_sequence
    last_time = exchange_arrival_at
    for event in events:
        if event.exchange_sequence <= arrival_sequence:
            continue
        if event.exchange_sequence <= last_sequence or event.exchange_time < last_time:
            raise ValueError("逐笔事件的交易所先后顺序不一致")
        last_sequence, last_time = event.exchange_sequence, event.exchange_time
        if event.exchange_time >= expires_at or event.kind == "cancel_effective":
            break
        if event.shares <= 0:
            raise ValueError("队列成交或撤销量必须为正整数股")
        if event.kind == "cancel_ahead":
            if event.shares > ahead:
                raise ValueError("可定位撤单量超过仍在前方的队列")
            ahead -= event.shares
        elif event.kind == "trade_at_limit":
            consumed_ahead = min(ahead, event.shares)
            ahead -= consumed_ahead
            filled = min(remaining, event.shares - consumed_ahead)
            if filled:
                fills.append((event.exchange_time, filled))
                remaining -= filled
                if remaining == 0:
                    break
        else:
            raise ValueError("队列事件类型未知")
    return fills
