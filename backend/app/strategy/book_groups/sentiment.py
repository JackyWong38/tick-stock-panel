"""Importable resources for strategy group seven, 情绪流龙头战法."""

from __future__ import annotations

from pathlib import Path
from pprint import pformat

from .leader_confirmation import STRATEGY_ID as CLOSE_CONFIRMATION_ID, render_strategy

GROUP_NAME = "情绪流龙头战法"
STRATEGY_IDS = tuple(f"book_sentiment_e{i:02d}" for i in range(1, 12))

_DESCRIPTIONS = {
    "E01": "冰点新题材首板观察。日线可列出首板形态；正式信号还要连续两日 S≤25、周期冰点计数≥2、题材新颖、指数不再创新低。缺全市场情绪/题材字段时仅为观察候选，不是入场指令。",
    "E02": "板块效应龙头确认观察。日线上涨停股列为观察候选；正式信号需升温情绪、T≥70、题材涨停≥3、龙头分≥80及分钟先封板排序。",
    "E03": "板块效应后的第二次机会观察。用日线回踩后再上攻或收盘封板列候选；正式信号需昨日涨停溢价、题材与龙头数据。",
    "E04": "龙头二板/三板观察。日线计算连板候选；等效板数使用逐日交易所涨跌幅规则换算，20%板最多两板，30%板剔除。题材/情绪字段缺失时不是正式入场信号。",
    "E05": "超预期人气股观察。按日线高开幅度、封板、成交量变化列候选；9:45前封板只能由分钟数据确认。",
    "E06": "反包形态观察。必须有收盘涨停、吞没前一根阴线实体，且近期有前龙涨停记录；龙头身份和板块延续仍需确认。日线结果不是盘中买点。",
    "E07": "分歧转一致观察。按日线低开/宽幅震荡后收盘涨停列候选；盘中回封、封单及VWAP仍需分钟/盘口确认。",
    "E08": "低位潜在龙头观察。按60日低位距离和首板列候选；三阳对三阴形态、题材新颖及评分需要人工复核。",
    "E09": "补涨龙头观察。需现有题材排名源标记为非首位；主龙头高度/强度和情绪字段缺失时只作候选。",
    "E10": "分钟开盘区间突破观察。情绪上下文可附同日扶摇竞价快照的真实价格、竞价量与昨量比例；阶段、昨日涨停溢价、龙头身份或开盘后不破竞价低点缺失时仍为观察。",
    "E11": "卡位龙头观察。日线仅能找出现有题材排名的后排涨停候选；先封板顺序、相对老龙头封单强度和老龙头未倒下均需分钟/盘口确认。",
}


def _render_strategy(setup: str, strategy_id: str) -> str:
    setup_num = int(setup[1:])
    meta = {
        "id": strategy_id,
        "name": f"{setup} · 观察候选",
        "description": _DESCRIPTIONS[setup],
        "tags": [GROUP_NAME],
        "asset_types": ["stock"],
        "screener_only": True,
        "timeframes": ["1m"] if setup == "E10" else ["1d"],
        "daily_history_bars": 60 if setup == "E08" else 3,
        "order_by": "score",
        "descending": True,
        "limit": 100,
        "params": [],
    }
    if setup == "E10":
        meta["exact_minute_date"] = True
        meta["daily_history_bars"] = 5
        return (
            "from _book_sentiment_rules import filter_e10_observation\n\n"
            f"META = {pformat(meta, sort_dicts=False, width=100)}\n"
            "EXECUTION_BACKEND = 'minute_filter'\n"
            "filter_minute_history = filter_e10_observation\n"
            "ENTRY_SIGNALS = []\nEXIT_SIGNALS = []\n"
        )
    return (
        "from _book_sentiment_rules import SentimentMatrixStrategy\n\n"
        f"META = {pformat(meta, sort_dicts=False, width=100)}\n"
        "EXECUTION_BACKEND = 'matrix_native'\n"
        f"MATRIX_STRATEGY = SentimentMatrixStrategy('E{setup_num:02d}')\n"
        f"ENTRY_SIGNALS = ['signal_book_sentiment_e{setup_num:02d}_observation', "
        f"'signal_book_sentiment_e{setup_num:02d}_confirmed']\n"
        "EXIT_SIGNALS = [\n"
        "    'signal_book_sentiment_x1_board_failure',\n"
        "    'signal_book_sentiment_x3_theme_weakening',\n"
        "    'signal_book_sentiment_x4_black_swan',\n"
        "    'signal_book_sentiment_x5_climax',\n"
        "]\n"
    )


def resources() -> dict[str, str]:
    """Return resource file names to UTF-8 Python source for the resource API."""
    source_dir = Path(__file__).parent
    result = {
        "_book_sentiment_rules.py": (source_dir / "sentiment_rules.py").read_text(encoding="utf-8")
    }
    for number, strategy_id in enumerate(STRATEGY_IDS, start=1):
        setup = f"E{number:02d}"
        result[f"{strategy_id}.py"] = _render_strategy(setup, strategy_id)
    result[f"{CLOSE_CONFIRMATION_ID}.py"] = render_strategy()
    return result
