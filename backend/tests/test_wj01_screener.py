from datetime import date
from types import SimpleNamespace

import polars as pl

from app.services.screener import ScreenerService
from app.strategy import wj01_context

WJ01_ID = "book_sentiment_wj01_strongest_core"


def test_wj01_context_uses_its_own_snapshot_and_refreshes_matrix(monkeypatch):
    day = date(2026, 12, 16)
    current = pl.DataFrame({"symbol": ["000158.SZ"], "date": [day]})
    history = current.clone()
    repo = SimpleNamespace(get_matrix_data_generation=lambda _: 42)
    screener = ScreenerService(repo)
    monkeypatch.setattr(screener, "_assert_integrity", lambda *_: None)
    monkeypatch.setattr(screener, "_load_enriched_history", lambda *_: history)
    engine = SimpleNamespace(required_history_bars=lambda *_, **__: 61)

    def attach(repo_arg, current_arg, history_arg, day_arg):
        assert repo_arg is repo
        assert current_arg is current and history_arg is history
        assert day_arg == day
        key = pl.lit(1).alias("wj_data_ready")
        return current.with_columns(key), history.with_columns(key), ["WJ01 数据检查"]

    monkeypatch.setattr(wj01_context, "attach_wj01_features", attach)
    prebuilt_matrix = object()
    context = screener.build_strategy_context(engine, day, [WJ01_ID], current=current, market=prebuilt_matrix)
    assert context.current["wj_data_ready"].item() == 1
    assert context.history["wj_data_ready"].item() == 1
    assert context.input_warnings[WJ01_ID] == ["WJ01 数据检查"]
    assert context.market is None and context.data_generation is None

    ordinary = screener.build_strategy_context(engine, day, ["ordinary"], current=current, market=prebuilt_matrix)
    assert "wj_data_ready" not in ordinary.current.columns
    assert ordinary.market is prebuilt_matrix and ordinary.data_generation == 42
