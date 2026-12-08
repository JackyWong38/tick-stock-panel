"""Long-form, date-pinned market recap data assembly and interpretation."""
from __future__ import annotations

import asyncio
import json
import logging
import math
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from typing import Any

from app.services import market_catalog
from app.services.index_const import CORE_INDEX_NAMES, CORE_INDEX_SYMBOLS
from app.services.market_overview_builder import build_market_overview

logger = logging.getLogger(__name__)

_SECTIONS = (
    "资金与成交结构",
    "全A情绪广度与题材",
    "宽基/主题 ETF 量价",
    "两融与 ETF 申赎",
    "下一交易日情景观察",
)
_BROAD_ETF_WORDS = ("沪深300", "中证A500", "中证500", "中证1000", "中证2000", "上证50", "创业板", "科创50", "宽基")
_THEME_ETF_WORDS = (
    "半导体", "芯片", "人工智能", "算力", "机器人", "软件", "云计算", "通信", "数据", "传媒", "游戏",
    "证券", "银行", "军工", "医药", "医疗", "创新药", "新能源", "光伏", "储能", "电池", "汽车",
    "消费", "白酒", "煤炭", "有色", "黄金", "电力", "地产", "基建", "红利", "价值", "成长",
)
_JSON_START = re.compile(r"\{", re.MULTILINE)
_ETF_SAMPLE = (
    ("510300.SH", "沪深300ETF", "宽基"), ("510500.SH", "中证500ETF", "宽基"),
    ("512100.SH", "中证1000ETF", "宽基"), ("588000.SH", "科创50ETF", "宽基"),
    ("159915.SZ", "创业板ETF", "宽基"), ("563230.SH", "卫星ETF", "行业/主题"),
    ("512660.SH", "军工ETF", "行业/主题"), ("159516.SZ", "半导体设备ETF", "行业/主题"),
    ("562500.SH", "机器人ETF", "行业/主题"), ("512690.SH", "酒ETF", "行业/主题"),
)


