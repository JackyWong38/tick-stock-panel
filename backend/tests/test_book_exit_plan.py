from datetime import date, datetime
from types import SimpleNamespace

import polars as pl
import pytest

from app.strategy.book_tactics import exit_plan
from app.strategy.book_tactics.catalog import STRATEGIES
from app.strategy.book_tactics.exit_plan import add_exit_references

_DAY = date(2026, 12, 4)
_DAILY, _OPENING, _TAIL = (strategy.id for strategy in STRATEGIES)


def test_c1_uses_signal_session_raw_low_and_independent_buffer():
    rows = [{"symbol": "600000.SH", "date": str(_DAY), "low": 8.0, "raw_low": 10.0}]
    add_exit_references(_DAILY, _DAY, rows, None)
    assert rows[0]["raw_protection_price"] == 9.99
    assert "信号日" in rows[0]["protection_basis"]


@pytest.mark.parametrize("strategy", [_OPENING, _TAIL])
def test_minute_protection_uses_the_matching_raw_minute_price(strategy, monkeypatch):
    monkeypatch.setattr(exit_plan, "minute_basis_is_raw", lambda _: True)
    raw = pl.DataFrame({
        "symbol": ["600000.SH"], "datetime": [datetime(2026, 12, 4, 14, 16)], "close": [10.0],
    })
    def read(symbols, days):
        assert symbols == ["600000.SH"] and days == [_DAY]
        return raw

    repo = SimpleNamespace(store=SimpleNamespace(data_dir=None), get_minute_for_backtest=read)
    rows = [{"symbol": "600000.SH", "last_datetime": f"{_DAY}T14:16:00", "protection_price": 7.0, "close": 8.0}]
    add_exit_references(strategy, _DAY, rows, repo)
    assert rows[0]["raw_protection_price"] == 8.75
    assert "低点" in rows[0]["protection_basis"] or "最低价" in rows[0]["protection_basis"]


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
    add_exit_references(_TAIL, _DAY, rows, repo)
    assert not calls
    monkeypatch.setattr(exit_plan, "minute_basis_is_raw", lambda _: True)
    add_exit_references(_TAIL, _DAY, rows, repo)
    assert calls == [True]
    assert all("raw_protection_price" not in row for row in rows)
