from __future__ import annotations

from datetime import date, datetime, time
from threading import Event
from types import SimpleNamespace

import polars as pl
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.custom.strategy_review.routes import build_router
from app.custom.strategy_review.service import ReviewService
from app.custom.strategy_review.store import ReviewStore
from app.market_time import CN_TZ
from app.strategy import config
from app.strategy.engine import StrategyDataContext, StrategyResult

FIRST = date(2026, 11, 30)
SECOND = date(2026, 12, 1)
THIRD = date(2026, 12, 2)
SYMBOL = "600000.SH"
OHLC = {FIRST: (10, 10.2, 9.9, 10), SECOND: (10, 10.3, 9.9, 10.1), THIRD: (10.2, 11.5, 10, 11)}


class Repo:
    def __init__(self, root):
        self.store = SimpleNamespace(data_dir=root)
        self.day = FIRST
        self.raw_enabled = True

    def latest_enriched_date(self):
        return self.day

    def get_instruments(self):
        return pl.DataFrame({"symbol": [SYMBOL]})

    def get_backtest_raw_daily(self, symbols, start, end):
        if not self.raw_enabled:
            raise ValueError("not ready")
        prices = dict(
            zip(("raw_open", "raw_high", "raw_low", "raw_close"), OHLC[start], strict=True)
        )
        return pl.DataFrame([{"symbol": SYMBOL, "date": start, **prices}])

    def daily_repair_nontrading_symbols(self, asset_type, day, symbols):
        return set()


class Engine:
    def __init__(self):
        self.registry = {}
        self.failed = set()
        self.selected = {FIRST, SECOND}
        self.calls = []

    def add(self, sid, *, timeframe="1d", **rules):
        backend = "minute_filter" if timeframe == "1m" else "polars_expr"
        self.registry[sid] = SimpleNamespace(
            meta={
                "id": sid,
                "name": sid.title(),
                "timeframes": [timeframe],
                "execution_backend": backend,
            },
            execution_backend=backend,
            exit_signals=[],
            **rules,
        )

    def list_strategies(self):
        return [strategy.meta for strategy in self.registry.values()]

    def has(self, sid):
        return sid in self.registry

    def get(self, sid):
        return self.registry[sid]

    def resolve_params(self, strategy, overrides):
        return {}

    def required_history_bars(self, ids, **kwargs):
        return 1

    def minute_daily_history_bars(self, ids):
        return 0

    def run(self, sid, context, **kwargs):
        self.calls.append((sid, context.as_of, context.timeframe))
        if sid in self.failed:
            raise ValueError("test failure")
        return StrategyResult(
            context.as_of,
            sid,
            rows=[{"symbol": SYMBOL, "name": "浦发银行"}] if context.as_of in self.selected else [],
        )


@pytest.fixture
def review(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "app.custom.strategy_review.service.job_store.recent_snapshot",
        lambda _: {"jobs": []},
    )
    monkeypatch.setattr(
        "app.custom.strategy_review.service.enriched_history_days",
        lambda *_args, **_kw: 30,
    )
    monkeypatch.setattr(
        "app.custom.strategy_review.service.preferences.get_pipeline_schedule",
        lambda: {"hour": 15, "minute": 35},
    )
    repo, engine = Repo(tmp_path), Engine()
    engine.add("first", take_profit=0.1, max_hold_days=3)
    store = ReviewStore(tmp_path, FIRST)
    service = ReviewService(repo, engine, store, Event())
    monkeypatch.setattr(service, "_session", lambda day, now: day.weekday() < 5)

    def context(_engine, day, _ids, *, timeframe="1d", current=None, **_kw):
        if current is None:
            current = pl.DataFrame(
                [
                    {
                        "symbol": SYMBOL,
                        "date": day,
                        "raw_close": OHLC[day][-1],
                        "limit_up_price": 12.0,
                        "limit_down_price": 8.0,
                    }
                ]
            )
        return StrategyDataContext("stock", timeframe, day, current)

    monkeypatch.setattr(service.screener, "build_strategy_context", context)
    return service, repo, engine, store


def tick(service, repo, day, hour=16, **quote_status):
    repo.day = day
    service.tick(datetime.combine(day, time(hour), tzinfo=CN_TZ), quote_status)


