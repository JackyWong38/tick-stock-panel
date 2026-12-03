from __future__ import annotations

import json
from datetime import UTC, datetime

import httpx
import pytest

from app.data_providers.base import ProviderRequestError
from app.data_providers.custom import loader
from app.market_time import CN_TZ
from app.plugins.sina_public.provider import SinaPublicProvider
from app.plugins.tencent_public.provider import TencentPublicProvider


@pytest.mark.parametrize(("symbol", "volume"), [("600519.SH", 446), ("688981.SH", 4.46)])
def test_tencent_minute_wall_clock_range_volume_and_amount(symbol, volume):
    def handle(request):
        code = f"sh{symbol[:6]}"
        assert request.url.params["param"] == f"{code},m1,,320"
        bars = [
            ["202611271500", "9.5", "9.7", "9.8", "9.4", "446", {}, "0.36"],
            ["202611271459", "9.6", "9.6", "9.6", "9.6", "0"],
        ]
        return httpx.Response(200, json={"code": 0, "data": {code: {"m1": bars}}})

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        provider = TencentPublicProvider(client)
        wall = datetime(2026, 11, 27, 15)
        utc = datetime(2026, 11, 27, 7, tzinfo=UTC)
        data = provider.get_minute([symbol], utc, utc)

    assert data.to_dicts() == [{
        "symbol": symbol, "datetime": wall, "open": 9.5, "high": 9.8, "low": 9.4,
        "close": 9.7, "volume": volume, "amount": None,
    }]


def test_tencent_minute_skips_beijing_and_reports_progress_without_request():
    def handle(request):
        pytest.fail(f"Unexpected upstream request: {request.url}")

    progress = []
    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        provider = TencentPublicProvider(client)
        data = provider.get_minute(
            ["920000.BJ"], None, None,
            on_chunk_done=lambda done, total: progress.append((done, total)),
        )

    assert data.is_empty()
    assert progress == [(1, 1)]


def test_sina_minute_accepts_jsonp_and_preserves_source_units():
    def handle(request):
        assert dict(request.url.params) == {
            "symbol": "bj920000", "scale": "1", "ma": "no", "datalen": "1023",
        }
        rows = [{
            "day": "2026-11-27 15:00:00", "open": "9.590", "high": "9.590",
            "low": "9.590", "close": "9.590", "volume": "28164", "amount": "270092.0000",
        }]
        return httpx.Response(200, text=f"/*新浪*/\n=({json.dumps(rows)});")

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        data = SinaPublicProvider(client).get_minute(
            ["920000.BJ"], None, datetime(2026, 11, 27, 15, tzinfo=CN_TZ),
        )

    assert data.row(0, named=True) == {
        "symbol": "920000.BJ", "datetime": datetime(2026, 11, 27, 15),
        "open": 9.59, "high": 9.59, "low": 9.59, "close": 9.59,
        "volume": 281.64, "amount": 270092.0,
    }


def test_tencent_five_levels_use_lots_and_real_quote_timestamp(caplog):
    def handle(request):
        assert request.url.path == "/q=sh688981,sz000001"
        bid = ["134.41", "95", "134.40", "227", "134.39", "8", "134.38", "7", "134.37", "6"]
        ask = [
            "134.42", "2414", "134.43", "816", "134.44", "140", "134.45", "1870", "134.46", "476",
        ]
        fields = ["1", "中芯国际", "688981", *["0"] * 6, *bid, *ask, "", "20261127161500"]
        quotes = f'v_sh688981="{"~".join(fields)}";\nv_sz000001="bad";'
        return httpx.Response(200, content=quotes.encode("gb18030"))

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        depth = TencentPublicProvider(client).get_depth_batch(["688981.SH", "000001.SZ"])

    assert depth == {"688981.SH": {
        "bid_prices": [134.41, 134.40, 134.39, 134.38, 134.37], "bid_volumes": [95, 227, 8, 7, 6],
        "ask_prices": [134.42, 134.43, 134.44, 134.45, 134.46],
        "ask_volumes": [2414, 816, 140, 1870, 476],
        "timestamp": int(datetime(2026, 11, 27, 16, 15, tzinfo=CN_TZ).timestamp() * 1000),
    }}
    assert "sz000001" in caplog.text


@pytest.mark.parametrize(("status", "body"), [(403, ""), (429, ""), (200, "not JSONP")])
def test_failed_minute_request_is_not_treated_as_empty_data(status, body):
    def handle(request):
        assert request.url.host == "quotes.sina.cn"
        return httpx.Response(status, text=body)

    transport = httpx.MockTransport(handle)
    with httpx.Client(transport=transport) as client:
        provider = SinaPublicProvider(client)
        with pytest.raises(ProviderRequestError):
            provider.get_minute(["600519.SH"], None, None)


@pytest.mark.parametrize("recovers", [True, False])
@pytest.mark.parametrize("first_failure", ["disconnect", "gateway"])
def test_sina_minute_retries_on_same_service_under_alternate_host(recovers, first_failure):
    calls = []

    def handle(request):
        calls.append(request)
        if len(calls) == 1 and first_failure == "gateway":
            return httpx.Response(502)
        if len(calls) == 1 or not recovers:
            raise httpx.RemoteProtocolError("Server disconnected", request=request)
        rows = [{
            "day": "2026-11-27 15:00:00", "open": "9.59", "high": "9.59",
            "low": "9.59", "close": "9.59", "volume": "1000",
        }]
        return httpx.Response(200, text=f"=({json.dumps(rows)});")

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        provider = SinaPublicProvider(client)
        if recovers:
            bars = provider.get_minute(["000001.SH"], None, None, asset_type="index")
            assert bars.select("symbol", "close", "volume").rows() == [("000001.SH", 9.59, 10.0)]
        else:
            with pytest.raises(ProviderRequestError, match="RemoteProtocolError"):
                provider.get_minute(["000001.SH"], None, None, asset_type="index")
    primary, retry = calls
    assert (primary.url.host, retry.url.host) == ("quotes.sina.cn", "quotes.sina.com.cn")
    assert primary.url.raw_path == retry.url.raw_path
    assert primary.headers["referer"] == retry.headers["referer"]


def test_loader_declares_only_sampled_public_capabilities(monkeypatch):
    monkeypatch.setattr(loader, "_PROVIDERS", {})
    monkeypatch.setattr(loader, "_PLUGIN_STATUS", {})
    for name, expected in (
        ("sina_public", {"minute"}), ("tencent_public", {"minute", "depth5"}),
    ):
        loader.load_bundled_manifest(name)
        provider = loader.get_provider(name)
        try:
            assert set(provider.config.datasets) == expected
            assert not loader.provider_has_dataset(name, "full_minute")
        finally:
            provider.close()
