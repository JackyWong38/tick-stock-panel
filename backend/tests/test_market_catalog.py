from types import SimpleNamespace

import polars as pl
from app.plugins.fuyao.provider import FuyaoProvider
from app.services import market_catalog


def test_index_catalog_keeps_every_category_and_untagged_index():
    provider = FuyaoProvider()
    client = SimpleNamespace(
        ticker_catalog=lambda asset_type: [
            {"thscode": "000001.SH", "name": "上证指数"},
            {"thscode": "880000.TI", "name": "其他指数"},
        ],
        index_catalog=lambda tag: [{"thscode": "885431.TI", "name": "新能源汽车"}] if tag != "region" else [],
    )
    provider._client = client

    rows, complete = provider.get_market_catalog("index")

    assert complete
    assert {row["symbol"]: row["categories"] for row in rows} == {
        "000001.SH": [], "880000.TI": [], "885431.TI": ["cn_concept", "industry", "tszs"],
    }


def test_complete_etf_catalog_does_not_include_local_subscription_codes(monkeypatch):
    repo = SimpleNamespace(get_instruments_asset=lambda asset_type: pl.DataFrame({
        "symbol": ["512490.SH", "512493.SH"],
        "name": ["红利ETF", "华安红利"],
    }))
    official = {"symbol": "512490.SH", "name": "红利ETF", "source": "fuyao"}

    class Provider:
        def get_market_catalog(self, asset_type):
            assert asset_type == "etf"
            return [official], True

    monkeypatch.setattr(market_catalog.custom, "get_provider", lambda name: Provider())

    assert market_catalog.read_catalog(repo, "etf") == {"rows": [official], "complete": True}
