from datetime import date, timedelta
from types import SimpleNamespace

import polars as pl

from app.services import market_mainline
from app.strategy import wj02_04_inputs


def _input_frames():
    dates = [
        date(2026, 9, 1) + timedelta(days=index)
        for index in range(100)
        if (date(2026, 9, 1) + timedelta(days=index)).weekday() < 5
    ][-61:]
    symbol = "600001.SH"
    history = pl.DataFrame({
        "symbol": [symbol] * len(dates),
        "date": dates,
        "close": [20.0] * (len(dates) - 1) + [18.0],
        "low": [19.5] * (len(dates) - 1) + [8.99],
        "raw_close": [10.0] * (len(dates) - 1) + [9.0],
        "raw_high": [10.1] * (len(dates) - 1) + [10.2],
        "raw_low": [9.9] * (len(dates) - 1) + [8.99],
        "amount": [1.2e9] * len(dates),
        "turnover_rate": [20.0] * len(dates),
        "consecutive_limit_ups": [0.0] * (len(dates) - 1) + [1.0],
        "change_pct": [0.0] * (len(dates) - 1) + [-0.07],
    })
    current = history.filter(pl.col("date") == dates[-1])
    instruments = pl.DataFrame({
        "symbol": [symbol], "name": ["示例股份"], "float_shares": [3e8],
    })
    return current, history, instruments, dates[-1]


def test_wj02_wj04_attach_uses_adjusted_prior_close_and_fail_closed_fields(monkeypatch, tmp_path):
    current, history, instruments, as_of = _input_frames()
    repo = SimpleNamespace(
        store=SimpleNamespace(data_dir=tmp_path),
        get_instruments=lambda: instruments,
    )
    monkeypatch.setattr(wj02_04_inputs, "_local_lhb", lambda *_args: {})
    monkeypatch.setattr(market_mainline, "load_mainline_history", lambda _root, kind: (
        pl.DataFrame({"date": [as_of], "leader_symbol": ["600001.SH"]})
        if kind == "industry" else pl.DataFrame()
    ))
    current, history, notes = wj02_04_inputs.attach_wj02_04_features(
        repo, current, history, as_of,
        {"book_sentiment_wj02_panic_reversal", "book_sentiment_wj04_fold_reversal"},
    )
    assert notes
    row = current.row(0, named=True)
    assert row["wj02_data_ready"] == 1
    assert row["wj04_data_ready"] == 1
    # Previous raw 10, adjusted close 20, current raw 9 and adjusted close 18
    # preserve a 10.00 reference for exchange limits on the ex-rights day.
    assert row["wj02_limit_touch"] == 1
    assert row["wj02_close_at_limit_down"] == 1
    assert row["wj04_touched_limit_up"] == 0
    assert row["wj02_panic_event"] == 1
    assert row["wj02_was_theme_leader_20d"] == 1
    assert abs(row["wj02_panic_low"] - 8.99) < 1e-5
    assert "wj02_data_ready" in history.columns
    assert "wj04_reverse_count_60d" in history.columns


def test_wj02_wj04_short_history_never_marks_data_ready(monkeypatch, tmp_path):
    current, history, instruments, as_of = _input_frames()
    recent = history["date"].unique().sort().to_list()[-30:]
    history = history.filter(pl.col("date").is_in(recent))
    repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path), get_instruments=lambda: instruments)
    monkeypatch.setattr(wj02_04_inputs, "_local_lhb", lambda *_args: {})
    current, _, _ = wj02_04_inputs.attach_wj02_04_features(
        repo, current, history, as_of, {"book_sentiment_wj02_panic_reversal"},
    )
    assert current["wj02_data_ready"].item() == 0
