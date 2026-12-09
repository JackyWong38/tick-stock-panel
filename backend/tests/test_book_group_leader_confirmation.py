from datetime import date
from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile

import polars as pl

from app.backtest.matrix import build_market_data_matrix
from app.services.resource_bundle import inspect_resources
from app.strategy.book_groups.leader_confirmation import STRATEGY_ID
from app.strategy.book_groups.sentiment import STRATEGY_IDS, resources


def _load_strategy():
    source = resources()[f"{STRATEGY_ID}.py"]
    namespace = {}
    exec(compile(source, f"{STRATEGY_ID}.py", "exec"), namespace)
    return source, namespace["MATRIX_STRATEGY"], namespace


def _panel(rows):
    defaults = {
        "raw_open": 10.0,
        "raw_high": 11.0,
        "raw_low": 9.8,
        "raw_close": 10.0,
        "open": 10.0,
        "high": 11.0,
        "low": 9.8,
        "close": 10.0,
        "volume": 100_000.0,
        "signal_limit_up": False,
        "price_limit_pct": 0.1,
        "turnover_rate": 10.0,
        "blc_seal_money": 50_000_000.0,
        "blc_seal_ok": 1.0,
        "blc_limit_up_verified": 1.0,
        "blc_inputs_ready": 1.0,
        "ext_tsp_book_sentiment_market_score": 60.0,
        "ext_tsp_book_sentiment_index_state": 1.0,
        "ext_tsp_concept_mainline_leaders_rank": 1.0,
        "ext_tsp_concept_mainline_leaders_limit_up_count": 3.0,
    }
    return pl.DataFrame([{**defaults, **row} for row in rows])


def test_close_confirmation_resource_filters_and_emits_t_plus_one_entry_and_x1_exit():
    source, strategy, namespace = _load_strategy()
    assert len(STRATEGY_IDS) == 11
    assert namespace["META"]["id"] == STRATEGY_ID
    assert namespace["META"]["screener_only"] is False
    assert namespace["META"]["paper_close_confirmed_only"] is True
    assert namespace["META"]["paper_open_gap_bounds"] == [0.02, 0.05]
    assert namespace["META"]["paper_max_position_pct"] == 0.2
    assert namespace["STOP_LOSS"] == 0.05
    assert namespace["MAX_HOLD_DAYS"] == 3
    compile(source, f"{STRATEGY_ID}.py", "exec")
    archive_buffer = BytesIO()
    with ZipFile(archive_buffer, "w", ZIP_DEFLATED) as archive:
        archive.writestr(f"strategies/custom/{STRATEGY_ID}.py", source.encode("utf-8"))
    preview = inspect_resources([("e2-close-confirmation.zip", archive_buffer.getvalue())])
    assert all(not entry["issues"] for entry in preview["entries"])

    panel = _panel([
        {
            "symbol": "600000.SH", "date": date(2026, 12, 7),
            "signal_limit_up": False, "blc_limit_up_verified": 0.0,
        },
        {
            "symbol": "600000.SH", "date": date(2026, 12, 8),
            "raw_open": 10.9, "raw_high": 11.0, "raw_low": 10.8, "raw_close": 11.0,
            "open": 10.9, "high": 11.0, "low": 10.8, "close": 11.0,
            "signal_limit_up": True,
        },
        {
            "symbol": "600000.SH", "date": date(2026, 12, 9),
            "raw_open": 11.0, "raw_high": 11.1, "raw_low": 10.7, "raw_close": 10.8,
            "open": 11.0, "high": 11.1, "low": 10.7, "close": 10.8,
            "signal_limit_up": False, "blc_limit_up_verified": 0.0,
        },
    ])
    market = build_market_data_matrix(panel, field_columns=strategy.required_fields())
    signals = strategy.compute_signals(market, {})
    assert signals.entry[:, 0].tolist() == [False, True, False]
    assert signals.exit[:, 0].tolist() == [False, False, True]
    assert signals.entry_signal_ids == ("signal_book_sentiment_e02_close_confirmation",)
    assert signals.exit_signal_ids == ("signal_book_sentiment_x1_board_failure",)


def test_close_confirmation_fails_closed_on_each_required_gate():
    _, strategy, _ = _load_strategy()
    rows = [
        {"symbol": "600000.SH", "date": date(2026, 12, 9), "signal_limit_up": True},
        {"symbol": "300001.SZ", "date": date(2026, 12, 9), "signal_limit_up": True},
        {"symbol": "600002.SH", "date": date(2026, 12, 9), "signal_limit_up": True, "blc_inputs_ready": 0.0},
        {"symbol": "600003.SH", "date": date(2026, 12, 9), "signal_limit_up": True,
         "blc_seal_money": 49_999_999.0, "blc_seal_ok": 0.0},
        {"symbol": "600004.SH", "date": date(2026, 12, 9), "signal_limit_up": True, "turnover_rate": 0.0},
        {"symbol": "600005.SH", "date": date(2026, 12, 9), "signal_limit_up": True, "ext_tsp_book_sentiment_market_score": 70.01},
        {"symbol": "600006.SH", "date": date(2026, 12, 9), "signal_limit_up": True, "ext_tsp_book_sentiment_index_state": 0.0},
        {"symbol": "600007.SH", "date": date(2026, 12, 9), "signal_limit_up": True, "ext_tsp_concept_mainline_leaders_rank": 2.0},
        {"symbol": "600008.SH", "date": date(2026, 12, 9), "signal_limit_up": True, "ext_tsp_concept_mainline_leaders_limit_up_count": 2.0},
        {"symbol": "600009.SH", "date": date(2026, 12, 9), "signal_limit_up": True, "blc_limit_up_verified": 0.0},
        {
            "symbol": "600011.SH", "date": date(2026, 12, 9), "signal_limit_up": True,
            "raw_open": 11.0, "raw_high": 11.0, "raw_low": 11.0, "raw_close": 11.0,
            "open": 11.0, "high": 11.0, "low": 11.0, "close": 11.0,
        },
    ]
    panel = _panel(rows)
    market = build_market_data_matrix(panel, field_columns=strategy.required_fields())
    signals = strategy.compute_signals(market, {})
    entries = dict(zip(market.symbols, signals.entry[0].tolist(), strict=True))
    assert entries["600000.SH"] == 1
    assert sum(entries.values()) == 1
