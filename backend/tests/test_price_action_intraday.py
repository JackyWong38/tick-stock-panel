from __future__ import annotations

from datetime import date, datetime, time, timedelta

import polars as pl

from app.strategy.book_groups.price_action_intraday import (
    aggregate_1m_to_60m,
    latest_complete_60m_ext,
)


def _minute_rows(day: date) -> list[dict]:
    windows = (
        (time(9, 31), time(11, 30)),
        (time(13, 1), time(15, 0)),
    )
    result = []
    for start, end in windows:
        cursor = datetime.combine(day, start)
        last = datetime.combine(day, end)
        while cursor <= last:
            price = 10.0 + len(result) / 1000
            result.append({
                "symbol": "600000.SH",
                "datetime": cursor,
                "open": price,
                "high": price + 0.02,
                "low": price - 0.02,
                "close": price + 0.01,
                "volume": 100.0,
                "amount": 1_000.0,
            })
            cursor += timedelta(minutes=1)
    return result


def test_aggregate_1m_to_real_60m_keeps_each_session_separate():
    day = date(2026, 12, 8)
    minute = pl.DataFrame(_minute_rows(day))

    bars = aggregate_1m_to_60m(minute, datetime.combine(day, time(15, 0)))

    assert bars["datetime"].to_list() == [
        datetime.combine(day, time(10, 30)),
        datetime.combine(day, time(11, 30)),
        datetime.combine(day, time(14, 0)),
        datetime.combine(day, time(15, 0)),
    ]
    assert bars["minute_count"].to_list() == [60, 60, 60, 60]
    assert bars["complete"].to_list() == [True, True, True, True]
    assert bars["volume"].to_list() == [6_000.0] * 4


def test_latest_complete_bar_obeys_target_time_and_ignores_partial_bar():
    day = date(2026, 12, 8)
    minute = pl.DataFrame(_minute_rows(day))

    before_first_close = latest_complete_60m_ext(minute, datetime.combine(day, time(10, 29)))
    during_second_bar = latest_complete_60m_ext(minute, datetime.combine(day, time(10, 45)))

    assert before_first_close.is_empty()
    assert during_second_bar["bpa_s11_60m_datetime"].item() == datetime.combine(day, time(10, 30))
    assert during_second_bar["bpa_s11_60m_as_of"].item() == datetime.combine(day, time(10, 45))
    assert during_second_bar["bpa_s11_60m_minute_count"].item() == 60
    assert during_second_bar["bpa_s11_60m_complete"].item() is True


def test_incomplete_or_gapped_minute_window_cannot_confirm():
    day = date(2026, 12, 8)
    rows = [row for row in _minute_rows(day) if row["datetime"].time() <= time(10, 30)]
    incomplete = pl.DataFrame(rows[:-1])

    partial_bars = aggregate_1m_to_60m(incomplete, datetime.combine(day, time(10, 30)))
    missing_summary = latest_complete_60m_ext(incomplete, datetime.combine(day, time(10, 30)))

    assert partial_bars["minute_count"].to_list() == [59]
    assert partial_bars["complete"].to_list() == [False]
    assert missing_summary.is_empty()

    gapped_rows = [
        row for row in rows
        if row["datetime"].time() != time(9, 45)
    ]
    gap_summary = latest_complete_60m_ext(
        pl.DataFrame(gapped_rows), datetime.combine(day, time(10, 30)),
    )
    assert gap_summary.is_empty()

    non_finite_rows = [row.copy() for row in rows]
    non_finite_rows[14]["close"] = float("nan")
    non_finite_summary = latest_complete_60m_ext(
        pl.DataFrame(non_finite_rows), datetime.combine(day, time(10, 30)),
    )
    assert non_finite_summary.is_empty()
