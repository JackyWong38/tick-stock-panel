from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import polars as pl
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import auth
from app.custom.investment_review import routes, service


class FakeRepository:
    def __init__(self, data_dir, daily: pl.DataFrame, asset_type: str = "stock", index: pl.DataFrame | None = None):
        self.store = SimpleNamespace(data_dir=data_dir)
        self.daily = daily
        self.asset_type = asset_type
        self.index = index if index is not None else pl.DataFrame()

    def resolve_asset_type(self, symbol):
        return self.asset_type

    def get_daily_asset(self, asset_type, symbol, start, end, columns=None):
        frame = self.index if asset_type == "index" else self.daily
        return frame.filter(pl.col("date").is_between(start, end)) if not frame.is_empty() else frame

    def get_name_map(self, symbols):
        return {symbols[0]: "示例证券"}


def _daily_frame(end: date = date(2026, 12, 3), count: int = 65) -> pl.DataFrame:
    rows = []
    for offset in range(count):
        close = 10.0 + offset * 0.08
        rows.append(
            {
                "date": end - timedelta(days=count - offset - 1),
                "close": close,
                "raw_close": close,
                "ma20": close - 0.4,
                "ma60": close - 0.8,
                "vol_ratio_5d": 1.4,
            }
        )
    return pl.DataFrame(rows)


def _metrics_frame() -> pl.DataFrame:
    return pl.DataFrame(
        {
            "symbol": ["600000.SH", "600000.SH"],
            "period_end": ["2026-09-30", "2026-10-31"],
            "announce_date": ["2026-10-30", "2026-12-04"],
            "roe": [16.0, 30.0],
            "bps": [5.0, 7.0],
            "debt_to_asset_ratio": [50.0, 10.0],
            "revenue_yoy": [8.0, 30.0],
            "net_income_yoy": [-6.0, 50.0],
            "gross_margin": [25.0, 35.0],
        }
    )


def _write_metrics(data_dir, frame: pl.DataFrame | None = None):
    path = data_dir / "financials" / "metrics" / "part.parquet"
    path.parent.mkdir(parents=True, exist_ok=True)
    (frame if frame is not None else _metrics_frame()).write_parquet(path)


@pytest.fixture(autouse=True)
def _fixed_clock(monkeypatch):
    service._financial_work.clear()
    monkeypatch.setattr(
        service,
        "cn_now",
        lambda: datetime.fromisoformat("2026-12-04T12:00:00+08:00"),
    )


def test_evaluate_uses_only_financial_records_announced_before_today(tmp_path, monkeypatch):
    _write_metrics(tmp_path)
    repo = FakeRepository(tmp_path, _daily_frame())

    report = service.evaluate_symbol(repo, "600000.SH")

    assert report["symbol"] == "600000.SH"
    assert report["name"] == "示例证券"
    assert report["asset_type"] == "stock"
    assert report["financial_as_of"] == "2026-10-30"
    assert report["as_of"] == "2026-12-03"
    assert "市净率使用原始收盘价" in report["price_basis"]
    frameworks = {item["id"]: item for item in report["frameworks"]}
    assert frameworks["graham"]["status"] == "mixed"
    assert {item["id"] for item in frameworks["graham"]["evidence"]} == {
        "roe",
        "debt_to_asset_ratio",
        "pb",
    }
    assert frameworks["lynch"]["status"] == "mixed"
    assert frameworks["lynch"]["evidence"][0]["as_of"] == "2026-10-30"
    assert frameworks["oneil"]["status"] == "mixed"
    assert frameworks["marks"]["status"] == "mixed"
    assert {item["id"] for item in frameworks["marks"]["evidence"]} == {"drawdown_60d", "max_drawdown_60d"}
    assert any("不是书中原规则" in row["detail"] for row in frameworks["graham"]["evidence"])


def test_etf_skips_company_financial_checklists(tmp_path, monkeypatch):
    def unexpected_financial_scan(*_, **__):
        pytest.fail("ETF evaluation must not read company financial data")

    monkeypatch.setattr(service.pl, "scan_parquet", unexpected_financial_scan)
    repo = FakeRepository(tmp_path, _daily_frame(), asset_type="etf")

    report = service.evaluate_symbol(repo, "510300.SH")

    frameworks = {item["id"]: item for item in report["frameworks"]}
    assert frameworks["graham"]["status"] == "insufficient"
    assert frameworks["lynch"]["status"] == "insufficient"
    assert frameworks["oneil"]["evidence"]
    assert frameworks["marks"]["evidence"]


