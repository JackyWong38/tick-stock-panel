from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

import polars as pl
import pytest

from app.indicators import pipeline
from app.services import screener as screener_module
from app.services import shared_work as shared_work_module
from app.services.screener import ScreenerService


class _Snapshot:
    def __init__(self, generation: str) -> None:
        self.generation = generation

    def through(self, end: date) -> str:
        return f"{self.generation}:{end.isoformat()}"


class _Repo:
    def __init__(self, data_dir: Path, frame: pl.DataFrame) -> None:
        self.store = SimpleNamespace(data_dir=data_dir)
        self.frame = frame
        self.generation = "g1"
        self.warm: pl.DataFrame | None = None
        self._enriched_history_cache = None
        self._enriched_history_snapshot = None
        self._enriched_history_generation = None
        self.range_reads = 0
        self.history_reads = 0

    def get_enriched_generation_snapshot(self, _asset_type: str) -> _Snapshot:
        return _Snapshot(self.generation)

    def get_enriched_history_span(self):
        if self.warm is None or self.warm.is_empty():
            return None
        return self.warm["date"].min(), self.warm["date"].max()

    def get_enriched_range(self, start: date, end: date):
        self.range_reads += 1
        if self.warm is None:
            return None
        return self.warm.filter(pl.col("date").is_between(start, end, closed="both"))

    def get_enriched_history(self, target_date: date, lookback_days: int):
        self.history_reads += 1
        if self.warm is None:
            return None
        dates = self.warm.filter(pl.col("date") <= target_date)["date"].unique().sort()
        start = dates[-(lookback_days + 1)] if len(dates) > lookback_days else dates[0]
        return self.warm.filter((pl.col("date") >= start) & (pl.col("date") <= target_date))

    def get_instruments_asset(self, _asset_type: str) -> pl.DataFrame:
        return pl.DataFrame()

    def get_historical_shares(self) -> pl.DataFrame:
        return pl.DataFrame()


def _trading_days(count: int = 240) -> list[date]:
    days = []
    day = date(2025, 1, 2)
    while len(days) < count:
        if day.weekday() < 5:
            days.append(day)
        day += timedelta(days=1)
    return days


def _frame(days: list[date], close: float = 10.0) -> pl.DataFrame:
    return pl.DataFrame(
        [
            {
                "symbol": "600001.SH",
                "date": day,
                "open": close,
                "high": close + 1,
                "low": close - 1,
                "close": close + index / 100,
                "raw_close": close + index / 100,
                "raw_high": close + 1,
                "raw_low": close - 1,
                "volume": 1000.0,
                "amount": 10000.0,
                "turnover_rate": 1.0,
            }
            for index, day in enumerate(days)
        ]
    )


@pytest.fixture(autouse=True)
def _clear_history_cache():
    ScreenerService.clear_history_cache()
    yield
    ScreenerService.clear_history_cache()


def _service(repo: _Repo, monkeypatch: pytest.MonkeyPatch, compute=None, *, asset_type="stock"):
    monkeypatch.setattr(screener_module, "parquet_glob", lambda _path: "unused")
    monkeypatch.setattr(screener_module, "scan_enriched_parquet", lambda _path: repo.frame.lazy())
    monkeypatch.setattr(pipeline, "compute_indicators", compute or (lambda frame: frame))
    monkeypatch.setattr(pipeline, "compute_signals", lambda frame: frame)
    service = ScreenerService(repo, asset_type=asset_type)
    service._assert_integrity = lambda *_args, **_kwargs: None
    return service


def test_cold_window_cache_is_exact_to_lookback(tmp_path, monkeypatch):
    days = _trading_days()
    repo = _Repo(tmp_path, _frame(days))
    calls = []
    service = _service(repo, monkeypatch, lambda frame: calls.append(1) or frame)

    first = service._load_enriched_history(days[-1], 10)
    repeated = service._load_enriched_history(days[-1], 10)
    shorter = service._load_enriched_history(days[-1], 5)

    assert len(calls) == 2
    assert first.equals(repeated)
    assert first["date"].unique().sort().to_list() == days[-11:]
    assert shorter["date"].unique().sort().to_list() == days[-6:]
    assert shorter["date"].max() == days[-1]


def test_generation_change_and_asset_type_get_distinct_history_windows(tmp_path, monkeypatch):
    days = _trading_days()
    repo = _Repo(tmp_path, _frame(days, close=10))
    calls = []
    stock = _service(repo, monkeypatch, lambda frame: calls.append(1) or frame)

    before = stock._load_enriched_history(days[-1], 8)
    repo.generation = "g2"
    repo.frame = _frame(days, close=100)
    after = stock._load_enriched_history(days[-1], 8)
    etf = _service(repo, monkeypatch, lambda frame: calls.append(1) or frame, asset_type="etf")
    etf_window = etf._load_enriched_history(days[-1], 8)

    assert len(calls) == 3
    assert before["close"].max() < 20
    assert after["close"].min() >= 100
    assert etf_window["close"].min() >= 100


