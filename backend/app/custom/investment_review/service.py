"""Deterministic evidence for original book-inspired analysis checklists."""
from __future__ import annotations

import logging
import math
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import polars as pl

from app.market_time import cn_now, cn_today
from app.services import financial_sync, market_catalog, preferences
from app.services.daily_health import DailyIntegrityError
from app.services.shared_work import SharedWork, WorkBusyError
from app.tickflow.capabilities import CapabilitySet

logger = logging.getLogger(__name__)

FRAMEWORKS = (
    {
        "id": "graham",
        "title": "格雷厄姆：估值与财务安全",
        "book": "The Intelligent Investor",
        "focus": "已公告的净资产、盈利能力与资产负债结构；用于观察估值和财务安全线索。",
        "source_url": "https://www.harpercollins.com/products/the-intelligent-investor-rev-ed-benjamin-graham",
        "applies_to": {"stock": True, "etf": False},
    },
    {
        "id": "lynch",
        "title": "彼得·林奇：业务成长与盈利组合",
        "book": "One Up on Wall Street",
        "focus": "已公告的营收、净利润同比和毛利率；不据此判断增长能否持续。",
        "source_url": "https://www.simonandschuster.com/books/One-Up-On-Wall-Street/Peter-Lynch/9780743200400",
        "applies_to": {"stock": True, "etf": False},
    },
    {
        "id": "oneil",
        "title": "威廉·欧奈尔：趋势、增长与量价",
        "book": "How to Make Money in Stocks",
        "focus": "日线趋势、近月价格变化、成交量变化，以及可用时的已公告利润增速。",
        "source_url": "https://www.mheducation.com/highered/mhp/product/how-make-money-stocks-winning-system-good-times-bad-fourth-edition.html",
        "applies_to": {"stock": True, "etf": True},
    },
    {
        "id": "marks",
        "title": "霍华德·马克斯：周期与下行风险",
        "book": "The Most Important Thing",
        "focus": "当前回撤与区间内最深回撤，把可观测的下行经历与尚待核对的市场周期分开看。",
        "source_url": "https://cup.columbia.edu/book/the-most-important-thing/9780231527095",
        "applies_to": {"stock": True, "etf": True},
    },
)

_FRAMEWORK_BY_ID = {item["id"]: item for item in FRAMEWORKS}
_WINDOW_DAYS = 180
_financial_work = SharedWork("investment-review-financial", max_pending=4, max_entries=32)


def frameworks_payload() -> dict[str, list[dict[str, Any]]]:
    return {
        "frameworks": [
            {**item, "applies_to": dict(item["applies_to"])} for item in FRAMEWORKS
        ]
    }


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return None
    return numeric if math.isfinite(numeric) else None


def _date_value(value: Any) -> date | None:
    if isinstance(value, date):
        if hasattr(value, "date"):
            return value.date()
        return value
    if value is None:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _metric_evidence(
    evidence_id: str,
    label: str,
    value: float,
    unit: str,
    status: str,
    basis: str,
    as_of: str | None,
    detail: str,
) -> dict[str, Any]:
    return {
        "id": evidence_id,
        "label": label,
        "value": round(value, 4),
        "unit": unit,
        "status": status,
        "basis": basis,
        "as_of": as_of,
        "detail": detail,
    }


def _combined_status(evidence: list[dict[str, Any]]) -> str:
    statuses = {row["status"] for row in evidence if row["status"] != "insufficient"}
    if not statuses:
        return "insufficient"
    if "mixed" in statuses or len(statuses) > 1:
        return "mixed"
    return next(iter(statuses))


def _latest_announced_metrics(
    data_dir: Path, symbol: str, as_of: date
) -> tuple[dict[str, Any] | None, str | None]:
    path = data_dir / "financials" / "metrics" / "part.parquet"
    if not path.exists():
        return None, None
    try:
        scan = pl.scan_parquet(path, glob=False)
        if "symbol" not in scan.collect_schema().names():
            return None, None
        frame = scan.filter(pl.col("symbol") == symbol).collect()
    except (OSError, pl.exceptions.PolarsError):
        logger.warning("investment review could not read the selected financial metrics row")
        return None, None
    return _announced_metrics(frame, symbol, as_of)


