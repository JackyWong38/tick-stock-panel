"""Build the reproducible Bagholder 50 signal, return vector, and index bundle."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from bagholder50.data import DataStore
from bagholder50.model import (
    BASE_DATE,
    BASE_POINT,
    COMPONENTS,
    TOP_N,
    build_index_frame,
    build_scores,
    compute_components,
    metadata,
    prepare_inputs,
    simulate_theoretical_returns,
)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _atomic_write(path: Path, write) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    os.close(descriptor)
    temporary_path = Path(temporary_name)
    try:
        write(temporary_path)
        os.replace(temporary_path, path)
    finally:
        temporary_path.unlink(missing_ok=True)


def _research_exports(
    scores: pd.DataFrame,
    research_rows: list[dict[str, object]],
    *,
    latest_date: str,
    names: dict[str, str],
) -> tuple[pd.DataFrame, pd.DataFrame]:
    latest_scores = scores.loc[latest_date].dropna().sort_values(ascending=False, kind="mergesort")
    latest = pd.DataFrame(
        {
            "signal_date": latest_date,
            "rank": range(1, len(latest_scores) + 1),
            "ts_code": latest_scores.index.astype(str),
            "score": latest_scores.to_numpy(dtype="float64"),
            "name": [names.get(str(code), "") for code in latest_scores.index],
        }
    )
    factor_columns = ["signal_date", "rank", "ts_code", "score", *COMPONENTS, "name"]
    factors = pd.DataFrame(research_rows, columns=factor_columns)
    if len(latest) < TOP_N or len(factors) == 0:
        raise ValueError("research exports require a complete score universe and Top50 selection history")
    return latest, factors


def build(
    data_root: str | Path,
    start: str,
    end: str,
    output_dir: str | Path,
    *,
    research_exports: bool = False,
) -> dict:
    start = pd.Timestamp(str(start)).strftime("%Y%m%d")
    end = pd.Timestamp(str(end)).strftime("%Y%m%d")
    if pd.Timestamp(start) != BASE_DATE:
        raise ValueError(f"start must equal the fixed base date {BASE_DATE.date()}")
    if pd.Timestamp(end) < BASE_DATE:
        raise ValueError("end must not be earlier than start")
    store = DataStore(data_root)
    inputs = prepare_inputs(store, start, end)
    sample_dates = [str(date) for date in inputs.dates if start <= str(date) <= end]
    store.require_trade_date_coverage("moneyflow", sample_dates)
    ranked_components = compute_components(inputs)
    research_rows: list[dict[str, object]] | None = [] if research_exports else None
    scores, selections = build_scores(
        inputs,
        start,
        end,
        ranked_components=ranked_components,
        research_rows=research_rows,
    )
    returns = simulate_theoretical_returns(inputs, scores, selections)
    index_frame = build_index_frame(returns, sample_dates)
    nav = index_frame.copy()
    nav["cumulative_return"] = nav["close"] / BASE_POINT - 1.0
    nav["drawdown"] = nav["close"] / nav["close"].cummax() - 1.0

    output = Path(output_dir).expanduser().resolve()
    output.mkdir(parents=True, exist_ok=True)
    _atomic_write(output / "daily_returns.csv", lambda path: returns.to_csv(path, index=False, encoding="utf-8-sig"))
    _atomic_write(output / "selection.csv", lambda path: selections.to_csv(path, index=False, encoding="utf-8-sig"))
    _atomic_write(output / "index_ohlc.csv", lambda path: index_frame.to_csv(path, index=False))
    _atomic_write(output / "index_nav.csv", lambda path: nav.to_csv(path, index=False))
    meta = metadata(index_frame, end=index_frame.iloc[-1]["date"])
    metadata_bytes = json.dumps(meta, ensure_ascii=False, indent=2).encode("utf-8")
    _atomic_write(output / "metadata.json", lambda path: path.write_bytes(metadata_bytes))
    artifact_names = [
        "daily_returns.csv",
        "index_nav.csv",
        "index_ohlc.csv",
        "metadata.json",
        "selection.csv",
    ]
    if research_exports:
        latest, factors = _research_exports(
            scores,
            research_rows or [],
            latest_date=str(scores.index[-1]),
            names=inputs.names,
        )
        _atomic_write(
            output / "scores_latest.csv",
            lambda path: latest.to_csv(path, index=False, encoding="utf-8-sig"),
        )
        _atomic_write(
            output / "selection_factors.csv",
            lambda path: factors.to_csv(path, index=False, encoding="utf-8-sig"),
        )
        artifact_names.extend(["scores_latest.csv", "selection_factors.csv"])
    manifest = {
        "project": "bagholder50",
        "methodology_version": meta["methodology_version"],
        "requested_start": start,
        "requested_end": end,
        "index_start": index_frame.iloc[0]["date"],
        "index_end": index_frame.iloc[-1]["date"],
        "signal_rows": len(selections),
        "return_rows": len(returns),
        "research_exports": research_exports,
        "files": {},
        "raw_data_in_repository": False,
        "tushare_token_in_repository": False,
    }
    for name in artifact_names:
        path = output / name
        manifest["files"][name] = {"bytes": path.stat().st_size, "sha256": _sha256(path)}
    manifest_bytes = (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    _atomic_write(output / "manifest.json", lambda path: path.write_bytes(manifest_bytes))
    print(json.dumps({"output_dir": str(output), "metadata": meta}, ensure_ascii=False, indent=2))
    return meta


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-root", default=None, help="normalized Tushare data root")
    parser.add_argument("--start", default="20160104")
    parser.add_argument("--end", required=True, help="last signal/index date, YYYYMMDD")
    parser.add_argument("--output-dir", default="outputs/bagholder50")
    parser.add_argument(
        "--research-exports",
        action="store_true",
        help="also export latest full-universe scores and historical Top50 factor ranks",
    )
    args = parser.parse_args()
    data_root = args.data_root or os.environ.get("BAGHOLDER50_DATA_ROOT", "data/raw")
    build(data_root, args.start, args.end, args.output_dir, research_exports=args.research_exports)


if __name__ == "__main__":
    main()
