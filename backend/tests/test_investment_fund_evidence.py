from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone

import pytest

from app.custom.investment_review import fund_evidence as fe
from app.plugins.fuyao import client as fc
from app.plugins.fuyao import provider as fp
from app.plugins.fuyao.provider import FuyaoProvider

_SH = timezone(timedelta(hours=8))


def _ms(day: date) -> int:
    return int(datetime.combine(day, time.min, tzinfo=_SH).timestamp() * 1000)


class _FundClient:
    def __init__(self, indicators=None, holdings=None, indicator_error=None, holdings_error=None):
        self.indicators = indicators
        self.holdings = holdings
        self.indicator_error = indicator_error
        self.holdings_error = holdings_error
        self.calls: list[tuple[str, str]] = []
        self.closed = False

    def get_fund_financial_indicators(self, symbol):
        self.calls.append(("financials", symbol))
        if self.indicator_error:
            raise self.indicator_error
        return self.indicators

    def get_fund_portfolio_holdings(self, symbol):
        self.calls.append(("holdings", symbol))
        if self.holdings_error:
            raise self.holdings_error
        return self.holdings

    def close(self):
        self.closed = True


@pytest.fixture(autouse=True)
def _clear_work_cache():
    fe._fund_work.clear()
    yield
    fe._fund_work.clear()


def _fund_source(monkeypatch, fake):
    monkeypatch.setattr(fe.custom, "get_provider", lambda name: fake)


def test_fund_evidence_filters_unpublished_rows_and_scopes_stock_concentration(monkeypatch):
    today = date(2026, 12, 4)
    prior_end, prior_publish = date(2026, 9, 30), date(2026, 10, 25)
    today_end, today_publish = date(2026, 11, 30), today
    future_end, future_publish = date(2026, 12, 1), date(2026, 12, 7)
    indicators = [
        {"end_date_ms": _ms(prior_end), "publish_date_ms": _ms(prior_publish), "share_nav": 1.2345, "asset_nav": 987654321.0},
        {"end_date_ms": _ms(today_end), "publish_date_ms": _ms(today_publish), "share_nav": 9.99, "asset_nav": 99.0},
        {"end_date_ms": _ms(future_end), "publish_date_ms": _ms(future_publish), "share_nav": 8.88, "asset_nav": 88.0},
    ]
    holdings = [
        {"stock_name": "甲公司", "hold_ratio": 2.2, "asset_type": "stock", "investment_rank": 1, "end_date_ms": _ms(prior_end), "publish_date_ms": _ms(prior_publish)},
        {"stock_name": "乙公司", "hold_ratio": 1.8, "asset_type": "港股", "investment_rank": 2, "end_date_ms": _ms(prior_end), "publish_date_ms": _ms(prior_publish)},
        {"stock_name": "债券", "hold_ratio": 20.0, "asset_type": "bond", "investment_rank": 3, "end_date_ms": _ms(prior_end), "publish_date_ms": _ms(prior_publish)},
        {"stock_name": "丙公司", "hold_ratio": 3.0, "asset_type": "stock", "investment_rank": 1, "end_date_ms": _ms(prior_end), "publish_date_ms": _ms(prior_publish)},
        {"stock_name": "越界公司", "hold_ratio": 3.0, "asset_type": "stock", "investment_rank": 11, "end_date_ms": _ms(prior_end), "publish_date_ms": _ms(prior_publish)},
        {"stock_name": "当日新披露", "hold_ratio": 100.0, "asset_type": "stock", "investment_rank": 1, "end_date_ms": _ms(today_end), "publish_date_ms": _ms(today_publish)},
        {"stock_name": "未来披露", "hold_ratio": 100.0, "asset_type": "stock", "investment_rank": 1, "end_date_ms": _ms(future_end), "publish_date_ms": _ms(future_publish)},
    ]
    fake = _FundClient(indicators=indicators, holdings=holdings)
    _fund_source(monkeypatch, fake)

    evidence, missing = fe.get_fund_evidence("510300.SH", today)

    by_id = {row["id"]: row for row in evidence}
    assert by_id["fund_share_nav"]["value"] == pytest.approx(1.2345)
    assert by_id["fund_share_nav"]["unit"] == "元/份（源未标币种）"
    assert by_id["fund_asset_nav"]["value"] == pytest.approx(987654321.0)
    assert by_id["fund_asset_nav"]["unit"] == "来源金额"
    assert by_id["fund_holding_1"]["value"] == pytest.approx(2.2)
    assert by_id["fund_holding_2"]["value"] == pytest.approx(1.8)
    assert by_id["fund_top10_stock_concentration"]["value"] == pytest.approx(4.0)
    assert "不代表基金全部资产配置" in by_id["fund_top10_stock_concentration"]["detail"]
    assert all(row["as_of"] == prior_publish.isoformat() for row in evidence)
    assert not any("当日新披露" in row["label"] or "未来披露" in row["label"] for row in evidence)
    assert not any("债券" in row["label"] for row in evidence)
    assert len(evidence) <= 13
    assert missing == []
    assert fake.calls == [("financials", "510300.SH"), ("holdings", "510300.SH")]


