"""Entry evidence, current scan state, and protection for book tactics."""

from __future__ import annotations

import math
from datetime import date, datetime, time

import polars as pl

from app.market_time import CN_TZ
from app.services.minute_adjust import minute_basis_is_raw

from .catalog import STRATEGIES

_DAILY, _OPENING, _TAIL = (strategy.id for strategy in STRATEGIES)
_DAILY_STOP_BUFFER = 0.001


def _positive(value: object) -> bool:
    return type(value) in (float, int) and math.isfinite(value) and value > 0


def _set_level(row: dict, field: str, value: float) -> None:
    if _positive(value) and (rounded := round(value, 4)) > 0:
        row[field] = rounded


def _set_position(row: dict, price: float, timestamp: str, source: str) -> None:
    if not _positive(price):
        return
    price = round(price, 4)
    trigger, protection = row.get("raw_entry_trigger"), row.get("raw_protection_price")
    if _positive(protection) and price <= protection:
        state = "at_or_below_stop"
    elif not _positive(trigger):
        state = "unverified_levels"
    elif price > trigger:
        state = "above_trigger"
    elif price < trigger:
        state = "below_trigger"
    else:
        state = "at_trigger"
    position = {"price": price, "as_of": timestamp, "source": source, "state": state}
    if _positive(trigger):
        position["distance_pct"] = round((price / trigger - 1) * 100, 2)
    row["market_position"] = position


def _daily_timestamp(row: dict, as_of: date) -> str:
    stamp = row.get("quote_ts")
    if _positive(stamp):
        try:
            captured = datetime.fromtimestamp(stamp / 1000, tz=CN_TZ)
            clock = captured.time()
            # Daily snapshots can carry the after-hours ingestion timestamp.
            if captured.date() == as_of and (time(9, 30) <= clock <= time(11, 30) or time(13) <= clock <= time(15)):
                return captured.isoformat(timespec="seconds")
        except (ValueError, OverflowError, OSError):
            pass
    return as_of.isoformat()


def _daily_plan(rows: list[dict], as_of: date, history: pl.DataFrame | None, params: dict) -> None:
    prior_highs: dict[str, float] = {}
    if history is not None and {"symbol", "date", "high", "close"}.issubset(history.columns):
        prior = history.filter(
            pl.col("symbol").is_in([row["symbol"] for row in rows]),
            pl.col("date") < as_of, pl.col("high").is_finite(), pl.col("close").is_finite(),
        ).sort("date").group_by("symbol").agg(pl.col("high").last())
        prior_highs = dict(prior.iter_rows())
    buffer = min(2.0, max(0.0, float(params.get("breakout_buffer_pct", 0.1))))
    for row in rows:
        row["entry_reasons"] = [
            "近 8 根有效日线内出现阶段新高，此后连续至少三根有效日线降高、收低。",
            f"当日未跳空高开，最高价触及前一根有效日线高点加 {buffer:g}% 的触发线。",
        ]
        if str(row.get("date")) != as_of.isoformat():
            continue
        low, raw_close, close = row.get("raw_low"), row.get("raw_close"), row.get("close")
        if _positive(low):
            _set_level(row, "raw_protection_price", low * (1 - _DAILY_STOP_BUFFER))
            if "raw_protection_price" in row:
                row["protection_basis"] = "信号日日线低点下方 0.1%"
        high = prior_highs.get(row["symbol"])
        if _positive(high):
            trigger = high * (1 + buffer / 100)
            row["trigger_price"] = trigger
            if _positive(close) and _positive(raw_close):
                _set_level(row, "raw_entry_trigger", trigger * (raw_close / close))
        _set_position(row, raw_close, _daily_timestamp(row, as_of), "daily")


