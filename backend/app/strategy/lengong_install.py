"""Install the cold-funnel v1.2 reference-signal strategy through local TSP APIs."""

from __future__ import annotations

import argparse
import json
import re
from datetime import datetime
from pathlib import Path
from pprint import pformat

from app.services.fs_utils import atomic_write_text
from app.strategy.book_groups.install import Group, LocalTspClient, build_pack, import_groups
from app.strategy.lengong_inputs import STRATEGY_ID, _read_json, validate_report

GROUP_NAME = "冷宫"


def load_snapshots(source_dir: Path) -> list[dict]:
    rows = []
    # A small immutable install-time snapshot also works on an already-running
    # backend before its next restart. The service adapter reads all newer dates.
    reports = [path for path in sorted(source_dir.glob("scan_v12_*.json"))
               if re.fullmatch(r"scan_v12_\d{8}\.json", path.name)][-20:]
    if not reports:
        raise ValueError("参考目录没有 v1.2 日报")
    for path in reports:
        day = datetime.strptime(path.stem[-8:], "%Y%m%d").date()
        rows.extend(validate_report(_read_json(path), day))
    return rows


def strategy_group(snapshots: list[dict] | None = None) -> Group:
    meta = {
        "id": STRATEGY_ID,
        "name": "冷宫漏斗 v1.2",
        "description": (
            "冷宫 quiet：近250交易日涨停至少3次，近60交易日无涨停；日线量价、"
            "MA120/200趋势与历史位置筛选，按市场、申万PIT行业、辨识度、均线及共振五因子取前4。"
            "采用原研究逐日验算的最终名单及原始1.30权重总分。计划T+1开盘入场，"
            "开盘涨停/停牌放弃；买入次日起以无滑点入场开盘价的93%止损，"
            "第10个交易日收盘退出，最多4只各约25%。当前为精确信号观察版。"
        ),
        "asset_types": ["stock"], "timeframes": ["1d"], "screener_only": True,
        "tags": ["冷宫", "回调低吸", "波段", "参考信号"],
        "scoring": {}, "order_by": "lg_score", "descending": True, "limit": 4,
        "params": [], "sizing_score_kind": "none",
    }
    records = [
        {key: value for key, value in row.items() if key not in {"name", "close"}}
        for row in snapshots or []
    ]
    code = (
        "import polars as pl\n\n"
        f"META = {pformat(meta, sort_dicts=False, width=110)}\n"
        "BASIC_FILTER = {'enabled': False}\n"
        "LOOKBACK_DAYS = 2\n"
        "STOP_LOSS = -0.07\nMAX_HOLD_DAYS = 10\n"
        "ENTRY_SIGNALS = []\nEXIT_SIGNALS = []\n\n"
        f"REFERENCE_ROWS = {pformat(records, sort_dicts=False, width=110)}\n\n"
        "def filter_history(df, params):\n"
        "    if not REFERENCE_ROWS:\n"
        "        return df.head(0)\n"
        "    reference = pl.DataFrame(REFERENCE_ROWS).with_columns(pl.col('date').str.to_date())\n"
        "    return df.join(reference, on=['symbol', 'date'], how='inner')\n"
    )
    return Group(GROUP_NAME, {f"{STRATEGY_ID}.py": code})


def configure_source(data_dir: Path, source_dir: Path) -> None:
    root = Path(data_dir) / "user_data" / "lengong"
    root.mkdir(parents=True, exist_ok=True)
    atomic_write_text(root / "config.json", json.dumps({"source_dir": str(source_dir.resolve())}, ensure_ascii=False, indent=2))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-dir", type=Path, required=True, help="Reference screener/out directory")
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--base-url", default="http://127.0.0.1:3018")
    parser.add_argument("--install", action="store_true", help="Install group and configure its reference source")
    parser.add_argument("--output", type=Path, help="Write an importable resource pack instead of calling the API")
    args = parser.parse_args()
    if not args.source_dir.is_dir():
        raise ValueError("参考报告目录不存在")
    snapshots = load_snapshots(args.source_dir)
    group = (strategy_group(snapshots),)
    if args.output:
        with args.output.open("xb") as stream:
            stream.write(build_pack(group))
        return
    report = import_groups(LocalTspClient(args.base_url), group, apply=args.install)
    if args.install:
        configure_source(args.data_dir, args.source_dir)
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
