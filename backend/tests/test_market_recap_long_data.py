"""Static regression tests for the independent long-form market recap service."""
import json
from datetime import date, timedelta

import polars as pl

from app.services import ai_provider, market_events
from app.services import market_recap_long_data as recap
from app.services import market_recap_long_etf as etf_review
from app.services import market_recap_long_funds as funds_review
from app.services import market_recap_long_hot as hot_review
from app.services import market_recap_long_tape as tape_review
from app.services.index_const import CORE_INDEX_SYMBOLS

AS_OF = date(2026, 12, 7)


class FakeRepo:
    def __init__(self):
        self.etfs = pl.DataFrame({
            "symbol": ["510300.SH", "159999.SZ", "510OLD.SH"],
            "name": ["沪深300ETF测试", "人工智能ETF测试", "旧日线ETF"],
        })

    def get_etf_instruments(self):
        return self.etfs

    def execute_all(self, sql, params=None):
        params = params or []
        symbols, target = params[:-1], params[-1]
        if "FROM kline_index_daily" in sql and symbols and symbols[0] in CORE_INDEX_SYMBOLS:
            rows = []
            for symbol in symbols:
                rows.extend([
                    (symbol, target, 101.0, 1000.0, 100.0, 1, 98.0, 103.0, 97.0),
                    (symbol, target - timedelta(days=3), 100.0, 900.0, 90.0, 2, 98.0, 102.0, 96.0),
                ])
            return rows
        if "FROM kline_etf_daily" in sql:
            return [
                ("159999.SZ", target, 10.2, 2_000_000.0, 200_000.0, 1),
                ("159999.SZ", target - timedelta(days=3), 10.0, 1_000_000.0, 100_000.0, 2),
                ("159999.SZ", target - timedelta(days=4), 9.9, 1_000_000.0, 100_000.0, 3),
                ("510300.SH", target, 4.04, 4_000_000.0, 400_000.0, 1),
                ("510300.SH", target - timedelta(days=3), 4.0, 2_000_000.0, 200_000.0, 2),
                ("510300.SH", target - timedelta(days=4), 4.0, 2_000_000.0, 200_000.0, 3),
                # The latest stored bar is earlier than the requested date. It must not be shown as current.
                ("510OLD.SH", target - timedelta(days=3), 8.0, 3_000_000.0, 300_000.0, 1),
            ]
        return []


def _overview(as_of: date = AS_OF) -> dict:
    return {
        "as_of": as_of.isoformat(),
        "breadth": {"total": 100, "up": 60, "down": 35, "flat": 5, "up_pct": 60.0},
        "amount": {"total": 1_000_000_000_000.0},
        "emotion": {"score": 62, "label": "偏暖"},
        "limit": {"limit_up": 45, "limit_down": 8},
        "turnover_leaders": [{"symbol": "600001.SH", "name": "样例股", "amount": 2_000_000_000, "change_pct": 0.012}],
        "concept_rank": {"leading": [{"name": "2", "avg_pct": 0.1, "count": 1}, {"name": "人工智能", "avg_pct": 0.03, "count": 4,
                                      "leader": {"name": "样例股", "change_pct": 0.05}}], "lagging": []},
        "industry_rank": {"leading": [], "lagging": []},
    }


def _patch_data(monkeypatch, as_of=AS_OF):
    async def inline(function, *args):
        return function(*args)

    monkeypatch.setattr(recap.asyncio, "to_thread", inline)
    monkeypatch.setattr(recap, "build_market_overview", lambda *args, **kwargs: _overview(as_of))
    monkeypatch.setattr(tape_review, "build_market_sections", lambda *_args: [{
        "title": "时段量价", "rows": [["09:30–10:30", "42.00"]], "note": AS_OF.isoformat(),
    }])
    monkeypatch.setattr(funds_review, "build_funds_sections", lambda *_args: [{
        "title": "两融与 ETF 申赎", "paragraphs": ["融资融券余额与真实申赎缺失。"], "note": AS_OF.isoformat(),
    }])
    monkeypatch.setattr(hot_review, "build_hot_section", lambda *_args: {
        "title": "多平台热股共识", "rows": [["样例", "同花顺、东方财富", "2"]], "note": AS_OF.isoformat(),
    })

    def sample_etfs(repo, day):
        names = recap._instrument_names(repo)
        bars = recap._query_ranked_daily(repo, "kline_etf_daily", list(names), day)
        sample = recap._etf_values(recap._exact_ranked_rows(bars, day), names, "ETF日线")
        return sample, [{
            "title": "宽基与主题 ETF", "rows": [[row["name"], recap._pct(row["change_pct"])] for row in sample],
            "note": day.isoformat(),
        }]

    monkeypatch.setattr(etf_review, "build_etf_review", sample_etfs)
    return FakeRepo()