def _finite(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _date_text(value: Any) -> str | None:
    if isinstance(value, (date, datetime)):
        return value.date().isoformat() if isinstance(value, datetime) else value.isoformat()
    if value is None:
        return None
    text = str(value)
    return text[:10] if len(text) >= 10 else text


def _pct(value: Any) -> str:
    number = _finite(value)
    return "—" if number is None else f"{number:+.2f}%"


def _rate_pct(value: Any) -> str:
    rate = _finite(value)
    return _pct(rate * 100) if rate is not None else "—"


def _amount_yi(value: Any) -> str:
    number = _finite(value)
    return "—" if number is None else f"{number / 100_000_000:.2f}"


def _number_text(value: Any, digits: int = 1) -> str:
    number = _finite(value)
    return "—" if number is None else f"{number:.{digits}f}"


def _query_ranked_daily(repo, table: str, symbols: tuple[str, ...] | list[str], as_of: date) -> list[tuple]:
    """Read only target-day rows and earlier bars for comparison; never relabel a stale close."""
    if not symbols:
        return []
    placeholders = ", ".join("?" for _ in symbols)
    sql = f"""
        WITH ranked AS (
            SELECT symbol, date, close, amount, volume,
                   row_number() OVER (PARTITION BY symbol ORDER BY date DESC) AS rn
            FROM {table}
            WHERE symbol IN ({placeholders}) AND date <= ?
        )
        SELECT symbol, date, close, amount, volume, rn
        FROM ranked
        WHERE rn <= 6
        ORDER BY symbol, rn
    """
    try:
        return list(repo.execute_all(sql, [*symbols, as_of]))
    except Exception:  # noqa: BLE001
        logger.debug("market recap could not read %s for %s", table, as_of, exc_info=True)
        return []


def _exact_ranked_rows(rows: list[tuple], as_of: date) -> dict[str, list[tuple]]:
    grouped: dict[str, list[tuple]] = {}
    for row in rows:
        symbol = str(row[0])
        grouped.setdefault(symbol, []).append(row)
    return {
        symbol: bars
        for symbol, bars in grouped.items()
        if bars and _date_text(bars[0][1]) == as_of.isoformat()
    }


def _read_indices(repo, as_of: date) -> list[dict]:
    bars_by_symbol = _exact_ranked_rows(_query_ranked_daily(repo, "kline_index_daily", CORE_INDEX_SYMBOLS, as_of), as_of)
    result = []
    for symbol in CORE_INDEX_SYMBOLS:
        bars = bars_by_symbol.get(symbol)
        if not bars:
            continue
        latest = bars[0]
        close = _finite(latest[2])
        previous = _finite(bars[1][2]) if len(bars) > 1 else None
        change = (close / previous - 1) * 100 if close is not None and previous not in (None, 0) else None
        result.append({
            "symbol": symbol,
            "name": CORE_INDEX_NAMES.get(symbol, symbol),
            "close": close,
            "change_pct": change,
        })
    return result


def _instrument_names(repo) -> dict[str, str]:
    try:
        frame = repo.get_etf_instruments()
        if frame is None or frame.is_empty():
            return {}
        return {
            str(row["symbol"]): str(row.get("name") or row["symbol"])
            for row in frame.select("symbol", "name").iter_rows(named=True)
        }
    except Exception:  # noqa: BLE001
        logger.debug("ETF instrument names unavailable for market recap", exc_info=True)
        return {}


def _etf_bucket(name: str) -> str:
    if any(word in name for word in _BROAD_ETF_WORDS):
        return "宽基"
    if any(word in name for word in _THEME_ETF_WORDS):
        return "行业/主题"
    return "其他"


def _etf_values(
    bars_by_symbol: dict[str, list[tuple]], names: dict[str, str],
    source: str, buckets: dict[str, str] | None = None,
) -> list[dict]:
    result = []
    for symbol, bars in bars_by_symbol.items():
        latest = bars[0]
        close = _finite(latest[2])
        previous = _finite(bars[1][2]) if len(bars) > 1 else None
        change = (close / previous - 1) * 100 if close is not None and previous not in (None, 0) else None
        prior_amounts = [_finite(bar[3]) for bar in bars[1:6]]
        prior_amounts = [amount for amount in prior_amounts if amount is not None and amount > 0]
        avg_prior_amount = sum(prior_amounts) / 5 if len(prior_amounts) == 5 else None
        amount = _finite(latest[3])
        result.append({
            "symbol": symbol,
            "name": names.get(symbol, symbol),
            "bucket": (buckets or {}).get(symbol) or _etf_bucket(names.get(symbol, symbol)),
            "source": source,
            "close": close,
            "change_pct": change,
            "amount": amount,
            "amount_vs_5d": amount / avg_prior_amount if amount is not None and avg_prior_amount else None,
        })
    result.sort(key=lambda item: item["change_pct"] if item["change_pct"] is not None else float("-inf"), reverse=True)
    return result


def _read_etfs(repo, as_of: date) -> list[dict]:
    names = _instrument_names(repo)
    rows = _query_ranked_daily(repo, "kline_etf_daily", list(names), as_of)
    if not rows and names:
        rows = _query_ranked_daily(repo, "kline_index_daily", list(names), as_of)
    local = _etf_values(_exact_ranked_rows(rows, as_of), names, "本地 ETF 日线")
    if any(row["change_pct"] is not None for row in local):
        return local

    def read_sample(item):
        symbol, _, _ = item
        frame = market_catalog.read_daily(symbol, as_of - timedelta(days=21), as_of, "etf")
        if frame.is_empty() or not {"symbol", "date", "close", "amount"}.issubset(frame.columns):
            return []
        return frame.sort("date", descending=True).head(6).select("symbol", "date", "close", "amount").rows()

    # Treat the fallback as a representative sample from one source, never a full-market ranking.
    with ThreadPoolExecutor(max_workers=4) as executor:
        sample_rows = [bar for batch in executor.map(read_sample, _ETF_SAMPLE) for bar in batch]
    return _etf_values(
        _exact_ranked_rows(sample_rows, as_of),
        {symbol: name for symbol, name, _ in _ETF_SAMPLE},
        "扶摇（同花顺 ETF 日线，代表品种样本）",
        {symbol: bucket for symbol, _, bucket in _ETF_SAMPLE},
    )


def _overview_is_current(overview: dict, as_of: date) -> bool:
    return _date_text(overview.get("as_of")) == as_of.isoformat()


def _sector_rows(overview: dict) -> list[list[str]]:
    rows: list[list[str]] = []
    for label, key in (("概念", "concept_rank"), ("行业", "industry_rank")):
        rank = overview.get(key) or {}
        for direction, field in (("领涨", "leading"), ("相对偏弱", "lagging")):
            groups = [
                item for item in (rank.get(field) or [])
                if (name := str(item.get("name") or "").strip()) and not name.isdecimal()
            ]
            for item in groups[:3]:
                leader = item.get("leader") or {}
                rows.append([
                    f"{label}{direction}",
                    str(item.get("name") or "—"),
                    _rate_pct(item.get("avg_pct")),
                    str(item.get("count") if item.get("count") is not None else "—"),
                    str(leader.get("name") or "—"),
                    _rate_pct(leader.get("change_pct")),
                ])
    return rows


def _overview_summary(overview: dict, indices: list[dict], as_of: date) -> str:
    breadth = overview.get("breadth") or {}
    amount = overview.get("amount") or {}
    emotion = overview.get("emotion") or {}
    usable = _finite(breadth.get("total")) or 0
    if not usable and not indices:
        return f"{as_of.isoformat()} 指定交易日的市场日线数据不完整，报告仅列出可核验的数据项。"
    index_text = "、".join(f"{item['name']}{_pct(item['change_pct'])}" for item in indices) or "指数数据缺失"
    breadth_text = f"上涨 {breadth.get('up', 0)} 家、下跌 {breadth.get('down', 0)} 家" if usable else "全A广度数据缺失"
    score = emotion.get("score")
    label = emotion.get("label")
    emotion_text = f"情绪 {score}（{label}）" if usable and score is not None and label else "情绪数据缺失"
    total_amount = _finite(amount.get("total"))
    amount_text = f"两市成交额 {_amount_yi(total_amount)} 亿元" if usable and total_amount is not None else "两市成交额数据缺失"
    return f"{as_of.isoformat()}：{index_text}；{breadth_text}；{emotion_text}；{amount_text}。"


def _fallback_sections(overview: dict, indices: list[dict], etfs: list[dict], as_of: date) -> list[dict]:
    breadth = overview.get("breadth") or {}
    amount = overview.get("amount") or {}
    emotion = overview.get("emotion") or {}
    total = _finite(breadth.get("total")) or 0
    up_pct = _finite(breadth.get("up_pct")) if total else None
    turnover = _finite(amount.get("total"))
    turnover_stocks = overview.get("turnover_leaders") or []
    stock_rows = [[str(item.get("name") or item.get("symbol") or "—"), _amount_yi(item.get("amount")), _rate_pct(item.get("change_pct"))]
                  for item in turnover_stocks[:5]]
    sector_rows = _sector_rows(overview)

    market_shape = "、".join(f"{item['name']}{_pct(item['change_pct'])}" for item in indices) or "当日指数收盘数据缺失"
    if turnover is None:
        activity_text = "指定交易日全A成交额不可用，资金活跃度暂不作判断。"
    else:
        activity_text = f"指定交易日全A成交额为 {_amount_yi(turnover)} 亿元；成交额表示交易活跃度，不等同于资金净流入。"

    if up_pct is None:
        breadth_text = "指定交易日全A涨跌家数数据不可用，情绪广度暂不作判断。"
    else:
        breadth_text = (f"全A上涨占比 {_number_text(up_pct)}%，上涨 {breadth.get('up', 0)} 家、"
                        f"下跌 {breadth.get('down', 0)} 家；情绪评分 {emotion.get('score', '—')}（{emotion.get('label', '—')}）。")

    if etfs:
        best = etfs[0]
        weakest = min((item for item in etfs if item.get("change_pct") is not None),
                      key=lambda item: item["change_pct"], default=None)
        etf_text = f"当日可核验 ETF 中，领涨为 {best['name']}（{_pct(best['change_pct'])}）。"
        if weakest:
            etf_text += f"相对偏弱为 {weakest['name']}（{_pct(weakest['change_pct'])}）。"
        etf_rows = []
        buckets = ("宽基", "行业/主题", "其他")
        for bucket in buckets:
            group = [item for item in etfs if item["bucket"] == bucket and item.get("change_pct") is not None]
            for item in group[:3]:
                ratio = item.get("amount_vs_5d")
                etf_rows.append([
                    bucket,
                    f"{item['name']}（{item['symbol'].split('.')[0]}）",
                    _pct(item["change_pct"]),
                    _number_text(item["close"], 3),
                    _amount_yi(item["amount"]),
                    f"{ratio:.2f}x" if ratio is not None else "—",
                ])
    else:
        etf_text = f"{as_of.isoformat()} 无可核验的 ETF 当日及前收日线组合，未将上一交易日行情作为当日表现。"
        etf_rows = []
    etf_source = etfs[0]["source"] if etfs else "本地 ETF 日线及面板 ETF 目录"

    if total and up_pct is not None:
        if up_pct >= 50:
            scenario = "若下一交易日成交活跃度保持且上涨家数优势延续，普涨结构可能延续；若量能收缩并转为跌多涨少，行情可能重新收敛。"
        else:
            scenario = "若下一交易日上涨家数扩大且主要指数同步改善，广度偏弱的状态可能修复；若成交活跃度减弱且下跌继续占优，结构可能延续分化。"
        if indices:
            scenario += "同时观察宽基指数与领涨题材能否保持同步，若两者背离，题材表现可能缺乏广度配合。"
    else:
        scenario = "指定交易日的关键市场数据覆盖不足，暂不建立方向性判断；后续观察全A涨跌家数、成交活跃度与宽基指数是否同向。"

    watch_rows = []
    if total:
        watch_rows.extend([
            ["市场广度", f"{breadth.get('up', '—')} 涨 / {breadth.get('down', '—')} 跌", "对比上涨家数和涨跌占比"],
            ["全A成交额", f"{_amount_yi(turnover)} 亿元", "观察量能能否配合价格方向"],
        ])
    if indices:
        benchmark = indices[0]
        watch_rows.append([benchmark["name"], _number_text(benchmark["close"], 2), "观察指数与领涨题材是否同步"])

    return [
        {
            "title": _SECTIONS[0],
            "paragraphs": [f"指数收盘结构：{market_shape}。", activity_text],
            "column_titles": ["成交额靠前个股", "成交额（亿元）", "涨跌幅"],
            "rows": stock_rows,
            "note": f"来源：指定交易日 {as_of.isoformat()} 的市场总览、指数日线与个股成交额；成交额不代表净流入。",
        },
        {
            "title": _SECTIONS[1],
            "paragraphs": [breadth_text],
            "column_titles": ["类别", "板块", "平均涨跌幅", "成分数", "代表股", "代表股涨跌幅"],
            "rows": sector_rows,
            "note": f"来源：市场总览的 {as_of.isoformat()} 全A日线、情绪评分及已配置行业/概念维度；无成分映射时表格为空。",
        },
        {
            "title": _SECTIONS[2],
            "paragraphs": [etf_text],
            "column_titles": ["分类", "ETF", "涨跌幅", "收盘价", "成交额（亿元）", "相对近5日成交额"],
            "rows": etf_rows,
            "note": f"来源：{etf_source}，截至 {as_of.isoformat()}；仅采用当日有收盘记录且可找到前收的项目。",
        },
        {
            "title": _SECTIONS[3],
            "paragraphs": ["当前仓库可用数据接口未提供指定日的融资融券余额、ETF 份额/申赎或跨市场净流向序列；这些数据标记为缺失，不用成交额、ETF 涨跌幅或榜单表现代替。"],
            "note": f"来源：本次可用的本地日线与市场总览数据契约；截至 {as_of.isoformat()} 未装配两融余额及 ETF 份额/申赎数据。",
        },
        {
            "title": _SECTIONS[4],
            "paragraphs": [scenario],
            "column_titles": ["观察维度", "本日基准", "下一交易日核对"],
            "rows": watch_rows,
            "note": f"条件观察依据：{as_of.isoformat()} 可核验的全A广度、成交活跃度、指数及题材数据；数据缺项时不做方向判断。",
        },
    ]


def _report_prompt(as_of: date, summary: str, metrics: list[dict], sections: list[dict]) -> str:
    payload = {
        "as_of": as_of.isoformat(),
        "summary": summary,
        "metrics": metrics,
        "sections": [
            {"title": item["title"], "paragraphs": item.get("paragraphs", []),
             "note": item.get("note", ""), "rows": item.get("rows", [])}
            for item in sections
        ],
    }
    return (
        "请基于下列本地盘后数据，为独立长图市场复盘撰写简洁、客观、可核验的解释。"
        "只输出 JSON 对象：{\"summary\": 字符串, \"sections\": [{\"title\": 原样标题, \"paragraphs\": [字符串]}]}。"
        "必须逐一保留给定的五个标题和顺序；每节写一至两段。只解释给定数据，不编造数字、新闻、净流向或未提供的指标。"
        "不要在正文写阿拉伯数字或具体数值，数值已在表格中展示；来源和数据日期由固定注记给出。"
        "最后一节必须写成有条件的情景观察，使用‘若……则……；若……则……’表达，不预测确定方向，不给出买卖、仓位或操作建议。"
        "若融资融券或 ETF 申赎缺失，应明确说数据缺失，不能从成交额或价格走势推断。"
        "不要使用 Markdown 代码围栏，不要添加 payload 以外的新 section。\n\n"
        f"数据：{json.dumps(payload, ensure_ascii=False, separators=(',', ':'))}"
    )


def _parse_ai_report(raw: str, sections: list[dict]) -> tuple[str, list[dict]] | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    match = _JSON_START.search(raw)
    if not match:
        return None
    try:
        parsed, _ = json.JSONDecoder().raw_decode(raw[match.start():])
    except json.JSONDecodeError:
        return None
    if not isinstance(parsed, dict) or not isinstance(parsed.get("summary"), str):
        return None
    generated = parsed.get("sections")
    if not isinstance(generated, list) or len(generated) != len(sections):
        return None
    by_title = {item.get("title"): item for item in generated if isinstance(item, dict)}
    if set(by_title) != set(_SECTIONS):
        return None

    texts: dict[str, list[str]] = {}
    for title in _SECTIONS:
        paragraphs = by_title[title].get("paragraphs")
        if not isinstance(paragraphs, list) or not paragraphs or not all(isinstance(text, str) and text.strip() for text in paragraphs):
            return None
        combined = " ".join(paragraphs)
        # Reject explicit numeric claims; the tables carry the sourced values.
        if re.search(r"\d", combined) or re.search(r"\d", parsed["summary"]):
            return None
        texts[title] = [text.strip() for text in paragraphs]

    ai_sections = []
    for section in sections:
        ai_sections.append({**section, "paragraphs": texts[section["title"]]})
    return parsed["summary"].strip(), ai_sections


def _collect_report(repo, target: date, depth_service) -> tuple[str, list[dict], list[dict]]:
    overview = build_market_overview(repo, quote_service=None, depth_service=depth_service, as_of=target)
    if not _overview_is_current(overview, target):
        logger.warning("market overview date mismatch: requested=%s actual=%s", target, overview.get("as_of"))
        overview = {"as_of": target.isoformat()}

    indices = _read_indices(repo, target)
    etfs = _read_etfs(repo, target)
    summary = _overview_summary(overview, indices, target)
    sections = _fallback_sections(overview, indices, etfs, target)

    breadth = overview.get("breadth") or {}
    emotion = overview.get("emotion") or {}
    amount = overview.get("amount") or {}
    best_etf = etfs[0] if etfs else None
    valid_market_day = (_finite(breadth.get("total")) or 0) > 0
    if not valid_market_day and not indices:
        raise ValueError("所选日期没有可用的当日市场日线，请选择已同步的交易日")
    shanghai = next((index for index in indices if index["symbol"] == "000001.SH"), {})
    shanghai_change = _finite(shanghai.get("change_pct"))
    limits = overview.get("limit") or {}
    metrics = [
        {"label": "上证指数收盘", "value": _number_text(shanghai.get("close"), 2),
         "detail": _pct(shanghai_change), "tone": "up" if (shanghai_change or 0) > 0 else "down" if (shanghai_change or 0) < 0 else "neutral"},
        {"label": "两市成交额", "value": f"{_amount_yi(amount.get('total'))} 亿元" if valid_market_day and _finite(amount.get("total")) is not None else "—",
         "detail": f"{breadth.get('up', '—')} 涨 / {breadth.get('down', '—')} 跌 · 上涨占比 {_number_text(breadth.get('up_pct'))}%"
         if valid_market_day else "全A广度不可用", "tone": "neutral"},
        {"label": "市场情绪", "value": f"{emotion.get('score', '—')} · {emotion.get('label', '—')}" if valid_market_day else "—",
         "detail": f"{limits.get('limit_up', '—')} 涨停 / {limits.get('limit_down', '—')} 跌停", "tone": "neutral"},
        {"label": "ETF 当日领涨", "value": f"{best_etf['name']} {_pct(best_etf['change_pct'])}" if best_etf and best_etf.get("change_pct") is not None else "—",
         "detail": best_etf["source"] if best_etf else f"{target.isoformat()} ETF 收盘数据缺失",
         "tone": "up" if best_etf and (_finite(best_etf.get("change_pct")) or 0) > 0 else "neutral"},
    ]
    return summary, metrics, sections


async def build_report(repo, as_of: date, depth_service=None) -> dict:
    """Build a static long-form recap from the caller-selected Shanghai trading date."""
    target = as_of
    summary, metrics, sections = await asyncio.to_thread(_collect_report, repo, target, depth_service)
    try:
        from app.services.ai_provider import generate_ai_text

        raw = await generate_ai_text(
            [
                {"role": "system", "content": "你是客观的 A 股盘后研究员。仅解读提供的本地数据，不提供投资建议。"},
                {"role": "user", "content": _report_prompt(target, summary, metrics, sections)},
            ],
            temperature=0.25,
            max_tokens=None,
        )
        generated = _parse_ai_report(raw, sections)
        if generated is None:
            raise ValueError("AI 输出不是符合数据边界的报告 JSON")
        summary, sections = generated
        ai_status = "generated"
    except Exception as exc:  # noqa: BLE001
        logger.warning("long market recap AI unavailable for %s: %s", target, type(exc).__name__)
        ai_status = "unavailable"

    return {
        "as_of": target.isoformat(),
        "summary": summary,
        "ai_status": ai_status,
        "metrics": metrics,
        "sections": sections,
    }
