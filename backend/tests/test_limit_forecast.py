from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import polars as pl
import pytest
from fastapi.testclient import TestClient

from app.custom.limit_forecast import context, model, runtime
from app.main import app
from app.market_time import CN_TZ


def bars(day, values):
    return pl.DataFrame(
        [
            {
                "symbol": symbol,
                "date": day,
                "raw_close": close,
                "raw_high": close,
                "limit_up_price": limit,
                "volume": volume,
                "consecutive_limit_ups": 2 if close >= (limit or 20) else 0,
            }
            for symbol, close, limit, volume in values
        ]
    )


def at(day, hour, minute=0):
    return datetime.combine(day, datetime.min.time(), tzinfo=CN_TZ).replace(
        hour=hour, minute=minute
    )


def test_uses_exact_adjacent_sessions_and_excludes_suspended_or_unlimited_rows():
    friday, monday, tuesday = date(2026, 11, 27), date(2026, 11, 30), date(2026, 12, 1)
    data = pl.concat(
        [
            bars(
                friday,
                [("A", 11, 11, 200), ("B", 11, 11, 200), ("C", 11, 11, 200), ("D", 11, 11, 200)],
            ),
            bars(monday, [("A", 12, 12, 200), ("C", 12, 12, 0), ("D", 12, None, 200)]),
            bars(tuesday, [("B", 12, 12, 200)]),
        ]
    )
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
            records.append(
                {
                    "cohort": "sealed",
                    "streak": streak,
                    "target": target,
                    "actual": item % 75 < (0 if streak == 1 else 47),
                }
            )
    data = pl.DataFrame(records)
    good = model.weekly_candidate(data, "cohort")
    assert good["samples"] == 750
    assert good["adopted"] and good["brier"] < good["baseline_brier"]
    end = data["target"].max() - timedelta(days=4)
    changed = data.with_columns(
        pl.when(pl.col("target") >= end)
        .then(~pl.col("actual"))
        .otherwise(pl.col("actual"))
        .alias("actual")
    )
    bad = model.weekly_candidate(changed, "cohort")
    assert not bad["adopted"] and bad["variant"] == "cohort"


def test_playbook_learns_from_prior_board_state_and_turnover_without_missing_data_boosts():
    rows = []
    for day_index in range(30):
        day = date(2026, 10, 20) + timedelta(days=day_index)
        for item in range(180):
            active = item >= 90
            rows.append(
                {
                    "target": day,
                    "cohort": "sealed",
                    "streak": 1,
                    "market": "mixed",
                    "turnover_band": "active" if active else "light",
                    "prior_cohort": "opened" if active else "rising",
                    "actual": active and item % 4 < 2,
                }
            )
    examples = pl.DataFrame(rows)
    fitted = model.fit(examples, "playbook")
    supported = fitted.estimate("sealed", 1, "mixed", "active", "opened")
    missing = fitted.estimate("sealed", 1, "mixed", "unknown", "opened")
    assert supported[0] > missing[0] and "playbook" in supported[2] and "playbook" not in missing[2]
    decision = model.weekly_candidate(examples, "streak-shrunk")
    assert decision["candidate"] == "playbook" and decision["adopted"]


def test_market_breadth_and_prior_state_never_read_target_day():
    thursday, friday, monday = date(2026, 11, 26), date(2026, 11, 27), date(2026, 11, 30)
    names = [f"S{i}" for i in range(600)]
    first = bars(thursday, [(name, 10, 11, 100) for name in names]).with_columns(
        pl.lit(11).alias("raw_high")
    )
    second = bars(friday, [(name, 11, 11, 100) for name in names]).with_columns(
        pl.lit(12.5).alias("turnover_rate")
    )
    final = bars(monday, [(name, 12, 12, 100) for name in names])
    examples = model.examples(
        pl.concat([first, second, final], how="diagonal_relaxed"),
        {thursday: friday, friday: monday},
    )
    fr = examples.filter(pl.col("date") == friday).row(0, named=True)
    thu = examples.filter(pl.col("date") == thursday).row(0, named=True)
    assert (fr["market"], fr["prior_cohort"], fr["turnover_band"]) == ("strong", "opened", "active")
    assert (thu["market"], thu["prior_cohort"], thu["turnover_band"]) == (
        "weak",
        "unknown",
        "unknown",
    )
    assert fr["target"] == monday and fr["actual"] is True


