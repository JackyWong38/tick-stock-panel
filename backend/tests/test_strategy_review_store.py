import sqlite3
from datetime import date

import pytest

from app.custom.strategy_review.store import ReviewStore


def test_activation_is_immutable_and_schema_is_versioned(tmp_path):
    store = ReviewStore(tmp_path, date(2026, 1, 2))
    reopened = ReviewStore(tmp_path, date(2026, 2, 3))

    assert reopened.activated_on == date(2026, 1, 2)
    assert reopened.observed_through() is None
    with sqlite3.connect(store.database) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 1
        assert db.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"


def test_run_retry_success_immutability_and_public_pick_projection(tmp_path):
    store = ReviewStore(tmp_path, date(2026, 1, 2))
    run_day = date(2026, 3, 5)
    pick = {
        "symbol": "600000.SH",
        "name": "浦发银行",
        "rules": ["突破"],
        "peak_price": 12.3,
        "pending_exit": False,
    }

    store.save_run(run_day, "alpha", "Alpha", "rev-1", [], error="temporary")
    assert store.run_status(run_day) == {"alpha": "error"}
    store.save_run(run_day, "alpha", "Alpha", "rev-1", [pick])
    stored = store.picks(None, None, None, 10, 0)
    assert stored["total"] == 1
    assert stored["items"][0]["status"] == "pending"
    assert stored["items"][0]["rules"] == ["突破"]
    assert "peak_price" not in stored["items"][0]
    assert store.active_before(date(2026, 3, 6))[0]["revision"] == "rev-1"

    store.save_run(run_day, "alpha", "Renamed", "rev-2", [{"symbol": "000001.SZ"}])
    assert store.run_status(run_day) == {"alpha": "ok"}
    assert store.picks(None, None, None, 10, 0)["items"][0]["symbol"] == "600000.SH"
    assert store.active_before(date(2026, 3, 6))[0]["revision"] == "rev-1"


def test_default_pick_order_remains_signal_date_then_id_desc(tmp_path):
    store = ReviewStore(tmp_path, date(2026, 1, 2))
    first_day = date(2026, 3, 5)
    second_day = date(2026, 3, 6)
    store.save_run(
        first_day,
        "alpha",
        "Alpha",
        "rev-1",
        [{"symbol": "FIRST"}, {"symbol": "SECOND"}],
    )
    store.save_run(second_day, "beta", "Beta", "rev-1", [{"symbol": "LATEST"}])

    items = store.picks(None, None, None, 10, 0)["items"]

    assert [(item["signal_date"], item["symbol"]) for item in items] == [
        (second_day.isoformat(), "LATEST"),
        (first_day.isoformat(), "SECOND"),
        (first_day.isoformat(), "FIRST"),
    ]


def test_pick_sort_is_applied_before_pagination(tmp_path):
    store = ReviewStore(tmp_path, date(2026, 1, 2))
    store.save_run(
        date(2026, 3, 5),
        "alpha",
        "Alpha",
        "rev-1",
        [
            {"symbol": "600000.SH", "return_pct": 0.2},
            {"symbol": "000001.SZ", "return_pct": -0.1},
            {"symbol": "300001.SZ", "return_pct": 0.05},
            {"symbol": "600001.SH", "return_pct": 0.4},
            {"symbol": "000002.SZ", "return_pct": 0.0},
        ],
    )

    page = store.picks(None, None, None, 2, 1, "return_pct", "asc")

    assert page["total"] == 5
    assert [item["symbol"] for item in page["items"]] == ["000002.SZ", "300001.SZ"]


@pytest.mark.parametrize(
    ("sort_dir", "expected_symbols"),
    [
        ("asc", ["600001.SH", "600000.SH", "000001.SZ"]),
        ("desc", ["600000.SH", "600001.SH", "000001.SZ"]),
    ],
)
def test_pick_sort_keeps_nulls_last_in_both_directions(tmp_path, sort_dir, expected_symbols):
    store = ReviewStore(tmp_path, date(2026, 1, 2))
    store.save_run(
        date(2026, 3, 5),
        "alpha",
        "Alpha",
        "rev-1",
        [
            {"symbol": "600000.SH", "return_pct": 0.1},
            {"symbol": "000001.SZ"},
            {"symbol": "600001.SH", "return_pct": -0.1},
        ],
    )

    result = store.picks(None, None, None, 10, 0, "return_pct", sort_dir)

    assert [item["symbol"] for item in result["items"]] == expected_symbols


def test_pick_sort_rejects_unlisted_fields_and_directions(tmp_path):
    store = ReviewStore(tmp_path, date(2026, 1, 2))

    with pytest.raises(ValueError, match="sort field"):
        store.picks(None, None, None, 10, 0, "payload_json")
    with pytest.raises(ValueError, match="sort direction"):
        store.picks(None, None, None, 10, 0, "signal_date", "sideways")


