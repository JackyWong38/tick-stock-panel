import sys
from datetime import date, timedelta
from io import BytesIO
from types import ModuleType
from zipfile import ZipFile

import numpy as np
import polars as pl

from app.backtest.matrix import build_market_data_matrix
from app.services.resource_bundle import inspect_resources
from app.strategy.book_groups.install import build_pack
from app.strategy.wj01_install import GROUP_NAME, STRATEGY_ID, strategy_group
from app.strategy.wj01_rules import WJ01StrongestCore


def _panel(*, missing_context=False, is_st=0.0):
    rows = []
    start = date(2026, 1, 1)
    for index in range(121):
        current = start + timedelta(days=index)
        for symbol, amount in (("000001.SZ", 1.3e9), ("000002.SZ", 2.0e9), ("600001.SH", 3.0e9)):
            candidate = symbol == "000001.SZ"
            wj = {
                "wj_data_ready": float(not missing_context),
                "wj_env_ok": 1.0,
                "wj_listed_days": 400.0,
                "wj_float_cap": 3e9,
                "wj_is_st": is_st if candidate else 0.0,
                "wj_theme_rank": 1.0 if candidate else 99.0,
                "wj_theme_limit_up_count": 10.0,
                "wj_theme_ge2_count": 3.0,
                "wj_theme_max_boards": 4.0,
                "wj_theme_rungs_filled": 3.0,
                "wj_theme_persistence": 0.8,
                "wj_theme_novelty": 1.0,
                "wj_theme_member_count": 10.0,
                "wj_leader_rank_in_theme": 1.0,
                "wj_amount_rank_in_theme": 1.0,
                "wj_is_theme_head": 1.0,
                "wj_max_board_60d": 2.0,
                "wj_hot_rank": float("nan"),
                "wj_lhb_light": 50.0,
            }
            rows.append({
                "symbol": symbol, "date": current, "open": 20.0, "high": 20.2, "low": 19.8, "close": 20.0,
                "raw_close": 20.0, "raw_high": 20.2, "raw_low": 19.8, "amount": amount,
                "volume": 100_000_000.0, "turnover_rate": 6.0, "consecutive_limit_ups": 1.0,
                **wj,
            })
    return pl.DataFrame(rows)


def test_strategy_resource_is_self_contained_screener_only_and_installable(monkeypatch):
    group = strategy_group()
    assert group.name == GROUP_NAME
    assert group.strategy_ids == [STRATEGY_ID]
    source = group.files[f"{STRATEGY_ID}.py"]
    helper = ModuleType("_book_sentiment_wj01_rules")
    exec(compile(group.files["_book_sentiment_wj01_rules.py"], helper.__name__, "exec"), helper.__dict__)
    monkeypatch.setitem(sys.modules, helper.__name__, helper)
    namespace = {}
    exec(compile(source, f"{STRATEGY_ID}.py", "exec"), namespace)
    assert namespace["META"]["screener_only"] is True
    assert namespace["META"]["id"] == STRATEGY_ID
    assert "阈值仍未回测" in namespace["META"]["description"]

    archive = BytesIO(build_pack((group,)))
    with ZipFile(archive) as pack:
        assert f"strategies/custom/{STRATEGY_ID}.py" in pack.namelist()
        assert "strategies/custom/_book_sentiment_wj01_rules.py" in pack.namelist()
    preview = inspect_resources([("wj01.zip", archive.getvalue())])
    assert all(not entry["issues"] for entry in preview["entries"])


def test_matrix_screen_emits_research_candidate_only_with_score_order():
    strategy = WJ01StrongestCore()
    panel = _panel()
    market = build_market_data_matrix(panel, field_columns=strategy.required_fields())
    result = strategy.compute_signals(market, {})

    assert result.entry[-1, 0]
    assert not result.entry[-1, 1:].any()
    assert result.exit.sum() == 0
    assert result.score[-1, 0] >= 55
    assert np.isfinite(result.score[-1, 0])


def test_missing_context_and_st_status_fail_closed():
    strategy = WJ01StrongestCore()
    panel = _panel(missing_context=True)
    market = build_market_data_matrix(panel, field_columns=strategy.required_fields())
    result = strategy.compute_signals(market, {})
    assert result.entry.sum() == 0

    panel = _panel(is_st=1.0)
    market = build_market_data_matrix(panel, field_columns=strategy.required_fields())
    result = strategy.compute_signals(market, {})
    assert not result.entry[-1, 0]
