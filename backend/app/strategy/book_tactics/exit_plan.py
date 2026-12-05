"""Price references for opt-in exit alerts on book-strategy scan candidates."""

from __future__ import annotations

import math
from datetime import date

import polars as pl

from app.services.minute_adjust import minute_basis_is_raw

from .catalog import STRATEGIES

_DAILY, _OPENING, _TAIL = (strategy.id for strategy in STRATEGIES)
_DAILY_STOP_BUFFER = 0.001


def _positive(value: object) -> bool:
    return type(value) in (float, int) and math.isfinite(value) and value > 0


def add_exit_references(
    strategy_id: str, as_of: date, rows: list[dict], repo,
) -> None:
    if strategy_id not in {_DAILY, _OPENING, _TAIL} or not rows:
        return
    if strategy_id == _DAILY:
        # C1 allows the signal bar's low as the stop reference.
        for row in rows:
            low = row.get("raw_low")
            if str(row.get("date")) == as_of.isoformat() and _positive(low):
                price = round(low * (1 - _DAILY_STOP_BUFFER), 4)
                if price > 0:
                    row["raw_protection_price"] = price
                    row["protection_basis"] = "信号日日线低点下方 0.1%"
        return

    if not minute_basis_is_raw(repo.store.data_dir):
        return
    candidates = {
        (row["symbol"], str(row["last_datetime"]).replace(" ", "T")): row
        for row in rows
        if str(row.get("last_datetime") or "")[:10] == as_of.isoformat()
        and _positive(row.get("protection_price")) and _positive(row.get("close"))
    }
    if not candidates:
        return
    raw = repo.get_minute_for_backtest(sorted({symbol for symbol, _ in candidates}), [as_of])
    if not minute_basis_is_raw(repo.store.data_dir) or not {"symbol", "datetime", "close"}.issubset(raw.columns):
        return
    # The underlying storage uses raw prices and the reader's adjustment is
    # constant per symbol/session. Anchor to the same bar that emitted the signal.
    anchors = raw.select("symbol", "datetime", "close").filter(pl.len().over("symbol", "datetime") == 1)
    basis = "截至突破分钟的当日最低价减策略缓冲" if strategy_id == _OPENING else "突破前整理区间低点减策略缓冲"
    for symbol, timestamp, close in anchors.iter_rows():
        row = candidates.get((symbol, timestamp.isoformat())) if timestamp is not None else None
        if row is not None and _positive(close):
            raw_price = row["protection_price"] * (close / row["close"])
            if _positive(raw_price):
                rounded = round(raw_price, 4)
                if rounded > 0:
                    row["raw_protection_price"] = rounded
                    row["protection_basis"] = basis
