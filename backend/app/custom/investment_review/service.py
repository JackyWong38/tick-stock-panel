"""Deterministic evidence for original book-inspired analysis checklists."""
from __future__ import annotations

import logging
import math
from datetime import date, time, timedelta
from pathlib import Path
from statistics import fmean
from typing import Any

import polars as pl

from app.data_providers import custom
from app.data_providers.base import ProviderRequestError
from app.market_time import cn_now
from app.plugins.fuyao.client import FuyaoError
from app.services import financial_sync, market_catalog, preferences
from app.services.daily_health import DailyIntegrityError
from app.services.index_const import CORE_INDEX_NAMES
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
_FINAL_DAILY_TIME = time(15, 35)
_financial_work = SharedWork("investment-review-financial", max_pending=4, max_entries=32)
_valuation_work = SharedWork("investment-review-valuation", max_pending=4, max_entries=32)
_GROWTH_FIELDS = ("revenue_yoy", "net_income_yoy", "gross_margin")
_REVIEW_FIELDS = ("roe", "debt_to_asset_ratio", *_GROWTH_FIELDS)
_CASH_FIELDS = ("net_operating_cash_flow", "capex")
_MARKET_INDEX = {"SH": "000001.SH", "SZ": "399001.SZ"}


class _NoFinancialRowsError(Exception):
    """An empty response may be an upstream failure and should remain retryable."""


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


def _local_financial_table(data_dir: Path, table: str, symbol: str) -> pl.DataFrame:
    path = data_dir / "financials" / table / "part.parquet"
    if not path.exists():
        return pl.DataFrame()
    try:
        scan = pl.scan_parquet(path, glob=False)
        if "symbol" in scan.collect_schema().names():
            return scan.filter(pl.col("symbol") == symbol).collect()
    except (OSError, pl.exceptions.PolarsError):
        logger.warning("investment review could not read financial table %s", table)
    return pl.DataFrame()


def _announced_rows(frame: pl.DataFrame, symbol: str, as_of: date) -> dict[str, dict]:
    required = {"symbol", "period_end", "announce_date"}
    if frame.is_empty() or not required.issubset(frame.columns):
        return {}
    rows: dict[str, dict] = {}
    for row in frame.iter_rows(named=True):
        if row["symbol"] != symbol:
            continue
        announcement = _date_value(row.get("announce_date"))
        period = _date_value(row.get("period_end"))
        # Match the repository's point-in-time factor rule: announcement day itself
        # is excluded because financial releases commonly arrive after the close.
        if announcement is None or period is None or not period <= announcement < as_of:
            continue
        period_key, announced = period.isoformat(), announcement.isoformat()
        if period_key not in rows or announced > rows[period_key]["_announce_date"]:
            rows[period_key] = {**row, "_period_end": period_key, "_announce_date": announced}
    return rows


def _supplement_table(table: str, symbol: str, provider: str, today: date, capset: CapabilitySet) -> pl.DataFrame:
    def fetch() -> pl.DataFrame:
        rows = financial_sync._fetch_table(table, [symbol], capset, latest_only=False, disclosed_only=True)
        if rows.is_empty():
            raise _NoFinancialRowsError
        return rows

    try:
        return _financial_work.run(
            (provider, table, symbol, today, capset), fetch, ttl_s=180,
        )
    except (_NoFinancialRowsError, WorkBusyError):
        return pl.DataFrame()


def _stock_valuation(symbol: str, today: date) -> dict:
    try:
        provider = custom.get_provider("fuyao")
        return _valuation_work.run((provider, symbol, today), lambda: provider.get_stock_valuation(symbol), ttl_s=180)
    except (FuyaoError, KeyError, ProviderRequestError, WorkBusyError, ValueError):
        return {}


