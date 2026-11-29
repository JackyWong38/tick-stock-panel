import sqlite3
from datetime import date, datetime
from types import SimpleNamespace

import polars as pl
from app.market_time import CN_TZ
from app.services.market_events import (
    _collect_outcomes,
    add_manual,
    browse,
    classify,
    probabilities,
)
from app.services.market_position import position_signal


def test_event_direction_and_outcome_cutoff():
    assert classify("某公司:股东减持股份计划的预披露公告") == ("negative", "股东减持计划")
    assert classify("某公司:股东拟减持股份的预披露公告") == ("negative", "股东减持计划")
    assert classify("某公司:关于回购公司股份方案的公告") == ("positive", "股份回购方案")
    assert classify("某公司:关于回购公司股份方案完成的公告") == ("neutral", "")
    history = {"股份回购方案": (
        [(date(2026, 11, 26), 1)] * 12
        + [(date(2026, 11, 26), -1)] * 18
        + [(date(2026, 11, 27), 1)] * 60
    )}
    assert probabilities(history, "股份回购方案", date(2026, 11, 26)) == {"sample_size": 0, "rates": None}
    assert probabilities(history, "股份回购方案", date(2026, 11, 27)) == {
        "sample_size": 30, "rates": {"up": 0.4, "down": 0.6, "flat": 0.0},
    }


def test_position_signal_checks_market_freshness_and_direction():
    now = datetime(2026, 11, 27, 10, tzinfo=CN_TZ)
    market = {
        "as_of": "2026-11-27",
        "quote_status": {"mode": "full_market", "running": True, "is_trading_hours": True, "quote_age_ms": 10_000},
        "breadth": {"total": 5000, "up": 3300, "down": 1500, "median_pct": 0.008},
        "trend": {"above_ma20_pct": 62},
    }
    assert position_signal(market, now)["range"] == [55, 75]
    market["quote_status"]["quote_age_ms"] = 125_000
    assert position_signal(market, now)["range"] is None
    market["breadth"] = {"total": 5000, "up": 1400, "down": 3400, "median_pct": -0.009}
    market["trend"]["above_ma20_pct"] = 35
    past = position_signal(market, now, historical=True)
    assert past["source"] == "historical"
    assert past["range"] == [15, 30]


def test_outcomes_read_raw_prices_and_skip_missing_next_session(tmp_path):
    for day in (24, 25, 26):
        partition = tmp_path / "kline_daily" / f"date=2026-11-{day}"
        partition.mkdir(parents=True)
        (partition / "part.parquet").touch()
    for item_id in ("one", "duplicate"):
        add_manual(tmp_path, (
            item_id, "000001.SZ", "", "股东会议通知", "2026-11-24T18:00:00", "notice",
            "neutral", "股东大会通知", "",
        ))
    add_manual(tmp_path, (
        "missing", "000002.SZ", "", "股东会议通知", "2026-11-24T18:00:00", "notice",
        "neutral", "股东大会通知", "",
    ))
    repo = SimpleNamespace(
        store=SimpleNamespace(data_dir=tmp_path),
        get_backtest_raw_daily=lambda *args: pl.DataFrame({
            "symbol": ["000001.SZ", "000002.SZ"],
            "date": [date(2026, 11, 25), date(2026, 11, 26)],
            "raw_open": [10, 10], "raw_close": [11, 9],
        }),
    )
    assert _collect_outcomes(repo, date(2026, 11, 27)) == {"股东大会通知": [(date(2026, 11, 25), 1)]}


def test_existing_archive_merges_matched_sources_and_keeps_stock_tags(tmp_path):
    folder = tmp_path / "user_data"
    folder.mkdir()
    db = sqlite3.connect(folder / "market_events.sqlite3")
    try:
        db.execute("""CREATE TABLE items (
            id TEXT, symbol TEXT, name TEXT, title TEXT, published TEXT,
            kind TEXT, direction TEXT, event_type TEXT, source_url TEXT, PRIMARY KEY (id, symbol))""")
        db.execute("INSERT INTO items VALUES (?,?,?,?,?,?,?,?,?)", (
            "AN100", "000001.SZ", "甲公司", "甲公司:关于董事会决议事项的公告", "2026-11-28T01:00:00",
            "notice", "neutral", "", "https://data.eastmoney.com/a",
        ))
        db.commit()
    finally:
        db.close()
    add_manual(tmp_path, (
        "cninfo-100", "000001.SZ", "甲公司", "关于董事会决议事项的公告", "2026-11-28T00:00:00",
        "notice", "neutral", "", "https://static.cninfo.com.cn/a",
    ))
    for symbol, name in (("600000.SH", "乙公司"), ("000001.SZ", "甲公司")):
        add_manual(tmp_path, (
            "ths-10" + symbol, symbol, name, "联合发布新的金融服务方案", "2026-11-28T12:00:00",
            "news", "neutral", "", "https://news.10jqka.com.cn/a",
        ))
    repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    cards = browse(repo, kind="", direction="", search="", page=1)
    assert cards["total"] == 2
    assert cards["rows"][0]["stocks"] == [
        {"symbol": "000001.SZ", "name": "甲公司"}, {"symbol": "600000.SH", "name": "乙公司"},
    ]
    notices = browse(repo, kind="", direction="", search="000001", page=1, source="cninfo")
    assert notices["total"] == 1
    assert [source["source"] for source in notices["rows"][0]["sources"]] == ["cninfo", "eastmoney"]
