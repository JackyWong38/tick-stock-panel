from datetime import date, datetime
from types import SimpleNamespace

import polars as pl

from app.strategy.book_groups.scan_inputs import _read_ticks, join_dated, order_flow_observations


def test_order_flow_reads_typed_partition_on_the_exact_date(tmp_path):
    day = date(2026, 12, 8)
    path = tmp_path / "l2_trades" / f"date={day.isoformat()}"
    path.mkdir(parents=True)
    pl.DataFrame({
        "symbol": ["600519.SH"] * 5,
        "timestamp": [
            datetime(2026, 12, 7, 10), datetime(2026, 12, 8, 9, 25), datetime(2026, 12, 8, 9, 31),
            datetime(2026, 12, 8, 10, 31), datetime(2026, 12, 8, 14, 58),
        ],
        "price": [15.0, 16.0, 13.0, 13.01, 15.0],
        "volume": [100, 100, 200, 300, 100],
        "aggressor_side": ["buy", "buy", "buy", "sell", "sell"],
    }).write_parquet(path / "part.parquet")

    tape = _read_ticks(tmp_path, [day], datetime(2026, 12, 8, 10))
    assert tape["price"].to_list() == [13.0]
    current = pl.DataFrame({"symbol": ["600519.SH"], "date": [day], "raw_close": [13.01]})
    repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    observations, notes = order_flow_observations(repo, day, current, None, {"book_wyckoff_w17"})
    assert observations["book_wyckoff_w17"][0]["symbol"] == "600519.SH"
    assert "覆盖 1 只" in notes["book_wyckoff_w17"][0]


def test_confirmations_join_only_the_matching_trading_day():
    a, b = date(2026, 12, 7), date(2026, 12, 8)
    history = pl.DataFrame({"symbol": ["600519.SH", "600519.SH"], "date": [a, b]})
    features = pl.DataFrame({"symbol": ["600519.SH"], "date": [b.isoformat()], "bpa_s11_60m_close": [12.0]})
    assert join_dated(history, features)["bpa_s11_60m_close"].to_list() == [None, 12.0]