def _derive_statement_metrics(metrics: dict, income: dict, balance: dict) -> None:
    period = metrics["_period_end"]
    current = income.get(period, {})
    previous = income.get(f"{int(period[:4]) - 1:04d}{period[4:]}", {})
    balance_row = balance.get(period, {})

    def add(key: str, numerator: float, denominator: float, basis: str, announced: str) -> None:
        if _number(metrics.get(key)) is None:
            value = _number(100 * numerator / denominator)
            if value is not None:
                metrics[key] = value
                metrics["_basis"][key] = (basis, announced)

    assets = _number(balance_row.get("total_assets"))
    liabilities = _number(balance_row.get("total_liabilities"))
    if assets is not None and assets > 0 and liabilities is not None and liabilities >= 0:
        add("debt_to_asset_ratio", liabilities, assets, "已公告资产负债表 · 总负债 / 总资产", balance_row["_announce_date"])

    revenue = _number(current.get("revenue"))
    cost = _number(current.get("operating_cost"))
    if revenue is not None and revenue > 0 and cost is not None and cost >= 0:
        add("gross_margin", revenue - cost, revenue, "已公告利润表 · (营业收入 − 营业成本) / 营业收入", current["_announce_date"])

    for metric_key, statement_key in (("revenue_yoy", "revenue"), ("net_income_yoy", "net_income_attributable")):
        actual, prior = _number(current.get(statement_key)), _number(previous.get(statement_key))
        if actual is not None and prior is not None and prior != 0:
            announced = max(current["_announce_date"], previous["_announce_date"])
            add(metric_key, actual - prior, abs(prior), "已公告同期利润表 · 变化额 / 上年同期绝对值", announced)


def _financial_evidence(
    data_dir: Path, symbol: str, today: date, supplement: bool, capset: CapabilitySet | None,
) -> tuple[dict | None, dict | None, str | None, bool]:
    provider = preferences.get_financial_provider()
    capabilities = capset or CapabilitySet({})
    added = False

    def read(table: str, local: dict[str, dict], *, use_remote: bool) -> dict[str, dict]:
        nonlocal added
        if not supplement or not use_remote:
            return local
        remote = _announced_rows(_supplement_table(table, symbol, provider, today, capabilities), symbol, today)
        for period, row in remote.items():
            if provider == "fuyao" and table == "metrics":
                row.pop("bps", None)  # Fuyao reconstructs BPS from its market snapshot.
            cached = local.get(period)
            complete_statement = table in {"income", "balance_sheet"} or (
                table == "cash_flow" and all(_number(row.get(key)) is not None for key in _CASH_FIELDS)
            )
            if cached is None or (complete_statement and row["_announce_date"] > cached["_announce_date"]):
                local[period] = row
                added = True
            elif table in {"metrics", "cash_flow"}:
                fields = (*_REVIEW_FIELDS, "bps") if table == "metrics" else _CASH_FIELDS
                for key in fields:
                    if _number(cached.get(key)) is None and _number(row.get(key)) is not None:
                        cached[key] = row[key]
                        cached.setdefault("_basis", {})[key] = ("已配置财务源 · 披露指标", row["_announce_date"])
                        added = True
        return local

    def local(table: str) -> dict[str, dict]:
        return _announced_rows(_local_financial_table(data_dir, table, symbol), symbol, today)

    metrics = local("metrics")
    latest = metrics.get(max(metrics, default=""), {})
    metrics = read("metrics", metrics, use_remote=any(_number(latest.get(key)) is None for key in _REVIEW_FIELDS))
    latest = metrics.get(max(metrics, default=""), {})
    need_growth = any(_number(latest.get(key)) is None for key in _GROWTH_FIELDS)
    need_debt = _number(latest.get("debt_to_asset_ratio")) is None
    income = read("income", local("income"), use_remote=True) if need_growth else {}
    balance = read("balance_sheet", local("balance_sheet"), use_remote=True) if need_debt else {}
    cash = local("cash_flow")
    latest_cash = cash.get(max(cash, default=""), {})
    cash = read("cash_flow", cash, use_remote=any(_number(latest_cash.get(key)) is None for key in _CASH_FIELDS))
    period = max((*metrics, *income, *balance), default="")
    current = metrics.get(period, {})
    if period:
        announced = max(source[period]["_announce_date"] for source in (metrics, income, balance) if period in source)
        current = {
            **current, "_period_end": period, "_announce_date": current.get("_announce_date", announced),
            "_basis": dict(current.get("_basis", {})),
        }
        _derive_statement_metrics(current, income, balance)
    source = "已配置财务源（单标的补查）" if added else "本地财务与报表"
    return current or None, cash.get(max(cash, default="")), source if current or cash else None, added


def _metric_basis(latest: dict, key: str) -> tuple[str, str]:
    return latest.get("_basis", {}).get(key, (f"已公告财务指标 · {key}", latest["_announce_date"]))


def _load_daily(repo, asset_type: str, symbol: str, end: date) -> pl.DataFrame:
    start = end - timedelta(days=_WINDOW_DAYS)
    try:
        frame = repo.get_daily_asset(
            asset_type,
            symbol,
            start,
            end,
            columns=["date", "close", "raw_close", "ma20", "ma60", "volume", "vol_ratio_5d"],
        )
    except DailyIntegrityError:
        logger.info("investment review daily data is awaiting integrity repair for %s", symbol)
        return pl.DataFrame()
    return frame.sort("date") if "date" in frame.columns else pl.DataFrame()


