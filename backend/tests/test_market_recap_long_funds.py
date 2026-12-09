from datetime import date, datetime
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import httpx

from app.services import market_recap_long_funds as funds

AS_OF = date(2026, 12, 7)
TRADE_DAYS = [date(2026, 12, 7), date(2026, 12, 4), date(2026, 12, 3),
              date(2026, 12, 2), date(2026, 12, 1), date(2026, 11, 30)]


class FakeRepo:
    def execute_all(self, sql, params=None):
        if "SUM(amount)" in sql:
            return [(day, 2_000_000_000_000.0) for day in TRADE_DAYS]
        return [(day,) for day in TRADE_DAYS]


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


def _szse_margin(day):
    return [{
        "metadata": {"tabkey": "tab1", "name": "融资融券交易总量", "subname": day.isoformat()},
        "data": [{"jrrzye": "10,372.19", "jrrzmr": "660.69"}],
    }]


def _request_payload(url, params):
    if url == funds._SSE_MARGIN_URL:
        records = [
            {"opDate": day.strftime("%Y%m%d"), "rzye": 1_143_399_483_327,
             "rzmre": 74_880_649_352, "rzche": 77_140_649_006}
            for day in TRADE_DAYS
        ]
        records.append({"opDate": "20261208", "rzye": 1, "rzmre": 1, "rzche": 0})
        return {"pageHelp": {"total": len(records), "data": records}}
    if url == funds._SZSE_REPORT_URL and params.get("CATALOGID") == "1837_xxpl":
        return _szse_margin(date.fromisoformat(params["txtDate"]))
    if url == funds._SSE_ETF_URL:
        day = date.fromisoformat(params["STAT_DATE"])
        records = [{
            "STAT_DATE": day.isoformat(), "SEC_CODE": "510300", "SEC_NAME": "沪深300ETF",
            "TOT_VOL": "1000000" if day != TRADE_DAYS[0] else "1100000",
        }]
        # A future row in the response must not be relabelled as the target date.
        records.append({
            "STAT_DATE": "2026-12-08", "SEC_CODE": "510300", "SEC_NAME": "沪深300ETF",
            "TOT_VOL": "9999999",
        })
        return {"pageHelp": {"total": len(records), "data": records}, "result": records}
    if url == funds._SZSE_REPORT_URL and params.get("CATALOGID") == "scsj_fund_jjgm":
        records = [{
            "size_date": day.isoformat(), "fund_code": "159915", "security_short_name": "创业板ETF",
            "current_size": f"{5_998_945.49 + idx * 1000:,.2f}",
        } for idx, day in enumerate(reversed(TRADE_DAYS))]
        records.append({
            "size_date": "2026-12-08", "fund_code": "159915", "security_short_name": "创业板ETF",
            "current_size": "999,999,999.00",
        })
        return [{"metadata": {"tabkey": "tab1", "recordcount": len(records)}, "data": records}]
    raise AssertionError(f"unexpected public endpoint: {url} {params}")


def test_build_funds_sections_uses_exchange_records_and_keeps_amounts_distinct(monkeypatch):
    calls = []

    def fake_get(url, *, params, headers, timeout, follow_redirects):
        calls.append((url, params, timeout, follow_redirects))
        assert urlparse(url).hostname in funds._ALLOWED_HOSTS
        assert timeout == funds._TIMEOUT
        assert follow_redirects is False
        return FakeResponse(_request_payload(url, params))

    monkeypatch.setattr(funds.httpx, "get", fake_get)
    monkeypatch.setattr(
        funds, "_now_bj", lambda: datetime(2026, 12, 8, 9, 30, tzinfo=ZoneInfo("Asia/Shanghai")),
    )

    margin, etf = funds.build_funds_sections(FakeRepo(), AS_OF)

    assert margin["title"] == "两融与 ETF 申赎"
    assert etf["title"] == "ETF 份额近五日变化"
    assert len(margin["rows"]) == 5
    latest = margin["rows"][0]
    assert latest[0].startswith("2026-12-07")
    assert latest[1] == "11433.99"
    assert latest[2] == "748.81"
    assert latest[3] == "-22.60"  # SSE buy minus repayment, yuan to 亿元.
    assert latest[4] == "10372.19"
    assert latest[5] == "660.69"  # SZSE gross financing buy; repayment is not published.
    assert latest[6] == "—"
    assert latest[7] == "20000.00"  # daily turnover, not financing or subscription flow.
    assert all("2026-12-08" not in row[0] for row in margin["rows"])
    assert any("深市及沪深合计融资净买入因此留空" in p for p in margin["paragraphs"])
    share_sse = next(row for row in etf["rows"] if row[0] == "510300")
    share_szse = next(row for row in etf["rows"] if row[0] == "159915")
    assert share_sse[5] == "+10.00"
    assert share_szse[5] == "+0.50"
    assert all("2026-12-08" not in row[2] for row in etf["rows"])
    assert "2026-12-08T09:30+08:00" in margin["note"]
    assert "接口未给出精确发布日期" in etf["note"]
    assert all(len(row) == 8 for row in margin["rows"])
    assert all(len(row) == 7 for row in etf["rows"])
    assert {call[1].get("CATALOGID") for call in calls if call[1].get("CATALOGID")} == {
        "1837_xxpl", "scsj_fund_jjgm",
    }
    sse_window = next(call[1] for call in calls if call[0] == funds._SSE_MARGIN_URL)
    assert sse_window["endDate"] == "20261207"


def test_public_source_failure_keeps_liquidity_but_marks_funding_missing(monkeypatch):
    def fail_sse_margin(url, *, params, headers, timeout, follow_redirects):
        if url == funds._SSE_MARGIN_URL:
            raise httpx.ConnectError("offline")
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(funds.httpx, "get", fail_sse_margin)

    margin, etf = funds.build_funds_sections(FakeRepo(), AS_OF)

    assert margin["rows"]
    assert margin["rows"][0][0].startswith("2026-12-07")
    assert margin["rows"][0][1:7] == ["—", "—", "—", "—", "—", "—"]
    assert margin["rows"][0][7] == "20000.00"
    assert any("上交所两融汇总暂不可用" in p for p in margin["paragraphs"])
    assert etf["rows"] == []
    assert any("没有两次可对照" in p for p in etf["paragraphs"])
