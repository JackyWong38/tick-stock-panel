from datetime import date, datetime, time
from types import SimpleNamespace

import polars as pl
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import indices
from app.services import index_sync, preferences


def _index_frame(rows):
    frame = pl.DataFrame(rows, schema={"symbol": pl.String, "date": pl.Date, "close": pl.Float64})
    return frame.with_columns(
        pl.col("close").alias("open"),
        pl.col("close").alias("high"),
        pl.col("close").alias("low"),
        pl.lit(100.0).alias("volume"),
    )


def test_index_gap_scan_uses_exact_partitions_and_staging(tmp_path, monkeypatch):
    from app.services import data_integrity
    monkeypatch.setattr(data_integrity, "_trading_calendar", lambda: {date(2026, 12, 17), date(2026, 12, 18)})
    folder = tmp_path / "kline_index_daily"
    existing = folder / "date=2026-12-17" / "part.parquet"
    existing.parent.mkdir(parents=True)
    _index_frame(
        [
            {"symbol": "000001.SH", "date": date(2026, 12, 17), "close": 10.0},
            {"symbol": "399001.SZ", "date": date(2026, 12, 17), "close": 20.0},
        ]
    ).write_parquet(existing)
    staging = tmp_path / "stage.parquet"
    _index_frame(
        [
            {"symbol": "000001.SH", "date": date(2026, 12, 18), "close": 11.0},
        ]
    ).write_parquet(staging)

    gaps = index_sync._daily_gaps(
        folder,
        ["000001.SH", "399001.SZ"],
        date(2026, 12, 17),
        date(2026, 12, 18),
        [staging],
    )

    assert gaps == {date(2026, 12, 18): {"399001.SZ"}}


def test_index_sync_retries_only_missing_symbol_day_keys(tmp_path, monkeypatch):
    from app.data_providers import custom as custom_sources
    from app.indicators import pipeline
    from app.services import data_integrity

    index_day = date(2026, 12, 18)
    monkeypatch.setattr(data_integrity, "_trading_calendar", lambda: {date(2025, 12, 18), date(2026, 12, 17), index_day})
    rebuilds = []
    monkeypatch.setattr(pipeline, "recompute_daily_symbols", lambda _repo, asset_type, **kwargs: rebuilds.append((asset_type, kwargs)))

    class Provider:
        config = SimpleNamespace(datasets={"daily": SimpleNamespace(asset_type_param="asset")})

        def iter_daily(self, symbols, **kwargs):
            # Retry may request a wider time range, but the storage filter must keep only the missing key.
            yield _index_frame(
                [
                    {"symbol": "000001.SH", "date": index_day, "close": 10.0},
                    {"symbol": "399001.SZ", "date": index_day, "close": 20.0},
                ]
            )

    provider = Provider()
    monkeypatch.setattr(preferences, "get_daily_data_provider", lambda: "custom")
    monkeypatch.setattr(custom_sources, "provider_has_dataset", lambda *_: True)
    monkeypatch.setattr(custom_sources, "get_provider", lambda *_: provider)
    monkeypatch.setattr(index_sync, "compute_enriched", lambda frame, **_: frame)

    class Repo:
        store = SimpleNamespace(data_dir=tmp_path)

        def get_index_instruments(self):
            return pl.DataFrame({"symbol": ["000001.SH", "399001.SZ"]})

        def append_index_daily(self, frame):
            folder = tmp_path / "kline_index_daily" / f"date={index_day}"
            folder.mkdir(parents=True, exist_ok=True)
            current = (
                pl.concat([pl.read_parquet(folder / "part.parquet"), frame])
                if (folder / "part.parquet").exists()
                else frame
            )
            current.unique(subset=["symbol", "date"], keep="last").write_parquet(
                folder / "part.parquet"
            )

        def append_index_enriched(self, _frame):
            pass

        def refresh_index_views(self):
            pass

    repo = Repo()
    prior_day = date(2026, 12, 17)
    prior_partition = tmp_path / "kline_index_daily" / f"date={prior_day}"
    prior_partition.mkdir(parents=True)
    _index_frame([
        {"symbol": "000001.SH", "date": prior_day, "close": 9.0},
        {"symbol": "399001.SZ", "date": prior_day, "close": 19.0},
    ]).write_parquet(prior_partition / "part.parquet")
    first = _index_frame([{"symbol": "000001.SH", "date": index_day, "close": 10.0}])
    iterator_calls = 0

    def initial_frame(_provider, _symbols, *_args, **_kwargs):
        nonlocal iterator_calls
        iterator_calls += 1
        return iter([first]) if iterator_calls == 1 else provider.iter_daily([])

    monkeypatch.setattr(index_sync, "_iter_custom_daily_frames", initial_frame)

    coverage = {}
    rows = index_sync.sync_and_persist_index_daily(
        repo,
        SimpleNamespace(has=lambda *_: False),
        start_date=datetime.combine(index_day, time.min),
        end_date=datetime.combine(index_day, time.max),
        coverage=coverage,
        retry_gaps=True,
    )

    written = pl.read_parquet(tmp_path / "kline_index_daily" / f"date={index_day}" / "part.parquet")
    assert rows == 2
    assert set(written["symbol"].to_list()) == {"000001.SH", "399001.SZ"}
    assert coverage["status"] == "full"
    assert "missing_symbol_days" not in coverage
    assert coverage["received"] == 2
    assert rebuilds == [("index", {"start": index_day, "symbols": ["399001.SZ"]})]


def test_missing_unseen_catalog_symbols_are_not_reported_fully_covered(tmp_path, monkeypatch):
    from app.services import data_integrity
    day = date(2026, 12, 18)
    monkeypatch.setattr(data_integrity, "_trading_calendar", lambda: {day})
    folder = tmp_path / "kline_index_daily"
    part = folder / f"date={day}" / "part.parquet"
    part.parent.mkdir(parents=True)
    _index_frame([{"symbol": "000001.SH", "date": day, "close": 10.0}]).write_parquet(part)
    coverage = {}
    index_sync._report_index_coverage(folder, ["000001.SH", "399001.SZ"], day, day, {"000001.SH"}, coverage)
    assert coverage["status"] == "partial"
    assert coverage["missing"] == 1


def test_index_sync_route_accepts_configured_custom_daily_source(monkeypatch, tmp_path):
    calls = {}
    monkeypatch.setattr(index_sync, "daily_source_available", lambda *_: True)
    monkeypatch.setattr(index_sync, "sync_index_instruments", lambda *_args, **_kwargs: 2)

    def sync(_repo, _caps, **kwargs):
        calls.update(kwargs)
        kwargs["coverage"].update(status="partial", missing_symbol_days=1)
        return 1

    monkeypatch.setattr(index_sync, "sync_and_persist_index_daily", sync)
    app = FastAPI()
    app.include_router(indices.router)
    app.state.repo = object()
    app.state.capabilities = SimpleNamespace(has=lambda cap: False)
    with TestClient(app) as client:
        result = client.post("/api/index/sync_daily?days=30")

    assert result.status_code == 200
    assert result.json()["status"] == "partial"
    assert result.json()["coverage"]["missing_symbol_days"] == 1
    assert calls["start_date"].tzinfo is not None
