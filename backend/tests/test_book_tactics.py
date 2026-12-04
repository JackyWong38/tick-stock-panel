from __future__ import annotations

from datetime import date, datetime, time, timedelta

import polars as pl
import pytest

from app.backtest.matrix import build_market_data_matrix
from app.services.resource_bundle import apply_resources, inspect_resources
from app.strategy.book_tactics import GROUP_NAME, STRATEGIES
from app.strategy.book_tactics import install as installer
from app.strategy.book_tactics.matrix import KeypointBuyMatrixStrategy
from app.strategy.book_tactics.minute import filter_opening_gap_30m, filter_tail_breakout
from app.strategy.engine import StrategyDataContext, StrategyEngine


def _daily_matrix(highs: list[float], *, current_open: float | None = None) -> pl.DataFrame:
    start = date(2026, 1, 5)
    closes = [value - 0.1 for value in highs]
    opens = [value - 0.1 for value in highs]
    if current_open is not None:
        opens[-1] = current_open
    return pl.DataFrame(
        {
            "symbol": ["600000.SH"] * len(highs),
            "date": [start + timedelta(days=i) for i in range(len(highs))],
            "open": opens,
            "high": highs,
            "low": [value - 0.3 for value in highs],
            "close": closes,
            "volume": [100_000.0] * len(highs),
        }
    )


def _c1_market(*, trigger: bool = True, gap_up: bool = False):
    highs = [9.50 + i * 0.01 for i in range(16)]
    highs += [10.80, 10.60, 10.40, 10.20, 10.23 if trigger else 10.20]
    open_today = 10.30 if gap_up else 10.10
    panel = _daily_matrix(highs, current_open=open_today)
    return build_market_data_matrix(panel), len(highs) - 1


def _daily_reference(day: date, previous_close: float = 100.0) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "symbol": ["600000.SH", "600000.SH"],
            # Deliberately skip natural days like a weekend or market holiday.
            "date": [day - timedelta(days=3), day],
            "close": [previous_close, 999.0],
            "raw_close": [previous_close, 999.0],
        }
    )


def _minute_frame(rows: list[tuple[datetime, float, float, float, float]]) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "symbol": ["600000.SH"] * len(rows),
            "datetime": [row[0] for row in rows],
            "open": [row[1] for row in rows],
            "high": [row[2] for row in rows],
            "low": [row[3] for row in rows],
            "close": [row[4] for row in rows],
            "volume": [1000.0] * len(rows),
            "amount": [100_000.0] * len(rows),
        }
    )


def _opening_rows(day: date, *, opening: float = 104.0):
    start = datetime.combine(day, time(9, 31))
    rows = []
    for offset in range(30):
        bar_time = start + timedelta(minutes=offset)
        rows.append((bar_time, opening, opening + 0.20, opening - 0.10, opening + 0.10))
    return rows


def _minute_for_slot(day: date, slot: int) -> datetime:
    minute_of_day = 9 * 60 + 30 + slot if slot <= 120 else 11 * 60 + slot
    return datetime.combine(day, time()) + timedelta(minutes=minute_of_day)


def _tail_session_rows(day: date, *, include_trigger: bool = True):
    rows = [(_minute_for_slot(day, 1), 10.0, 10.01, 10.0, 10.01)]
    for slot in range(105, 195):
        rows.append((_minute_for_slot(day, slot), 10.01, 10.02, 10.0, 10.01))
    if include_trigger:
        rows.append((_minute_for_slot(day, 195), 10.02, 10.04, 10.01, 10.04))
    return rows


