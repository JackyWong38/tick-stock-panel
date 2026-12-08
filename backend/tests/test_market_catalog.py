from datetime import date, datetime
from types import SimpleNamespace

import polars as pl

from app.api import indices
from app.market_time import CN_TZ
from app.plugins.fuyao.client import FuyaoError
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


def test_index_catalog_keeps_partial_results_without_stacking_transport_timeouts():
    provider = FuyaoProvider()
    calls = []

    def tag_catalog(tag):
        calls.append(tag)
        raise FuyaoError("transport error", transport=True)

    provider._client = SimpleNamespace(
        ticker_catalog=lambda asset_type: [{"thscode": "000001.SH", "name": "上证指数"}],
        index_catalog=tag_catalog,
    )
    rows, complete = provider.get_market_catalog("index")
    assert not complete and [row["symbol"] for row in rows] == ["000001.SH"]
    assert calls == ["cn_concept"]


def test_catalog_snapshot_isolates_bad_symbols_and_supports_bse():
    provider = FuyaoProvider()
    calls = []

    def snapshot(batch):
        calls.append(batch)
        if "000000.SH" in batch:
            raise FuyaoError("unknown index", code=1002)
        return [{"thscode": symbol, "last_price": 1150, "price_change_ratio_pct": 2.5} for symbol in batch], 0

    provider._client = SimpleNamespace(index_snapshot=snapshot)
    rows = provider.get_catalog_index_snapshots(["000004.SH", "000000.SH", "899050.BJ", "000510.CSI"])
    assert [row["symbol"] for row in rows] == ["000004.SH", "899050.BJ"]
    assert all(row["change_pct"] == 0.025 for row in rows)
    assert len(calls) <= 7
    assert all("000510.CSI" not in call for call in calls)


def test_quote_pages_share_cached_symbols_and_use_csi_daily(monkeypatch):
    moment = datetime(2026, 12, 1, 8, tzinfo=CN_TZ)
    monkeypatch.setattr(market_catalog, "cn_now", lambda: moment)
    monkeypatch.setattr(market_catalog, "cn_today", lambda: moment.date())
    market_catalog._index_quote_work.clear()
    market_catalog._index_close_work.clear()
    calls = []

    def snapshots(symbols):
        calls.append(symbols)
        return [{"symbol": symbol, "last_price": 112, "change_pct": 0.015}
                for symbol in symbols if not symbol.endswith(".CSI")]

    def daily(symbol, start, end, asset_type):
        assert symbol == "000510.CSI" and end == moment.date() and asset_type == "index"
        return pl.DataFrame({"date": [date(2026, 11, 27), date(2026, 11, 30)], "close": [100, 105]})

    class Provider:
        get_catalog_index_snapshots = staticmethod(snapshots)
        get_market_daily = staticmethod(daily)

    source = Provider()
    monkeypatch.setattr(market_catalog.custom, "get_provider", lambda _: source)
    page = market_catalog.read_index_quotes(["000004.SH", "000510.CSI"])
    assert page["000004.SH"]["change_pct"] == 1.5
    assert "000510.CSI" not in page
    close = market_catalog.read_index_closes(["000510.CSI"])["000510.CSI"]
    assert close["date"] == "2026-11-30"
    assert round(close["change_pct"], 2) == 5
    assert market_catalog.read_index_quotes(["000004.SH", "000510.CSI"]) == page
    market_catalog.read_index_quotes(["000004.SH", "000005.SH"])
    assert calls == [["000004.SH", "000510.CSI"], ["000005.SH"]]


def test_catalog_quotes_merge_cached_rows_only_for_unavailable_symbols(monkeypatch):
    monkeypatch.setattr(market_catalog, "read_index_quotes", lambda _: {"000004.SH": {"symbol": "000004.SH"}})

    def cached(_request, symbols):
        assert symbols == "000001.SH"
        return {"rows": [{"symbol": symbols, "source": "index_daily", "change_pct": 1.5}]}

    monkeypatch.setattr(indices, "cached_index_quotes", cached)
    result = indices.get_catalog_quotes(SimpleNamespace(), "000001.SH,000004.SH,000004.SH")
    assert [row["symbol"] for row in result["rows"]] == ["000001.SH", "000004.SH"]
