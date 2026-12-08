"""Static regression tests for the independent long-form market recap service."""
import json
from datetime import date, timedelta

import polars as pl

from app.services import ai_provider
from app.services import market_recap_long_data as recap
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
                    (symbol, target, 101.0, 1000.0, 100.0, 1),
                    (symbol, target - timedelta(days=3), 100.0, 900.0, 90.0, 2),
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
    assert [section["title"] for section in report["sections"]] == list(recap._SECTIONS)
    etf_section = report["sections"][2]
    assert all("510OLD.SH" not in row for row in etf_section["rows"])
    assert any(row[1].startswith("人工智能ETF测试（") and row[2] == "+2.00%" for row in etf_section["rows"])
    assert report["sections"][0]["rows"][0][-1] == "+1.20%"
    assert report["sections"][1]["rows"][0][-1] == "+5.00%"
    assert report["sections"][1]["rows"][0][1] == "人工智能"
    ai_section = report["sections"][3]
    assert "融资融券余额" in ai_section["paragraphs"][0]
    assert "缺失" in ai_section["paragraphs"][0]
    assert all(section.get("note") for section in report["sections"])


def test_report_keeps_target_date_source_notes_when_ai_generates(monkeypatch):
    repo = _patch_data(monkeypatch)
    generated = {
        "summary": "指数与个股广度呈现分化，观察成交活跃度是否延续。",
        "sections": [
            {"title": title, "paragraphs": ["仅基于当日可用数据，后续变化仍需观察。"]}
            for title in recap._SECTIONS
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
            for title in recap._SECTIONS
        ],
    }

    async def fake_ai(messages, **kwargs):
        return json.dumps(generated, ensure_ascii=False)

    monkeypatch.setattr(ai_provider, "generate_ai_text", fake_ai)
    report = _run_immediate(recap.build_report(repo, AS_OF))

    assert report["ai_status"] == "unavailable"
    assert report["summary"] != generated["summary"]
    assert "成交额表示交易活跃度" in report["sections"][0]["paragraphs"][1]


def test_representative_etf_fallback_uses_current_bar_and_labels_its_source(monkeypatch):
    repo = FakeRepo()
    monkeypatch.setattr(repo, "execute_all", lambda *_args: [])
    received = []

    def read_daily(symbol, start, end, asset):
        received.append((symbol, asset))
        last = end if symbol == "510300.SH" else end - timedelta(days=1)
        return pl.DataFrame({
            "symbol": [symbol, symbol], "date": [last - timedelta(days=1), last],
            "close": [5.0, 5.1], "amount": [100.0, 150.0],
        })

    monkeypatch.setattr(recap.market_catalog, "read_daily", read_daily)
    rows = recap._read_etfs(repo, AS_OF)
    assert len(received) == len(recap._ETF_SAMPLE)
    assert [row["symbol"] for row in rows] == ["510300.SH"]
    assert rows[0]["bucket"] == "宽基"
    assert "代表品种样本" in rows[0]["source"]
