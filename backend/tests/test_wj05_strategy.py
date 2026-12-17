from datetime import date, datetime, timedelta

import polars as pl
import pytest

from app.strategy.wj05_rules import filter_minute_history

DAY = date(2026, 12, 1)
SYMBOL = "000001.SZ"


def _minute_window(trigger_at=35, *, prefix=61, tz_aware=False):
    rows = []
    start = datetime.combine(DAY, datetime.min.time()).replace(hour=9, minute=31)
    for minute in range(prefix):
        stamp = start + timedelta(minutes=minute)
        # 09:31–09:45 makes a complete 15-minute opening range. The first
        # qualifying breakout is at 10:06 (scan minute 35).
        price = 10.02 + minute * 0.003 if minute < 15 else 10.14
        volume = 100.0 if minute < 15 else 90.0
        if minute == trigger_at:
            price, volume = 10.25, 200.0
        if minute > trigger_at:
            price, volume = 10.30, 500.0
        rows.append({
            "symbol": SYMBOL,
            "datetime": stamp,
            "open": price - 0.01,
            "high": price + 0.01,
            "low": price - 0.02,
            "close": price,
            "volume": volume,
            "amount": price * volume * 100,
        })
    bars = pl.DataFrame(rows)
    if tz_aware:
        bars = bars.with_columns(pl.col("datetime").dt.replace_time_zone("Asia/Shanghai"))
    return bars


def _daily(*, include_previous=True):
    rows = []
    if include_previous:
        rows.append({"symbol": SYMBOL, "date": date(2026, 11, 30), "close": 10.0})
    rows.append({"symbol": SYMBOL, "date": DAY, "close": 10.2})
    return pl.DataFrame(rows)


def test_first_causal_breakout_emits_protection_and_units():
    result = filter_minute_history(_minute_window(), {}, daily=_daily())
    row = result.row(0, named=True)
    assert result.height == 1
    assert row["symbol"] == SYMBOL
    assert row["last_datetime"] == datetime(2026, 12, 1, 10, 6)
    assert row["trigger_price"] == row["close"] == pytest.approx(10.25)
    opening_high = max(10.02 + minute * 0.003 + 0.01 for minute in range(15))
    assert row["protection_price"] == pytest.approx(opening_high * 0.99)
    assert row["opening_gap_pct"] == pytest.approx(0.1)
    assert row["range_pct"] > 0
    assert row["score"] > 0
    assert row["observation_status"] == "trigger"


def test_prefix_causality_and_later_breakout_do_not_rewrite_first_trigger():
    whole = filter_minute_history(_minute_window(trigger_at=35), {}, daily=_daily())
    prefix = filter_minute_history(_minute_window(trigger_at=35, prefix=40), {}, daily=_daily())
    assert whole.row(0, named=True) == prefix.row(0, named=True)
    assert filter_minute_history(_minute_window(prefix=30), {}, daily=_daily()).is_empty()


@pytest.mark.parametrize("daily", [None, pl.DataFrame(), _daily(include_previous=False)])
def test_missing_previous_raw_close_fails_closed(daily):
    assert filter_minute_history(_minute_window(), {}, daily=daily).is_empty()


def test_timezone_aware_minutes_are_converted_to_beijing():
    naive = filter_minute_history(_minute_window(), {}, daily=_daily())
    aware = filter_minute_history(_minute_window(tz_aware=True), {}, daily=_daily())
    assert aware.to_dicts() == naive.to_dicts()


@pytest.mark.parametrize("params", [
    {"opening_minutes": 4},
    {"scan_end_minutes": 15},
    {"opening_minutes": 30, "scan_end_minutes": 16},
    {"open_gap_min": 0.1, "open_gap_max": 0.05},
    {"vol_mult": float("nan")},
])
def test_invalid_parameter_combinations_raise(params):
    with pytest.raises(ValueError, match="WJ05"):
        filter_minute_history(_minute_window(), params, daily=_daily())
