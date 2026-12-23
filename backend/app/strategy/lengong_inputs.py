"""Read the dated, verified output of the cold-funnel reference screener."""

from __future__ import annotations

import json
import math
import re
from datetime import date
from pathlib import Path

import polars as pl

STRATEGY_ID = "lengong_funnel_v12"
LENGONG_UNAVAILABLE_PREFIX = "冷宫信号未就绪"
MAX_REPORT_BYTES = 2 * 1024 * 1024

WEIGHTS = {"env": .25, "sector": .35, "recog": .25, "ma": .25, "res": .20}
PARAMETERS = {
    "min_listing": 120, "min_price": 2.0, "min_amt20": 5e7, "min_fmv": 2e9,
    "lg_lu250": 3, "lg_max_streak": 2, "lg_mode": "quiet",
    "d_dist_lo": -.03, "d_dist_hi": .10, "d_mom5_max": .10,
    "d_turn_lo": 1.1, "d_turn_hi": 1.8, "d_amt_lo": 1.0, "d_amt_hi": 2.5,
    "d_boards20_max": 1, "d_streak_max": 0, "use_daily": True,
    "use_weekly": True, "wk_ma": 120, "wk_slope": 20, "wk_ma200_ratio": .98,
    "use_monthly": True, "m_lookback": 2500, "m_min_hist": 250,
    "m_near_high": .90, "m_pos_max": .85, "use_lengong": True,
    "res_scope": "lg", "res_min_sector": 2, "persist_days": 5, "persist_min": 2,
    "res_flag": "any", "w_env": .25, "w_sector": .35, "w_recog": .25,
    "w_ma": .25, "w_res": .20, "env_mode": "ratio", "top_n": 4, "score_scope": "lg",
}
FACTOR_NAMES = {"env": "f_env", "sector": "f_sec", "recog": "f_recog", "ma": "f_ma", "res": "f_res"}


def _root(data_dir: Path) -> Path:
    return Path(data_dir) / "user_data" / "lengong"


def _read_json(path: Path, *, limit: int = MAX_REPORT_BYTES) -> dict:
    with path.open("rb") as stream:
        payload = stream.read(limit + 1)
    if not payload or len(payload) > limit:
        raise ValueError("文件为空或超出大小限制")
    value = json.loads(payload.decode("utf-8-sig"))
    if not isinstance(value, dict):
        raise ValueError("报告须为 JSON 对象")
    return value


def reference_file(data_dir: Path, as_of: date) -> Path:
    root = _root(data_dir)
    filename = f"scan_v12_{as_of:%Y%m%d}.json"
    config = root / "config.json"
    if config.is_file():
        source_dir = _read_json(config, limit=16_384).get("source_dir")
        if not isinstance(source_dir, str) or not Path(source_dir).is_absolute():
            raise ValueError("冷宫来源目录配置无效")
        external = Path(source_dir) / filename
        if external.is_file():
            return external
    local = root / "signals" / filename
    if not local.is_file():
        raise FileNotFoundError(filename)
    return local


def source_fingerprint(data_dir: Path, as_of: date) -> tuple | None:
    config = _root(data_dir) / "config.json"
    if not config.exists() and not (_root(data_dir) / "signals").exists():
        return None
    try:
        path = reference_file(data_dir, as_of)
        stat = path.stat()
        return (str(path), stat.st_mtime_ns, stat.st_size)
    except (OSError, ValueError):
        return ("missing", as_of.isoformat())