def test_context_uses_exact_previous_session_and_dated_industry_membership():
    prior, day, target = date(2026, 11, 27), date(2026, 11, 30), date(2026, 12, 1)
    symbols = [f"S{i}" for i in range(550)]
    before = bars(prior, [(symbol, 10, 11, 100) for symbol in symbols]).with_columns(
        pl.Series("change_pct", [-0.04] * 12 + [-0.01] * 538)
    )
    today = bars(day, [(symbol, 10.8, 11, 100) for symbol in symbols]).with_columns(
        pl.Series("change_pct", [0.06] * 12 + [0.01] * 538),
        pl.lit(9.5).alias("raw_low"), pl.lit(11.0).alias("raw_high"), pl.lit(1.4).alias("vol_ratio_5d"),
    )
    following = bars(target, [(symbol, 11, 11, 100) for symbol in symbols]).with_columns(
        pl.lit(-0.9).alias("change_pct")
    )
    frame = pl.concat([before, today, following], how="diagonal_relaxed")
    industries = pl.DataFrame({"date": [day] * 12, "symbol": symbols[:12], "sector": ["示例行业"] * 12})
    example = model.examples(frame, {prior: day, day: target}, industries)
    stock = example.filter((pl.col("date") == day) & (pl.col("symbol") == symbols[0])).row(0, named=True)
    assert (stock["sentiment"], stock["rotation"], stock["strength"], stock["support"]) == (
        "warming", "rotating_in", "leading", "absorbing",
    )
    assert stock["advance_delta"] == 1 and stock["relative_gain"] == pytest.approx(0.05)
    assert stock["sector_delta"] == pytest.approx(0.08)
    assert "量价承接代理（观察）" in " ".join(model.reasons(stock, ("cohort",), 100))
    without_archive = model.examples(frame, {prior: day, day: target})
    assert without_archive["rotation"].unique().to_list() == ["unknown"]
    missing_prior = context.enrich(model.features(today), {day: prior}, industries)
    assert missing_prior["sentiment"].unique().to_list() == ["unknown"]
    assert missing_prior["rotation"].unique().to_list() == ["unknown"]


def test_context_learns_independently_and_rotation_needs_multiple_dates():
    rows = []
    for i in range(30):
        for j in range(160):
            strong = j < 80
            rows.append({
                "date": date(2026, 10, 1) + timedelta(days=i),
                "target": date(2026, 10, 2) + timedelta(days=i),
                "cohort": "sealed", "streak": 1, "actual": strong and j % 2 == 0,
                "strength": "leading" if strong else "lagging",
                "rotation": "firm" if strong else "soft",
            })
    frame = pl.DataFrame(rows)
    candidate = model.fit(frame, "context")
    lead = candidate.estimate("sealed", 1, strength="leading", rotation="firm")
    weak = candidate.estimate("sealed", 1, strength="lagging")
    assert lead[0] > weak[0]
    assert lead[2][-1] == "strength" and "rotation" not in lead[2]
    sector = model.fit(frame, "context-sector")
    assert "rotation" in sector.estimate("sealed", 1, rotation="firm")[2]
    brief = model.fit(frame.head(160 * 9), "context-sector")
    assert "rotation" not in brief.estimate("sealed", 1, rotation="firm")[2]
    weekly = model.weekly_candidate(frame, "cohort")
    assert weekly["adopted"] and weekly["candidate"] in {"context", "context-sector"}


