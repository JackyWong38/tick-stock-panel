from datetime import date, datetime
from types import SimpleNamespace

from app.plugins.tdx_public_minute import provider as tdx
from pytdxdata.models import Adjust, KlinePeriod


def test_reads_unadjusted_minutes_for_all_three_exchanges(monkeypatch):
    calls = []

    class FakeTdxData:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def get_bars(self, symbols, period, *, count, adjust, concurrency):
            calls.append((symbols, period, count, adjust))
            return [
                SimpleNamespace(
                    symbol=symbol, datetime=datetime(2026, 11, day, 10, 0),
                    open=9.5, high=10.5, low=9.0, close=10.0, vol=12345, amount=123450,
                )
                for symbol in symbols
                for day in (26, 27)
            ]

    monkeypatch.setattr(tdx, "TdxData", FakeTdxData)
    monkeypatch.setattr(tdx, "cn_today", lambda: date(2026, 11, 27))
    source = tdx.TdxPublicMinuteProvider()
    symbols = ["600519.SH", "000001.SZ", "920000.BJ"]
    frame = source.get_intraday_batch(symbols)
    assert frame["symbol"].to_list() == symbols
    assert frame["datetime"].to_list() == [datetime(2026, 11, 27, 10)] * 3
    assert frame[0, "volume"] == 123.45
    assert frame[0, "amount"] == 123450
    assert source.get_intraday_latest(symbols).height == 3
    assert calls == [
        (["sh600519", "sz000001", "bj920000"], KlinePeriod.MIN_1, count, Adjust.NONE)
        for count in (300, 5)
    ]
