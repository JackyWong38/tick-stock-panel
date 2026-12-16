from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from build_index import build
from verify_output import verify

from bagholder50.data import DataContractError, DataStore
from bagholder50.model import (
    COMPONENTS,
    PreparedInputs,
    _st_flag,
    simulate_theoretical_returns,
)


def _write_inputs(root: Path, end: str) -> None:
    # Include the warm-up window required by the 20/120-day features.
    dates = pd.bdate_range("20150501", pd.Timestamp(end)).strftime("%Y%m%d").tolist()
    codes = [f"{i:06d}.SZ" for i in range(1, 61)]
    rows = []
    for day_index, date in enumerate(dates):
        for code_index, code in enumerate(codes):
            close = 10.0 + code_index * 0.01 + day_index * 0.02
            rows.append(
                {
                    "ts_code": code,
                    "trade_date": date,
                    "open": close,
                    "high": close * 1.01,
                    "close": close,
                    "pre_close": close - 0.02,
                    "pct_chg": 0.2,
                    "amount": 100_000.0 + code_index,
                }
            )
    daily = pd.DataFrame(rows)
    daily.to_parquet(root / "daily.parquet", index=False)

    key = daily[["ts_code", "trade_date"]].copy()
    key["adj_factor"] = 1.0
    key.to_parquet(root / "adj_factor.parquet", index=False)
    key["turnover_rate"] = 5.0 + key["ts_code"].str.extract(r"(\d+)")[0].astype(float) / 100_000.0
    key.to_parquet(root / "daily_basic.parquet", index=False)
    key["up_limit"] = 20.0
    key.to_parquet(root / "stk_limit.parquet", index=False)

    moneyflow = key[["ts_code", "trade_date"]].copy()
    for field in (
        "buy_sm_amount",
        "sell_sm_amount",
        "buy_md_amount",
        "sell_md_amount",
        "buy_lg_amount",
        "sell_lg_amount",
        "buy_elg_amount",
        "sell_elg_amount",
    ):
        moneyflow[field] = 10.0 if field.startswith("buy_") else 5.0
    moneyflow.to_parquet(root / "moneyflow.parquet", index=False)

    top_list = key.iloc[::97][["ts_code", "trade_date"]]
    top_list.to_parquet(root / "top_list.parquet", index=False)

    stock_basic = pd.DataFrame(
        {
            "ts_code": codes,
            "name": [f"测试{code[:6]}" for code in codes],
            "list_date": ["20100101"] * len(codes),
            "delist_date": [""] * len(codes),
            "list_status": ["L"] * len(codes),
            "market": ["主板"] * len(codes),
        }
    )
    stock_basic.to_parquet(root / "stock_basic.parquet", index=False)
    pd.DataFrame(columns=["ts_code", "name", "start_date", "end_date"]).to_parquet(
        root / "namechange.parquet", index=False
    )


def test_datastore_preserves_stock_codes(tmp_path: Path) -> None:
    frame = pd.DataFrame({"ts_code": ["000001.SZ"], "name": ["平安银行"], "list_date": ["20100101"]})
    frame.to_parquet(tmp_path / "stock_basic.parquet", index=False)
    loaded = DataStore(tmp_path).read_table("stock_basic", ["ts_code", "name", "list_date"])
    assert loaded.loc[0, "ts_code"] == "000001.SZ"


def test_end_to_end_build_and_manifest(tmp_path: Path) -> None:
    end = "20160630"
    data_root = tmp_path / "raw"
    data_root.mkdir()
    _write_inputs(data_root, end)
    output = tmp_path / "outputs"

    meta = build(data_root, "20160104", end, output)

    assert meta["components"] == list(COMPONENTS)
    assert meta["base_date"] == "2016-01-04"
    selection = pd.read_csv(output / "selection.csv", dtype={"signal_date": str})
    assert (selection.groupby("signal_date").size() == 50).all()
    index = pd.read_csv(output / "index_ohlc.csv")
    assert index.iloc[0]["date"] == "2016-01-04"
    assert (index["close"] > 0).all()
    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["raw_data_in_repository"] is False
    assert manifest["tushare_token_in_repository"] is False
    assert verify(output) >= 20


