"""Build or import the base and enhanced observation cards through TSP resources."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from pprint import pformat

from app.strategy.book_groups.install import Group, LocalTspClient, build_pack, import_groups
from app.strategy.leader_board import FLOW_STRATEGIES, STRATEGIES
from app.strategy.leader_board_flow_rules import FLOW_DEFAULTS
from app.strategy.leader_board_rules import DEFAULTS


def strategy_group() -> Group:
    shared = Path(__file__).with_name("leader_board_rules.py").read_text(encoding="utf-8")
    flow_rules = Path(__file__).with_name("leader_board_flow_rules.py").read_text(encoding="utf-8")
    files = {"_leader_board_rules.py": shared, "_leader_board_flow_rules.py": flow_rules}
    for strategy_id, boards in {**STRATEGIES, **FLOW_STRATEGIES}.items():
        setup = DEFAULTS[boards]
        enhanced = strategy_id in FLOW_STRATEGIES
        helper, function = ("_leader_board_flow_rules", "screen_flow") if enhanced else ("_leader_board_rules", "screen")
        meta = {
            "id": strategy_id,
            "name": ("一进二" if boards == 1 else "二进三") + " · 竞价确认打板",
            "description": "上一交易日换手封板及主线过滤，开盘集合竞价终态和早盘首个分钟封板确认。结果用于观察。",
            "asset_types": ["stock"], "timeframes": ["1m"], "screener_only": True,
            # The generic amount floor treats a minute amount as a whole-day amount.
            "basic_filter": {"enabled": False},
            "daily_history_bars": 5, "exact_minute_date": True, "order_by": "score", "limit": 10,
            "tags": ["龙头接力", "竞价", "观察"],
            "params": [
                {"id": "gap_min", "label": "最低竞价高开（%）", "type": "float", "default": setup.gap_min,
                 "min": 0.0, "max": 8.0, "step": 0.5},
                {"id": "gap_max", "label": "最高竞价高开（%）", "type": "float", "default": setup.gap_max,
                 "min": 1.0, "max": 9.0, "step": 0.5},
                {"id": "amount_ratio_min", "label": "最低竞价额占昨成交额（%）", "type": "float",
                 "default": setup.amount_ratio_min, "min": 0.5, "max": 10.0, "step": 0.5},
            ],
        }
        if enhanced:
            flow = FLOW_DEFAULTS[boards]
            meta["name"] = ("一进二" if boards == 1 else "二进三") + " · 承接量能增强"
            meta["description"] = "区分首封和开板回封，核对分时承接、同刻放量、题材共振和可对账的主动成交。结果用于观察。"
            meta["params"].extend([
                {"id": "same_time_volume_min", "label": "最低同时段累计量倍数", "type": "float",
                 "default": flow.same_time_volume_min, "min": 1.0, "max": 4.0, "step": 0.05},
                {"id": "above_vwap_pct", "label": "最低均价上方分钟占比（%）", "type": "float",
                 "default": flow.above_vwap_pct, "min": 50.0, "max": 95.0, "step": 5.0},
                {"id": "max_reseal_minutes", "label": "最长开板后回封分钟数", "type": "int",
                 "default": flow.max_reseal_minutes, "min": 1, "max": 8, "step": 1},
                {"id": "require_orderflow", "label": "仅保留逐笔主动买量确认", "type": "bool", "default": False},
            ])
        files[f"{strategy_id}.py"] = (
            f"from {helper} import {function}\n\n"
            f"META = {pformat(meta, sort_dicts=False, width=100)}\n\n"
            "EXECUTION_BACKEND = 'minute_filter'\nENTRY_SIGNALS = []\nEXIT_SIGNALS = []\n\n"
            "def filter_minute_history(minutes, params, *, daily=None):\n"
            f"    return {function}(minutes, params, boards={boards})\n"
        )
    return Group("打板策略", files)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:3018")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--output", type=Path)
    mode.add_argument("--install", action="store_true")
    args = parser.parse_args()
    group = (strategy_group(),)
    if args.output:
        with args.output.open("xb") as stream:
            stream.write(build_pack(group))
        return
    result = import_groups(LocalTspClient(args.base_url), group, apply=args.install)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