def test_fund_evidence_returns_missing_for_no_prior_disclosures(monkeypatch):
    today = date(2026, 12, 4)
    same_day = [{"end_date_ms": _ms(date(2026, 11, 30)), "publish_date_ms": _ms(today), "share_nav": 1.0}]
    fake = _FundClient(indicators=same_day, holdings=same_day)
    _fund_source(monkeypatch, fake)

    evidence, missing = fe.get_fund_evidence("159502.SZ", today)

    assert evidence == []
    assert len(missing) == 2
    assert all("早于分析日" in note for note in missing)


def test_fund_evidence_deduplicates_rank_and_skips_over_100_percent_sum(monkeypatch):
    today = date(2026, 12, 4)
    end_date, publish_date = date(2026, 9, 30), date(2026, 10, 25)
    holdings = [
        {"stock_name": "甲公司", "hold_ratio": 60.0, "asset_type": "stock", "investment_rank": 1, "end_date_ms": _ms(end_date), "publish_date_ms": _ms(publish_date)},
        {"stock_name": "乙公司", "hold_ratio": 50.0, "asset_type": "stock", "investment_rank": 2, "end_date_ms": _ms(end_date), "publish_date_ms": _ms(publish_date)},
        {"stock_name": "乙公司重复行", "hold_ratio": 50.0, "asset_type": "stock", "investment_rank": 2, "end_date_ms": _ms(end_date), "publish_date_ms": _ms(publish_date)},
    ]
    _fund_source(monkeypatch, _FundClient(indicators=[], holdings=holdings))

    evidence, missing = fe.get_fund_evidence("510300.SH", today)

    ids = [row["id"] for row in evidence]
    assert ids.count("fund_holding_2") == 1
    assert "fund_top10_stock_concentration" not in ids
    assert any("合计超过 100%" in note for note in missing)


def test_fund_evidence_isolates_endpoint_failure_and_does_not_return_nonfinite_values(monkeypatch):
    today = date(2026, 12, 4)
    report_date, publish_date = date(2026, 9, 30), date(2026, 10, 25)
    rows = [{"end_date_ms": _ms(report_date), "publish_date_ms": _ms(publish_date), "share_nav": float("nan"), "asset_nav": float("inf")}]
    fake = _FundClient(indicators=rows, holdings=None, holdings_error=fc.FuyaoError("offline"))
    _fund_source(monkeypatch, fake)

    evidence, missing = fe.get_fund_evidence("510300.SH", today)

    assert evidence == []
    assert any("有效单位净值" in note for note in missing)
    assert any("有效基金资产净值" in note for note in missing)
    assert any("持仓请求失败" in note for note in missing)
    assert fe._fund_work.cache_info()["entries"] == 1


def test_fund_evidence_handles_missing_key_and_invalid_inputs(monkeypatch):
    monkeypatch.setattr(fe.custom, "get_provider", lambda name: (_ for _ in ()).throw(ValueError(name)))
    evidence, missing = fe.get_fund_evidence("510300.SH", date(2026, 12, 4))
    assert evidence == []
    assert "数据源未配置或未启用" in missing[0]
    assert fe.get_fund_evidence("", date(2026, 12, 4)) == ([], ["基金代码或分析日期无效，无法读取公开证据。"])