def _build_graham(
    latest: dict[str, Any] | None,
    daily: pl.DataFrame,
    data_date: str | None,
    asset_type: str,
    valuation: dict,
    cash_flow: dict | None,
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
            "missing": [],
        }

    if latest is None:
        missing.append("缺少有公告日期且已生效的财务指标记录。")
    else:
        roe = _number(latest.get("roe"))
        debt_ratio = _number(latest.get("debt_to_asset_ratio"))
        bps = _number(latest.get("bps"))
        if roe is not None:
            status = "positive" if roe >= 15 else "negative" if roe < 0 else "mixed"
            basis, disclosed = _metric_basis(latest, "roe")
            evidence.append(
                _metric_evidence(
                    "roe", "净资产收益率", roe, "%", status,
                    basis,
                    disclosed,
                    f"报告期 {latest['_period_end']}；本地筛查线 ≥15% 为正向，<0% 为负向。该筛查线不是书中原规则。",
                )
            )
        else:
            missing.append("最新已公告记录没有 ROE。")

        if debt_ratio is not None:
            basis, disclosed = _metric_basis(latest, "debt_to_asset_ratio")
            evidence.append(
                _metric_evidence(
                    "debt_to_asset_ratio", "资产负债率", debt_ratio, "%", "insufficient",
                    basis,
                    disclosed,
                    f"报告期 {latest['_period_end']}。财务结构随行业而异，需结合同行与利息覆盖核对。",
                )
            )
        else:
            missing.append("最新已公告记录没有资产负债率。")

        last_bar = daily[-1].to_dicts()[0] if daily.height else {}
        raw_close = _number(last_bar.get("raw_close"))
        if bps is not None and bps > 0 and raw_close is not None and raw_close > 0:
            pb = raw_close / bps
            _, bps_disclosed = _metric_basis(latest, "bps")
            status = "positive" if pb <= 1 else "negative" if pb > 3 else "mixed"
            evidence.append(
                _metric_evidence(
                    "pb", "市净率（原始收盘价 / 已公告每股净资产）", pb, "倍", status,
                    "latest_raw_close / latest_announced_metrics.bps",
                    data_date,
                    f"每股净资产报告期 {latest['_period_end']}，公告日 {bps_disclosed}；本地筛查线 ≤1 倍为正向，>3 倍为负向。该筛查线不是书中原规则。",
                )
            )
    if not any(item["id"] == "pb" for item in evidence):
        pb = _number(valuation.get("pb_mrq"))
        if pb is not None and pb > 0:
            evidence.append(_metric_evidence(
                "pb", "市净率（最近报告期）", pb, "倍", "insufficient", "同花顺估值快照 · PB（MRQ）",
                valuation.get("as_of"), "按数据源最近报告期口径展示，估值日期可与本地日线日期不同。",
            ))
        else:
            missing.append("暂缺可用的市净率或计算市净率所需的原始价格与每股净资产。")
    pe = _number(valuation.get("pe_ttm"))
    if pe is not None and pe != 0:
        evidence.append(_metric_evidence(
            "pe_ttm", "滚动市盈率（TTM）", pe, "倍", "insufficient", "同花顺估值快照 · PE（TTM）",
            valuation.get("as_of"),
            "滚动利润为负，负倍数不适合与盈利公司横向比较。" if pe < 0 else "使用数据源的近十二个月盈利口径，可结合同行与历史区间核对。",
        ))
    else:
        missing.append("暂缺可用的滚动市盈率。")

    cash = cash_flow or {}
    operating = _number(cash.get("net_operating_cash_flow"))
    capex = _number(cash.get("capex"))
    if operating is not None and capex is not None and capex >= 0:
        cash_date = max(_metric_basis(cash, key)[1] for key in _CASH_FIELDS)
        evidence.append(_metric_evidence(
            "free_cash_flow", "经营现金流扣除资本开支", (operating - capex) / 1e8, "亿元", "insufficient",
            "已公告现金流量表 · 经营现金净额 − 资本支出", cash_date,
            f"报告期 {cash['_period_end']}。这是本期现金流观察值，现金流折现还需要未来假设。",
        ))
    else:
        missing.append("暂缺同一报告期的经营现金净额或资本支出。")
    missing.append("现金流折现与内在价值估算需要独立的未来假设。")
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
    asset_type: str,
    cash_flow: dict | None,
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
            "missing": [],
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
            basis, disclosed = _metric_basis(latest, key)
            detail = "状态只表示同比方向。亏损收窄也可能显示正同比。" if key == "net_income_yoy" else "状态只表示同比方向。"
            evidence.append(
                _metric_evidence(
                    key, label, value, "%", status,
                    basis, disclosed,
                    f"报告期 {latest['_period_end']}。{detail}",
                )
            )
        margin = _number(latest.get("gross_margin"))
        if margin is not None:
            basis, disclosed = _metric_basis(latest, "gross_margin")
            evidence.append(
                _metric_evidence(
                    "gross_margin", "毛利率", margin, "%", "insufficient",
                    basis, disclosed,
                    f"报告期 {latest['_period_end']}；这是单期水平，不代表毛利率变化趋势。",
                )
            )
        else:
            missing.append("最新已公告记录没有毛利率。")
    operating = _number(cash_flow.get("net_operating_cash_flow")) if cash_flow else None
    if operating is not None and cash_flow is not None:
        _, cash_date = _metric_basis(cash_flow, "net_operating_cash_flow")
        evidence.append(_metric_evidence(
            "operating_cash_flow", "经营活动现金净额", operating / 1e8, "亿元", "insufficient",
            "已公告现金流量表", cash_date,
            f"报告期 {cash_flow['_period_end']}。结合利润同比可观察经营回款与盈利方向。",
        ))
    missing.append("经营分类、同行比较和增长持续性仍需单独核对。")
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
    daily: pl.DataFrame,
    data_date: str | None,
    asset_type: str,
) -> dict[str, Any]:
    evidence: list[dict[str, Any]] = []
    missing: list[str] = []
    if daily.is_empty():
        missing.append("日线数据不可用。")
    else:
        current = daily[-1].to_dicts()[0]
        close = _number(current.get("close"))
        for period in (20, 60):
            key = f"ma{period}"
            label = f"收盘价相对 {period} 日均线"
            average = _number(current.get(key))
            if average is None and "close" in daily.columns and daily.height >= period:
                closes = [_number(value) for value in daily["close"].tail(period)]
                if all(value is not None and value > 0 for value in closes):
                    average = fmean(closes)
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
        if volume_ratio is None and "volume" in daily.columns and daily.height >= 6:
            volumes = [_number(value) for value in daily["volume"].tail(6)]
            if all(value is not None and value >= 0 for value in volumes):
                prior_average = fmean(volumes[:-1])
                if prior_average > 0:
                    volume_ratio = volumes[-1] / prior_average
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
                    "日线当日成交量 / 前五个交易日平均成交量", data_date,
                    "放量上涨标为正向、放量下跌标为负向；缩量或平盘仅标混合。",
                )
            )

    if asset_type == "stock" and latest is not None:
        earnings_growth = _number(latest.get("net_income_yoy"))
        if earnings_growth is not None:
            status = "positive" if earnings_growth > 0 else "negative" if earnings_growth < 0 else "mixed"
            basis, disclosed = _metric_basis(latest, "net_income_yoy")
            evidence.append(
                _metric_evidence(
                    "net_income_yoy", "已公告归母净利润同比", earnings_growth, "%", status,
                    basis, disclosed,
                    f"财务报告期 {latest['_period_end']}。亏损收窄也可能显示正同比。",
                )
            )
        else:
            missing.append("最新已公告记录没有归母净利润同比。")
    elif asset_type == "stock":
        missing.append("没有可用的已公告归母净利润同比。")
    return {
        "id": "oneil",
        "title": _FRAMEWORK_BY_ID["oneil"]["title"],
        "status": _combined_status(evidence),
        "summary": "日线趋势、价格变化和量价状态汇总" + ("，并列出可用利润增速。" if latest else "。"),
        "evidence": evidence,
        "missing": missing,
    }


