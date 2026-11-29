"""Read the equity index and listed ETF catalogs without changing stock pools."""
from __future__ import annotations

import logging
from datetime import date, timedelta

import polars as pl

from app.data_providers import custom
from app.data_providers.base import ProviderRequestError
from app.indicators.pipeline import compute_enriched
from app.market_time import cn_today
from app.plugins.fuyao.client import FuyaoError
from app.services.shared_work import SharedWork, WorkBusyError

logger = logging.getLogger(__name__)
_catalog_work = SharedWork("market-catalog", max_pending=4, max_entries=4)
_daily_work = SharedWork("market-catalog-daily", max_pending=8, max_entries=64,
                         size_of=lambda frame: frame.estimated_size())
_SOURCE_ERRORS = (FuyaoError, KeyError, ProviderRequestError, ValueError, WorkBusyError)


def read_catalog(repo, asset_type: str) -> dict:
    local = repo.get_instruments_asset(asset_type)
    rows = {}
    if not local.is_empty():
        for row in local.select("symbol", "name").iter_rows(named=True):
            symbol = row["symbol"]
            rows[symbol] = {
                **row, "asset_type": asset_type, "exchange": symbol.rpartition(".")[2],
                "categories": [], "source": "local",
            }
    complete = False
    try:
        provider = custom.get_provider("fuyao")
        official, complete = _catalog_work.run(
            (provider, asset_type), lambda: provider.get_market_catalog(asset_type), ttl_s=900,
        )
        if asset_type == "etf" and complete:
            # 本地维表还收录部分一级市场认购代码，场内列表采用同花顺 ETF 目录。
            rows.clear()
        rows.update((row["symbol"], row) for row in official)
    except _SOURCE_ERRORS:
        logger.debug("同花顺 %s 目录不可用，使用本地标的", asset_type)
    return {"rows": sorted(rows.values(), key=lambda row: row["symbol"]), "complete": complete}


def read_daily(symbol: str, start: date, end: date, asset_type: str) -> pl.DataFrame:
    today = cn_today()
    try:
        floor = today.replace(year=today.year - 5)
    except ValueError:
        floor = today.replace(year=today.year - 5, day=28)
    padded_start = max(floor, start - timedelta(days=120))
    if padded_start > end:
        return pl.DataFrame()
    try:
        provider = custom.get_provider("fuyao")

        def load():
            raw = provider.get_market_daily(symbol, padded_start, end, asset_type)
            return raw if raw.is_empty() else compute_enriched(raw, factors=None, instruments=None)

        enriched = _daily_work.run(
            (provider, symbol, padded_start, end, asset_type),
            load, ttl_s=120,
        )
    except _SOURCE_ERRORS:
        logger.debug("同花顺 %s 日线不可用: %s", asset_type, symbol)
        return pl.DataFrame()
    return enriched if enriched.is_empty() else enriched.filter(pl.col("date").is_between(start, end))
