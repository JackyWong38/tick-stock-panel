from datetime import date, datetime
from types import SimpleNamespace

import polars as pl
import pytest

from app.market_time import CN_TZ
from app.strategy.book_tactics import exit_plan
from app.strategy.book_tactics.catalog import STRATEGIES
from app.strategy.book_tactics.exit_plan import add_candidate_plan

_DAY = date(2026, 12, 4)
_DAILY, _OPENING, _TAIL = (strategy.id for strategy in STRATEGIES)


def test_c1_uses_signal_session_raw_low_and_independent_buffer():
    ingested = datetime(2026, 12, 4, 23, 38, tzinfo=CN_TZ)
    rows = [{"symbol": "600000.SH", "date": str(_DAY), "low": 8.0, "raw_low": 10.0, "close": 8.5,
             "raw_close": 10.625, "quote_ts": int(ingested.timestamp() * 1000)}]
    hist = pl.DataFrame({
        "symbol": ["600000.SH"] * 4,
        "date": [date(2026, 12, 2), date(2026, 12, 3), _DAY, date(2026, 12, 7)],
        "high": [8.6, 99.0, 8.8, 50.0], "close": [8.5, None, 8.5, 40.0],
    })
    add_candidate_plan(_DAILY, _DAY, rows, None, history=hist, params={"breakout_buffer_pct": 0.25})
    assert rows[0]["raw_protection_price"] == 9.99
    assert "信号日" in rows[0]["protection_basis"]
    assert rows[0]["raw_entry_trigger"] == 10.7769
    assert "0.25%" in rows[0]["entry_reasons"][-1]
    assert rows[0]["market_position"]["state"] == "below_trigger"
    assert rows[0]["market_position"]["as_of"] == str(_DAY)


@pytest.mark.parametrize("strategy", [_OPENING, _TAIL])
def test_minute_protection_uses_the_matching_raw_minute_price(strategy, monkeypatch):
    monkeypatch.setattr(exit_plan, "minute_basis_is_raw", lambda _: True)
    raw = pl.DataFrame({
        "symbol": ["600000.SH"] * 4,
        "datetime": [datetime(2026, 12, 4, 14, 16), datetime(2026, 12, 4, 14, 17),
                     datetime(2026, 12, 4, 15, 1), datetime(2026, 12, 7, 9, 31)],
        "close": [10.0, 8.75, 13.0, 20.0],
    })
    def read(symbols, days):
        assert symbols == ["600000.SH"] and days == [_DAY]
        return raw

    repo = SimpleNamespace(store=SimpleNamespace(data_dir=None), get_minute_for_backtest=read)
    rows = [{"symbol": "600000.SH", "last_datetime": f"{_DAY}T14:16:00", "protection_price": 7.0,
             "trigger_price": 8.4, "close": 8.0, "opening_gap_pct": 5.2, "range_pct": 1.2}]
    add_candidate_plan(strategy, _DAY, rows, repo)
    assert rows[0]["raw_protection_price"] == 8.75
    assert rows[0]["raw_entry_trigger"] == 10.5
    assert "低点" in rows[0]["protection_basis"] or "最低价" in rows[0]["protection_basis"]
    assert len(rows[0]["entry_reasons"]) == 2
    assert rows[0]["market_position"] == {
        "price": 8.75, "as_of": f"{_DAY}T14:17:00", "source": "minute",
        "state": "at_or_below_stop", "distance_pct": -16.67,
    }


def test_protection_omits_legacy_missing_or_stale_prices(monkeypatch):
    raw = pl.DataFrame({
        "symbol": ["600000.SH", "600001.SH", "600002.SH"],
        "datetime": [datetime(2026, 12, 4, 14, 17)] * 3,
        "close": [10.0, 10.0, None],
    })
    rows = [
        {"symbol": "600000.SH", "last_datetime": f"{_DAY}T14:16:00", "protection_price": 7.0, "close": 8.0},
        {"symbol": "600001.SH", "last_datetime": "2026-12-03T15:00:00", "protection_price": 7.0, "close": 8.0},
        {"symbol": "600002.SH", "last_datetime": f"{_DAY}T14:17:00", "protection_price": 7.0, "close": 8.0},
    ]
    calls = []
    def read(*_):
        calls.append(True)
        return raw

    repo = SimpleNamespace(store=SimpleNamespace(data_dir=None), get_minute_for_backtest=read)
    monkeypatch.setattr(exit_plan, "minute_basis_is_raw", lambda _: False)
    add_candidate_plan(_TAIL, _DAY, rows, repo)
    assert not calls
    monkeypatch.setattr(exit_plan, "minute_basis_is_raw", lambda _: True)
    add_candidate_plan(_TAIL, _DAY, rows, repo)
    assert calls == [True]
    assert all("raw_protection_price" not in row for row in rows)
