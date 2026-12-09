"""Regression coverage for the long-form representative ETF review."""
import threading
from datetime import date, timedelta

import polars as pl
import pytest

from app.services import market_recap_long_etf as etf_recap

AS_OF = date(2026, 12, 8)


class FakeRepo:
    def __init__(self, rows=None):
        self.rows = rows or []
        self.etfs = pl.DataFrame({
            "symbol": [symbol for symbol, _, _ in etf_recap._ETF_SAMPLE],
            "name": [name for _, name, _ in etf_recap._ETF_SAMPLE],
        })

    def get_etf_instruments(self):
        return self.etfs

    def execute_all(self, sql, params=None):
        if "FROM kline_etf_daily" in sql:
            return self.rows
        return []


def _target_bars(symbol: str, *, close=110.0, amount=200_000_000.0):
    rows = [(symbol, AS_OF, close, amount, 1_000_000.0, 1)]
    rows.extend(
        (symbol, AS_OF - timedelta(days=offset), 100.0, 100_000_000.0, 900_000.0, offset + 1)
        for offset in range(1, 21)
    )
    return rows


def test_local_etf_rows_are_pinned_to_target_date_and_use_prior_amount_window(monkeypatch):
    local = _target_bars("510300.SH")
    # A stale last bar and a target-day bar without a prior close are not reportable changes.
    local.append(("510500.SH", AS_OF - timedelta(days=1), 12.0, 50_000_000.0, 1.0, 1))
    local.append(("510050.SH", AS_OF, 4.0, 50_000_000.0, 1.0, 1))
    repo = FakeRepo(local)
    source_calls = []

    def no_source_data(symbol, start, end, asset_type):
        source_calls.append((symbol, start, end, asset_type))
        return pl.DataFrame()

    monkeypatch.setattr(etf_recap.market_catalog, "read_daily", no_source_data)

    etfs, sections = etf_recap.build_etf_review(repo, AS_OF)

    assert [item["symbol"] for item in etfs] == ["510300.SH"]
    item = etfs[0]
    assert item["source"] == "本地 ETF 日线"
    assert item["close"] == 110.0
    assert item["change_pct"] == pytest.approx(10.0)
    assert item["amount"] == 200_000_000.0
    assert item["amount_vs_5d"] == pytest.approx(2.0)
    assert item["amount_vs_window"] == pytest.approx(2.0)
    assert item["amount_window_days"] == 20
    assert len(source_calls) == len(etf_recap._ETF_SAMPLE) - 1
    assert all(call[2] == AS_OF and call[3] == "etf" for call in source_calls)

    assert [section["title"] for section in sections] == [
        "ETF 样本概览",
        "宽基 ETF 代表样本",
        "行业/主题 ETF 代表样本",
        "ETF 成交额窗口对比",
    ]
    assert sections[1]["rows"][0][1:] == ["+10.00%", "110.000", "2.00", "2.00x（20日）"]
    assert "成交额" in sections[1]["note"]


def test_source_fallback_labels_provider_and_rejects_stale_rows(monkeypatch):
    repo = FakeRepo()
    calls = []
    lock = threading.Lock()

    def source_daily(symbol, start, end, asset_type):
        with lock:
            calls.append((symbol, start, end, asset_type))
        if symbol == "510300.SH":
            return pl.DataFrame({
                "symbol": [symbol, symbol],
                "date": [AS_OF - timedelta(days=1), AS_OF],
                "close": [100.0, 101.0],
                "amount": [90_000_000.0, 120_000_000.0],
            })
        # A plausible prior close must not be relabeled as the requested date.
        return pl.DataFrame({
            "symbol": [symbol],
            "date": [AS_OF - timedelta(days=1)],
            "close": [100.0],
            "amount": [100_000_000.0],
        })

    monkeypatch.setattr(etf_recap.market_catalog, "read_daily", source_daily)
    etfs, sections = etf_recap.build_etf_review(repo, AS_OF)

    assert len(calls) == len(etf_recap._ETF_SAMPLE)
    assert all(call[1] < call[2] == AS_OF and call[3] == "etf" for call in calls)
    assert [item["symbol"] for item in etfs] == ["510300.SH"]
    assert etfs[0]["source"] == "扶摇（同花顺 ETF 日线，代表品种样本）"
    assert etfs[0]["change_pct"] == pytest.approx(1.0)
    assert etfs[0]["amount_vs_5d"] is None
    assert etfs[0]["amount_vs_window"] == pytest.approx(4 / 3)
    assert etfs[0]["amount_window_days"] == 1
    assert "扶摇" in sections[0]["note"]
    assert "1日" in sections[1]["rows"][0][-1]


def test_missing_amount_and_all_missing_data_are_explicit(monkeypatch):
    repo = FakeRepo([
        ("510300.SH", AS_OF, 100.0, None, 1.0, 1),
        ("510300.SH", AS_OF - timedelta(days=1), 99.0, 100_000_000.0, 1.0, 2),
    ])

    def no_source_data(*_args):
        return pl.DataFrame()

    monkeypatch.setattr(etf_recap.market_catalog, "read_daily", no_source_data)
    etfs, sections = etf_recap.build_etf_review(repo, AS_OF)

    assert len(etfs) == 1
    assert etfs[0]["amount"] is None
    assert etfs[0]["amount_vs_window"] is None
    assert etfs[0]["amount_window_days"] == 1
    assert sections[1]["rows"][0][3:] == ["—", "—"]
    assert all("nan" not in cell.lower() for section in sections for row in section.get("rows", []) for cell in row)

    empty_repo = FakeRepo()
    monkeypatch.setattr(etf_recap.market_catalog, "read_daily", no_source_data)
    empty_etfs, empty_sections = etf_recap.build_etf_review(empty_repo, AS_OF)
    assert empty_etfs == []
    assert all(section.get("note") for section in empty_sections)
    assert all(not section.get("rows") for section in empty_sections[1:])