def test_strategy_review_captures_new_strategies_and_keeps_original_rules(review):
    service, repo, engine, store = review
    tick(service, repo, FIRST, hour=14)
    assert store.run_status(FIRST) == {}
    tick(service, repo, FIRST, running=True, realtime_allowed=True, final_sync_done=False)
    assert store.run_status(FIRST) == {}
    tick(service, repo, FIRST)
    tick(service, repo, FIRST)
    assert store.run_status(FIRST) == {"first": "ok"}
    assert engine.calls == [("first", FIRST, "1d")]
    first = store.picks("first", FIRST, None, 20, 0)["items"][0]
    assert first["status"] == "pending"

    engine.add("second", max_hold_days=2)
    config.save_override(repo.store.data_dir, "first", {"take_profit": 0.3, "max_hold_days": 7})
    tick(service, repo, SECOND)
    assert store.run_status(SECOND) == {"first": "ok", "second": "ok"}
    config.delete_override(repo.store.data_dir, "first")
    del engine.registry["first"]
    tick(service, repo, THIRD)
    position = store.picks("first", FIRST, None, 20, 0)["items"][0]
    assert position["rules"]["take_profit"] == pytest.approx(0.1)
    assert position["entry_date"] == SECOND.isoformat()
    assert position["exit_date"] == THIRD.isoformat()
    assert position["exit_reason"] == "take_profit"
    assert position["return_pct"] == pytest.approx(0.1)
    observations = store.observations(first["id"])
    assert [item["event"] for item in observations] == ["entry", "take_profit"]
    summaries = {item["strategy_id"]: item for item in service.summaries()["strategies"]}
    assert summaries["first"]["availability"] == "archived"
    assert summaries["first"]["win_rate"] == 1
    assert summaries["second"]["win_rate"] is None


def test_missing_market_data_and_failed_strategies_retry_without_duplicate_picks(review):
    service, repo, engine, store = review
    engine.add("failed", max_hold_days=2)
    engine.failed.add("failed")
    repo.raw_enabled = False
    tick(service, repo, FIRST)
    assert store.observed_through() is None
    assert "等待原始日线" in service.summaries()["message"]
    repo.raw_enabled = True
    tick(service, repo, FIRST)
    assert store.run_status(FIRST) == {"first": "ok", "failed": "error"}
    engine.failed.clear()
    tick(service, repo, FIRST)
    assert store.run_status(FIRST) == {"first": "ok", "failed": "ok"}
    assert store.picks(None, FIRST, None, 20, 0)["total"] == 2
    assert [sid for sid, *_ in engine.calls] == ["failed", "first", "failed"]


def test_observation_strategies_are_captured_without_simulated_entry(review):
    service, repo, engine, store = review
    engine.add("observer", max_hold_days=2)
    engine.get("observer").meta["screener_only"] = True
    engine.add("auction", max_hold_days=2)
    engine.get("auction").meta["paper_close_confirmed_only"] = True
    tick(service, repo, FIRST)
    assert store.run_status(FIRST) == {"auction": "ok", "first": "ok", "observer": "ok"}
    record = store.picks("observer", FIRST, None, 20, 0)["items"][0]
    assert record["status"] == "observing"
    assert record["entry_date"] == FIRST.isoformat()
    assert record["entry_price"] == 10
    assert record["rules"]["observation_only"] is True
    tick(service, repo, SECOND)
    tick(service, repo, THIRD)
    record = store.picks("observer", FIRST, None, 20, 0)["items"][0]
    assert record["status"] == "closed"
    assert record["exit_reason"] == "observation_complete"
    assert record["return_pct"] == pytest.approx(.1)
    summary = next(item for item in service.summaries()["strategies"] if item["strategy_id"] == "observer")
    assert summary["availability"] == "ready" and summary["review_mode"] == "observation"
    assert summary["wins"] == 0 and summary["win_rate"] is None
    assert summary["observation_settled"] == 1 and summary["observation_up_rate"] == 1
    assert summary["observation_avg_return"] == pytest.approx(.1)


def test_revisits_latest_confirmed_day_after_restart_and_catches_missed_sessions(review):
    service, repo, engine, store = review
    tick(service, repo, SECOND)
    assert store.run_status(FIRST)["first"] == "ok"
    assert store.picks("first", FIRST, None, 20, 0)["items"][0]["rules"]["reconstructed"] is True
    engine.add("late", max_hold_days=2)
    service.tick(datetime.combine(THIRD, time(8), tzinfo=CN_TZ), {})
    assert store.run_status(SECOND)["late"] == "ok"
    assert store.picks("late", SECOND, None, 20, 0)["total"] == 1
    coverage = service.summaries()["coverage"]
    assert coverage == {"total": 2, "completed": 2, "failed": 0, "waiting": 0, "with_picks": 2}
    service.tick(datetime.combine(THIRD, time(8), tzinfo=CN_TZ), {})
    assert store.picks("late", SECOND, None, 20, 0)["total"] == 1


def test_completed_empty_run_advances_cursor_after_interrupted_collection(review):
    service, repo, engine, store = review
    store.save_run(FIRST, "first", "First", "revision", [])
    tick(service, repo, FIRST)
    assert store.observed_through() == FIRST
    assert engine.calls == []


