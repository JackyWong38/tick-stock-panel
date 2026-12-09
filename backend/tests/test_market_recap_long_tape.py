from datetime import date, timedelta

import duckdb

from app.services import market_recap_long_tape as recap

AS_OF = date(2026, 12, 8)
PREVIOUS = date(2026, 12, 7)


def _overview(day: date) -> dict:
    return {
        "as_of": day.isoformat(),
        "breadth": {"total": 100, "up": 60, "down": 35, "flat": 5, "up_pct": 60.0},
        "amount": {"total": 1_000_000_000_000.0},
        "emotion": {"score": 62, "label": "偏暖"},
        "limit": {
            "limit_up": 45, "broken": 9, "limit_down": 8, "max_boards": 5,
            "seal_rate": 83.3, "sealed_ready": False,
            "tiers": [{"boards": 5, "count": 1, "stocks": [{"symbol": "600001.SH", "name": "龙头股"}]},
                      {"boards": 2, "count": 3, "stocks": [{"symbol": "000001.SZ", "name": "连板样例"}]}],
        },
        "concept_rank": {"leading": [{"name": "人工智能", "avg_pct": 0.035, "count": 20,
                                       "leader": {"name": "样例股", "symbol": "300001.SZ", "change_pct": 0.2}}]},
        "industry_rank": {"leading": [{"name": "电子制造", "avg_pct": 0.021, "count": 30,
                                        "leader": {"name": "制造股", "change_pct": 0.1}}]},
    }


def _history_rows() -> list[tuple]:
    rows = [(AS_OF, 100, 60, 35, 5, 1_000_000_000_000.0, 100, 100)]
    day = AS_OF
    sessions = []
    while len(sessions) < 5:
        day -= timedelta(days=1)
        if day.weekday() < 5:
            sessions.append(day)
    for day in sessions:
        rows.append((day, 100, 50, 45, 5, 800_000_000_000.0, 100, 100))
    return rows


def _minute_rows() -> list[tuple]:
    return [
        ("09:30–10:30", 100, 60, 35, 5, 0.004, 20_000_000_000.0, 100, 100, 60),
        ("10:31–11:30", 100, 55, 40, 5, -0.002, 30_000_000_000.0, 100, 100, 60),
        ("13:00–14:00", 100, 48, 47, 5, -0.001, 25_000_000_000.0, 100, 100, 60),
        ("14:01–15:00", 100, 65, 30, 5, 0.006, 25_000_000_000.0, 100, 100, 60),
    ]


class FakeRepo:
    def __init__(self, history=None, minute=None):
        self.history = _history_rows() if history is None else history
        self.minute = _minute_rows() if minute is None else minute
        self.calls = []

    def execute_all(self, sql, params=None):
        self.calls.append((sql, params))
        if "FROM kline_daily" in sql:
            return self.history
        if "FROM kline_minute" in sql:
            return self.minute
        raise AssertionError("unexpected query")


def test_sections_compare_exact_previous_day_and_five_realized_sessions(monkeypatch):
    repo = FakeRepo()
    previous_calls = []

    def overview_builder(_repo, quote_service, depth_service, as_of):
        previous_calls.append(as_of)
        assert quote_service is None
        assert depth_service is None
        previous = _overview(as_of)
        previous["breadth"] = {"total": 100, "up": 50, "down": 45, "flat": 5, "up_pct": 50.0}
        previous["amount"] = {"total": 800_000_000_000.0}
        previous["emotion"] = {"score": 58, "label": "中性"}
        return previous

    monkeypatch.setattr(recap, "build_market_overview", overview_builder)
    sections = recap.build_market_sections(repo, AS_OF, _overview(AS_OF))

    assert len(sections) == 3
    daily = sections[0]
    assert daily["rows"][0] == [AS_OF.isoformat(), "60 / 35 / 5", "60.0%", "10000.00 亿元"]
    assert daily["rows"][1][0] == PREVIOUS.isoformat()
    expected_dates = []
    day = AS_OF
    while len(expected_dates) < 5:
        day -= timedelta(days=1)
        if day.weekday() < 5:
            expected_dates.append(day.isoformat())
    assert [row[0] for row in daily["rows"][1:6]] == expected_dates
    assert daily["rows"][6] == ["前5个交易日均值（5日）", "50.0 / 45.0 / 5.0", "50.0%", "8000.00 亿元"]
    assert "提高 10.0 个百分点" in daily["paragraphs"][0]
    assert previous_calls == [PREVIOUS]
    assert len([call for call in repo.calls if "FROM kline_daily" in call[0]]) == 1