def test_explicit_supplement_queries_one_symbol_and_does_not_use_inferred_bps(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(service.preferences, "get_financial_provider", lambda: "fuyao")

    def fetch(table, symbols, _capset, **_):
        calls.append((table, symbols))
        return _metrics_frame() if table == "metrics" else pl.DataFrame()

    monkeypatch.setattr(service.financial_sync, "_fetch_table", fetch)
    monkeypatch.setattr(service, "_stock_valuation", lambda *_: {})
    repo = FakeRepository(tmp_path, _daily_frame())
    baseline = service.evaluate_symbol(repo, "600000.SH")
    assert baseline["financial_as_of"] is None and not calls
    report = service.evaluate_symbol(repo, "600000.SH", supplement=True)
    assert calls == [("metrics", ["600000.SH"]), ("cash_flow", ["600000.SH"])]
    assert report["financial_as_of"] == "2026-10-30"
    assert report["financial_source"]
    assert {item["id"] for item in report["frameworks"][0]["evidence"]} == {"roe", "debt_to_asset_ratio"}
    assert service._financial_work.cache_info()["entries"] == 1  # Empty cash flow does not get a data TTL.


def test_supplement_fills_partial_stock_report_from_dated_statements(tmp_path, monkeypatch):
    local = _metrics_frame().with_columns(
        pl.lit(None).alias("debt_to_asset_ratio"), pl.lit(None).alias("revenue_yoy"),
        pl.lit(None).alias("gross_margin"), pl.lit(None).alias("net_income_yoy"),
    )
    _write_metrics(tmp_path, local)
    local_cash_path = tmp_path / "financials" / "cash_flow" / "part.parquet"
    local_cash_path.parent.mkdir()
    pl.DataFrame({
        "symbol": ["600000.SH"], "period_end": ["2026-09-30"], "announce_date": ["2026-10-26"],
        "net_operating_cash_flow": [2e8],
    }).write_parquet(local_cash_path)
    reports = {
        "metrics": pl.DataFrame(),
        "income": pl.DataFrame({
            "symbol": ["600000.SH"] * 4,
            "period_end": ["2025-09-30", "2026-09-30", "2026-09-30", "2026-10-31"],
            "announce_date": ["2025-10-30", "2026-10-28", "2026-12-04", "2026-12-05"],
            "revenue": [100, 120, 999, 555], "operating_cost": [80, 78, 1, 1],
            "net_income_attributable": [-40, -20, 100, 100],
        }),
        "balance_sheet": pl.DataFrame({
            "symbol": ["600000.SH"], "period_end": ["2026-09-30"], "announce_date": ["2026-10-31"],
            "total_assets": [100], "total_liabilities": [55],
        }),
        "cash_flow": pl.DataFrame({
            "symbol": ["600000.SH"], "period_end": ["2026-09-30"], "announce_date": ["2026-10-29"],
            "capex": [0.5e8],
        }),
    }
    def fetch(table, symbols, _caps, **_):
        assert symbols == ["600000.SH"]
        return reports[table]

    monkeypatch.setattr(service.financial_sync, "_fetch_table", fetch)
    monkeypatch.setattr(service, "_stock_valuation", lambda *_: {"pe_ttm": -12, "pb_mrq": 9, "as_of": "2026-12-04"})
    report = service.evaluate_symbol(FakeRepository(tmp_path, _daily_frame()), "600000.SH", supplement=True)
    assert report["supplement_added"] is True
    graham, lynch, _, _ = report["frameworks"]
    fields = {item["id"]: item for item in graham["evidence"] + lynch["evidence"]}
    assert fields["roe"]["value"] == 16
    assert fields["debt_to_asset_ratio"]["value"] == 55
    assert fields["debt_to_asset_ratio"]["as_of"] == "2026-10-31"
    assert fields["revenue_yoy"]["value"] == 20
    assert fields["net_income_yoy"]["value"] == 50
    assert fields["gross_margin"]["value"] == 35
    assert fields["free_cash_flow"]["value"] == 1.5
    assert fields["free_cash_flow"]["as_of"] == "2026-10-29"
    assert fields["pe_ttm"]["status"] == "insufficient"
    assert fields["pb"]["value"] != 9


def test_etf_supplement_builds_fund_evidence_even_with_local_prices(tmp_path, monkeypatch):
    from app.custom.investment_review import fund_evidence

    calls = []
    def fund(symbol, today):
        calls.append((symbol, today))
        return [{"id": "fund_share_nav"}], []
    monkeypatch.setattr(fund_evidence, "get_fund_evidence", fund)
    monkeypatch.setattr(service.market_catalog, "read_daily", lambda *_: pl.DataFrame())
    repo = FakeRepository(tmp_path, _daily_frame(), asset_type="etf")
    baseline = service.evaluate_symbol(repo, "510300.SH")
    assert baseline["supplement_available"] and not calls
    result = service.evaluate_symbol(repo, "510300.SH", supplement=True)
    assert calls == [("510300.SH", date(2026, 12, 4))]
    assert result["supplement_added"]
    assert any(row["id"] == "fund_share_nav" for view in result["frameworks"] for row in view["evidence"])
    assert not any("归母净利润" in message for message in result["frameworks"][2]["missing"])


def test_price_fallbacks_and_market_context_require_matching_data(tmp_path):
    daily = _daily_frame().select("date", "close").with_columns(pl.lit(100).alias("volume"))
    index = daily.select("date", "close")
    report = service.evaluate_symbol(FakeRepository(tmp_path, daily, index=index), "600000.SH")
    technical = {row["id"]: row for row in report["frameworks"][2]["evidence"]}
    risk = {row["id"]: row for row in report["frameworks"][3]["evidence"]}
    assert {"ma20", "ma60", "vol_ratio_5d"} <= technical.keys()
    assert technical["vol_ratio_5d"]["value"] == 1
    assert risk["market_return_20d"]["value"] == technical["return_20d"]["value"]
    stale_index = FakeRepository(tmp_path, daily, index=index.head(-1))
    stale_report = service.evaluate_symbol(stale_index, "600000.SH")
    assert "market_return_20d" not in {row["id"] for row in stale_report["frameworks"][3]["evidence"]}


def test_today_daily_bar_only_used_after_post_market_window(tmp_path, monkeypatch):
    repo = FakeRepository(tmp_path, _daily_frame(end=date(2026, 12, 4)))
    assert service.evaluate_symbol(repo, "600000.SH")["as_of"] == "2026-12-03"
    monkeypatch.setattr(service, "cn_now", lambda: datetime.fromisoformat("2026-12-04T15:35:00+08:00"))
    assert service.evaluate_symbol(repo, "600000.SH")["as_of"] == "2026-12-04"


def test_ai_commentary_sends_only_symbol_and_public_synthesized_evidence(tmp_path, monkeypatch):
    _write_metrics(tmp_path)
    app = FastAPI()
    app.include_router(routes.build_router())
    app.state.repo = FakeRepository(tmp_path, _daily_frame())
    captured = {}

    monkeypatch.setattr(routes.ai_provider, "ai_configured", lambda: True)
    monkeypatch.setattr(auth.auth, "is_configured", lambda: False)

    async def mock_generate(messages, **kwargs):
        captured["messages"] = messages
        captured["kwargs"] = kwargs
        return "四种视角的证据存在差异。"

    monkeypatch.setattr(routes.ai_provider, "generate_ai_text", mock_generate)

    client = TestClient(app, base_url="http://localhost", client=("127.0.0.1", 5500))
    path = "/api/custom/investment-review/commentary"
    assert client.post(path, json={"symbol": "600000.SH", "cost_price": 10}).status_code == 422
    assert client.post(path, json={"symbol": "600000.SH"}, headers={"Origin": "https://example.test"}).status_code == 403
    response = client.post(path, json={"symbol": "600000.SH"})

    assert response.status_code == 200
    assert response.json()["commentary"] == "四种视角的证据存在差异。"
    assert captured["kwargs"]["max_tokens"] is None
    public_evidence = json.loads(captured["messages"][1]["content"])
    assert public_evidence["symbol"] == "600000.SH"
    assert set(public_evidence) == {
        "symbol",
        "name",
        "as_of",
        "financial_as_of",
        "financial_source",
        "price_basis",
        "frameworks",
        "disclaimer",
    }
    serialized = json.dumps(public_evidence, ensure_ascii=False).lower()
    for private_field in ("quantity", "cost_price", "market_price", "account_id", "holdings"):
        assert private_field not in serialized


def test_framework_catalog_includes_original_sources_and_asset_scope(tmp_path):
    app = FastAPI()
    app.include_router(routes.build_router())
    app.state.repo = FakeRepository(tmp_path, pl.DataFrame())

    response = TestClient(app).get("/api/custom/investment-review/frameworks")

    assert response.status_code == 200
    frameworks = response.json()["frameworks"]
    assert {item["id"] for item in frameworks} == {"graham", "lynch", "oneil", "marks"}
    assert all(item["source_url"].startswith("https://") for item in frameworks)
    assert next(item for item in frameworks if item["id"] == "lynch")["applies_to"]["etf"] is False


def test_invalid_symbol_is_rejected(tmp_path):
    app = FastAPI()
    app.include_router(routes.build_router())
    app.state.repo = FakeRepository(tmp_path, pl.DataFrame())

    response = TestClient(app).get("/api/custom/investment-review/evaluate?symbol=bad")

    assert response.status_code == 422
