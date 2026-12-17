"""Package the WJ01 strongest-core strategy for the TSP resource API."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from pprint import pformat

from app.strategy.book_groups.install import Group, LocalTspClient, build_pack, import_groups

GROUP_NAME = "乌江望月"
STRATEGY_ID = "book_sentiment_wj01_strongest_core"
DESCRIPTION = (
    "乌江望月 WJ01「最强核心」研究筛选版：T日收盘依据环境、主线和个股强度过滤，"
    "再按六项加权 CoreScore 排序。该规格是自研的隔夜主线核心子策略，阈值仍未回测。"
    "数据不完整时不输出候选。本页只提供候选观察，尚未启用 9:25 竞价下单、T+2 收盘退出和模拟盘。"
)


def _strategy_source() -> str:
    meta = {
        "id": STRATEGY_ID,
        "name": "WJ01 · 乌江望月最强核心",
        "description": DESCRIPTION,
        "tags": [GROUP_NAME, "WJ01", "主线核心", "未回测"],
        "asset_types": ["stock"],
        "timeframes": ["1d"],
        "screener_only": True,
        "basic_filter": {
            "boards": ["沪主板", "深主板", "创业板", "科创板"],
            "exclude_st": True,
            "price_min": 2.0,
            "price_max": 500.0,
            "amount_min": 5e8,
        },
        "daily_history_bars": 120,
        "order_by": "score",
        "descending": True,
        "limit": 30,
        "params": [],
    }
    docstring = f'"""{DESCRIPTION}"""'
    return (
        docstring + "\n"
        + "from _book_sentiment_wj01_rules import WJ01StrongestCore\n\n"
        + "META = " + pformat(meta, sort_dicts=False, width=100) + "\n"
        + "EXECUTION_BACKEND = 'matrix_native'\n"
        + "MATRIX_STRATEGY = WJ01StrongestCore()\n"
        + "ENTRY_SIGNALS = ['signal_book_sentiment_wj01_strongest_core']\n"
        + "EXIT_SIGNALS = []\n"
    )


def strategy_group() -> Group:
    rules = Path(__file__).with_name("wj01_rules.py").read_text(encoding="utf-8")
    return Group(GROUP_NAME, {
        "_book_sentiment_wj01_rules.py": rules,
        f"{STRATEGY_ID}.py": _strategy_source(),
    })


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:3018")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--output", type=Path)
    mode.add_argument("--install", action="store_true", help="Import and group this research-only screener strategy")
    options = parser.parse_args()
    group = (strategy_group(),)
    if options.output:
        with options.output.open("xb") as stream:
            stream.write(build_pack(group))
        return
    result = import_groups(LocalTspClient(options.base_url), group, apply=options.install)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
