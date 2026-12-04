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
    def __init__(self, data_dir, daily: pl.DataFrame, asset_type: str = "stock"):
        self.store = SimpleNamespace(data_dir=data_dir)
        self.daily = daily
        self.asset_type = asset_type

    def resolve_asset_type(self, symbol):
        return self.asset_type

    def get_daily_asset(self, asset_type, symbol, start, end, columns=None):
        return self.daily.filter(pl.col("date").is_between(start, end)) if not self.daily.is_empty() else self.daily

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
    monkeypatch.setattr(service, "cn_today", lambda: date(2026, 12, 4))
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

    def fetch(table, symbols, _capset):
        calls.append((table, symbols))
        return _metrics_frame()

    monkeypatch.setattr(service.financial_sync, "_fetch_table", fetch)
    repo = FakeRepository(tmp_path, _daily_frame())
    baseline = service.evaluate_symbol(repo, "600000.SH")
    assert baseline["financial_as_of"] is None and not calls
    report = service.evaluate_symbol(repo, "600000.SH", supplement=True)
    assert calls == [("metrics", ["600000.SH"])]
    assert report["financial_as_of"] == "2026-10-30"
    assert report["financial_source"]
    assert {item["id"] for item in report["frameworks"][0]["evidence"]} == {"roe", "debt_to_asset_ratio"}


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