def test_intraday_sections_use_exact_date_four_periods_and_yuan_to_yi():
    repo = FakeRepo()
    sections = recap.build_market_sections(repo, AS_OF, _overview(AS_OF))
    intraday = sections[1]

    assert [row[0] for row in intraday["rows"]] == list(recap._PERIODS)
    assert intraday["rows"][0][3] == "200.00 亿元"
    assert intraday["rows"][0][4] == "20.0%"
    assert intraday["rows"][0][-1] == "60/60"
    minute_call = next(params for sql, params in repo.calls if "FROM kline_minute" in sql)
    assert minute_call == [AS_OF]
    assert "分钟 amount 合同单位为元" in intraday["note"]


def test_partial_minute_amount_and_wrong_overview_date_fail_closed(monkeypatch):
    rows = _minute_rows()
    rows[2] = (*rows[2][:7], 30, 100, rows[2][9])
    repo = FakeRepo(minute=rows)
    previous_calls = []
    monkeypatch.setattr(recap, "build_market_overview", lambda *args, **kwargs: previous_calls.append(kwargs))

    sections = recap.build_market_sections(repo, AS_OF, _overview(AS_OF - timedelta(days=1)))

    assert sections[0]["rows"] == []
    assert "不一致" in sections[0]["paragraphs"][0]
    assert sections[2]["rows"] == []
    assert all(row[3].startswith("—") and row[4] == "—" for row in sections[1]["rows"])
    assert any("部分为空" in text for text in sections[1]["paragraphs"])
    assert previous_calls == []


def test_minute_read_failure_is_explicit_and_rows_stay_blank():
    repo = FakeRepo(minute=[])
    sections = recap.build_market_sections(repo, AS_OF, _overview(AS_OF))
    intraday = sections[1]

    assert all(row[1:6] == ["—", "—", "—", "—", "—"] for row in intraday["rows"])
    assert "分钟聚合不可读" in intraday["paragraphs"][0]


def test_daily_amount_is_blank_when_any_active_symbol_has_no_amount():
    history = _history_rows()
    history[0] = (*history[0][:6], 99, 100)
    daily = recap._daily_history(FakeRepo(history=history), AS_OF)

    assert daily[0]["amount"] is None


def test_aggregate_sql_reads_only_recent_daily_sessions_and_exact_minute_date():
    connection = duckdb.connect(":memory:")
    connection.execute("CREATE TABLE kline_daily (symbol VARCHAR, date DATE, close DOUBLE, amount DOUBLE, volume DOUBLE)")
    connection.execute("CREATE TABLE kline_minute (symbol VARCHAR, datetime TIMESTAMP, open DOUBLE, close DOUBLE, amount DOUBLE)")
    sessions = [AS_OF]
    day = AS_OF
    while len(sessions) < 7:
        day -= timedelta(days=1)
        if day.weekday() < 5:
            sessions.append(day)
    for offset, session in enumerate(reversed(sessions)):
        connection.executemany(
            "INSERT INTO kline_daily VALUES (?, ?, ?, ?, ?)",
            [("600001.SH", session, 100 + offset, 1_000_000_000.0, 100.0),
             ("000001.SZ", session, 100 - offset, 2_000_000_000.0, 100.0)],
        )
    for index, _period in enumerate(recap._PERIODS):
        stamp = ("09:31", "10:32", "13:01", "14:02")[index]
        connection.executemany(
            "INSERT INTO kline_minute VALUES (?, ?, ?, ?, ?)",
            [("600001.SH", f"{AS_OF.isoformat()} {stamp}:00", 10.0, 11.0, 100.0),
             ("000001.SZ", f"{AS_OF.isoformat()} {stamp}:00", 10.0, 9.0, 200.0)],
        )

    class DuckRepo:
        def execute_all(self, sql, params=None):
            return connection.execute(sql, params or []).fetchall()

    daily = recap._daily_history(DuckRepo(), AS_OF)
    minute, ok = recap._minute_periods(DuckRepo(), AS_OF)

    assert daily[0]["date"] == AS_OF.isoformat()
    assert daily[0]["up"] == 1 and daily[0]["down"] == 1
    assert daily[0]["amount"] == 3_000_000_000.0
    assert ok
    assert set(minute) == set(recap._PERIODS)
    assert minute[recap._PERIODS[0]]["amount"] == 300.0
    assert minute[recap._PERIODS[0]]["up"] == 1
    assert minute[recap._PERIODS[0]]["down"] == 1
    connection.close()