def _market_comparison(repo, symbol: str, daily: pl.DataFrame) -> dict | None:
    benchmark = _MARKET_INDEX.get(symbol.rpartition(".")[2])
    if not benchmark or daily.height < 21 or not {"date", "close"} <= set(daily.columns):
        return None
    start, end = daily["date"][-21], daily["date"][-1]
    prices = _load_daily(repo, "index", benchmark, end)
    if prices.is_empty():
        return None
    matched = prices.filter(pl.col("date").is_in([start, end]))
    if matched.height != 2 or "close" not in matched.columns:
        return None
    previous, current = map(_number, matched["close"])
    if previous is None or previous <= 0 or current is None or current <= 0:
        return None
    return _metric_evidence(
        "market_return_20d", f"{CORE_INDEX_NAMES[benchmark]}同期涨跌", (current / previous - 1) * 100,
        "%", "insufficient", "本地指数日线 · 与证券近 20 个交易区间对齐", end.isoformat(),
        "交易所宽基作为市场背景参考。行业景气与宏观周期仍需独立判断。",
    )


def _build_marks(daily: pl.DataFrame, data_date: str | None, market: dict | None) -> dict[str, Any]:
    evidence: list[dict[str, Any]] = []
    missing: list[str] = ["宏观与行业周期仍需结合其他数据核对。"]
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
    if market is not None:
        evidence.append(market)
    return {
        "id": "marks",
        "title": _FRAMEWORK_BY_ID["marks"]["title"],
        "status": _combined_status(evidence),
        "summary": "观察近期价格回撤及可用的市场背景。" if evidence else "缺少可用的价格回撤证据。",
        "evidence": evidence,
        "missing": missing,
    }