def test_c1_keypoint_requires_recent_advance_three_lower_highs_and_cross():
    market, today = _c1_market()
    result = KeypointBuyMatrixStrategy().compute_signals(market, {})
    assert result.entry[today, 0] == 1
    assert result.entry_signal_ids == ("signal_book_tactics_c1_keypoint",)

    no_cross, no_cross_today = _c1_market(trigger=False)
    assert KeypointBuyMatrixStrategy().compute_signals(no_cross, {}).entry[no_cross_today, 0] == 0

    gap_up, gap_today = _c1_market(gap_up=True)
    assert KeypointBuyMatrixStrategy().compute_signals(gap_up, {}).entry[gap_today, 0] == 0

    highs = [9.50 + i * 0.01 for i in range(16)] + [10.80, 10.60, 10.40, 10.20, 10.23]
    panel = _daily_matrix(highs)
    closes = panel["close"].to_list()
    closes[19] = 10.40  # Highs still step down, but the third pullback close does not.
    panel = panel.with_columns(pl.Series("close", closes))
    close_rebound = KeypointBuyMatrixStrategy().compute_signals(
        build_market_data_matrix(panel), {}
    )
    assert close_rebound.entry[-1, 0] == 0


def test_c2_requires_complete_opening_range_gap_and_later_break():
    day = date(2026, 4, 9)
    rows = _opening_rows(day)
    rows.append((datetime.combine(day, time(10, 1)), 104.2, 104.31, 104.1, 104.2))
    frame = _minute_frame(rows)
    result = filter_opening_gap_30m(frame, {}, daily=_daily_reference(day))
    assert result["symbol"].to_list() == ["600000.SH"]
    assert result["last_datetime"].item() == datetime.combine(day, time(10, 1))
    assert result["opening_gap_pct"].item() == pytest.approx(4.0)
    assert result["trigger_price"].item() == pytest.approx(104.3042)
    assert result["protection_price"].item() == pytest.approx(103.7961)
    assert result["gap_retrace_pct"].item() == pytest.approx(2.5)
    projected = frame.with_columns(pl.col(["open", "high", "low", "close"]) * 0.8)
    adjusted_daily = _daily_reference(day).with_columns(pl.col("close") * 0.8)
    adjusted = filter_opening_gap_30m(projected, {}, daily=adjusted_daily)
    assert adjusted["opening_gap_pct"].item() == pytest.approx(4.0)
    assert adjusted["trigger_price"].item() == pytest.approx(104.3042 * 0.8)

    trap_rows = _opening_rows(day)
    trap_rows[14] = (
        trap_rows[14][0],
        trap_rows[14][1],
        trap_rows[14][2],
        101.6,
        trap_rows[14][4],
    )
    trap_rows.append(rows[-1])
    assert filter_opening_gap_30m(
        _minute_frame(trap_rows), {}, daily=_daily_reference(day)
    ).is_empty()

    missing_opening_bar = _minute_frame([*rows[:14], *rows[15:]])
    assert filter_opening_gap_30m(
        missing_opening_bar, {}, daily=_daily_reference(day)
    ).is_empty()
    assert filter_opening_gap_30m(frame, {}, daily=_daily_reference(day, 101.0)).is_empty()
    assert filter_opening_gap_30m(frame, {}, daily=None).is_empty()


def test_c3_uses_90_contiguous_trading_minutes_and_only_signals_after_1415():
    day = date(2026, 4, 9)
    frame = _minute_frame(_tail_session_rows(day))
    result = filter_tail_breakout(frame, {}, daily=_daily_reference(day, 10.0))
    assert result["symbol"].to_list() == ["600000.SH"]
    assert result["last_datetime"].item() == datetime.combine(day, time(14, 15))
    assert result["range_pct"].item() == pytest.approx(0.2)
    assert result["protection_price"].item() == pytest.approx(9.99)

    before_window = _minute_frame(_tail_session_rows(day, include_trigger=False))
    assert filter_tail_breakout(
        before_window, {}, daily=_daily_reference(day, 10.0)
    ).is_empty()

    early_rows = [(_minute_for_slot(day, 1), 10.0, 10.01, 10.0, 10.01)]
    early_rows.extend(
        (_minute_for_slot(day, slot), 10.01, 10.02, 10.0, 10.01)
        for slot in range(104, 194)
    )
    early_rows.append((_minute_for_slot(day, 194), 10.02, 10.04, 10.01, 10.04))
    assert filter_tail_breakout(
        _minute_frame(early_rows), {}, daily=_daily_reference(day, 10.0)
    ).is_empty()

    rows_with_missing_minute = _tail_session_rows(day)
    rows_with_missing_minute = [row for row in rows_with_missing_minute if row[0] != _minute_for_slot(day, 105)]
    assert filter_tail_breakout(
        _minute_frame(rows_with_missing_minute), {}, daily=_daily_reference(day, 10.0)
    ).is_empty()