def test_repo_warm_history_cache_keeps_repository_window(tmp_path, monkeypatch):
    days = _trading_days()
    repo = _Repo(tmp_path, _frame(days))
    repo.warm = _frame(days)
    repo._enriched_history_cache = repo.warm
    repo._enriched_history_snapshot = (repo.warm, _Snapshot(repo.generation))
    repo._enriched_history_generation = repo.generation
    calls = []
    service = _service(repo, monkeypatch, lambda frame: calls.append(1) or frame)

    result = service._load_enriched_history(days[-1], 12)

    assert len(calls) == 0
    assert repo.history_reads == 1
    assert result["date"].unique().sort().to_list() == days[-13:]


def test_cold_window_cache_is_scoped_to_data_directory(tmp_path, monkeypatch):
    days = _trading_days()
    calls = []
    first_repo = _Repo(tmp_path / "first", _frame(days, close=10))
    second_repo = _Repo(tmp_path / "second", _frame(days, close=100))
    first = _service(first_repo, monkeypatch, lambda frame: calls.append(1) or frame)
    first_result = first._load_enriched_history(days[-1], 8)
    second = _service(second_repo, monkeypatch, lambda frame: calls.append(1) or frame)
    second_result = second._load_enriched_history(days[-1], 8)

    assert len(calls) == 2
    assert first_result["close"].max() < 20
    assert second_result["close"].min() >= 100


def test_identical_cold_windows_are_single_flight(tmp_path, monkeypatch):
    days = _trading_days()
    repo = _Repo(tmp_path, _frame(days))
    started = threading.Event()
    release = threading.Event()
    waiter_joined = threading.Event()
    calls = []
    call_lock = threading.Lock()

    def compute(frame):
        with call_lock:
            calls.append(1)
        started.set()
        assert release.wait(5)
        return frame

    service = _service(repo, monkeypatch, compute)
    shared_work = screener_module._history_work["stock"]
    original_run = shared_work.run

    def track_join(key, fn, *, ttl_s=0):
        with shared_work._lock:
            if key in shared_work._pending:
                waiter_joined.set()
        return original_run(key, fn, ttl_s=ttl_s)

    monkeypatch.setattr(shared_work, "run", track_join)
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(service._load_enriched_history, days[-1], 20)]
        assert started.wait(3)
        futures.extend(pool.submit(service._load_enriched_history, days[-1], 20) for _ in range(3))
        assert waiter_joined.wait(3)
        release.set()
        results = [future.result(timeout=5) for future in futures]

    assert len(calls) == 1
    assert all(result.equals(results[0]) for result in results[1:])


def test_clear_during_cold_compute_discards_result_and_retries(tmp_path, monkeypatch):
    days = _trading_days()
    repo = _Repo(tmp_path, _frame(days, close=10))
    started = threading.Event()
    release = threading.Event()
    calls = []

    def compute(frame):
        calls.append(1)
        if len(calls) == 1:
            started.set()
            assert release.wait(5)
        return frame

    service = _service(repo, monkeypatch, compute)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(service._load_enriched_history, days[-1], 10)
        assert started.wait(3)
        repo.generation = "g2"
        repo.frame = _frame(days, close=100)
        ScreenerService.clear_history_cache(asset_type="stock")
        release.set()
        result = future.result(timeout=8)

    assert len(calls) == 2
    assert result["close"].min() >= 100


def test_history_window_cache_obeys_entry_bound(tmp_path, monkeypatch):
    days = _trading_days()
    repo = _Repo(tmp_path, _frame(days))
    service = _service(repo, monkeypatch)
    monkeypatch.setattr(screener_module._history_work["stock"], "_max_entries", 2)

    for target in days[-3:]:
        service._load_enriched_history(target, 5)

    info = screener_module._history_work["stock"].cache_info()
    assert info["entries"] == 2
    assert info["bytes"] <= screener_module._HISTORY_CACHE_MAX_BYTES


def test_cold_history_cache_expires_by_ttl(tmp_path, monkeypatch):
    days = _trading_days()
    repo = _Repo(tmp_path, _frame(days))
    calls = []
    service = _service(repo, monkeypatch, lambda frame: calls.append(1) or frame)
    clock = [100.]
    monkeypatch.setattr(
        shared_work_module, "time",
        SimpleNamespace(monotonic=lambda: clock[0], perf_counter=time.perf_counter),
    )

    service._load_enriched_history(days[-1], 5)
    service._load_enriched_history(days[-1], 5)
    clock[0] += screener_module._HISTORY_CACHE_TTL + 1
    service._load_enriched_history(days[-1], 5)

    assert len(calls) == 2
