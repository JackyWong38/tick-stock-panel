from __future__ import annotations

from datetime import date, datetime, time, timedelta

import polars as pl

from app.strategy.book_groups.price_action import GROUP_NAME, resources
from app.strategy.engine import StrategyEngine


def _trading_dates(count: int) -> list[date]:
    result = []
    day = date(2024, 1, 1)
    while len(result) < count:
        if day.weekday() < 5:
            result.append(day)
        day += timedelta(days=1)
    return result


def _synthetic_history(count: int = 180, *, include_limit_fields: bool = True) -> pl.DataFrame:
    dates = _trading_dates(count)
    rows = []
    for index, day in enumerate(dates):
        if index < count - 20:
            close = 50.0 + index * 0.1
        elif index < count - 1:
            close = 50.0 + (count - 21) * 0.1 + ((index % 3) - 1) * 0.05
        else:
            box_high = 50.0 + (count - 21) * 0.1 + 0.15
            close = box_high * 1.015
        open_ = close - 0.05
        high = close + (0.14 if index == count - 1 else 0.1)
        low = close - 0.1
        previous_close = (50.0 + (index - 1) * 0.1) if index > 0 else close
        row = {
            "symbol": "600000.SH",
            "date": day,
            "name": "浦发银行",
            "open": open_,
            "high": high,
            "low": low,
            "close": close,
            "volume": 2_000_000.0 if index == count - 1 else 1_000_000.0,
            "amount": 200_000_000.0,
            "total_shares": 1_000_000_000.0,
            "change_pct": (close / previous_close) - 1.0 if previous_close else 0.0,
        }
        if include_limit_fields:
            row.update({
                "raw_open": open_,
                "raw_high": high,
                "raw_low": low,
                "raw_close": close,
                "limit_up_price": close * 1.1,
                "limit_down_price": close * 0.9,
            })
        rows.append(row)
    return pl.DataFrame(rows)


def _load_pack(tmp_path):
    pack = resources()
    for filename, source in pack.items():
        (tmp_path / filename).write_text(source, encoding="utf-8")
    loaded = {}
    for filename in pack:
        if filename.startswith("_"):
            continue
        strategy = StrategyEngine._load_file(tmp_path / filename)
        loaded[strategy.meta["id"]] = strategy
    return loaded


def test_resources_are_loadable_and_s2_candidate_has_observation_risk_fields(tmp_path):
    pack = resources()
    strategy_files = [name for name in pack if name.startswith("book_price_action_")]
    assert GROUP_NAME == "价格行为选股体系"
    assert len(strategy_files) == 11
    assert "_book_price_action_rules.py" in pack

    loaded = _load_pack(tmp_path)
    assert len(loaded) == 11
    s2 = loaded["book_price_action_s02_box_breakout"]
    result = s2.filter_history_fn(_synthetic_history(), {})

    assert result["symbol"].to_list() == ["600000.SH"]
    assert result["pa_pattern"].to_list() == ["S2"]
    assert result["pa_entry_trigger"].item() > result["pa_invalidation_price"].item()
    assert result["pa_risk_ratio"].item() > 0
    assert result["pa_candidate_status"].item().startswith("盘后形态候选")
    assert "公司事件" in result["pa_manual_checks"].item()
    assert result["pa_limit_check"].item().startswith("已按原始价核验")