def _announced_metrics(frame: pl.DataFrame, symbol: str, as_of: date) -> tuple[dict[str, Any] | None, str | None]:
    required = {"symbol", "period_end", "announce_date"}
    if frame.is_empty() or not required.issubset(frame.columns):
        return None, None
    rows: list[tuple[date, date, dict[str, Any]]] = []
    for row in frame.iter_rows(named=True):
        if row["symbol"] != symbol:
            continue
        announcement = _date_value(row.get("announce_date"))
        period = _date_value(row.get("period_end"))
        # Match the repository's point-in-time factor rule: announcement day itself
        # is excluded because financial releases commonly arrive after the close.
        if announcement is None or period is None or announcement >= as_of:
            continue
        rows.append((period, announcement, row))
    if not rows:
        return None, None
    period, announcement, row = max(rows, key=lambda item: (item[0], item[1]))
    row["_period_end"] = period.isoformat()
    row["_announce_date"] = announcement.isoformat()
    return row, announcement.isoformat()


def _supplement_metrics(symbol: str, today: date, capset: CapabilitySet | None) -> tuple[dict[str, Any] | None, str | None]:
    provider = preferences.get_financial_provider()
    capabilities = capset or CapabilitySet({})
    try:
        frame = _financial_work.run(
            (provider, symbol, today, capabilities),
            lambda: financial_sync._fetch_table("metrics", [symbol], capabilities), ttl_s=180,
        )
    except WorkBusyError:
        return None, None
    metrics, announced = _announced_metrics(frame, symbol, today)
    if metrics and provider == "fuyao":
        # The provider reconstructs BPS from a market valuation snapshot, not the filing.
        metrics.pop("bps", None)
    return metrics, announced


def _load_daily(repo, asset_type: str, symbol: str, end: date) -> pl.DataFrame:
    start = end - timedelta(days=_WINDOW_DAYS)
    try:
        frame = repo.get_daily_asset(
            asset_type,
            symbol,
            start,
            end,
            columns=["date", "close", "raw_close", "ma20", "ma60", "vol_ratio_5d"],
        )
    except DailyIntegrityError:
        logger.info("investment review daily data is awaiting integrity repair for %s", symbol)
        return pl.DataFrame()
    return frame.sort("date") if not frame.is_empty() and "date" in frame.columns else frame


