"""Package the five 乌江望月 research screens through the strategy resource API."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from pprint import pformat

from app.strategy import wj_ids
from app.strategy.book_groups.install import Group, LocalTspClient, build_pack, import_groups
from app.strategy.wj01_install import strategy_group as wj01_group

_DAILY = (
    (wj_ids.WJ02, "wj02", "WJ02PanicReversal", "WJ02 · 恐慌反核（高标杀跌承接）",
     "收盘观察前期核心股急跌、触及跌停后回收及成交承接，按前期身位、反转质量、恐慌强度和流动性评分。", 500),
    (wj_ids.WJ03, "wj03", "WJ03IpoEffect", "WJ03 · 新股/次新赚钱效应",
     "收盘筛选次新板块赚钱效应、科技关键词、上市以来收盘新高及成交量价；科技分级使用可核对的代理。", 2000),
    (wj_ids.WJ04, "wj04", "WJ04FoldReversal", "WJ04 · 折叠反包（监管重压）",
     "收盘筛选前日涨停、当日冲高回落的高换手折叠形态，结合人气、历史反包次数和当日龙虎榜辅助评分。", 500),
)

_MINUTE_PARAMS = (
    ("opening_minutes", "开盘区间分钟数（09:31 起）", 15, 5, 30, 1),
    ("scan_end_minutes", "最晚触发分钟（09:30 起）", 60, 16, 120, 1),
    ("open_gap_min", "开盘跳空下限（小数）", 0.0, -0.05, 0.05, 0.005),
    ("open_gap_max", "开盘跳空上限（小数）", 0.05, 0.0, 0.20, 0.005),
    ("breakout_buffer", "突破缓冲（小数）", 0.002, 0.0, 0.05, 0.0005),
    ("vol_mult", "相对开盘均量的放量倍数", 1.5, 1.0, 10.0, 0.1),
    ("min_gain", "触发涨幅下限（小数）", 0.02, 0.0, 0.20, 0.005),
    ("max_gain", "触发涨幅上限（小数）", 0.09, 0.0, 0.20, 0.005),
)


def _common_meta(sid: str, name: str, description: str) -> dict:
    return {
        "id": sid, "name": name, "description": description,
        "tags": ["乌江望月", name.split()[0], "观察", "未回测"],
        "asset_types": ["stock"], "screener_only": True, "order_by": "score", "descending": True,
    }


def _strategy_source(helper: str, entry: str, meta: dict, *, minute: bool = False) -> str:
    backend = "minute_filter" if minute else "matrix_native"
    init = "" if minute else f"MATRIX_STRATEGY = {entry}()\n"
    return (
        f"from {helper} import {entry}\n\n"
        f"META = {pformat(meta, sort_dicts=False, width=100)}\n"
        f"EXECUTION_BACKEND = {backend!r}\n"
        f"{init}ENTRY_SIGNALS = []\nEXIT_SIGNALS = []\n"
    )


def strategy_group() -> Group:
    base = wj01_group()
    sources = dict(base.files)
    for sid, prefix, entry, name, description, price_max in _DAILY:
        helper = f"_book_sentiment_{prefix}_rules"
        sources[f"{helper}.py"] = Path(__file__).with_name(f"{prefix}_rules.py").read_text(encoding="utf-8")
        meta = _common_meta(sid, name, description + "候选用于观察，执行规则待单独验证。")
        meta.update(
            timeframes=["1d"], limit=30, params=[],
            basic_filter={
                "boards": ["沪主板", "深主板", "创业板", "科创板"], "exclude_st": True,
                "price_min": 2.0, "price_max": price_max, "amount_min": 5e8,
            },
        )
        sources[f"{sid}.py"] = _strategy_source(helper, entry, meta)
    meta = _common_meta(
        wj_ids.WJ05, "WJ05 · 盘中半路突破（分钟）",
        "观察早盘完整开盘区间后的放量突破、累计均价、跳空及涨幅，显示首次触发价和保护参考。"
        "打板、加仓和做 T 属于文档的人工观察规则。",
    )
    meta.update(
        timeframes=["1m"], daily_history_bars=2, exact_minute_date=True, minute_entry_fill="next_open",
        basic_filter={"enabled": False}, limit=50,
        params=[
            {"id": key, "label": label, "type": "int" if isinstance(default, int) else "float",
             "default": default, "min": lo, "max": hi, "step": step}
            for key, label, default, lo, hi, step in _MINUTE_PARAMS
        ],
    )
    helper = "_book_sentiment_wj05_rules"
    sources[f"{helper}.py"] = Path(__file__).with_name("wj05_rules.py").read_text(encoding="utf-8")
    sources[f"{wj_ids.WJ05}.py"] = _strategy_source(helper, "filter_minute_history", meta, minute=True)
    return Group(base.name, sources)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:3018")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--output", type=Path)
    mode.add_argument("--install", action="store_true")
    args = parser.parse_args()
    groups = (strategy_group(),)
    if args.output:
        with args.output.open("xb") as output:
            output.write(build_pack(groups))
        return
    result = import_groups(LocalTspClient(args.base_url), groups, apply=args.install)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
