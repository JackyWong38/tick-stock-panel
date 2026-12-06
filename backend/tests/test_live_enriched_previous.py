"""实时增量 enriched 必须使用上一交易日帧，而不是今天自己的实时帧。"""
from __future__ import annotations

from datetime import date
from pathlib import Path
from types import SimpleNamespace

import polars as pl

import app.indicators.pipeline as pipeline
import app.services.quote_service as quote_module
from app.services.quote_service import QuoteService

TODAY = date(2026, 9, 24)
PREVIOUS = date(2026, 9, 23)


class _Repo:
    _enriched_history_cache = object()

    def __init__(self) -> None:
        self.store = SimpleNamespace(data_dir=Path("."))
        self.previous_calls: list[date] = []
        self.flushed: list[pl.DataFrame] = []
        self.previous_frame = pl.DataFrame({
            "symbol": ["600000.SH"], "date": [PREVIOUS], "close": [9.0],
        })

    def get_live_agg(self):
        return pl.DataFrame({"symbol": ["600000.SH"], "close": [10.0]})

    def get_enriched_previous(self, before: date):
        self.previous_calls.append(before)
        return self.previous_frame, PREVIOUS

    def get_enriched_latest(self):
        raise AssertionError("实时增量不应再使用 get_enriched_latest() 作为昨日帧")

    def get_instruments(self):
        return pl.DataFrame({"symbol": ["600000.SH"], "float_shares": [1_000_000.0]})

    def flush_live_enriched_asset(self, asset_type: str, frame: pl.DataFrame) -> None:
        self.flushed.append(frame)


def test_live_flush_uses_previous_day_and_caches_per_history(monkeypatch):
    monkeypatch.setattr(quote_module, "cn_today", lambda: TODAY)
    captured: list[pl.DataFrame] = []

    def _compute(live_agg, prev_enriched, today_ohlcv, instruments=None, elapsed_minutes=None):
        captured.append(prev_enriched)
        return today_ohlcv.with_columns(pl.lit(TODAY).alias("date"))

    monkeypatch.setattr(pipeline, "compute_enriched_today", _compute)
    monkeypatch.setattr(pipeline, "attach_deviation_columns_today", lambda frame, *a, **k: frame)

    repo = _Repo()
    service = QuoteService()
    service._repo = repo
    daily = pl.DataFrame({
        "symbol": ["600000.SH"], "date": [TODAY],
        "open": [9.5], "high": [10.2], "low": [9.4], "close": [10.0],
        "volume": [1000.0], "amount": [10_000.0], "quote_ts": [1_700_000_000_000],
    })

    service._flush_live_enriched(daily, None, asset_type="stock")
    service._flush_live_enriched(daily, None, asset_type="stock")

    assert repo.previous_calls == [TODAY]
    assert len(captured) == 2
    assert all(frame.equals(repo.previous_frame) for frame in captured)
    assert len(repo.flushed) == 2
