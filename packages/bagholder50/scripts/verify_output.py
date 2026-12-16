"""Verify a generated Bagholder 50 output bundle without accessing Tushare."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from bagholder50.model import BASE_DATE, COMPONENTS, TOP_N


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _require_columns(frame: pd.DataFrame, columns: tuple[str, ...], name: str) -> None:
    missing = [column for column in columns if column not in frame.columns]
    if missing:
        raise AssertionError(f"{name} missing columns: {missing}")


def verify(output_dir: str | Path) -> int:
    output = Path(output_dir).resolve()
    required = (
        "metadata.json",
        "manifest.json",
        "daily_returns.csv",
        "selection.csv",
        "index_ohlc.csv",
        "index_nav.csv",
    )
    failures: list[str] = []
    for name in required:
        if not (output / name).is_file():
            failures.append(f"missing {name}")
    if failures:
        raise AssertionError("; ".join(failures))

    meta = json.loads((output / "metadata.json").read_text(encoding="utf-8"))
    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    returns = pd.read_csv(output / "daily_returns.csv")
    selection = pd.read_csv(output / "selection.csv", dtype={"signal_date": str, "ts_code": str})
    ohlc = pd.read_csv(output / "index_ohlc.csv")
    nav = pd.read_csv(output / "index_nav.csv")
    _require_columns(
        returns,
        ("date", "signal_date", "entry_date", "exit_date", "long_return", "n_selected", "n_holdings"),
        "daily_returns.csv",
    )
    _require_columns(selection, ("signal_date", "rank", "ts_code", "score"), "selection.csv")
    _require_columns(ohlc, ("date", "open", "close"), "index_ohlc.csv")
    _require_columns(nav, ("date", "open", "close", "cumulative_return", "drawdown"), "index_nav.csv")

    manifest_files = manifest.get("files", {})
    optional_artifacts = ("scores_latest.csv", "selection_factors.csv")
    declared_optional = [name for name in optional_artifacts if name in manifest_files]
    if declared_optional and len(declared_optional) != len(optional_artifacts):
        failures.append("research export manifest must include both optional files")
    for name in [item for item in required if item != "manifest.json"] + declared_optional:
        path = output / name
        if not path.is_file():
            failures.append(f"missing {name}")
            continue
        record = manifest_files.get(name, {})
        if record.get("bytes") != path.stat().st_size:
            failures.append(f"manifest byte count for {name}")
        if record.get("sha256") != _sha256(path):
            failures.append(f"manifest SHA-256 for {name}")
    if bool(declared_optional) != bool(manifest.get("research_exports", False)):
        failures.append("research export manifest flag")

    returns_values = pd.to_numeric(returns["long_return"], errors="coerce").to_numpy(dtype="float64")
    selection_sizes = selection.groupby("signal_date").size()
    rank_sets = selection.groupby("signal_date")["rank"].apply(lambda values: set(pd.to_numeric(values)))
    unique_codes = selection.groupby("signal_date")["ts_code"].nunique()
    ohlc_dates = pd.to_datetime(ohlc["date"], errors="coerce")
    checks = [
        (meta.get("index_name_en") == "Bagholder 50", "index name"),
        (meta.get("components") == list(COMPONENTS), "frozen components"),
        (meta.get("base_date") == BASE_DATE.strftime("%Y-%m-%d"), "base date"),
        (len(selection) > 0 and (selection_sizes == TOP_N).all(), "50 names per signal date"),
        (
            len(rank_sets) > 0 and rank_sets.map(lambda values: values == set(range(1, TOP_N + 1))).all(),
            "rank set 1..50",
        ),
        (len(unique_codes) > 0 and (unique_codes == TOP_N).all(), "unique names per signal date"),
        (not returns.empty and np.isfinite(returns_values).all(), "finite return vector"),
        ((pd.to_numeric(returns["n_selected"]) == TOP_N).all(), "50 selected names per return"),
        ((pd.to_numeric(returns["n_holdings"]) == TOP_N).all(), "50 holdings per return"),
        (not ohlc.empty and ohlc.iloc[0]["date"] == BASE_DATE.strftime("%Y-%m-%d"), "index base row"),
        (ohlc["close"].gt(0).all(), "positive index levels"),
        (
            ohlc_dates.notna().all() and ohlc_dates.is_monotonic_increasing and not ohlc_dates.duplicated().any(),
            "ordered unique index dates",
        ),
        (len(nav) == len(ohlc), "NAV row parity"),
        (nav["date"].equals(ohlc["date"]), "NAV date parity"),
        (np.allclose(nav["close"], ohlc["close"], equal_nan=False), "NAV value parity"),
        (manifest.get("signal_rows") == len(selection), "manifest signal row count"),
        (manifest.get("return_rows") == len(returns), "manifest return row count"),
        (meta.get("data", {}).get("raw_snapshot_in_repository") is False, "raw data excluded"),
        (meta.get("data", {}).get("token_in_repository") is False, "token excluded"),
    ]
    if len(declared_optional) == len(optional_artifacts):
        latest_scores = pd.read_csv(
            output / "scores_latest.csv",
            dtype={"signal_date": str, "ts_code": str},
        )
        selection_factors = pd.read_csv(
            output / "selection_factors.csv",
            dtype={"signal_date": str, "ts_code": str},
        )
        latest_columns = ("signal_date", "rank", "ts_code", "score", "name")
        factor_columns = ("signal_date", "rank", "ts_code", "name", "score", *COMPONENTS)
        _require_columns(latest_scores, latest_columns, "scores_latest.csv")
        _require_columns(selection_factors, factor_columns, "selection_factors.csv")
        latest_score_values = pd.to_numeric(latest_scores["score"], errors="coerce").to_numpy(dtype="float64")
        factor_values = selection_factors[list(COMPONENTS)].apply(pd.to_numeric, errors="coerce")
        factor_scores = pd.to_numeric(selection_factors["score"], errors="coerce").to_numpy(dtype="float64")
        computed_scores = factor_values.mean(axis=1).to_numpy(dtype="float64")
        latest_ranks = pd.to_numeric(latest_scores["rank"], errors="coerce")
        factor_ranks = pd.to_numeric(selection_factors["rank"], errors="coerce")
        latest_dates = latest_scores["signal_date"].dropna().unique()
        factors_match = selection_factors[
            ["signal_date", "rank", "ts_code"]
        ].equals(selection[["signal_date", "rank", "ts_code"]])
        checks.extend([
            (not latest_scores.empty and np.isfinite(latest_score_values).all(), "finite latest full-universe scores"),
            (len(latest_scores) >= TOP_N, "complete latest score universe"),
            (latest_dates.tolist() == [str(meta.get("data_end_date", "")).replace("-", "")], "latest score date"),
            (not latest_scores["ts_code"].duplicated().any(), "unique latest score symbols"),
            (latest_ranks.tolist() == list(range(1, len(latest_scores) + 1)), "latest score ranks"),
            (
                latest_score_values.tolist() == sorted(latest_score_values.tolist(), reverse=True),
                "latest scores sorted descending",
            ),
            (len(selection_factors) == len(selection), "Top50 factor row count"),
            (factors_match, "Top50 factor rows match official selection"),
            (factor_ranks.notna().all(), "Top50 factor ranks are present"),
            (
                factor_values.notna().all().all()
                and ((factor_values >= 0) & (factor_values <= 1)).all().all(),
                "Top50 factor percentiles are valid",
            ),
            (
                np.isfinite(factor_scores).all()
                and np.allclose(factor_scores, computed_scores, rtol=1e-5, atol=1e-6),
                "Top50 composite matches factor percentiles",
            ),
        ])
    for ok, label in checks:
        if not ok:
            failures.append(label)
    if failures:
        raise AssertionError("; ".join(failures))
    check_count = len(checks) + 2 * (len(required) - 1)
    print(f"verified {check_count}/{check_count} checks: {output}")
    return check_count


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", default="outputs/bagholder50")
    args = parser.parse_args()
    verify(args.output_dir)


if __name__ == "__main__":
    main()