def evaluate_symbol(repo, symbol: str, *, supplement: bool = False, capset: CapabilitySet | None = None) -> dict[str, Any]:
    """Build a read-only report from repository daily bars and announced financials."""
    now = cn_now()
    today = now.date()
    asset_type = repo.resolve_asset_type(symbol)
    if asset_type not in {"stock", "etf"}:
        raise ValueError("仅支持 A 股和 ETF")

    # Match the daily pipeline's earliest final-bar time after fixed-price trading.
    end = today if now.time() >= _FINAL_DAILY_TIME else today - timedelta(days=1)
    daily = _load_daily(repo, asset_type, symbol, end)
    price_basis = "已落盘的本地日线，趋势与回撤使用复权收盘价。盘中使用上一可用交易日。"
    if asset_type == "stock":
        price_basis += "本地市净率使用原始收盘价。"
    added_daily = False
    if supplement and asset_type == "etf":
        remote_daily = market_catalog.read_daily(symbol, end - timedelta(days=_WINDOW_DAYS), end, "etf")
        if not remote_daily.is_empty() and (
            daily.is_empty() or (remote_daily["date"][-1], remote_daily.height) > (daily["date"][-1], daily.height)
        ):
            daily = remote_daily
            price_basis = "同花顺场内 ETF 日线（前复权，单标的补查）。"
            added_daily = True
    last_day = _date_value(daily[-1].to_dicts()[0].get("date")) if daily.height else None
    data_date = last_day.isoformat() if last_day else None
    metrics = cash_flow = valuation = market = financial_source = None
    added_financial = False
    if asset_type == "stock":
        metrics, cash_flow, financial_source, added_financial = _financial_evidence(
            Path(repo.store.data_dir), symbol, today, supplement, capset,
        )
        if supplement:
            valuation = _stock_valuation(symbol, today)
        market = _market_comparison(repo, symbol, daily)
    financial_dates = [
        announced for row in (metrics, cash_flow) if row is not None
        for announced in (row["_announce_date"], *(disclosed for _, disclosed in row.get("_basis", {}).values()))
    ]
    financial_as_of = max(financial_dates, default=None)
    name = repo.get_name_map([symbol]).get(symbol)
    frameworks = [
        _build_graham(metrics, daily, data_date, asset_type, valuation or {}, cash_flow),
        _build_lynch(metrics, asset_type, cash_flow),
        _build_oneil(metrics, daily, data_date, asset_type),
        _build_marks(daily, data_date, market),
    ]
    fund_rows = []
    if asset_type == "etf":
        from .fund_evidence import get_fund_evidence

        fund_rows, missing = get_fund_evidence(symbol, today) if supplement else ([], [])
        frameworks.append({
            "id": "fund", "title": "ETF 基金披露", "status": "insufficient",
            "summary": "观察报告期单位净值、基金规模及定期披露的主要持仓。",
            "evidence": fund_rows, "missing": missing,
        })
    added_valuation = any(
        row["basis"].startswith("同花顺估值快照") for row in frameworks[0]["evidence"]
    )
    return {
        "symbol": symbol,
        "name": name,
        "asset_type": asset_type,
        "evaluated_at": now.isoformat(),
        "as_of": data_date,
        "price_basis": price_basis,
        "financial_as_of": financial_as_of,
        "financial_source": financial_source,
        "supplement_available": True,
        "supplement_added": bool(added_financial or added_valuation or added_daily or fund_rows),
        "frameworks": frameworks,
        "disclaimer": "仅为基于可用公开行情与已公告财务数据的分析清单，不构成投资建议；启发式阈值为本产品观察线，不代表原书规则。",
    }
