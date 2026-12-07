"""回测基础筛选的价格/市值界必须按原始价, 不能用复权 close。

qfq/hfq 的 close 与用户输入的「现价」差几个数量级, 直接比较会让价格区间
筛选整体失效 (或整列误杀)。
"""
from __future__ import annotations

from datetime import date

import polars as pl

from app.backtest.matrix import build_basic_filter_mask, build_market_data_matrix
from app.backtest.strategy import _basic_filter_dependencies
from app.strategy.engine import StrategyEngine


def _frame() -> pl.DataFrame:
    return pl.DataFrame({
        "symbol": ["A", "B"],
        "date": [date(2024, 1, 2)] * 2,
        "open": [2.0, 20.0],
        "high": [2.0, 20.0],
        "low": [2.0, 20.0],
        "close": [10.0, 10.0],       # 复权价: 两只一样
        "raw_close": [2.0, 20.0],    # 原始价: 只有 B 满足 >= 3
        "volume": [1.0, 1.0],
        "amount": [1.0, 1.0],
    })


def test_price_bound_uses_raw_close_when_available():
    market = build_market_data_matrix(_frame(), field_columns={"raw_close"})
    mask = build_basic_filter_mask(market, {"enabled": True, "price_min": 3.0})
    assert mask[0].tolist() == [False, True]


def test_basic_filter_declares_raw_close_dependency():
    deps = _basic_filter_dependencies({"enabled": True, "price_min": 3.0})
    assert "raw_close" in deps
    deps_cap = _basic_filter_dependencies({"enabled": True, "market_cap_max": 1e9})
    assert "raw_close" in deps_cap


def test_realtime_basic_filter_uses_raw_close_when_present():
    df = pl.DataFrame({"symbol": ["A", "B"], "close": [10.0, 10.0], "raw_close": [2.0, 20.0]})
    expr = StrategyEngine._basic_filter_expr(df, {"price_min": 3.0})
    assert df.filter(expr)["symbol"].to_list() == ["B"]


def test_realtime_basic_filter_falls_back_to_close_without_raw_close():
    df = pl.DataFrame({"symbol": ["A", "B"], "close": [2.0, 20.0]})
    expr = StrategyEngine._basic_filter_expr(df, {"price_min": 3.0})
    assert df.filter(expr)["symbol"].to_list() == ["B"]


def test_market_cap_bounds_use_raw_close():
    frame = _frame().with_columns(
        pl.Series("total_shares", [5.0, 5.0]),
        pl.Series("float_shares", [5.0, 5.0]),
    )
    market = build_market_data_matrix(
        frame, field_columns={"raw_close", "total_shares", "float_shares"},
    )
    cap = build_basic_filter_mask(market, {"enabled": True, "market_cap_min": 30.0})
    assert cap[0].tolist() == [False, True]   # 2*5=10 < 30, 20*5=100 >= 30
    float_cap = build_basic_filter_mask(market, {"enabled": True, "float_cap_max": 50.0})
    assert float_cap[0].tolist() == [True, False]