def _number(value, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{field} 缺少有效数值")
    return float(value)


def _symbol(code) -> str:
    if not isinstance(code, str) or not re.fullmatch(r"\d{6}", code):
        raise ValueError("标的代码无效")
    if code.startswith(("60", "68")):
        return code + ".SH"
    if code.startswith(("00", "30")):
        return code + ".SZ"
    raise ValueError("报告包含非沪深 A 股标的")


def validate_report(report: dict, as_of: date) -> list[dict]:
    """Accept only the v1.2 reference producer's verified final list."""
    day = as_of.isoformat()
    meta, verification = report.get("meta"), report.get("score_verify")
    if not isinstance(meta, dict) or meta.get("variant") != "v1.2" or meta.get("date") != day or meta.get("data_end") != day:
        raise ValueError("版本或报告日期与目标交易日不一致")
    params = meta.get("params")
    if not isinstance(params, dict) or any(params.get(key) != value for key, value in PARAMETERS.items()):
        raise ValueError("参数与冷宫漏斗 v1.2 规格不一致")
    if not isinstance(verification, dict) or any(verification.get(key) is not True for key in ("passed", "order_match", "final_set_match")):
        raise ValueError("原始评分验算未通过")
    if verification.get("weights") != {f"w_{name}": w for name, w in WEIGHTS.items()}:
        raise ValueError("评分权重不一致")
    final = report.get("final_list")
    counts = report.get("funnel_counts")
    trade_plan = report.get("trade_plan")
    if not isinstance(final, list) or len(final) > 4 or not isinstance(counts, dict) or counts.get("final") != len(final):
        raise ValueError("最终名单与漏斗计数不一致")
    if not isinstance(trade_plan, dict) or trade_plan.get("basis_date") != day:
        raise ValueError("交易计划信号日期不一致")
    next_day = trade_plan.get("t_plus_1_date")
    if next_day is not None and (not isinstance(next_day, str) or date.fromisoformat(next_day) <= as_of):
        raise ValueError("下一交易日无效")
    plans = trade_plan.get("plans")
    if not isinstance(plans, list) or len(plans) != len(final):
        raise ValueError("交易计划与最终名单不一致")
    rows = []
    seen: set[str] = set()
    last_score = float("inf")
    for rank, (item, plan) in enumerate(zip(final, plans, strict=True), start=1):
        if not isinstance(item, dict) or not isinstance(plan, dict) or item.get("rank") != rank or plan.get("code") != item.get("code"):
            raise ValueError("最终名单排名与交易计划不一致")
        symbol = _symbol(item.get("code"))
        score = _number(item.get("score_stored_f64", item.get("score")), "原始分")
        display = _number(item.get("score"), "展示分")
        close = _number(item.get("close"), "参考收盘价")
        if symbol in seen or score > last_score or not -.00001 <= score <= 1.30001 or abs(score - display) > 1e-6 or close <= 0:
            raise ValueError("原始评分、价格或排序无效")
        factors, contributions = item.get("factors"), item.get("contributions")
        if not isinstance(factors, dict) or not isinstance(contributions, dict):
            raise ValueError("缺少五因子评分分解")
        factor_values = {name: _number(factors.get(FACTOR_NAMES[name]), name) for name in WEIGHTS}
        contribution_values = {name: _number(contributions.get(f"c_{'sec' if name == 'sector' else name}"), name) for name in WEIGHTS}
        if any(not 0 <= value <= 1 for value in factor_values.values()):
            raise ValueError("五因子分数越界")
        if any(abs(contribution_values[key] - factor_values[key] * weight) > 0.0001 for key, weight in WEIGHTS.items()):
            raise ValueError("单因子加权贡献不一致")
        tie = _number(item.get("tie"), "并列排序项")
        if abs(sum(contribution_values.values()) + tie - score) > 0.0002:
            raise ValueError("评分贡献与原始分不一致")
        name = item.get("name")
        if not isinstance(name, str) or not name:
            raise ValueError("股票名称缺失")
        rows.append({
            "symbol": symbol, "name": name, "date": day, "close": close,
            "score": display, "lg_score": score, "lg_rank": rank, "lg_final": True,
            "lg_reference_close": close, "lg_sw_l1": str(item.get("sw_l1") or ""),
            "lg_reference_date": day, "lg_data_mode": str(meta.get("data_mode") or "panel"),
            "lg_entry": "下一交易日开盘，开盘涨停、停牌或仓位已满时放弃",
            "lg_exit": "买入次日起以无滑点开盘参考价×0.93止损；第10个交易日收盘退出",
            "lg_next_trade_date": next_day,
            **{f"lg_{FACTOR_NAMES[k]}": v for k, v in factor_values.items()},
            **{f"lg_c_{'sec' if k == 'sector' else k}": v for k, v in contribution_values.items()},
            "lg_tie": tie,
        })
        seen.add(symbol)
        last_score = score
    codes = [item["code"] for item in final]
    if verification.get("stored_final_codes") != codes or verification.get("recomputed_final_codes") != codes:
        raise ValueError("评分验算最终代码与报告名单不一致")
    return rows


def prepare_lengong_observations(data_dir: Path, current: pl.DataFrame | None, as_of: date) -> tuple[list[dict], list[str]]:
    try:
        rows = validate_report(_read_json(reference_file(data_dir, as_of)), as_of)
    except (OSError, ValueError, OverflowError) as exc:
        return [], [f"{LENGONG_UNAVAILABLE_PREFIX}：{as_of.isoformat()}，{exc}"]
    market_rows = {}
    if current is not None and not current.is_empty() and {"symbol", "date"} <= set(current.columns):
        market_rows = {row["symbol"]: row for row in current.filter(
            (pl.col("date") == as_of) & pl.col("symbol").is_in([row["symbol"] for row in rows])
        ).to_dicts()}
    output = [{**market_rows.get(row["symbol"], {}), **row} for row in rows]
    return output, [f"冷宫 v1.2 精确日期信号 {as_of.isoformat()}，参考报告验算通过，最终候选 {len(output)} 只"]