def _minute_reasons(strategy_id: str, row: dict) -> list[str]:
    if strategy_id == _OPENING:
        reasons = ["高开后收齐开盘 30 分钟，随后触及开盘区间上沿加缓冲的触发线。"]
        gap, retrace = row.get("opening_gap_pct"), row.get("gap_retrace_pct")
        if _positive(gap):
            reasons.append(f"开盘较昨收高开 {gap:.2f}%。")
        if type(retrace) in (float, int) and math.isfinite(retrace) and retrace >= 0:
            reasons.append(f"开盘第 10–20 分钟回吐了 {retrace:.1f}% 的高开缺口，低于战术上限。")
        return reasons
    reasons = ["最后 45 个交易分钟突破此前 90 个交易分钟的整理区间，触发时日内上涨且收盘靠近当时的日内高点。"]
    width = row.get("range_pct")
    if type(width) in (int, float) and math.isfinite(width) and width >= 0:
        reasons.append(f"突破前整理区间振幅 {width:.2f}%。")
    return reasons


def add_candidate_plan(
    strategy_id: str, as_of: date, rows: list[dict], repo, *,
    history: pl.DataFrame | None = None, current: pl.DataFrame | None = None, params: dict | None = None,
) -> None:
    if strategy_id not in {_DAILY, _OPENING, _TAIL} or not rows:
        return
    if strategy_id == _DAILY:
        _daily_plan(rows, as_of, history, params or {})
        return

    for row in rows:
        row["entry_reasons"] = _minute_reasons(strategy_id, row)
    if current is not None and {"symbol", "date", "raw_close"}.issubset(current.columns):
        quote = ["quote_ts"] if "quote_ts" in current.columns else []
        eligible = current.filter(
            pl.col("date") == as_of, pl.col("symbol").is_in([row["symbol"] for row in rows]),
        ).select("symbol", "raw_close", *quote).filter(pl.len().over("symbol") == 1)
        daily_positions = {row["symbol"]: row for row in eligible.to_dicts()}
        for row in rows:
            daily = daily_positions.get(row["symbol"])
            if daily is not None:
                _set_position(row, daily["raw_close"], _daily_timestamp(daily, as_of), "daily")
    if not minute_basis_is_raw(repo.store.data_dir):
        return
    candidates = {
        (row["symbol"], str(row["last_datetime"]).replace(" ", "T")): row
        for row in rows
        if str(row.get("last_datetime") or "")[:10] == as_of.isoformat()
        and _positive(row.get("close"))
    }
    if not candidates:
        return
    raw = repo.get_minute_for_backtest(sorted({symbol for symbol, _ in candidates}), [as_of])
    if not minute_basis_is_raw(repo.store.data_dir) or not {"symbol", "datetime", "close"}.issubset(raw.columns):
        return
    # The underlying storage uses raw prices and the reader's adjustment is
    # constant per symbol/session. Anchor to the same bar that emitted the signal.
    stamps = pl.col("datetime").dt.time()
    anchors = (
        raw.select("symbol", "datetime", "close")
        .filter(
            pl.col("datetime").dt.date() == as_of,
            stamps.is_between(time(9, 31), time(11, 30)) | stamps.is_between(time(13, 1), time(15)),
            pl.len().over("symbol", "datetime") == 1,
            pl.col("close").is_finite(), pl.col("close") > 0,
        ).sort("datetime")
    )
    latest = {}
    basis = "截至突破分钟的当日最低价减策略缓冲" if strategy_id == _OPENING else "突破前整理区间低点减策略缓冲"
    for symbol, timestamp, close in anchors.iter_rows():
        when = timestamp.isoformat()
        latest[symbol] = (when, close)
        row = candidates.get((symbol, when))
        if row is None:
            continue
        ratio = close / row["close"]
        if _positive(row.get("trigger_price")):
            _set_level(row, "raw_entry_trigger", row["trigger_price"] * ratio)
        if _positive(row.get("protection_price")):
            _set_level(row, "raw_protection_price", row["protection_price"] * ratio)
            if "raw_protection_price" in row:
                row["protection_basis"] = basis
    for (symbol, signal_time), row in candidates.items():
        captured, price = latest.get(symbol, ("", 0))
        daily_position = row.get("market_position")
        if daily_position is not None and daily_position["as_of"][:19] > captured:
            _set_position(row, daily_position["price"], daily_position["as_of"], "daily")
            continue
        if captured >= signal_time:
            _set_position(row, price, captured, "minute")