def _build_graham(
    latest: dict[str, Any] | None,
    financial_as_of: str | None,
    daily: pl.DataFrame,
    data_date: str | None,
    asset_type: str,
) -> dict[str, Any]:
    evidence: list[dict[str, Any]] = []
    missing: list[str] = []
    if asset_type == "etf":
        return {
            "id": "graham",
            "title": _FRAMEWORK_BY_ID["graham"]["title"],
            "status": "insufficient",
            "summary": "该企业个股框架不适用于 ETF 成份组合。",
            "evidence": evidence,
            "missing": ["ETF 需使用成份股汇总和基金估值资料；本接口未接入这些数据。"],
        }

    if latest is None:
        missing.append("缺少有公告日期且已生效的财务指标记录。")
    else:
        roe = _number(latest.get("roe"))
        debt_ratio = _number(latest.get("debt_to_asset_ratio"))
        bps = _number(latest.get("bps"))
        if roe is not None:
            status = "positive" if roe >= 15 else "negative" if roe < 0 else "mixed"
            evidence.append(
                _metric_evidence(
                    "roe", "净资产收益率", roe, "%", status,
                    "latest_announced_metrics.roe",
                    financial_as_of,
                    f"报告期 {latest['_period_end']}；本地筛查线 ≥15% 为正向，<0% 为负向。该筛查线不是书中原规则。",
                )
            )
        else:
            missing.append("最新已公告记录没有 ROE。")

        if debt_ratio is not None:
            evidence.append(
                _metric_evidence(
                    "debt_to_asset_ratio", "资产负债率", debt_ratio, "%", "insufficient",
                    "latest_announced_metrics.debt_to_asset_ratio",
                    financial_as_of,
                    f"报告期 {latest['_period_end']}。财务结构随行业而异，需结合同行与利息覆盖核对。",
                )
            )
        else:
            missing.append("最新已公告记录没有资产负债率。")

        last_bar = daily[-1].to_dicts()[0] if daily.height else {}
        raw_close = _number(last_bar.get("raw_close"))
        if bps is not None and bps > 0 and raw_close is not None and raw_close > 0:
            pb = raw_close / bps
            status = "positive" if pb <= 1 else "negative" if pb > 3 else "mixed"
            evidence.append(
                _metric_evidence(
                    "pb", "市净率（原始收盘价 / 已公告每股净资产）", pb, "倍", status,
                    "latest_raw_close / latest_announced_metrics.bps",
                    data_date,
                    f"每股净资产报告期 {latest['_period_end']}，公告日 {financial_as_of}；本地筛查线 ≤1 倍为正向，>3 倍为负向。该筛查线不是书中原规则。",
                )
            )
        else:
            missing.append("缺少正值每股净资产或原始收盘价，无法计算市净率。")

    missing.append("市盈率、现金流折现和完整内在价值估算未接入。")
    return {
        "id": "graham",
        "title": _FRAMEWORK_BY_ID["graham"]["title"],
        "status": _combined_status(evidence),
        "summary": "根据已公告 ROE、资产负债率和市净率筛查线汇总；不能替代完整估值。" if evidence else "缺少可用的已公告财务证据。",
        "evidence": evidence,
        "missing": missing,
    }


def _build_lynch(
    latest: dict[str, Any] | None,
    financial_as_of: str | None,
    asset_type: str,
) -> dict[str, Any]:
    evidence: list[dict[str, Any]] = []
    missing: list[str] = []
    if asset_type == "etf":
        return {
            "id": "lynch",
            "title": _FRAMEWORK_BY_ID["lynch"]["title"],
            "status": "insufficient",
            "summary": "该企业个股成长框架不适用于 ETF 成份组合。",
            "evidence": evidence,
            "missing": ["ETF 成份股汇总财报和行业比较未接入。"],
        }
    if latest is None:
        missing.append("缺少有公告日期且已生效的财务指标记录。")
    else:
        for key, label in (
            ("revenue_yoy", "营业收入同比"),
            ("net_income_yoy", "归母净利润同比"),
        ):
            value = _number(latest.get(key))
            if value is None:
                missing.append(f"最新已公告记录没有{label}。")
                continue
            status = "positive" if value > 0 else "negative" if value < 0 else "mixed"
            evidence.append(
                _metric_evidence(
                    key, label, value, "%", status,
                    f"latest_announced_metrics.{key}", financial_as_of,
                    f"报告期 {latest['_period_end']}；状态只表示同比方向，未判断增长质量或持续性。",
                )
            )
        margin = _number(latest.get("gross_margin"))
        if margin is not None:
            evidence.append(
                _metric_evidence(
                    "gross_margin", "毛利率", margin, "%", "insufficient",
                    "latest_announced_metrics.gross_margin", financial_as_of,
                    f"报告期 {latest['_period_end']}；这是单期水平，不代表毛利率变化趋势。",
                )
            )
        else:
            missing.append("最新已公告记录没有毛利率。")
    missing.append("公司业务分类、行业比较和增长持续性证据未接入。")
    return {
        "id": "lynch",
        "title": _FRAMEWORK_BY_ID["lynch"]["title"],
        "status": _combined_status(evidence),
        "summary": "已公告财务增速与毛利率方向汇总；不外推未来增长。" if evidence else "缺少可用的已公告成长证据。",
        "evidence": evidence,
        "missing": missing,
    }