def test_c3_excludes_wide_or_nonpositive_sessions_and_does_not_use_future_bars():
    day = date(2026, 4, 9)
    wide_rows = _tail_session_rows(day)
    wide_rows[20] = (wide_rows[20][0], 9.8, 10.02, 9.8, 9.9)
    assert filter_tail_breakout(
        _minute_frame(wide_rows), {}, daily=_daily_reference(day, 10.0)
    ).is_empty()

    assert filter_tail_breakout(
        _minute_frame(_tail_session_rows(day)), {}, daily=_daily_reference(day, 10.1)
    ).is_empty()

    rows = _tail_session_rows(day)
    rows.append((_minute_for_slot(day, 196), 10.03, 12.0, 10.02, 11.9))
    result = filter_tail_breakout(
        _minute_frame(rows), {}, daily=_daily_reference(day, 10.0)
    )
    assert result["last_datetime"].item() == datetime.combine(day, time(14, 15))
    assert result["trigger_price"].item() == pytest.approx(10.03002)


def test_strategy_pack_inspects_installs_and_reloads_without_overwrite(tmp_path, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "data_dir", tmp_path)
    pack = installer.build_pack()
    uploads = [("book-tactics.zip", pack)]
    preview = inspect_resources(uploads)
    assert all(not entry["issues"] for entry in preview["entries"])
    assert {
        entry["id"] for entry in preview["entries"] if entry["kind"] == "strategy"
    } == {spec.id for spec in STRATEGIES}

    engine = StrategyEngine([tmp_path / "strategies" / "custom"])
    applied = apply_resources(
        uploads,
        engine=engine,
        selected=[f"strategy:{spec.id}" for spec in STRATEGIES],
        overwrite=[],
        revision=preview["revision"],
    )
    assert applied["counts"]["strategy"] == len(STRATEGIES)
    assert not engine.load_errors()
    assert engine.get(STRATEGIES[0].id).execution_backend == "matrix_native"
    assert engine.get(STRATEGIES[1].id).execution_backend == "minute_filter"
    assert engine.get(STRATEGIES[2].id).meta["daily_history_bars"] == 2
    assert all(engine.get(spec.id).stop_loss is None for spec in STRATEGIES)
    assert {
        param["id"]: param["default"]
        for param in engine.get(STRATEGIES[1].id).meta["params"]
    }["max_gap_retrace_pct"] == 60.0
    day = date(2026, 4, 9)
    rows = _opening_rows(day)
    rows.append((datetime.combine(day, time(10, 1)), 104.2, 104.31, 104.1, 104.2))
    result = engine.run(
        STRATEGIES[1].id,
        StrategyDataContext(
            asset_type="stock",
            timeframe="1m",
            as_of=day,
            current=pl.DataFrame(
                {
                    "symbol": ["600000.SH"],
                    "date": [day],
                    "name": ["浦发银行"],
                    "amount": [100_000_000.0],
                }
            ),
            history=_minute_frame(rows),
            daily_history=_daily_reference(day),
        ),
    )
    assert result.total == 1

    repeat = inspect_resources(uploads)
    second = apply_resources(
        uploads,
        engine=engine,
        selected=[f"strategy:{spec.id}" for spec in STRATEGIES],
        overwrite=[],
        revision=repeat["revision"],
    )
    assert second["imported"] == 0