def test_forecast_freezes_sector_members_and_never_backfills_old_dates(tmp_path, monkeypatch):
    first, later = date(2026, 11, 27), date(2026, 11, 30)
    sector = "电子"
    def industries(_repo, _kind):
        return pl.DataFrame({"_sym_up": ["600000.SH"], "industry": [f"{sector}-细分"]}), 1

    monkeypatch.setattr(runtime, "_load_concept_map_df", industries)
    repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    service = runtime.ForecastRuntime(repo, tmp_path)
    assert service._day_membership(later)["sector"].to_list() == ["电子"]
    sector = "医药"
    restored = runtime.ForecastRuntime(repo, tmp_path)
    assert restored._day_membership(later)["sector"].to_list() == ["电子"]
    assert restored._historical_memberships(first, first).is_empty()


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
    forecast.model = model.CohortModel(
        {"sealed": (200, 155), "other": (1000, 30)}, {}, 0.1, "cohort"
    )
    forecast.model_version = "cohort-v1/test"
    forecast._capture(today, start, end, at(start, 10), final=False)
    live = forecast.active_view({"C"}, at(start, 10, 1))
    assert live["state"] == "ready" and live["covered"] == 3
    assert live["threshold"] == 0.20 and live["rows"][0]["reasons"]
    assert [row["symbol"] for row in live["rows"]] == ["A", "B"]
    assert live["requested"][0]["symbol"] == "C" and live["requested"][0]["probability"] < 0.4
    forecast._capture(today, start, end, at(start, 15, 25), final=True)
    forecast.model = model.CohortModel(
        {"sealed": (200, 10), "other": (1000, 30)}, {}, 0.1, "cohort"
    )
    forecast._capture(today, start, end, at(start, 15, 30), final=True)
    forecast._settle(end, include_today=False)
    assert forecast.review(None)["rows"] == []
    forecast._settle(end, include_today=True)
    assert [(row["symbol"], row["outcome"]) for row in forecast.review(None)["rows"]] == [
        ("A", "hit"),
        ("C", "missed"),
        ("B", "false_positive"),
    ]
    restored = runtime.ForecastRuntime(repo, tmp_path)
    assert restored.active_view(set(), at(end, 12))["state"] == "stale"
    assert restored.review(end) == forecast.review(end)

    monkeypatch.setattr(app.state, "limit_forecast", restored, raising=False)
    monkeypatch.setattr("app.services.auth.is_configured", lambda: False)
    client = TestClient(app, client=("127.0.0.1", 5080))
    assert (
        client.get("/api/custom/limit-forecast/live?symbols=A").json()["requested"][0]["symbol"]
        == "A"
    )
    assert (
        client.get(f"/api/custom/limit-forecast/review?date={end}").json()["rows"][0]["outcome"]
        == "hit"
    )


def test_live_strict_twenty_threshold_and_exact_previous_session(tmp_path, monkeypatch):
    earlier, friday, monday = date(2026, 11, 26), date(2026, 11, 27), date(2026, 11, 30)
    monkeypatch.setattr(runtime, "_sessions", lambda _now: [earlier, friday, monday])
    rows = [
        {"symbol": "A", "name": "甲", "probability": 0.2},
        {"symbol": "B", "name": "乙", "probability": 0.2001},
    ]
    snapshot = runtime.Snapshot(
        at(friday, 16).isoformat(),
        str(friday),
        str(monday),
        "cohort-v2/playbook",
        2,
        2,
        tuple(rows),
        closed=True,
    )
    assert [row["symbol"] for row in snapshot.public(set(), state="ready")["rows"]] == ["B"]
    service = runtime.ForecastRuntime(None, tmp_path)
    with service._db() as db:
        db.execute(
            "INSERT INTO review VALUES (?, ?, ?)", (str(friday), str(earlier), runtime._pack([]))
        )
    absent = service.review(None, previous=True, now=at(monday, 10))
    assert (absent["state"], absent["date"], absent["feature_date"]) == (
        "unavailable",
        str(monday),
        str(friday),
    )
    assert absent["dates"] == [str(friday)] and absent["rows"] == []
    with service._db() as db:
        db.execute(
            "INSERT INTO close_forecast VALUES (?, ?, ?)",
            (
                str(monday),
                str(friday),
                runtime._pack({"ranked": rows, "threshold": model.THRESHOLD}),
            ),
        )
    pending = service.review(None, previous=True, now=at(monday, 10))
    assert pending["state"] == "pending" and pending["counts"]["pending"] == 1
    assert [(row["symbol"], row["outcome"]) for row in pending["rows"]] == [("B", "pending")]
    assert service.review(friday)["threshold"] == 0.40