def _build_oneil(
    latest: dict[str, Any] | None,
    financial_as_of: str | None,
    daily: pl.DataFrame,
    data_date: str | None,
) -> dict[str, Any]:
    evidence: list[dict[str, Any]] = []
    missing: list[str] = []
    if daily.is_empty():
        missing.append("日线数据不可用。")
    else:
        current = daily[-1].to_dicts()[0]
        close = _number(current.get("close"))
        for key, label in (("ma20", "收盘价相对 20 日均线"), ("ma60", "收盘价相对 60 日均线")):
            average = _number(current.get(key))
            if close is None or close <= 0 or average is None or average <= 0:
                missing.append(f"缺少{label}所需的有效价格。")
                continue
            status = "positive" if close > average else "negative" if close < average else "mixed"
            relative = (close / average - 1) * 100
            evidence.append(
                _metric_evidence(
                    key, label, relative, "%", status,
                    f"qfq_enriched_close vs {key}", data_date,
                    "正值表示收盘价高于均线，负值表示低于均线；仅描述当前关系。",
                )
            )
        if daily.height >= 21 and close is not None:
            start_close = _number(daily[-21].to_dicts()[0].get("close"))
            if start_close and start_close > 0 and close > 0:
                change = (close / start_close - 1) * 100
                status = "positive" if change > 0 else "negative" if change < 0 else "mixed"
                evidence.append(
                    _metric_evidence(
                        "return_20d", "近 20 根日线收盘变化", change, "%", status,
                        "qfq_enriched_close: last 20 bars", data_date,
                        "按现有日线顺序计算，不代表未来趋势。",
                    )
                )
            else:
                missing.append("近 20 根日线的起始收盘价无效。")
        else:
            missing.append("不足 21 根日线，无法计算 20 个交易区间的收盘变化。")

        volume_ratio = _number(current.get("vol_ratio_5d"))
        if volume_ratio is None:
            missing.append("日线缺少五日成交量比。")
        else:
            today_change = 0.0
            if daily.height >= 2:
                previous = _number(daily[-2].to_dicts()[0].get("close"))
                if previous:
                    today_change = (close / previous - 1) if close is not None else 0.0
            status = "positive" if volume_ratio >= 1 and today_change > 0 else "negative" if volume_ratio >= 1 and today_change < 0 else "mixed"
            evidence.append(
                _metric_evidence(
                    "vol_ratio_5d", "成交量 / 前五日均量", volume_ratio, "倍", status,
                    "daily_enriched.vol_ratio_5d", data_date,
                    "放量上涨标为正向、放量下跌标为负向；缩量或平盘仅标混合。",
                )
            )

    if latest is not None:
        earnings_growth = _number(latest.get("net_income_yoy"))
        if earnings_growth is not None:
            status = "positive" if earnings_growth > 0 else "negative" if earnings_growth < 0 else "mixed"
            evidence.append(
                _metric_evidence(
                    "net_income_yoy", "已公告归母净利润同比", earnings_growth, "%", status,
                    "latest_announced_metrics.net_income_yoy", financial_as_of,
                    f"财务报告期 {latest['_period_end']}；只表示已公告同比方向。",
                )
            )
        else:
            missing.append("最新已公告记录没有归母净利润同比。")
    else:
        missing.append("没有可用的已公告归母净利润同比。")
    return {
        "id": "oneil",
        "title": _FRAMEWORK_BY_ID["oneil"]["title"],
        "status": _combined_status(evidence),
        "summary": "日线趋势、价格变化和量价状态汇总" + ("，并列出可用利润增速。" if latest else "。"),
        "evidence": evidence,
        "missing": missing,
    }


