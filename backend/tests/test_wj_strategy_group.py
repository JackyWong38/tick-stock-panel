from datetime import date, datetime
from types import SimpleNamespace

import polars as pl

from app.services.screener import ScreenerService
from app.strategy import wj_ids
from app.strategy.engine import StrategyEngine
from app.strategy.wj01_install import strategy_group as wj01_group
from app.strategy.wj_install import strategy_group


def test_complete_group_loads_with_existing_wj01_resources(tmp_path):
    group = strategy_group()
    assert group.name == "乌江望月"
    assert group.strategy_ids == [wj_ids.WJ01, wj_ids.WJ02, wj_ids.WJ03, wj_ids.WJ04, wj_ids.WJ05]
    for name, source in wj01_group().files.items():
        assert group.files[name] == source
    for name, source in group.files.items():
        (tmp_path / name).write_text(source, encoding="utf-8")
    engine = StrategyEngine([tmp_path])
    assert not engine.load_errors()
    for sid in group.strategy_ids:
        strategy = engine.get(sid)
        assert strategy.meta["screener_only"] is True
        assert strategy.execution_backend == ("minute_filter" if sid == wj_ids.WJ05 else "matrix_native")


def test_wj05_never_falls_back_to_another_session(monkeypatch):
    target = date(2026, 12, 16)
    current = pl.DataFrame({"symbol": ["600000.SH"], "date": [target]})
    requested_dates = []

    def minutes(symbols, dates):
        assert symbols == ["600000.SH"]
        requested_dates.extend(dates)
        return pl.DataFrame()

    def unexpected_fallback():
        raise AssertionError("WJ05 must use only the selected session")

    repo = SimpleNamespace(get_minute_by_dates=minutes, latest_minute_date_global=unexpected_fallback)
    engine = SimpleNamespace(minute_daily_history_bars=lambda _: 2)
    service = ScreenerService(repo)
    monkeypatch.setattr(service, "_assert_integrity", lambda *_: None)
    monkeypatch.setattr(service, "_load_enriched_history", lambda *_: current)
    ctx = service.build_strategy_context(engine, target, [wj_ids.WJ05], current=current, timeframe="1m")
    assert requested_dates == [target]
    assert ctx.strategy_minute_history[wj_ids.WJ05].is_empty()
    assert "目标交易日" in ctx.input_warnings[wj_ids.WJ05][0]

    other_session = pl.DataFrame({"symbol": ["600000.SH"], "datetime": [datetime(2026, 12, 15, 9, 46)]})
    ctx = service.build_strategy_context(
        engine, target, [wj_ids.WJ05], current=current, timeframe="1m", minute_history=other_session,
    )
    assert ctx.strategy_minute_history[wj_ids.WJ05].is_empty()