@pytest.mark.parametrize(
    ("persisted_threshold", "expected_threshold"),
    [
        (None, model.LEGACY_THRESHOLD),
        (model.LEGACY_THRESHOLD, model.LEGACY_THRESHOLD),
        (model.THRESHOLD, model.THRESHOLD),
    ],
)
def test_restored_close_snapshot_keeps_its_persisted_threshold(
    tmp_path, persisted_threshold, expected_threshold
):
    day, target = date(2026, 11, 27), date(2026, 11, 30)
    service = runtime.ForecastRuntime(None, tmp_path)
    payload = {
        "as_of": at(day, 16).isoformat(),
        "feature_date": str(day),
        "target_date": str(target),
        "model_version": "cohort-v1/legacy",
        "covered": 1,
        "universe": 1,
        "ranked": [{"symbol": "A", "probability": 0.3}],
    }
    if persisted_threshold is not None:
        payload["threshold"] = persisted_threshold
    with service._db() as db:
        db.execute(
            "INSERT INTO close_forecast VALUES (?, ?, ?)",
            (str(target), str(day), runtime._pack(payload)),
        )

    restored = runtime.ForecastRuntime(None, tmp_path)
    live = restored.active_view(set(), at(day, 16))

    assert live["threshold"] == expected_threshold
    assert [row["symbol"] for row in live["rows"]] == (
        ["A"] if expected_threshold < 0.3 else []
    )


def test_live_job_moves_rank_when_new_market_quote_arrives(tmp_path, monkeypatch):
    day, target = date(2026, 11, 30), date(2026, 12, 1)
    now = at(day, 10)
    market = [("A", 11, 11, 200), ("B", 9, 11, 200)]
    monkeypatch.setattr(runtime, "cn_now", lambda: now)
    monkeypatch.setattr(runtime, "_sessions", lambda _: [day, target])

    def snapshot():
        return bars(day, market).with_columns(
            pl.lit(int(now.timestamp() * 1000)).alias("quote_ts")
        ), day

    repo = SimpleNamespace(
        get_enriched_latest=snapshot,
        get_name_map=lambda: {},
        get_instruments=lambda: bars(day, market),
    )
    service = runtime.ForecastRuntime(repo, tmp_path)
    service.model = model.CohortModel({"sealed": (200, 150), "other": (1000, 9)}, {}, 0.1, "cohort")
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


def test_post_close_restart_can_show_last_quote_without_freezing_it(tmp_path, monkeypatch):
    day, target = date(2026, 11, 30), date(2026, 12, 1)
    now = at(day, 15, 18)
    latest = bars(day, [("A", 11, 11, 200)]).with_columns(
        pl.lit(int(at(day, 14, 59).timestamp() * 1000)).alias("quote_ts")
    )
    monkeypatch.setattr(runtime, "cn_now", lambda: now)
    monkeypatch.setattr(runtime, "_sessions", lambda _: [day, target])
    repo = SimpleNamespace(
        get_enriched_latest=lambda: (latest, day),
        get_name_map=lambda: {},
        get_instruments=lambda: latest,
    )
    service = runtime.ForecastRuntime(repo, tmp_path)
    service.model = model.CohortModel({"sealed": (200, 150)}, {}, 0.1, "cohort")
    service.model_day = day
    service.run()
    live = service.active_view(set(), now)
    assert live["state"] == "stale" and live["snapshot_kind"] == "intraday"
    assert live["rows"][0]["reasons"] and live["as_of"] == at(day, 14, 59).isoformat()
    with service._db() as db:
        assert db.execute("SELECT count(*) FROM close_forecast").fetchone()[0] == 0


@pytest.mark.asyncio
async def test_ai_weekly_report_uses_only_aggregates_and_runs_once(tmp_path, monkeypatch):
    monday = date(2026, 11, 30)
    monkeypatch.setattr(runtime, "cn_now", lambda: at(monday, 18))
    monkeypatch.setattr(runtime.ai_provider, "ai_configured", lambda: True)
    generate = AsyncMock(return_value="样本需继续积累。")
    monkeypatch.setattr(runtime.ai_provider, "generate_ai_text", generate)
    service = runtime.ForecastRuntime(None, tmp_path)
    with service._db() as db:
        db.execute(
            "INSERT INTO weekly(week, metrics) VALUES (?, ?)",
            ("2026-11-23", runtime._pack({"variant": "cohort", "samples": 500})),
        )
        db.execute(
            "INSERT INTO review VALUES (?, ?, ?)",
            ("2026-11-26", "2026-11-25", runtime._pack([{"symbol": "PRIVATE", "outcome": "hit"}])),
        )
    await service.weekly_report()
    await service.weekly_report()
    generate.assert_awaited_once()
    assert "PRIVATE" not in str(generate.call_args)
    assert service.review(None)["weekly"]["report"] == "样本需继续积累。"