def _build_marks(daily: pl.DataFrame, data_date: str | None) -> dict[str, Any]:
    evidence: list[dict[str, Any]] = []
    missing: list[str] = ["宏观与行业周期数据未接入，不能判断周期位置。"]
    if daily.height < 2 or "close" not in daily.columns:
        missing.append("日线数据不足，无法计算近期高点回撤。")
    else:
        closes = [_number(value) for value in daily.tail(60)["close"].to_list()]
        valid = [value for value in closes if value is not None and value > 0]
        if len(valid) < 2 or closes[-1] != valid[-1]:
            missing.append("近期日线缺少有效收盘价，无法计算回撤。")
        else:
            drawdown = (valid[-1] / max(valid) - 1) * 100
            peak = valid[0]
            worst = 0.0
            for close in valid:
                peak = max(peak, close)
                worst = min(worst, (close / peak - 1) * 100)
            evidence.append(
                _metric_evidence(
                    "drawdown_60d", f"相对近 {len(valid)} 根有效日线高点的回撤", drawdown, "%",
                    "negative" if drawdown <= -25 else "mixed", "现价相对窗口内最高收盘价", data_date,
                    "回撤达到 25% 时提示下行压力。接近近期高点仍需结合估值、流动性与市场周期。",
                )
            )
            evidence.append(_metric_evidence(
                "max_drawdown_60d", "区间最大回撤", worst, "%", "negative" if worst <= -25 else "mixed",
                "按日期顺序计算，高点必须早于随后的低点", data_date,
                "已经修复的回撤也计入历史下行幅度。",
            ))
    return {
        "id": "marks",
        "title": _FRAMEWORK_BY_ID["marks"]["title"],
        "status": _combined_status(evidence),
        "summary": "报告近期价格回撤；周期部分因缺少宏观与行业数据而留空。" if evidence else "缺少可用的价格回撤证据。",
        "evidence": evidence,
        "missing": missing,
    }


def evaluate_symbol(repo, symbol: str, *, supplement: bool = False, capset: CapabilitySet | None = None) -> dict[str, Any]:
    """Build a read-only report from repository daily bars and announced financials."""
    now = cn_now()
    today = cn_today()
    asset_type = repo.resolve_asset_type(symbol)
    if asset_type not in {"stock", "etf"}:
        raise ValueError("仅支持 A 股和 ETF")

    end = today - timedelta(days=1)
    daily = _load_daily(repo, asset_type, symbol, end)
    price_basis = "评估日前已落盘的本地日线。趋势与回撤使用复权收盘价，市净率使用原始收盘价。"
    if supplement and asset_type == "etf" and daily.is_empty():
        daily = market_catalog.read_daily(symbol, end - timedelta(days=_WINDOW_DAYS), end, "etf")
        if not daily.is_empty():
            daily = daily.sort("date")
            price_basis = "同花顺场内 ETF 日线（前复权，单标的补查）。"
    last_day = _date_value(daily[-1].to_dicts()[0].get("date")) if daily.height else None
    data_date = last_day.isoformat() if last_day else None
    metrics, financial_as_of = _latest_announced_metrics(
        Path(repo.store.data_dir), symbol, today
    ) if asset_type == "stock" else (None, None)
    financial_source = "本地财务指标" if metrics else None
    if supplement and asset_type == "stock" and metrics is None:
        metrics, financial_as_of = _supplement_metrics(symbol, today, capset)
        if metrics:
            financial_source = "已配置财务源（单标的补查）"
    name = repo.get_name_map([symbol]).get(symbol)
    frameworks = [
        _build_graham(metrics, financial_as_of, daily, data_date, asset_type),
        _build_lynch(metrics, financial_as_of, asset_type),
        _build_oneil(metrics, financial_as_of, daily, data_date),
        _build_marks(daily, data_date),
    ]
    return {
        "symbol": symbol,
        "name": name,
        "asset_type": asset_type,
        "evaluated_at": now.isoformat(),
        "as_of": data_date,
        "price_basis": price_basis,
        "financial_as_of": financial_as_of,
        "financial_source": financial_source,
        "frameworks": frameworks,
        "disclaimer": "仅为基于可用公开行情与已公告财务数据的分析清单，不构成投资建议；启发式阈值为本产品观察线，不代表原书规则。",
    }
