from datetime import date, timedelta
from types import SimpleNamespace

import polars as pl

from app.backtest.matrix import build_market_data_matrix
from app.strategy import wj03_inputs
from app.strategy.wj03_rules import WJ03IpoEffect


def _inputs(*, listing_days: int = 6, count: int = 6):
    end = date(2026, 12, 16)
    days = [end - timedelta(days=offset) for offset in range(listing_days - 1, -1, -1)]
    symbols = [f"{index:06d}.SZ" for index in range(1, count + 1)]
    prices = [10.0, 10.5, 11.0, 11.2, 11.5, 12.0]
    history_rows = []
    current_rows = []
    for index, symbol in enumerate(symbols):
        for day_index, day in enumerate(days):
            price = prices[min(day_index, 5)] if index == 0 else (12.0 if day == end and index < 5 else 10.0)
            history_rows.append({"symbol": symbol, "date": day, "close": price})
            if day == end:
                current_rows.append({
                    "symbol": symbol, "date": day, "name": "测试科技" if index == 0 else f"样本{index}",
                    "close": price, "change_pct": 0.10 if index < 5 else 0.0,
                })
    current = pl.DataFrame(current_rows)
    history = pl.DataFrame(history_rows)
    names = [
        {"symbol": symbol, "listing_date": days[0], "name": "测试科技" if i == 0 else f"样本{i}"}
        for i, symbol in enumerate(symbols)
    ]
    repo = SimpleNamespace(
        get_instruments=lambda: pl.DataFrame(names),
    )
    members = {
        symbol: ({"芯片"} if index == 0 else {"家电"})
        for index, symbol in enumerate(symbols)
    }
    return repo, current, history, end, members


def test_wj03_computes_market_heat_and_listing_metrics_without_overwriting_shared_age(monkeypatch):
    repo, current, history, day, members = _inputs()
    monkeypatch.setattr(wj03_inputs, "_members", lambda _repo, _kind: members)
    joined_current, joined_history, notes = wj03_inputs.attach_wj03_features(repo, current, history, day)

    row = joined_current.filter(pl.col("symbol") == "000001.SZ").row(0, named=True)
    assert row["wj03_data_ready"] == 1
    assert row["wj03_listed_days"] == 6
    assert row["wj03_tech_tag"] == 1
    assert row["wj03_tech_grade"] == 1
    assert row["wj03_high_close_since_listing"] == 12.0
    # Five of six cohort stocks rose and four reached +9% on the final session.
    assert row["wj03_ipo_heat_score"] > 50
    assert row["wj03_ipo_heat_ok"] == 1
    assert "wj_listed_days" not in joined_current.columns
    assert joined_history.filter(pl.col("date") == day)["wj03_ipo_heat_score"].is_not_null().all()
    assert any("关键词代理" in note for note in notes)


def test_wj03_has_no_cohort_heat_when_all_stocks_exceed_the_listing_band(monkeypatch):
    repo, current, history, day, members = _inputs(listing_days=61, count=3)
    monkeypatch.setattr(wj03_inputs, "_members", lambda _repo, _kind: members)
    joined, _, notes = wj03_inputs.attach_wj03_features(repo, current, history, day)
    assert "wj03_ipo_heat_score" not in joined.columns
    assert any("股票样本缺失" in note for note in notes)


def test_wj03_missing_history_fails_closed():
    repo, current, _, day, _ = _inputs()
    result_current, result_history, notes = wj03_inputs.attach_wj03_features(repo, current, None, day)
    assert result_current is current
    assert result_history is None
    assert notes


def test_wj03_checks_heat_value_even_when_readiness_flag_is_true():
    old, current = date(2026, 12, 15), date(2026, 12, 16)
    frame = pl.DataFrame({
        "symbol": ["600000.SH"] * 2, "date": [old, current], "open": [10.0, 10.2],
        "high": [10.0, 11.0], "low": [9.9, 10.2], "close": [10.0, 10.8],
        "volume": [100, 200], "amount": [1e9, 1.5e9], "turnover_rate": [14.0, 25.0],
        "raw_high": [10.0, 11.0], "raw_low": [9.9, 10.2],
        "wj03_data_ready": [0.0, 1.0], "wj03_listed_days": [7.0, 8.0],
        "wj03_tech_grade": [1.0, 1.0], "wj03_float_cap": [2e9, 2e9],
        "wj03_ipo_heat_score": [40.0, 40.0], "wj03_ipo_heat_ok": [1.0, 1.0],
        "wj03_high_close_since_listing": [10.0, 10.8],
    })
    strategy = WJ03IpoEffect()
    fields = strategy.required_fields()
    assert strategy.compute_signals(build_market_data_matrix(frame, field_columns=fields), {}).entry.sum() == 0
    frame = frame.with_columns(pl.lit(65.0).alias("wj03_ipo_heat_score"))
    signals = strategy.compute_signals(build_market_data_matrix(frame, field_columns=fields), {})
    assert signals.entry.flatten().tolist() == [0, 1]
    assert abs(signals.score[-1, 0] - 80.45) < 0.01
