from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import polars as pl
import pytest
from fastapi.testclient import TestClient

from app.custom.limit_forecast import model, runtime
from app.main import app
from app.market_time import CN_TZ


def bars(day, values):
    return pl.DataFrame([{
        "symbol": symbol, "date": day, "raw_close": close, "raw_high": close,
        "limit_up_price": limit, "volume": volume, "consecutive_limit_ups": 2 if close >= (limit or 20) else 0,
    } for symbol, close, limit, volume in values])


def at(day, hour, minute=0):
    return datetime.combine(day, datetime.min.time(), tzinfo=CN_TZ).replace(hour=hour, minute=minute)


def test_uses_exact_adjacent_sessions_and_excludes_suspended_or_unlimited_rows():
    friday, monday, tuesday = date(2026, 11, 27), date(2026, 11, 30), date(2026, 12, 1)
    data = pl.concat([
        bars(friday, [("A", 11, 11, 200), ("B", 11, 11, 200), ("C", 11, 11, 200), ("D", 11, 11, 200)]),
        bars(monday, [("A", 12, 12, 200), ("C", 12, 12, 0), ("D", 12, None, 200)]),
        bars(tuesday, [("B", 12, 12, 200)]),
    ])
    result = model.examples(data, {friday: monday, monday: tuesday})
    assert result.select("symbol", "target", "actual").rows() == [("A", monday, True)]


def test_official_calendar_skips_weekend_and_exchange_holiday():
    days = runtime._sessions(at(date(2026, 9, 30), 15))
    index = days.index(date(2026, 9, 30))
    assert days[index + 1] == date(2026, 10, 8)


def test_weekly_promotion_uses_separate_validation_and_holdout_days():
    records = []
    for day in range(30):
        target = date(2026, 10, 20) + timedelta(days=day)
        for item in range(150):
            streak = 1 if item < 75 else 2
            records.append({"cohort": "sealed", "streak": streak, "target": target,
                            "actual": item % 75 < (9 if streak == 1 else 47)})
    data = pl.DataFrame(records)
    good = model.weekly_candidate(data, "cohort")
    assert good["samples"] == 750
    assert good["adopted"] and good["brier"] < good["baseline_brier"]
    end = data["target"].max() - timedelta(days=4)
    changed = data.with_columns(pl.when(pl.col("target") >= end).then(~pl.col("actual"))
                                .otherwise(pl.col("actual")).alias("actual"))
    bad = model.weekly_candidate(changed, "cohort")
    assert not bad["adopted"] and bad["variant"] == "cohort"


def test_pins_close_snapshot_and_reviews_confirmed_market_outcomes(tmp_path, monkeypatch):
    start, end = date(2026, 11, 27), date(2026, 11, 30)
    today = bars(start, [("A", 11, 11, 200), ("B", 11, 11, 200), ("C", 10, 11, 200)])
    tomorrow = bars(end, [("A", 12, 12, 200), ("B", 11, 12, 200), ("C", 11, 11, 200)])
    repo = SimpleNamespace(
        get_name_map=lambda: {"A": "甲", "B": "乙", "C": "丙"},
        get_instruments=lambda: today,
        get_enriched_range=lambda *args, **kwargs: tomorrow,
    )
    forecast = runtime.ForecastRuntime(repo, tmp_path)
    forecast.model = model.CohortModel({"sealed": (200, 155), "other": (1000, 30)}, {}, .1, "cohort")
    forecast.model_version = "cohort-v1/test"
    forecast._capture(today, start, end, at(start, 10), final=False)
    live = forecast.active_view({"C"}, at(start, 10, 1))
    assert live["state"] == "ready" and live["covered"] == 3
    assert [row["symbol"] for row in live["rows"]] == ["A", "B"]
    assert live["requested"][0]["symbol"] == "C" and live["requested"][0]["probability"] < .4
    forecast._capture(today, start, end, at(start, 15, 25), final=True)
    forecast.model = model.CohortModel({"sealed": (200, 10), "other": (1000, 30)}, {}, .1, "cohort")
    forecast._capture(today, start, end, at(start, 15, 30), final=True)
    forecast._settle(end, include_today=False)
    assert forecast.review(None)["rows"] == []
    forecast._settle(end, include_today=True)
    assert [(row["symbol"], row["outcome"]) for row in forecast.review(None)["rows"]] == [
        ("A", "hit"), ("C", "missed"), ("B", "false_positive"),
    ]
    restored = runtime.ForecastRuntime(repo, tmp_path)
    assert restored.active_view(set(), at(end, 12))["state"] == "stale"
    assert restored.review(end) == forecast.review(end)

    monkeypatch.setattr(app.state, "limit_forecast", restored, raising=False)
    monkeypatch.setattr("app.services.auth.is_configured", lambda: False)
    client = TestClient(app, client=("127.0.0.1", 5080))
    assert client.get("/api/custom/limit-forecast/live?symbols=A").json()["requested"][0]["symbol"] == "A"
    assert client.get(f"/api/custom/limit-forecast/review?date={end}").json()["rows"][0]["outcome"] == "hit"


def test_live_job_moves_rank_when_new_market_quote_arrives(tmp_path, monkeypatch):
    day, target = date(2026, 11, 30), date(2026, 12, 1)
    now = at(day, 10)
    market = [("A", 11, 11, 200), ("B", 9, 11, 200)]
    monkeypatch.setattr(runtime, "cn_now", lambda: now)
    monkeypatch.setattr(runtime, "_sessions", lambda _: [day, target])

    def snapshot():
        return bars(day, market).with_columns(pl.lit(int(now.timestamp() * 1000)).alias("quote_ts")), day

    repo = SimpleNamespace(get_enriched_latest=snapshot, get_name_map=lambda: {},
                           get_instruments=lambda: bars(day, market))
    service = runtime.ForecastRuntime(repo, tmp_path)
    service.model = model.CohortModel({"sealed": (200, 150), "other": (1000, 9)}, {}, .1, "cohort")
    service.model_day = day
    service.run()
    service.run()
    assert [row["symbol"] for row in service.active_view(set())["rows"]] == ["A"]
    now += timedelta(seconds=22)
    market[:] = [("A", 9, 11, 200), ("B", 11, 11, 200)]
    service.run()
    assert [row["symbol"] for row in service.active_view(set())["rows"]] == ["B"]
    with service._db() as db:
        assert db.execute("SELECT count(*) FROM intraday").fetchone()[0] == 2


@pytest.mark.asyncio
async def test_ai_weekly_report_uses_only_aggregates_and_runs_once(tmp_path, monkeypatch):
    monday = date(2026, 11, 30)
    monkeypatch.setattr(runtime, "cn_now", lambda: at(monday, 18))
    monkeypatch.setattr(runtime.ai_provider, "ai_configured", lambda: True)
    generate = AsyncMock(return_value="样本需继续积累。")
    monkeypatch.setattr(runtime.ai_provider, "generate_ai_text", generate)
    service = runtime.ForecastRuntime(None, tmp_path)
    with service._db() as db:
        db.execute("INSERT INTO weekly(week, metrics) VALUES (?, ?)",
                   ("2026-11-23", runtime._pack({"variant": "cohort", "samples": 500})))
        db.execute("INSERT INTO review VALUES (?, ?, ?)",
                   ("2026-11-26", "2026-11-25", runtime._pack([{"symbol": "PRIVATE", "outcome": "hit"}])))
    await service.weekly_report()
    await service.weekly_report()
    generate.assert_awaited_once()
    assert "PRIVATE" not in str(generate.call_args)
    assert service.review(None)["weekly"]["report"] == "样本需继续积累。"