def test_fund_client_endpoints_keep_raw_item_rows(monkeypatch):
    payloads = {
        "/api/fund/financials/indicators": {"timestamp": 1, "item": [{"share_nav": 1.2}]},
        "/api/fund/portfolio/holdings": {"timestamp": 2, "item": [{"stock_name": "甲公司"}]},
    }
    fake_http = type("HTTP", (), {"close": lambda self: None})()
    fake_http.get = lambda path, params=None: type(
        "Response", (), {"status_code": 200, "json": lambda self: {"code": 0, "data": payloads[path]}}
    )()
    monkeypatch.setattr(fc.httpx, "Client", lambda **kwargs: fake_http)
    client = fc.FuyaoClient(api_key="test-key")

    assert client.fund_financial_indicators("510300.SH") == [{"share_nav": 1.2}]
    assert client.fund_portfolio_holdings("510300.SH") == [{"stock_name": "甲公司"}]


def test_stock_valuation_uses_snapshot_timestamp_and_finite_values(monkeypatch):
    class _ValuationClient:
        def valuations_snapshot_with_timestamp(self, symbols):
            assert symbols == ["603228.SH"]
            return ([{"thscode": "603228.SH", "pe_ttm": 35.536714, "pb_mrq": 3.621499}], _ms(date(2026, 12, 4)) + 12_000)

        def close(self):
            pass

    fake = _ValuationClient()
    monkeypatch.setattr(fp, "fuyao_client", type("Module", (), {"FuyaoClient": lambda **kwargs: fake}))
    monkeypatch.setattr(fp, "get_api_key", lambda: "test-key")

    assert FuyaoProvider().get_stock_valuation("603228.SH") == {
        "pe_ttm": pytest.approx(35.536714),
        "pb_mrq": pytest.approx(3.621499),
        "as_of": "2026-12-04",
    }


def test_stock_valuation_preserves_missing_fields_and_filters_nonfinite(monkeypatch):
    class _ValuationClient:
        def valuations_snapshot_with_timestamp(self, symbols):
            return ([{"thscode": "603228.SH", "pe_ttm": float("nan"), "pb_mrq": None}], None)

        def close(self):
            pass

    fake = _ValuationClient()
    monkeypatch.setattr(fp, "fuyao_client", type("Module", (), {"FuyaoClient": lambda **kwargs: fake}))
    monkeypatch.setattr(fp, "get_api_key", lambda: "test-key")

    assert FuyaoProvider().get_stock_valuation("603228.SH") == {
        "pe_ttm": None,
        "pb_mrq": None,
        "as_of": None,
    }


@pytest.mark.parametrize(("code", "message", "attempts"), [
    (4001, "User quota exceeded: rate_limited", 2),
    (2003, "No access", 1),
])
def test_etf_daily_retries_temporary_limit_only(monkeypatch, code, message, attempts):
    day = date(2026, 12, 4)
    calls = []

    def fetch(symbol, start, end, asset_type):
        calls.append((symbol, start, end, asset_type))
        if len(calls) == 1:
            raise fc.FuyaoError(code=code, api_message=message)
        return [{
            "date_ms": _ms(day), "open_price": 1.5, "high_price": 1.8,
            "low_price": 1.2, "close_price": 1.6, "volume": 2000,
        }]

    provider = FuyaoProvider()
    monkeypatch.setattr(provider, "_get_client", lambda: type("Client", (), {"market_daily": staticmethod(fetch)})())
    monkeypatch.setattr(fp.time, "sleep", lambda _: None)
    if attempts == 2:
        row = provider.get_market_daily("510300.SH", day, day, "etf").row(0, named=True)
        assert row["date"] == day and row["close"] == 1.6 and row["volume"] == 20
    else:
        with pytest.raises(fc.FuyaoError):
            provider.get_market_daily("510300.SH", day, day, "etf")
    assert calls == [("510300.SH", _ms(day), _ms(day), "etf")] * attempts
