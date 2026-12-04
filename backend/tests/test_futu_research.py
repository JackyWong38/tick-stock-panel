from __future__ import annotations

import json
import math
import subprocess
import sys
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.custom.investment_review import futu_research, routes


class FakeContext:
    def __init__(self):
        self.calls = []
        self.closed = False

    def get_research_analyst_consensus(self, code):
        self.calls.append(("consensus", code))
        return 0, {
            "highest": 125.0,
            "average": 100.0,
            "lowest": 75.0,
            "rating": 4,
            "total": 12,
            "update_time": 1_790_000_000,
            "update_time_str": "2026-12-03",
            "buy": 58.0,
            "hold": 25.0,
            "sell": 17.0,
            "strong_buy": 0.0,
            "underperform": 0.0,
        }

    def get_research_rating_summary(self, code, **kwargs):
        self.calls.append(("ratings", code, kwargs))
        return 0, {
            "analyst_rating_summary_list": [{
                "analyst_info": {
                    "analyst_name": "Analyst Example",
                    "institution_info": {"institution_name": "Research House"},
                },
                "rating_item_list": [{
                    "rating": 4,
                    "target_price": 101.5,
                    "recommendation_date_str": "2026-11-30",
                    "update_time_str": "2026-12-01",
                    "rating_url": "https://research.example/report/1",
                }],
            }],
            "next_key": "-1",
        }

    def get_research_morningstar_report(self, code):
        self.calls.append(("morningstar", code))
        return 0, {
            "rating_type": 2,
            "star_rating": 4,
            "star_update_time_str": "2026-12-01",
            "fair_value": 99.0,
            "economic_moat_label": "Wide",
            "uncertainty_label": "Medium",
            "financial_health_label": "Strong",
            "capital_allocation_label": "Standard",
            "analyst_report_by_line": ["Analyst Author"],
            "analyst_report_update_time_str": "2026-11-30",
            "pdf_url": "https://reports.example/morningstar.pdf",
            "fair_value_content": {"context": "long copyrighted report prose"},
            "bull_say": [{"context": "long bull case"}],
            "bear_say": [{"context": "long bear case"}],
        }

    def close(self):
        self.closed = True


class FakeOpenDProbe:
    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


def _install_fake_futu(monkeypatch, context):
    fake = SimpleNamespace(
        RET_OK=0,
        OpenQuoteContext=lambda **kwargs: context,
    )
    monkeypatch.setitem(sys.modules, "futu", fake)


def _run_fake_worker(monkeypatch):
    def run(_command, **kwargs):
        request = json.loads(kwargs["input"])
        result = futu_research._query_with_opend(request["symbol"], request["port"])
        return SimpleNamespace(
            returncode=0,
            stdout=json.dumps(result, ensure_ascii=True, allow_nan=False),
        )

    monkeypatch.setattr(futu_research.subprocess, "run", run)


def setup_function():
    futu_research._clear_cache_for_tests()


def test_us_research_uses_official_read_methods_and_omits_report_prose(monkeypatch):
    context = FakeContext()
    _install_fake_futu(monkeypatch, context)
    _run_fake_worker(monkeypatch)
    probes = []

    def probe(address, timeout):
        probes.append((address, timeout))
        return FakeOpenDProbe()

    monkeypatch.setattr(futu_research.socket, "create_connection", probe)
    monkeypatch.setenv("TSP_FUTU_OPEND_PORT", "12345")
    monkeypatch.setenv("SECRET_AI_KEY", "must-not-reach-worker")

    result = futu_research.get_research("us.aapl")
    research = result["research"]

    assert result["symbol"] == "US.AAPL"
    assert research["analyst_consensus"]["data"]["average"] == 100.0
    assert research["analyst_consensus"]["provider_time"] == "2026-12-03"
    assert research["analyst_ratings"]["data"] == [{
        "institution": "Research House",
        "analyst": "Analyst Example",
        "rating": 4,
        "target_price": 101.5,
        "recommendation_date_str": "2026-11-30",
        "update_time_str": "2026-12-01",
        "rating_url": "https://research.example/report/1",
    }]
    assert research["analyst_ratings"]["status"] == "available"
    morningstar = research["morningstar_report"]
    assert morningstar["status"] == "available"
    assert morningstar["provider_time"] == "2026-11-30"
    assert morningstar["source_url"] == "https://reports.example/morningstar.pdf"
    assert morningstar["data"]["fair_value"] == 99.0
    assert "fair_value_content" not in morningstar["data"]
    assert "bull_say" not in morningstar["data"]
    assert "bear_say" not in morningstar["data"]
    assert all(call[1] == "US.AAPL" for call in context.calls)
    assert context.calls[1][2] == {"rating_dimension_type": 2, "num": 20}
    assert probes == [(('127.0.0.1', 12345), futu_research._CONNECT_TIMEOUT_SECONDS)]
    assert context.closed

    # A cache hit is independent of mutable objects returned to API callers.
    research["analyst_consensus"]["data"]["average"] = -1
    assert futu_research.get_research("US.AAPL")["research"]["analyst_consensus"]["data"]["average"] == 100.0
    assert len(context.calls) == 3


def test_a_share_codes_map_to_futu_and_non_us_ratings_are_explicitly_unsupported(monkeypatch):
    context = FakeContext()
    _install_fake_futu(monkeypatch, context)
    _run_fake_worker(monkeypatch)
    monkeypatch.setattr(futu_research.socket, "create_connection", lambda *_args, **_kwargs: FakeOpenDProbe())

    result = futu_research.get_research("600000.sh")

    assert result["symbol"] == "600000.SH"
    assert all(call[1] == "SH.600000" for call in context.calls)
    assert result["research"]["analyst_consensus"]["status"] == "available"
    ratings = result["research"]["analyst_ratings"]
    assert ratings["status"] == "unsupported_market"
    assert ratings["data"] == []
    assert not any(call[0] == "ratings" for call in context.calls)


