import gc
import time
import weakref
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import backtest as api
from app.backtest import worker
from app.services import heavy_job_limiter
from app.services.shared_work import WorkBusyError


@pytest.fixture(autouse=True)
def isolate(monkeypatch):
    monkeypatch.setattr(api, "_running_jobs", {})
    monkeypatch.setattr(api, "_daily_data_revisions", lambda: {})


def test_active_limit_keeps_reconnects_available(monkeypatch):
    monkeypatch.setattr(api, "_MAX_ACTIVE_JOBS", 1)
    job, new = api._acquire_or_evict_job("a", force=False)
    assert new
    assert api._acquire_or_evict_job("a", force=False) == (job, False)
    with pytest.raises(WorkBusyError):
        api._acquire_or_evict_job("b", force=False)


def test_only_one_connection_can_start_an_unstarted_job():
    job, _ = api._acquire_or_evict_job("a", force=False)
    with ThreadPoolExecutor(20) as pool:
        results = list(pool.map(lambda _: api._claim_job_start(job), range(50)))
    assert sum(results) == 1


def test_completed_cache_eviction_does_not_retain_results_via_timer(monkeypatch):
    timers = []

    class Timer:
        def __init__(self, delay, callback):
            self.callback = callback
            self.cancelled = False
            timers.append(self)

        def start(self):
            pass

        def cancel(self):
            self.cancelled = True

    monkeypatch.setattr(api.threading, "Timer", Timer)
    monkeypatch.setattr(api, "_MAX_FINISHED_JOBS", 1)
    first, _ = api._acquire_or_evict_job("a", force=False)
    reference = weakref.ref(first)
    api._finish_job(first, result={"large": [1] * 1000})
    second, _ = api._acquire_or_evict_job("b", force=False)
    api._finish_job(second, result={})
    api._cleanup_stale_jobs()
    assert set(api._running_jobs) == {"b"}
    assert sum(not timer.cancelled for timer in timers) == 1
    del first
    gc.collect()
    assert reference() is None


def _stream_client(monkeypatch, *, old_timeout, worker_call):
    limiter = heavy_job_limiter.HeavyJobLimiter(capacity=2, queue_timeout_s=old_timeout)
    monkeypatch.setattr(heavy_job_limiter, "shared_heavy_job_limiter", limiter)
    monkeypatch.setattr(heavy_job_limiter, "_memory_admission_ok", lambda: True)
    monkeypatch.setattr(api, "admit_request", lambda *_args: None)
    monkeypatch.setattr(worker, "make_worker_task", lambda *_args: {})
    monkeypatch.setattr(worker, "run_worker_task", worker_call)
    app = FastAPI()
    app.include_router(api.router)
    return TestClient(app), limiter


_BACKTEST_URL = "/api/backtest/strategy/stream?strategy_id=demo&start=2026-12-01&end=2026-12-08"


def test_stream_waits_beyond_old_deadline_and_uses_data_revision_after_admission(monkeypatch):
    revision = {"stock": "before-repair"}
    monkeypatch.setattr(api, "_daily_data_revisions", lambda: dict(revision))
    calls = []

    def run(*_args):
        calls.append(revision["stock"])
        return {"stats": {"total_return": 0.0}}

    client, limiter = _stream_client(monkeypatch, old_timeout=0.02, worker_call=run)
    with ThreadPoolExecutor(1) as pool:
        with limiter.slot("exclusive"):
            pending = pool.submit(client.get, _BACKTEST_URL)
            deadline = time.monotonic() + 3
            while limiter.snapshot()["waiting"] != 1 and not pending.done() and time.monotonic() < deadline:
                time.sleep(0.01)
            assert limiter.snapshot()["waiting"] == 1
            time.sleep(0.06)
            assert not pending.done() and not calls
            revision["stock"] = "after-repair"
        response = pending.result(timeout=5)

    assert response.status_code == 200
    assert '"phase": "capacity_wait"' in response.text
    assert "event: done" in response.text
    assert '"stock": "after-repair"' in response.text
    assert calls == ["after-repair"]
    assert limiter.in_use == 0


def test_stream_timeout_is_reported_and_same_request_can_run_after_capacity_recovers(monkeypatch):
    calls = []

    def run(*_args):
        calls.append(True)
        return {"stats": {}}

    client, limiter = _stream_client(monkeypatch, old_timeout=0.02, worker_call=run)
    monkeypatch.setattr(api, "_STRATEGY_CAPACITY_TIMEOUT_S", 0.02)
    with limiter.slot("exclusive"):
        failure = client.get(_BACKTEST_URL)

    assert "event: error" in failure.text
    assert "等待计算容量" in failure.text
    assert not calls and not api._running_jobs
    response = client.get(_BACKTEST_URL)
    assert "event: done" in response.text
    assert calls == [True]