def test_installer_preflight_preserves_group_archive_and_pool(monkeypatch, tmp_path):
    from app.config import settings

    monkeypatch.setattr(settings, "data_dir", tmp_path)
    state = {
        "groups": [
            {"id": "book-group", "name": GROUP_NAME},
            {"id": "user-group", "name": "我的分组"},
        ],
        "pool": ["existing_strategy"],
        "meta": {
            STRATEGIES[0].id: {"group": "user-group", "archived": False},
            STRATEGIES[1].id: {"group": None, "archived": True},
        },
    }
    calls = []

    class FakeClient:
        def __init__(self, *_args, **_kwargs):
            pass

        def call(self, path, **kwargs):
            calls.append(path)
            if path == installer.POOL_PATH:
                return state
            if path == f"{installer.RESOURCE_PATH}/inspect":
                return inspect_resources([("book-tactics.zip", installer.build_pack())])
            raise AssertionError(f"preflight must be read-only: {path}")

    monkeypatch.setattr(installer, "LocalTspClient", FakeClient)
    result = installer.preflight("http://127.0.0.1:3018")
    assert result["safe"] is True
    assert result["group_assignments"][STRATEGIES[0].id] == "保留已有分组"
    assert result["group_assignments"][STRATEGIES[1].id] == "保留归档"
    assert result["pool_will_change"] is False
    assert calls == [installer.POOL_PATH, f"{installer.RESOURCE_PATH}/inspect"]


def test_installer_assigns_only_ungrouped_unarchived_and_never_adds_to_pool(
    monkeypatch, tmp_path
):
    from app.config import settings

    monkeypatch.setattr(settings, "data_dir", tmp_path)
    state = {
        "groups": [
            {"id": "book-group", "name": GROUP_NAME},
            {"id": "user-group", "name": "我的分组"},
        ],
        "pool": ["existing_strategy"],
        "meta": {
            STRATEGIES[0].id: {"group": "user-group", "archived": False},
            STRATEGIES[1].id: {"group": None, "archived": True},
        },
    }
    calls = []

    class FakeClient:
        def __init__(self, *_args, **_kwargs):
            pass

        def call(self, path, **kwargs):
            calls.append((path, kwargs))
            if path == installer.POOL_PATH:
                return state
            if path == f"{installer.RESOURCE_PATH}/inspect":
                return inspect_resources([("book-tactics.zip", installer.build_pack())])
            if path == f"{installer.RESOURCE_PATH}/apply":
                return {"imported": len(STRATEGIES)}
            if path == f"{installer.POOL_PATH}/strategies/{STRATEGIES[2].id}/group":
                state["meta"][STRATEGIES[2].id] = {
                    "group": "book-group",
                    "archived": False,
                }
                return state
            raise AssertionError(f"unexpected API call: {path}")

    monkeypatch.setattr(installer, "LocalTspClient", FakeClient)
    result = installer.install("http://127.0.0.1:3018")
    assert result["assigned"] == [STRATEGIES[2].id]
    assert set(result["preserved"]) == {STRATEGIES[0].id, STRATEGIES[1].id}
    assert result["pool_changed"] is False
    assert result["auto_trading"] is False
    assert state["pool"] == ["existing_strategy"]


def test_installer_refuses_different_existing_id_content(monkeypatch, tmp_path):
    from app.config import settings

    monkeypatch.setattr(settings, "data_dir", tmp_path)
    class FakeClient:
        def __init__(self, *_args, **_kwargs):
            pass

        def call(self, path, **kwargs):
            if path == installer.POOL_PATH:
                return {"groups": [], "pool": [], "meta": {}}
            if path == f"{installer.RESOURCE_PATH}/inspect":
                result = inspect_resources([("book-tactics.zip", installer.build_pack())])
                next(entry for entry in result["entries"] if entry["id"] == STRATEGIES[0].id)["action"] = "conflict"
                return result
            raise AssertionError(f"conflicts must stop before writes: {path}")

    monkeypatch.setattr(installer, "LocalTspClient", FakeClient)
    with pytest.raises(RuntimeError, match="拒绝覆盖"):
        installer.install("http://127.0.0.1:3018")
