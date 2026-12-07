"""连板梯队封单监控按 direction 过滤标的。

`_sealed_vol` 是涨停买一量与跌停卖一量的合并列; 不过滤方向时, 一条 direction=up
(炸板预警) 规则会把跌停股封单缩小也报成炸板, 反之亦然。
"""
from __future__ import annotations

import polars as pl

from app.strategy.monitor import MonitorRuleEngine


def _rule(direction: str) -> dict:
    return {
        "id": f"ladder-{direction}", "name": "连板梯队", "type": "ladder",
        "asset_type": "stock", "scope": "all", "enabled": True,
        "metric": "sealed_vol", "threshold": 5000,
        "direction": direction, "cooldown_seconds": 0, "severity": "warn",
    }


def _df() -> pl.DataFrame:
    return pl.DataFrame({
        "symbol": ["UP.SH", "DOWN.SZ", "PLAIN.SH"],
        "name": ["涨停甲", "跌停乙", "普通丙"],
        "close": [11.0, 9.0, 10.0],
        "change_pct": [0.10, -0.10, 0.0],
        "signal_limit_up": [True, False, False],
        "signal_limit_down": [False, True, False],
        "_sealed_vol": [3000, 3000, 3000],
    })


def test_ladder_up_only_fires_for_limit_up():
    eng = MonitorRuleEngine()
    eng.set_rules([_rule("up")])
    events = eng.evaluate(_df())
    assert [e["symbol"] for e in events] == ["UP.SH"]
    assert events[0]["type"] == "炸板预警"


def test_ladder_down_only_fires_for_limit_down():
    eng = MonitorRuleEngine()
    eng.set_rules([_rule("down")])
    events = eng.evaluate(_df())
    assert [e["symbol"] for e in events] == ["DOWN.SZ"]
    assert events[0]["type"] == "翘板预警"


def test_ladder_missing_direction_column_does_not_misfire():
    """无法区分封单方向时 fail-closed, 不把合并列当成同方向封单发错告警。"""
    eng = MonitorRuleEngine()
    eng.set_rules([_rule("up")])
    assert eng.evaluate(_df().drop("signal_limit_up")) == []
