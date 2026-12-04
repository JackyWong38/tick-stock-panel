"""Point-in-time ETF facts backed by Fuyao's public fund disclosures."""
from __future__ import annotations

import logging
import math
from datetime import date, datetime
from typing import Any

from app.data_providers import custom
from app.data_providers.base import ProviderRequestError
from app.market_time import CN_TZ
from app.plugins.fuyao.client import FuyaoError
from app.services.shared_work import SharedWork, WorkBusyError

logger = logging.getLogger(__name__)

_fund_work = SharedWork(
    "investment-review-fund-evidence", max_pending=4, max_entries=32
)
_CACHE_TTL_S = 180
_MAX_HOLDINGS = 10


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (OverflowError, TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _date_from_ms(value: Any) -> date | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        milliseconds = int(value)
        if milliseconds <= 0:
            return None
        return datetime.fromtimestamp(milliseconds / 1000, CN_TZ).date()
    except (OverflowError, OSError, TypeError, ValueError):
        return None


def _eligible_report(row: dict, today: date) -> tuple[date, date] | None:
    end_date = _date_from_ms(row.get("end_date_ms"))
    publish_date = _date_from_ms(row.get("publish_date_ms"))
    # Exclude same-day and future disclosures: the API timestamp does not prove
    # that a release was available before the close on its publication date.
    if end_date is None or publish_date is None or end_date > today or publish_date >= today:
        return None
    if end_date > publish_date:
        return None
    return end_date, publish_date


def _latest_report(rows: Any, today: date) -> tuple[dict | None, tuple[date, date] | None]:
    candidates: list[tuple[tuple[date, date], dict]] = []
    if not isinstance(rows, list):
        return None, None
    for row in rows:
        if not isinstance(row, dict):
            continue
        report = _eligible_report(row, today)
        if report is not None:
            candidates.append((report, row))
    if not candidates:
        return None, None
    report, row = max(candidates, key=lambda item: item[0])
    return row, report


def _evidence(
    evidence_id: str,
    label: str,
    value: float,
    unit: str,
    basis: str,
    as_of: date,
    detail: str,
) -> dict[str, Any]:
    return {
        "id": evidence_id,
        "label": label,
        "value": round(value, 4),
        "unit": unit,
        "status": "insufficient",
        "basis": basis,
        "as_of": as_of.isoformat(),
        "detail": detail,
    }


def _stock_asset(value: Any) -> bool:
    text = str(value or "").strip().casefold()
    return bool(text) and any(
        token in text
        for token in ("stock", "equity", "股票", "个股", "a股", "港股", "美股", "境外股")
    )


def _rank(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or not number.is_integer():
        return None
    result = int(number)
    return result if 1 <= result <= _MAX_HOLDINGS else None


def _holding_rows(rows: Any, report: tuple[date, date]) -> list[tuple[int, dict]]:
    if not isinstance(rows, list):
        return []
    end_date, publish_date = report
    by_rank: dict[int, dict] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        if _eligible_report(row, date.max) != (end_date, publish_date):
            continue
        rank = _rank(row.get("investment_rank"))
        name = str(row.get("stock_name") or "").strip()
        ratio = _number(row.get("hold_ratio"))
        if rank is None or not name or not _stock_asset(row.get("asset_type")):
            continue
        if ratio is None or not 0 <= ratio <= 100:
            continue
        by_rank.setdefault(rank, row)
    return [(rank, by_rank[rank]) for rank in sorted(by_rank)]


def _fetch(symbol: str, today: date) -> tuple[list[dict], list[str]]:
    evidence: list[dict] = []
    missing: list[str] = []
    try:
        provider = custom.get_provider("fuyao")
    except (KeyError, ValueError, ProviderRequestError):
        logger.warning("ETF public evidence provider is unavailable")
        return evidence, ["扶摇基金公开资料暂不可用（数据源未配置或未启用）。"]

    indicators = None
    holdings = None
    indicator_failed = False
    holdings_failed = False
    try:
        indicators = _fund_work.run(
            (provider, "financials", symbol, today),
            lambda: provider.get_fund_financial_indicators(symbol), ttl_s=_CACHE_TTL_S,
        )
    except (FuyaoError, ProviderRequestError, KeyError, WorkBusyError):
        indicator_failed = True
        logger.warning("ETF financial disclosure request failed for %s", symbol)
    try:
        holdings = _fund_work.run(
            (provider, "holdings", symbol, today),
            lambda: provider.get_fund_portfolio_holdings(symbol), ttl_s=_CACHE_TTL_S,
        )
    except (FuyaoError, ProviderRequestError, KeyError, WorkBusyError):
        holdings_failed = True
        logger.warning("ETF portfolio disclosure request failed for %s", symbol)

    indicator, report = _latest_report(indicators, today)
    if indicator is None or report is None:
        missing.append(
            "基金财务指标请求失败，暂无法核实公开披露。"
            if indicator_failed
            else "没有早于分析日已生效的基金财务指标披露。"
        )
    else:
        end_date, publish_date = report
        period_note = f"报告期截至 {end_date.isoformat()}；公告日 {publish_date.isoformat()}。"
        share_nav = _number(indicator.get("share_nav"))
        if share_nav is not None and share_nav > 0:
            evidence.append(
                _evidence(
                    "fund_share_nav",
                    "基金单位净值",
                    share_nav,
                    "元/份（源未标币种）",
                    "Fuyao /api/fund/financials/indicators.share_nav",
                    publish_date,
                    period_note,
                )
            )
        else:
            missing.append("最近已生效基金财务指标缺少有效单位净值。")

        asset_nav = _number(indicator.get("asset_nav"))
        if asset_nav is not None and asset_nav >= 0:
            evidence.append(
                _evidence(
                    "fund_asset_nav",
                    "基金资产净值",
                    asset_nav,
                    "来源金额",
                    "Fuyao /api/fund/financials/indicators.asset_nav",
                    publish_date,
                    f"{period_note} 按上游原值展示；接口未注明金额单位。",
                )
            )
        else:
            missing.append("最近已生效基金财务指标缺少有效基金资产净值。")

    holding_report, report = _latest_report(holdings, today)
    if holding_report is None or report is None:
        missing.append(
            "基金持仓请求失败，暂无法核实公开披露。"
            if holdings_failed
            else "没有早于分析日已生效的基金持仓报告。"
        )
    else:
        end_date, publish_date = report
        rows = _holding_rows(holdings, report)[:_MAX_HOLDINGS]
        if not rows:
            missing.append("最近已生效持仓报告未提供可识别的前十大股票持仓。")
        else:
            ratios: list[float] = []
            for rank, row in rows:
                ratio = _number(row.get("hold_ratio"))
                if ratio is None:
                    continue
                ratios.append(ratio)
                stock_name = str(row.get("stock_name") or "").strip()
                evidence.append(
                    _evidence(
                        f"fund_holding_{rank}",
                        f"前十大股票：{stock_name}",
                        ratio,
                        "%",
                        "Fuyao /api/fund/portfolio/holdings.hold_ratio；上游值为百分点",
                        publish_date,
                        f"报告期截至 {end_date.isoformat()}；公告日 {publish_date.isoformat()}；排名第 {rank}。",
                    )
                )
            total_ratio = sum(ratios)
            if ratios and total_ratio <= 100:
                evidence.append(
                    _evidence(
                        "fund_top10_stock_concentration",
                        "已披露前十大股票集中度",
                        total_ratio,
                        "%",
                        "同一报告期内已披露前十大股票 hold_ratio 合计",
                        publish_date,
                        f"报告期截至 {end_date.isoformat()}；公告日 {publish_date.isoformat()}；前十大中识别 {len(ratios)} 只股票。仅表示所披露前十大股票的合计权重，不代表基金全部资产配置。",
                    )
                )
            elif ratios:
                missing.append("最近已生效前十大股票持仓比例合计超过 100%，未显示集中度汇总。")
            else:
                missing.append("最近已生效持仓报告没有有效的股票持仓比例。")

    return evidence, missing


def get_fund_evidence(symbol: str, today: date) -> tuple[list[dict], list[str]]:
    """Return bounded, point-in-time ETF evidence and explicit missing-data notes."""
    normalized_symbol = str(symbol or "").strip().upper()
    if not normalized_symbol or not isinstance(today, date):
        return [], ["基金代码或分析日期无效，无法读取公开证据。"]
    return _fetch(normalized_symbol, today)
