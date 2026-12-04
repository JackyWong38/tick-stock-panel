from __future__ import annotations

from datetime import date, datetime, time, timedelta
from types import SimpleNamespace

import polars as pl
import pytest

from app.backtest.minute_replay import MinuteSignalReplayer


def _minute_frame(day: date, bars: list[tuple[str, float, float]]) -> pl.DataFrame:
    """(HH:MM, open, close) bars in one normalized Beijing session."""
    rows = []
    for hhmm, open_price, close_price in bars:
        hour, minute = (int(part) for part in hhmm.split(":"))
        rows.append(
            (
                "600000.SH",
                datetime.combine(day, time(hour, minute)),
                open_price,
                max(open_price, close_price),
                min(open_price, close_price),
                close_price,
            )
        )
    return pl.DataFrame(
        rows,
        schema=["symbol", "datetime", "open", "high", "low", "close"],
        orient="row",
    )


def _replay(
    *,
    trigger_time: str,
    minute_bars: list[tuple[str, float, float]],
    next_open: bool,
    signal_close: float = 10.05,
    previous_close: float = 10.0,
    day_close: float = 10.0,
    raw_previous_close: float = 10.0,
    raw_day_close: float = 10.0,
):
    day = date(2026, 4, 9)
    prior_day = day - timedelta(days=1)
    trigger_dt = datetime.combine(day, time.fromisoformat(trigger_time))
    history = _minute_frame(day, [(trigger_time, signal_close, signal_close), *minute_bars])
    panel = pl.DataFrame(
        {
            "symbol": ["600000.SH", "600000.SH"],
            "date": [prior_day, day],
            "close": [previous_close, day_close],
            "raw_close": [raw_previous_close, raw_day_close],
            "name": ["浦发银行", "浦发银行"],
        }
    )
    repo = SimpleNamespace(
        list_minute_dates=lambda *_args: [day],
        get_minute_by_dates=lambda *_args: history,
    )
    fake_strategy_engine = SimpleNamespace(
        run=lambda *_args: SimpleNamespace(
            rows=[
                {
                    "symbol": "600000.SH",
                    "close": signal_close,
                    "last_datetime": trigger_dt,
                }
            ],
            scores={},
        )
    )
    strategy = SimpleNamespace(
        minute_daily_bars=1,
        meta={
            "id": "test_minute_candidate",
            "minute_entry_fill": "next_open" if next_open else "trigger_close",
        },
    )
    result = MinuteSignalReplayer(
        SimpleNamespace(repo=repo), fake_strategy_engine
    ).replay(
        strategy,
        panel=panel,
        start=day,
        end=day,
        params={},
        overrides={},
    )
    return result


def test_opt_in_uses_next_continuous_minute_open_and_returns_fill_time():
    result = _replay(
        trigger_time="10:00",
        minute_bars=[("10:01", 10.02, 10.03)],
        next_open=True,
    )
    assert len(result.hits) == 1
    assert result.hits[0].entry_price == pytest.approx(10.02)
    # The existing downstream displays this field as the entry timestamp.
    assert result.hits[0].trigger_time == "10:01"


def test_non_opt_in_minute_strategy_keeps_trigger_close_behavior():
    result = _replay(
        trigger_time="10:00",
        minute_bars=[("10:01", 10.02, 10.03)],
        next_open=False,
    )
    assert len(result.hits) == 1
    assert result.hits[0].entry_price == pytest.approx(10.05)
    assert result.hits[0].trigger_time == "10:00"


def test_next_open_crosses_lunch_break_without_using_a_later_missing_minute():
    result = _replay(
        trigger_time="11:30",
        minute_bars=[("13:01", 10.02, 10.03), ("13:02", 10.50, 10.60)],
        next_open=True,
    )
    assert len(result.hits) == 1
    assert result.hits[0].entry_price == pytest.approx(10.02)
    assert result.hits[0].trigger_time == "13:01"


@pytest.mark.parametrize(
    ("trigger_time", "minute_bars"),
    [
        ("10:00", [("10:02", 10.02, 10.03)]),
        ("15:00", [("15:01", 10.02, 10.03)]),
    ],
)
def test_missing_next_bar_or_after_close_signal_is_skipped(trigger_time, minute_bars):
    result = _replay(
        trigger_time=trigger_time,
        minute_bars=minute_bars,
        next_open=True,
    )
    assert result.hits == []
    assert result.strategy_matches == 1


def test_limit_up_rejection_uses_next_open_converted_to_raw_scale():
    result = _replay(
        trigger_time="10:00",
        minute_bars=[("10:01", 5.5, 5.5)],
        next_open=True,
        signal_close=5.4,
        previous_close=5.0,
        day_close=5.3,
        raw_previous_close=10.0,
        raw_day_close=10.6,
    )
    assert result.hits == []
    assert result.buy_limit_up == 1