def test_beijing_market_is_reported_unsupported_without_connecting(monkeypatch):
    def unexpected_probe(*_args, **_kwargs):
        raise AssertionError("BJ must not attempt an OpenD connection")

    monkeypatch.setattr(futu_research.socket, "create_connection", unexpected_probe)
    result = futu_research.get_research("430047.BJ")

    assert {section["status"] for section in result["research"].values()} == {"unsupported_market"}


def test_missing_sdk_and_unreachable_opend_are_distinguished(monkeypatch):
    monkeypatch.setitem(sys.modules, "futu", None)
    result = futu_research.get_research("HK.00700")
    assert {section["status"] for section in result["research"].values()} == {"sdk_missing"}

    futu_research._clear_cache_for_tests()
    fake = SimpleNamespace(RET_OK=0, OpenQuoteContext=lambda **kwargs: FakeContext())
    monkeypatch.setitem(sys.modules, "futu", fake)
    monkeypatch.setattr(futu_research.socket, "create_connection", lambda *_args, **_kwargs: (_ for _ in ()).throw(ConnectionRefusedError()))
    result = futu_research.get_research("HK.00700")
    assert {section["status"] for section in result["research"].values()} == {"opend_unavailable"}


def test_stalled_opend_worker_is_killed_at_deadline_and_gets_only_symbol_and_port(monkeypatch):
    monkeypatch.setitem(sys.modules, "futu", SimpleNamespace())
    monkeypatch.setattr(futu_research.socket, "create_connection", lambda *_args, **_kwargs: FakeOpenDProbe())
    monkeypatch.setenv("SECRET_AI_KEY", "must-not-reach-worker")
    captured = {}

    def timeout_worker(command, **kwargs):
        captured["command"] = command
        captured.update(kwargs)
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    monkeypatch.setattr(futu_research.subprocess, "run", timeout_worker)
    result = futu_research.get_research("US.AAPL")

    assert {section["status"] for section in result["research"].values()} == {"opend_timeout"}
    assert captured["command"][:3] == [sys.executable, "-m", "app.custom.investment_review.futu_research_worker"]
    assert json.loads(captured["input"]) == {"symbol": "US.AAPL", "port": 11111}
    assert captured["timeout"] == futu_research._WORKER_TIMEOUT_SECONDS < 30
    assert captured["stderr"] == subprocess.DEVNULL
    assert "SECRET_AI_KEY" not in captured["env"]
    if sys.platform == "win32":
        assert captured["creationflags"] == subprocess.CREATE_NO_WINDOW


def test_non_finite_values_and_invalid_source_dates_or_urls_are_cleared(monkeypatch):
    context = FakeContext()
    context.get_research_analyst_consensus = lambda _code: (0, {
        "highest": math.nan,
        "average": math.inf,
        "update_time_str": "not-a-day",
    })
    context.get_research_rating_summary = lambda _code, **_kwargs: (0, {
        "analyst_rating_summary_list": [{
            "analyst_info": {"analyst_name": "Example", "institution_info": {"institution_name": "Firm"}},
            "rating_item_list": [{
                "rating": 4,
                "target_price": math.nan,
                "recommendation_date_str": "2026-13-99",
                "update_time_str": "n/a",
                "rating_url": "javascript:alert(1)",
            }],
        }],
    })
    context.get_research_morningstar_report = lambda _code: (0, {
        "star_rating": 4,
        "star_update_time_str": "20261301",
        "fair_value": -math.inf,
        "pdf_url": "file:///private/report.pdf",
    })
    _install_fake_futu(monkeypatch, context)
    _run_fake_worker(monkeypatch)
    monkeypatch.setattr(futu_research.socket, "create_connection", lambda *_args, **_kwargs: FakeOpenDProbe())

    result = futu_research.get_research("US.AAPL")["research"]

    consensus = result["analyst_consensus"]
    assert consensus["data"]["highest"] is None
    assert consensus["data"]["average"] is None
    assert consensus["provider_time"] is None
    rating = result["analyst_ratings"]["data"][0]
    assert rating["target_price"] is None
    assert rating["recommendation_date_str"] is None
    assert rating["update_time_str"] is None
    assert rating["rating_url"] is None
    morningstar = result["morningstar_report"]
    assert morningstar["data"]["fair_value"] is None
    assert morningstar["data"]["star_update_time_str"] is None
    assert morningstar["data"]["pdf_url"] is None
    assert morningstar["source_url"] is None


def test_research_route_validates_market_symbol_without_management_auth():
    app = FastAPI()
    app.include_router(routes.build_router())
    client = TestClient(app)

    response = client.get("/api/custom/investment-review/research?symbol=bad")

    assert response.status_code == 422


def test_entitlement_errors_are_not_reported_as_empty_data():
    assert futu_research._error_status("No permission for this data") == "entitlement_missing"
    assert futu_research._error_status("权限不足") == "entitlement_missing"
    assert futu_research._error_status("query failed") == "provider_error"


def test_symbol_cache_is_bounded(monkeypatch):
    monkeypatch.setattr(
        futu_research,
        "_fetch_uncached",
        lambda symbol, _code, _market: futu_research._empty_result(symbol, "empty"),
    )

    for index in range(futu_research._CACHE_MAX_SYMBOLS + 1):
        futu_research.get_research(f"US.A{index}")

    assert len(futu_research._CACHE) == futu_research._CACHE_MAX_SYMBOLS
    assert "US.A0" not in futu_research._CACHE
    assert "US.A64" in futu_research._CACHE