def test_s1_and_s11_fail_closed_on_insufficient_history_and_s11_requires_intraday(tmp_path):
    loaded = _load_pack(tmp_path)
    short = _synthetic_history(110)
    assert loaded["book_price_action_s01_trend"].filter_history_fn(short, {}).is_empty()
    assert loaded["book_price_action_s11_multitimeframe"].filter_history_fn(short, {}).is_empty()

    s1 = loaded["book_price_action_s01_trend"].filter_history_fn(_synthetic_history(), {})
    assert s1.tail(1)["pa_candidate_status"].item().startswith("趋势观察池")

    signal_history = _synthetic_history(420)
    rows = signal_history.to_dicts()
    signal = rows[-1]
    target_date = signal["date"] + timedelta(days=1)
    while target_date.weekday() >= 5:
        target_date += timedelta(days=1)
    target_close = signal["high"] + 0.05
    target = {
        **signal,
        "date": target_date,
        "open": target_close - 0.05,
        "high": target_close + 0.10,
        "low": target_close - 0.10,
        "close": target_close,
        "raw_open": target_close - 0.05,
        "raw_high": target_close + 0.10,
        "raw_low": target_close - 0.10,
        "raw_close": target_close,
        "limit_up_price": target_close * 1.1,
        "limit_down_price": target_close * 0.9,
        "change_pct": 0.01,
        "bpa_s11_60m_close": target_close,
        "bpa_s11_60m_datetime": datetime.combine(target_date, time(10, 30)),
        "bpa_s11_60m_as_of": datetime.combine(target_date, time(10, 30)),
        "bpa_s11_60m_minute_count": 60,
        "bpa_s11_60m_complete": True,
    }
    history = pl.concat([pl.DataFrame(rows), pl.DataFrame([target])], how="diagonal_relaxed")
    s11 = loaded["book_price_action_s11_multitimeframe"]

    assert s11.filter_history_fn(signal_history, {}).is_empty()
    result = s11.filter_history_fn(history, {})
    assert result["pa_pattern"].to_list() == ["S11"]
    assert result["date"].to_list() == [target_date]
    assert result["pa_daily_pattern"].to_list() == ["S2"]
    assert result["pa_entry_trigger"].item() == signal["high"]
    assert result["pa_s11_60m_datetime"].item() == datetime.combine(target_date, time(10, 30))
    assert "完整60分钟收盘突破" in result["pa_candidate_status"].item()


def test_s11_requires_a_complete_hourly_breakout_at_or_before_as_of(tmp_path):
    loaded = _load_pack(tmp_path)
    rows = _synthetic_history(420).to_dicts()
    signal = rows[-1]
    target_date = signal["date"] + timedelta(days=1)
    while target_date.weekday() >= 5:
        target_date += timedelta(days=1)
    target_close = signal["high"] + 0.05
    target = {
        **signal,
        "date": target_date,
        "open": target_close - 0.05,
        "high": target_close + 0.10,
        "low": target_close - 0.10,
        "close": target_close,
        "raw_open": target_close - 0.05,
        "raw_high": target_close + 0.10,
        "raw_low": target_close - 0.10,
        "raw_close": target_close,
        "limit_up_price": target_close * 1.1,
        "limit_down_price": target_close * 0.9,
        "change_pct": 0.01,
        "bpa_s11_60m_close": target_close,
        "bpa_s11_60m_datetime": datetime.combine(target_date, time(10, 30)),
        "bpa_s11_60m_as_of": datetime.combine(target_date, time(10, 29)),
        "bpa_s11_60m_minute_count": 60,
        "bpa_s11_60m_complete": True,
    }
    history = pl.concat([pl.DataFrame(rows), pl.DataFrame([target])], how="diagonal_relaxed")
    s11 = loaded["book_price_action_s11_multitimeframe"]

    assert s11.filter_history_fn(history, {}).is_empty()
    assert s11.filter_history_fn(
        history.with_columns(pl.lit(False).alias("bpa_s11_60m_complete")), {},
    ).is_empty()
    assert s11.filter_history_fn(
        history.with_columns((pl.col("bpa_s11_60m_close") - 1.0).alias("bpa_s11_60m_close")), {},
    ).is_empty()


def test_s2_degrades_explicitly_when_raw_limit_fields_are_unavailable(tmp_path):
    loaded = _load_pack(tmp_path)
    history = _synthetic_history(include_limit_fields=False)
    result = loaded["book_price_action_s02_box_breakout"].filter_history_fn(history, {})

    assert result["symbol"].to_list() == ["600000.SH"]
    assert "人工核对一字板" in result["pa_limit_check"].item()


def test_s2_excludes_one_word_limit_up_and_fails_closed_without_daily_change(tmp_path):
    s2 = _load_pack(tmp_path)["book_price_action_s02_box_breakout"]
    rows = _synthetic_history().to_dicts()
    last = rows[-1]
    for column in ("open", "high", "low", "raw_open", "raw_high", "raw_low", "raw_close"):
        last[column] = last["close"]
    last["limit_up_price"] = last["close"]
    locked = pl.DataFrame(rows)

    assert s2.filter_history_fn(locked, {}).is_empty()
    assert s2.filter_history_fn(_synthetic_history().drop("change_pct"), {}).is_empty()


def test_all_daily_pattern_filters_run_on_one_synthetic_history(tmp_path):
    loaded = _load_pack(tmp_path)
    history = _synthetic_history(420)

    for strategy in loaded.values():
        result = strategy.filter_history_fn(history, {})
        assert isinstance(result, pl.DataFrame), strategy.meta["id"]