def _run_immediate(awaitable):
    """Drive this no-I/O service coroutine without Windows' blocked loopback socketpair."""
    iterator = awaitable.__await__()
    try:
        iterator.send(None)
    except StopIteration as completed:
        return completed.value
    iterator.close()
    raise AssertionError("fake AI unexpectedly suspended")


async def _ai_unavailable(messages, **kwargs):
    raise RuntimeError("provider unavailable")


def test_build_report_uses_exact_date_and_labels_unavailable_money_data(monkeypatch):
    repo = _patch_data(monkeypatch)
    monkeypatch.setattr(ai_provider, "generate_ai_text", _ai_unavailable)

    report = _run_immediate(recap.build_report(repo, AS_OF))

    assert report["as_of"] == AS_OF.isoformat()
    assert report["ai_status"] == "unavailable"
    assert report["summary"].startswith(AS_OF.isoformat())
    assert report["metrics"][0]["value"] == "101.00"
    assert "上涨占比 60.0%" in report["metrics"][1]["detail"]
    sections = {section["title"]: section for section in report["sections"]}
    assert list(sections)[:3] == ["今日核心结论", "主要指数收盘与量价对照", "高成交个股与全A成交结构"]
    assert sections["主要指数收盘与量价对照"]["rows"][0][1] == "98.00 / 103.00 / 97.00 / 101.00"
    assert "时段量价" in sections
    assert sections["多平台热股共识"]["rows"][0][-1] == "2"
    assert sections["下一交易日指数观察位"]["rows"][0][:2] == ["当日高点", "103.00"]
    assert len(sections["下一交易日走势研判与关键观察点"]["rows"]) >= 5
    etf_section = sections["宽基与主题 ETF"]
    assert all("510OLD.SH" not in row for row in etf_section["rows"])
    assert ["人工智能ETF测试", "+2.00%"] in etf_section["rows"]
    assert sections["高成交个股与全A成交结构"]["rows"][0][-1] == "+1.20%"
    assert sections["核心主线、相对偏弱题材与代表股"]["rows"][0][-1] == "+5.00%"
    assert sections["核心主线、相对偏弱题材与代表股"]["rows"][0][1] == "人工智能"
    ai_section = sections["两融与 ETF 申赎"]
    assert "融资融券余额" in ai_section["paragraphs"][0]
    assert "缺失" in ai_section["paragraphs"][0]
    assert all(section.get("note") for section in report["sections"])


def test_report_keeps_target_date_source_notes_when_ai_generates(monkeypatch):
    repo = _patch_data(monkeypatch)
    generated = {
        "summary": "指数与个股广度呈现分化，观察成交活跃度是否延续。",
        "sections": [
            {"title": title, "paragraphs": ["仅基于当日可用数据，后续变化仍需观察。"]}
            for title in ["今日核心结论", "核心主线、相对偏弱题材与代表股"]
        ],
    }
    captured = []

    async def fake_ai(messages, **kwargs):
        assert kwargs["max_tokens"] is None
        captured.extend(messages)
        return json.dumps(generated, ensure_ascii=False)

    monkeypatch.setattr(ai_provider, "generate_ai_text", fake_ai)
    report = _run_immediate(recap.build_report(repo, AS_OF))

    assert report["ai_status"] == "generated"
    assert report["summary"] == generated["summary"]
    assert any("纳入统计" in paragraph for paragraph in report["sections"][0]["paragraphs"])
    assert report["sections"][0]["paragraphs"][-1] == "仅基于当日可用数据，后续变化仍需观察。"
    assert all(section["note"].find(AS_OF.isoformat()) >= 0 for section in report["sections"])
    assert AS_OF.isoformat() in captured[1]["content"]


def test_mismatched_overview_is_not_relabelled_as_requested_day(monkeypatch):
    repo = _patch_data(monkeypatch, AS_OF - timedelta(days=1))
    monkeypatch.setattr(ai_provider, "generate_ai_text", _ai_unavailable)

    report = _run_immediate(recap.build_report(repo, AS_OF))

    assert report["as_of"] == AS_OF.isoformat()
    assert "9999" not in report["summary"]
    assert report["metrics"][1]["value"] == "—"
    assert report["metrics"][2]["value"] == "—"


def test_ai_numeric_claim_is_rejected_to_local_recap(monkeypatch):
    repo = _patch_data(monkeypatch)
    generated = {
        "summary": "上涨占比达到 60%，等待观察。",
        "sections": [
            {"title": title, "paragraphs": ["涨幅为 5%，后续仍需观察。"]}
            for title in ["今日核心结论", "核心主线、相对偏弱题材与代表股"]
        ],
    }

    async def fake_ai(messages, **kwargs):
        return json.dumps(generated, ensure_ascii=False)

    monkeypatch.setattr(ai_provider, "generate_ai_text", fake_ai)
    report = _run_immediate(recap.build_report(repo, AS_OF))

    assert report["ai_status"] == "unavailable"
    assert report["summary"] != generated["summary"]
    assert "量能结构" in report["sections"][0]["paragraphs"][1]


