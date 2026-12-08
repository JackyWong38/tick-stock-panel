"""盘后管道分钟K阶段门控: 自定义 minute 源无需 TickFlow KLINE_MINUTE_BATCH 能力。

门控口径与 api/kline._minute_allowed 一致 — minute_data_provider 解析为自定义源
(声明 minute 数据集) 即放行, TickFlow 档位无能力时才跳过。
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from pathlib import Path
from types import SimpleNamespace

import polars as pl
import pytest

from app.data_providers.base import ProviderRequestError
from app.jobs import daily_pipeline
from app.services import data_integrity, preferences
from app.tickflow.capabilities import CapabilitySet


def _run_pipeline(tmp_path: Path, monkeypatch, minute_provider: str, *,
                  minute_error: Exception | None = None, on_progress=None,
                  universe: list[str] | None = None, run_date: date = date(2026, 9, 28),
                  call_out: list[dict] | None = None, events_out: list[str] | None = None,
                  ) -> tuple[dict, list[dict]]:
    """跑 run_now 到分钟阶段, 返回 (result, sync_and_persist_minute 调用记录)。"""
    monkeypatch.setattr(daily_pipeline.settings, "data_dir", tmp_path)
    monkeypatch.setattr(preferences, "load", lambda: {
        "pipeline_pull_a_share": False, "pipeline_pull_etf": False,
        "pipeline_regime_enabled": False, "minute_sync_enabled": True,
        "minute_sync_days": 5, "minute_data_provider": minute_provider,
        "adj_factor_provider": "tickflow",
    })
    monkeypatch.setattr(daily_pipeline.instrument_sync, "sync_instruments", lambda *_: 0)
    monkeypatch.setattr(daily_pipeline, "_resolve_universe", lambda *_: universe or [])
    monkeypatch.setattr(daily_pipeline, "cn_today", lambda: run_date)
    monkeypatch.setattr(
        daily_pipeline, "cn_now", lambda: datetime.combine(run_date, time(21, 0)),
    )
    monkeypatch.setattr(daily_pipeline, "_invalidate", lambda *_: None)
    monkeypatch.setattr(daily_pipeline, "_refresh_views", lambda *_: None)
    monkeypatch.setattr(daily_pipeline, "_refresh_single_view", lambda *_: None)
    monkeypatch.setattr(data_integrity, "scan_recent_integrity", lambda *_, **__: [])
    if minute_provider == "tickflow":
        monkeypatch.setattr(
            daily_pipeline.kline_sync, "_resolve_minute_provider",
            lambda name: (None, True, None),
        )
    else:
        # 真 resolver + monkeypatch 自定义源注册表: 该源声明 minute 数据集
        from app.data_providers import custom as custom_sources

        # 绕开 provider 白名单过滤, 让门控拿到的就是被测的源名
        monkeypatch.setattr(
            preferences, "get_minute_data_provider", lambda: minute_provider,
        )

        monkeypatch.setattr(
            custom_sources, "provider_has_dataset",
            lambda name, ds: name == minute_provider and ds == "minute",
        )
        monkeypatch.setattr(custom_sources, "get_provider", lambda name: object())

    calls: list[dict] = call_out if call_out is not None else []

    def fake_sync_minute(symbols, *args, **kwargs):
        calls.append({"symbols": symbols, **kwargs})
        if events_out is not None:
            events_out.append("history")
        if minute_error is not None:
            raise minute_error
        return 1

    monkeypatch.setattr(
        daily_pipeline.kline_sync, "sync_and_persist_minute", fake_sync_minute,
    )
    repo = SimpleNamespace(
        store=SimpleNamespace(data_dir=tmp_path),
        latest_daily_date=lambda: run_date,
        get_etf_symbol_set=lambda: set(),
    )
    return daily_pipeline.run_now(repo, CapabilitySet(set()), on_progress=on_progress), calls


def _write_complete_minute_day(root: Path, trade_date: date, symbols: list[str], *, missing=()):
    daily_dir = root / "kline_daily" / f"date={trade_date}"
    daily_dir.mkdir(parents=True, exist_ok=True)
    pl.DataFrame({
        "symbol": symbols,
        "volume": [100.0] * len(symbols),
        "amount": [1000.0] * len(symbols),
    }).write_parquet(daily_dir / "part.parquet")

    rows = []
    for symbol in symbols:
        if symbol in missing:
            continue
        for start in (datetime.combine(trade_date, time(9, 31)),
                      datetime.combine(trade_date, time(13, 1))):
            rows.extend(
                (symbol, start + timedelta(minutes=i)) for i in range(120)
            )
    minute_dir = root / "kline_minute" / f"date={trade_date}"
    minute_dir.mkdir(parents=True, exist_ok=True)
    pl.DataFrame(rows, schema={
        "symbol": pl.String, "datetime": pl.Datetime("us"),
    }, orient="row").write_parquet(minute_dir / "part.parquet")


@pytest.mark.parametrize("provider,expect_called", [
    ("customsrc", True),  # 自定义源声明 minute 数据集 → 放行 (本次修复的行为)
    ("tickflow", False),  # TickFlow 无 KLINE_MINUTE_BATCH → 跳过
])
def test_minute_stage_gate_routes_by_provider(tmp_path, monkeypatch, provider, expect_called):
    result, calls = _run_pipeline(tmp_path, monkeypatch, provider)
    assert bool(calls) is expect_called
    if expect_called:
        assert calls[0]["date_range"] == (date(2026, 9, 23), date(2026, 9, 28))
        assert "sync_minute" not in result["skipped_stages"]
    else:
        assert "sync_minute" in result["skipped_stages"]


def test_minute_provider_failure_keeps_independent_close_stages_running(tmp_path, monkeypatch):
    progress = []
    with pytest.raises(daily_pipeline.PipelineStageError, match=r"sync_minute.*新浪财经连接中断"):
        _run_pipeline(tmp_path, monkeypatch, "customsrc",
                      minute_error=ProviderRequestError("新浪财经连接中断"),
                      on_progress=lambda stage, _pct, message, **_: progress.append((stage, message)))

    assert any(stage == "sync_minute" and "新浪财经连接中断" in message for stage, message in progress)
    stages = [stage for stage, _ in progress]
    assert stages.index("paper_settle") < stages.index("refresh_views") < stages.index("done")


def test_minute_stage_skips_request_when_local_range_is_complete(tmp_path, monkeypatch):
    symbols = ["600000.SH", "000001.SZ"]
    for day in (date(2026, 9, 23), date(2026, 9, 24), date(2026, 9, 25), date(2026, 9, 28)):
        _write_complete_minute_day(tmp_path, day, symbols)
    progress = []

    result, calls = _run_pipeline(
        tmp_path, monkeypatch, "customsrc", universe=symbols,
        on_progress=lambda stage, _pct, message, **_: progress.append((stage, message)),
    )

    assert calls == []
    assert "sync_minute" not in result["skipped_stages"]
    assert any(stage == "sync_minute" for stage, _ in progress)


def test_minute_stage_targets_gaps_and_reports_public_source_failure(tmp_path, monkeypatch):
    symbols = ["600000.SH", "000001.SZ"]
    days = (date(2026, 9, 23), date(2026, 9, 24), date(2026, 9, 25), date(2026, 9, 28))
    for day in days:
        _write_complete_minute_day(
            tmp_path, day, symbols, missing=("600000.SH",) if day == days[0] else (),
        )
    progress = []
    calls: list[dict] = []

    with pytest.raises(daily_pipeline.PipelineStageError, match=r"sync_minute.*仍有 1 个标的日"):
        _run_pipeline(
            tmp_path, monkeypatch, "customsrc", universe=symbols,
            minute_error=ProviderRequestError("新浪财经 连接失败（ConnectError）"),
            on_progress=lambda stage, _pct, message, **_: progress.append((stage, message)),
            call_out=calls,
        )

    assert len(calls) == 1
    assert calls[0]["symbols"] == ["600000.SH"]
    assert calls[0]["repair_date"] == date(2026, 9, 23)
    assert any("仍有 1 个标的日不完整" in message for stage, message in progress if stage == "sync_minute")


def test_minute_stage_tries_full_market_today_repair_before_history_source(tmp_path, monkeypatch):
    symbols = ["600000.SH", "000001.SZ"]
    days = (date(2026, 9, 23), date(2026, 9, 24), date(2026, 9, 25), date(2026, 9, 28))
    for day in days:
        _write_complete_minute_day(
            tmp_path, day, symbols, missing=("600000.SH",) if day == days[-1] else (),
        )
    events = []
    full_source_calls = []

    def full_source_repair(repo, trade_date, missing_symbols):
        full_source_calls.append((repo, trade_date, missing_symbols))
        events.append("full_market")
        raise ProviderRequestError("全量分钟不可用")

    monkeypatch.setattr(
        daily_pipeline.kline_sync, "repair_today_stock_minutes_from_full_source", full_source_repair,
    )
    with pytest.raises(daily_pipeline.PipelineStageError, match=r"sync_minute.*仍有 1 个标的日"):
        _run_pipeline(
            tmp_path, monkeypatch, "customsrc", universe=symbols,
            minute_error=ProviderRequestError("新浪财经连接中断"),
            events_out=events,
        )

    assert [event for event in events if event in {"full_market", "history"}] == ["full_market", "history"]
    assert full_source_calls[0][1:] == (date(2026, 9, 28), ["600000.SH"])