def test_save_day_compares_cursor_and_commits_states_observations_atomically(tmp_path):
    store = ReviewStore(tmp_path, date(2026, 1, 2))
    store.save_run(
        date(2026, 3, 5),
        "alpha",
        "Alpha",
        "rev-7",
        [{"symbol": "600000.SH", "peak_price": 10.5}],
    )
    pick = store.active_before(date(2026, 3, 6))[0]
    pick["status"] = "observing"
    pick["peak_price"] = 11.0

    assert not store.save_day(date(2026, 3, 6), [(pick, None)], expected_previous=date(2026, 3, 4))
    assert store.observed_through() is None
    with pytest.raises(ValueError, match="observation date must match"):
        store.save_day(
            date(2026, 3, 6),
            [(pick, {"date": date(2026, 3, 7), "event": "too early"})],
            expected_previous=None,
        )
    assert store.observed_through() is None
    assert store.active_before(date(2026, 3, 6))[0]["status"] == "pending"
    assert store.save_day(
        date(2026, 3, 6),
        [
            (
                pick,
                {
                    "open": 10.0,
                    "high": 11.2,
                    "low": 9.9,
                    "close": 11.0,
                    "return_pct": 0.1,
                    "stop_price": 9.0,
                    "target_price": 12.0,
                    "event": "observe",
                },
            )
        ],
        expected_previous=None,
    )
    assert store.observed_through() == date(2026, 3, 6)
    assert store.active_before(date(2026, 3, 7))[0]["peak_price"] == 11.0
    pick_id = store.picks(None, None, None, 10, 0)["items"][0]["id"]
    assert store.observations(pick_id) == [
        {
            "date": "2026-03-06",
            "open": 10.0,
            "high": 11.2,
            "low": 9.9,
            "close": 11.0,
            "return_pct": 0.1,
            "stop_price": 9.0,
            "target_price": 12.0,
            "event": "observe",
        }
    ]
    assert store.observations(999999) is None
    assert store.save_day(date(2026, 3, 7), [], expected_previous=date(2026, 3, 5)) is False
    assert store.observed_through() == date(2026, 3, 6)


def test_summaries_exclude_signal_gaps_from_settled_performance(tmp_path):
    store = ReviewStore(tmp_path, date(2026, 1, 2))
    day = date(2026, 3, 5)
    store.save_run(
        day,
        "alpha",
        "Alpha",
        "rev-1",
        [
            {"symbol": "A", "status": "closed", "return_pct": 0.1},
            {"symbol": "B", "status": "closed", "return_pct": -0.05},
            {"symbol": "C", "status": "closed", "return_pct": 0.0},
            {"symbol": "D", "status": "closed", "return_pct": 0.5, "signal_gap": True},
            {"symbol": "E", "status": "unfilled"},
        ],
    )

    summary = store.summaries()[0]
    assert summary["total"] == 5
    assert summary["closed"] == 4
    assert summary["unfilled"] == 1
    assert summary["incomplete"] == 1
    assert (summary["wins"], summary["losses"], summary["flat"]) == (1, 1, 1)
    assert summary["win_rate"] == pytest.approx(1 / 3)
    assert summary["avg_return"] == pytest.approx((0.1 - 0.05 + 0.0) / 3)


def test_observation_and_reconstructed_picks_remain_visible_but_exclude_trade_stats(tmp_path):
    store = ReviewStore(tmp_path, date(2026, 1, 2))
    day = date(2026, 3, 5)
    store.save_run(day, "alpha", "Alpha", "rev-1", [
        {"symbol": "TRADE", "status": "closed", "return_pct": .1},
        {"symbol": "OBS", "status": "closed", "return_pct": .4,
         "rules": {"observation_only": True, "observation_days": 5}},
        {"symbol": "OLD", "status": "closed", "return_pct": -.2,
         "rules": {"reconstructed": True}},
    ])
    summary = store.summaries()[0]
    assert summary["total"] == 3
    assert summary["observation_count"] == 1
    assert summary["reconstructed_count"] == 1
    assert summary["wins"] == 1 and summary["losses"] == 0
    assert summary["win_rate"] == 1
    assert summary["avg_return"] == pytest.approx(.1)
    assert store.run_pick_counts(day) == {"alpha": 3}
    visible = store.picks(None, None, None, 10, 0)["items"]
    assert {row["symbol"] for row in visible} == {"TRADE", "OBS", "OLD"}


def test_unknown_schema_fails_closed(tmp_path):
    database = tmp_path / "user_data/extensions/strategy_review/review.sqlite3"
    database.parent.mkdir(parents=True)
    with sqlite3.connect(database) as db:
        db.execute("PRAGMA user_version = 99")

    with pytest.raises(ValueError, match="unsupported strategy review schema"):
        ReviewStore(tmp_path, date(2026, 1, 2))
    with sqlite3.connect(database) as db:
        assert db.execute("PRAGMA journal_mode").fetchone()[0].lower() == "delete"