def test_persisted_close_pipeline_allows_capture_after_realtime_service_restarts(
    review, monkeypatch
):
    service, repo, _, store = review
    monkeypatch.setattr(
        "app.custom.strategy_review.service.job_store.recent_snapshot",
        lambda _: {
            "jobs": [
                {
                    "status": "succeeded",
                    "finished_at": "2026-11-30T07:42:00Z",
                    "result": {"enriched_total_days": 253, "integrity_issues": 0},
                }
            ]
        },
    )
    tick(service, repo, FIRST, running=True, realtime_allowed=True, final_sync_done=False)
    assert store.run_status(FIRST) == {"first": "ok"}


def test_minute_strategy_rejects_fallback_and_accepts_confirmed_same_day_bars(review, monkeypatch):
    service, repo, engine, store = review
    engine.add("minute", timeframe="1m")
    base_context = service.screener.build_strategy_context
    minute_day = FIRST

    def context(*args, **kwargs):
        value = base_context(*args, **kwargs)
        if kwargs.get("timeframe") == "1m":
            value.history = pl.DataFrame(
                {
                    "symbol": [SYMBOL],
                    "datetime": [datetime.combine(minute_day, time(15))],
                }
            )
        return value

    partition = repo.store.data_dir / "kline_minute" / f"date={SECOND}"
    partition.mkdir(parents=True)
    (partition / "part.parquet").touch()
    monkeypatch.setattr(service.screener, "build_strategy_context", context)
    tick(service, repo, SECOND)
    assert store.run_status(SECOND)["minute"] == "error"
    minute_day = SECOND
    tick(service, repo, SECOND)
    assert store.run_status(SECOND)["minute"] == "ok"
    assert store.picks("minute", SECOND, None, 20, 0)["total"] == 1


def test_leader_review_uses_candidate_history_and_reports_auction_gap(review, monkeypatch):
    from datetime import timedelta
    from app.strategy import leader_board

    service, repo, engine, store = review
    sid = "leader_board_1_to_2"
    engine.add(sid, timeframe="1m")
    engine.get(sid).meta["screener_only"] = True
    base_context = service.screener.build_strategy_context
    prepared = pl.DataFrame()

    def context(*args, **kwargs):
        value = base_context(*args, **kwargs)
        if kwargs.get("timeframe") == "1m":
            value.history = pl.DataFrame()
            value.strategy_minute_history = {sid: prepared}
            value.input_warnings = {sid: ["无目标日 09:25–09:30 可用竞价终态，或昨收参考价不一致"]}
        return value

    partition = repo.store.data_dir / "kline_minute" / f"date={FIRST}"
    partition.mkdir(parents=True)
    (partition / "part.parquet").touch()
    monkeypatch.setattr(service.screener, "build_strategy_context", context)
    tick(service, repo, FIRST)
    assert store.run_status(FIRST)[sid] == "error"
    summary = next(item for item in store.summaries() if item["strategy_id"] == sid)
    assert "竞价终态" in summary["last_error"]
    first = datetime.combine(FIRST, leader_board.FIRST_BAR)
    last = datetime.combine(FIRST, leader_board.LAST_ENTRY)
    stamps = [first + timedelta(minutes=i) for i in range(int((last-first).total_seconds()/60)+1)]
    prepared = pl.DataFrame({"symbol": [SYMBOL] * len(stamps), "datetime": stamps})
    tick(service, repo, FIRST)
    assert store.run_status(FIRST)[sid] == "ok"
    assert store.picks(sid, FIRST, None, 20, 0)["total"] == 1


def test_review_router_initializes_and_exposes_endpoints(tmp_path, monkeypatch):
    app = FastAPI()
    app.state.repo = Repo(tmp_path)
    app.state.strategy_engine = Engine()
    app.state.strategy_engine.add("demo", max_hold_days=2)
    monkeypatch.setattr(
        "app.custom.strategy_review.routes.cn_now",
        lambda: datetime.combine(FIRST, time(8), tzinfo=CN_TZ),
    )
    app.include_router(build_router())
    with TestClient(app) as client:
        prefix = "/api/custom/strategy-review"
        payload = client.get(f"{prefix}/strategies").json()
        assert payload["strategies"][0]["strategy_id"] == "demo"
        assert client.post(f"{prefix}/refresh").json() == {"status": "queued"}
        assert client.get(f"{prefix}/picks", params={"limit": 10}).json() == {
            "items": [],
            "total": 0,
        }
        assert client.get(
            f"{prefix}/picks", params={"sort_by": "return_pct", "sort_dir": "asc"}
        ).status_code == 200
        assert client.get(f"{prefix}/picks", params={"sort_by": "payload_json"}).status_code == 422
        assert client.get(f"{prefix}/picks", params={"sort_dir": "sideways"}).status_code == 422
        assert client.get(f"{prefix}/picks/50/observations").status_code == 404
        assert client.get(f"{prefix}/picks", params={"status": "invalid"}).status_code == 422