def test_headlines_exclude_lunch_and_other_days(tmp_path):
    with market_events._db(tmp_path) as db:
        for index, stamp in enumerate(("2026-12-04T09:45", "2026-12-07T09:45", "2026-12-07T12:20", "2026-12-07T14:32")):
            db.execute(
                "INSERT INTO items VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (str(index), "600001.SH", "样例", f"快讯 {index}", stamp, "news", "", "", "", "ths", str(index)),
            )
    headlines = market_events.recap_headlines(tmp_path, AS_OF)
    assert [item["title"] for item in headlines] == ["快讯 1", "快讯 3"]


def test_rotation_uses_target_day_and_reports_changes_in_the_lead(monkeypatch):
    result = {
        "date": AS_OF.isoformat(),
        "basis": "prev_close",
        "series": {"buckets": ["09:30", "09:45", "12:00"], "sectors": ["科技", "制造"],
                   "matrix": [[0.03, 0.02, 0.01], [0.02, 0.04, 0.07]]},
        "timeline": [{"time": "09:45", "market_pct": 0.01}],
    }

    def read_rotation(repo, *, as_of, **_options):
        assert as_of == AS_OF
        return result

    monkeypatch.setattr(recap.sector_rotation, "build_sector_rotation", read_rotation)
    report = recap._rotation_section(FakeRepo(), _overview(), AS_OF)
    assert report["rows"][1] == ["09:45", "制造", "+4.00%", "+3.00", "科技 +2.00%", "由科技切换"]
    assert len(report["rows"]) == 2

    result["date"] = "2026-12-08"
    assert recap._rotation_section(FakeRepo(), _overview(), AS_OF)["rows"] == []


def test_outlook_quantifies_emotion_theme_and_highest_board_observations(monkeypatch):
    monkeypatch.setattr(recap, "_following_session", lambda _day: AS_OF + timedelta(days=1))
    overview = _overview()
    overview["breadth"]["avg_pct"] = 0.01
    overview["emotion"] = {"score": 68, "label": "偏暖"}
    overview["concept_rank"]["leading"][1]["leader"]["symbol"] = "600001.SH"
    overview["limit"] = {
        "max_boards": 4,
        "limit_down": 2,
        "broken": 3,
        "seal_rate": 75.0,
        "tiers": [{
            "boards": 4,
            "stocks": [
                {"symbol": "600002.SH", "name": "高标甲", "amount": 1_000_000_000},
                {"symbol": "000001.SZ", "name": "高标乙", "amount": 2_000_000_000},
            ],
        }],
    }
    indices = [{
        "symbol": "000001.SH", "close": 101.0, "high": 103.0, "low": 97.0,
        "prior_high": 102.0, "prior_low": 96.0,
    }]

    price_section, watch_section = recap._outlook_sections(overview, indices, [], AS_OF)
    watch = {row[0]: row[1:] for row in watch_section["rows"]}

    assert watch["情绪评分"][0] == "68 分（偏暖）"
    assert "评分回升" in watch["情绪评分"][1] and "信号背离" in watch["情绪评分"][1]
    assert "人工智能" in watch["领涨题材承接"][0]
    assert "样例股（600001.SH）" in watch["领涨题材承接"][0]
    assert "题材相对走强" in watch["领涨题材承接"][1]
    assert "代表股同步转弱" in watch["领涨题材承接"][1]
    assert watch["最高连板代表"][0] == "4 板；成交额靠前代表股 高标乙（000001.SZ）"
    assert "继续封板" in watch["最高连板代表"][1]
    assert "代表股断板或炸板" in watch["最高连板代表"][1]
    assert [row[:2] for row in price_section["rows"]] == [
        ["当日高点", "103.00"], ["当日收盘", "101.00"], ["当日低点", "97.00"],
        ["此前5日高点", "102.00"], ["此前5日低点", "96.00"],
    ]


def test_outlook_keeps_missing_score_and_representative_data_explicit(monkeypatch):
    monkeypatch.setattr(recap, "_following_session", lambda _day: None)
    overview = {
        "breadth": {"up": 10, "down": 20},
        "amount": {},
        "emotion": {},
        "limit": {"limit_down": 1},
        "trend": {},
        "concept_rank": {"leading": [{"name": "人工智能"}]},
    }
    indices = [{"symbol": "000001.SH", "close": 101.0}]

    price_section, watch_section = recap._outlook_sections(overview, indices, [], AS_OF)
    watch = {row[0]: row[1:] for row in watch_section["rows"]}

    assert watch["情绪评分"][0] == "—（评分缺失）"
    assert "代表股未提供" in watch["领涨题材承接"][0]
    assert watch["最高连板代表"][0] == "—（最高板数缺失）"
    assert price_section["rows"] == [["当日收盘", "101.00", "核对开盘后相对收盘点位的强弱，结合开盘缺口观察"]]
    assert "下一交易日日期以交易所日历为准" in price_section["note"]