def test_research_exports_include_latest_universe_and_top50_factors(tmp_path: Path) -> None:
    end = "20160630"
    data_root = tmp_path / "raw"
    data_root.mkdir()
    _write_inputs(data_root, end)
    output = tmp_path / "outputs"

    build(data_root, "20160104", end, output, research_exports=True)
    latest = pd.read_csv(output / "scores_latest.csv", dtype={"signal_date": str, "ts_code": str})
    factors = pd.read_csv(output / "selection_factors.csv", dtype={"signal_date": str, "ts_code": str})
    selection = pd.read_csv(output / "selection.csv", dtype={"signal_date": str, "ts_code": str})
    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))

    assert list(latest.columns) == ["signal_date", "rank", "ts_code", "score", "name"]
    assert len(latest) == 60
    assert latest["signal_date"].unique().tolist() == [end]
    assert latest["rank"].tolist() == list(range(1, 61))
    assert latest["score"].is_monotonic_decreasing
    assert len(factors) == len(selection)
    assert factors[["signal_date", "rank", "ts_code"]].equals(selection[["signal_date", "rank", "ts_code"]])
    assert (factors[list(COMPONENTS)].mean(axis=1) - factors["score"]).abs().max() < 1e-5
    assert manifest["files"]["scores_latest.csv"]["sha256"]
    assert manifest["files"]["selection_factors.csv"]["sha256"]
    assert manifest["research_exports"] is True
    assert verify(output) >= 30


def test_missing_moneyflow_date_fails_closed(tmp_path: Path) -> None:
    end = "20160630"
    data_root = tmp_path / "raw"
    data_root.mkdir()
    _write_inputs(data_root, end)
    moneyflow = pd.read_parquet(data_root / "moneyflow.parquet")
    moneyflow = moneyflow[moneyflow["trade_date"] != "20160104"]
    moneyflow.to_parquet(data_root / "moneyflow.parquet", index=False)
    with np.testing.assert_raises_regex(RuntimeError, "moneyflow has no data"):
        build(data_root, "20160104", end, tmp_path / "outputs")


def test_only_risk_warning_name_periods_are_excluded() -> None:
    dates = pd.Index(["20260105", "20260106", "20260107"])
    codes = pd.Index(["000001.SZ", "000002.SZ"])
    namechange = pd.DataFrame(
        [
            {
                "ts_code": "000001.SZ",
                "name": "平安银行",
                "start_date": "20260105",
                "end_date": "20260107",
            },
            {
                "ts_code": "000002.SZ",
                "name": "*ST测试",
                "start_date": "20260105",
                "end_date": "20260107",
            },
        ]
    )

    flags = _st_flag(dates, codes, namechange)

    assert not flags["000001.SZ"].any()
    assert flags.loc["20260105", "000002.SZ"]
    assert flags.loc["20260106", "000002.SZ"]
    assert not flags.loc["20260107", "000002.SZ"]


def test_missing_selected_open_price_fails_closed() -> None:
    dates = pd.Index(["20160104", "20160105", "20160106"], name="trade_date")
    codes = pd.Index(["000001.SZ", "000002.SZ"], name="ts_code")
    values = pd.DataFrame(1.0, index=dates, columns=codes)
    open_adj = values.copy()
    open_adj.loc["20160106", "000002.SZ"] = np.nan
    inputs = PreparedInputs(
        dates=dates,
        codes=codes,
        open_adj=open_adj,
        close_adj=values,
        close=values,
        high=values,
        amount=values,
        turnover_rate=values,
        up_limit=values,
        toplist_flag=values,
        mf_elg_net=values,
        mf_total=values,
        universe=values.astype(bool),
        names={},
    )
    scores = values.copy()
    selections = pd.DataFrame(
        [
            {"signal_date": "20160104", "rank": 1, "ts_code": "000001.SZ", "score": 1.0},
            {"signal_date": "20160104", "rank": 2, "ts_code": "000002.SZ", "score": 0.5},
        ]
    )

    with np.testing.assert_raises_regex(DataContractError, "invalid open-to-open prices"):
        simulate_theoretical_returns(inputs, scores, selections, top_n=2)


def test_verifier_rejects_tampered_artifact(tmp_path: Path) -> None:
    end = "20160630"
    data_root = tmp_path / "raw"
    data_root.mkdir()
    _write_inputs(data_root, end)
    output = tmp_path / "outputs"
    build(data_root, "20160104", end, output)
    with (output / "index_nav.csv").open("a", encoding="utf-8") as handle:
        handle.write("\n")

    with np.testing.assert_raises_regex(AssertionError, "manifest byte count"):
        verify(output)
