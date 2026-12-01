"""Read the equity index and listed ETF catalogs without changing stock pools."""
from __future__ import annotations

import logging
import math
from datetime import date, time, timedelta

import polars as pl

from app.data_providers import custom
from app.data_providers.base import ProviderRequestError
from app.indicators.pipeline import compute_enriched
from app.market_time import cn_now, cn_today
from app.plugins.fuyao.client import FuyaoError
from app.services.shared_work import SharedWork, WorkBusyError

logger = logging.getLogger(__name__)
_catalog_work = SharedWork("market-catalog", max_pending=4, max_entries=4)
_daily_work = SharedWork("market-catalog-daily", max_pending=8, max_entries=64,
                         size_of=lambda frame: frame.estimated_size())
_index_quote_work = SharedWork("market-catalog-quotes", max_pending=128, max_entries=2048, wait_timeout_s=5)
_index_close_work = SharedWork("market-catalog-closes", max_pending=32, max_entries=256, wait_timeout_s=5)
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


def _catalog_quote_values(provider, symbols: list[str]) -> dict[str, dict | None]:
    quotes: dict[str, dict | None] = dict.fromkeys(symbols)
    for record in provider.get_catalog_index_snapshots(symbols):
        symbol = record["symbol"]
        last, ratio = record.get("last_price"), record.get("change_pct")
        if symbol in quotes and last is not None and ratio is not None and last > 0 and math.isfinite(last) and math.isfinite(ratio):
            quotes[symbol] = {"symbol": symbol, "last_price": last, "change_pct": ratio * 100,
                              "source": "fuyao_snapshot"}

    return quotes


def read_index_quotes(symbols: list[str]) -> dict[str, dict]:
    now = cn_now()
    day = now.date()
    market_time = now.time()
    trading_window = now.weekday() < 5 and (time(9, 15) <= market_time <= time(11, 35)
                                             or time(12, 55) <= market_time <= time(15, 35))
    try:
        provider = custom.get_provider("fuyao")
        if not callable(getattr(provider, "get_catalog_index_snapshots", None)):
            return {}

        def load(keys):
            rows = _catalog_quote_values(provider, [key[3] for key in keys])
            return {key: rows[key[3]] for key in keys}

        records = _index_quote_work.run_many(
            [(provider, day, trading_window, symbol) for symbol in symbols],
            load,
            ttl_s=20 if trading_window else 180,
        )
    except _SOURCE_ERRORS as exc:
        logger.debug("同花顺指数列表快照暂不可用: %s", type(exc).__name__)
        return {}
    return {key[3]: row for key, row in records.items() if row is not None}


def _catalog_daily_close(provider, symbol: str, day: date) -> dict | None:
    try:
        daily = provider.get_market_daily(symbol, day - timedelta(days=21), day, "index")
    except _SOURCE_ERRORS:
        return None
    if daily.height < 2:
        return None
    pairs = daily.select("date", "close").tail(2)
    (previous_day, previous), (latest_day, last) = pairs.rows()
    if (previous_day < latest_day <= day and previous is not None and last is not None
            and previous > 0 and last > 0 and math.isfinite(previous) and math.isfinite(last)):
        return {"symbol": symbol, "date": latest_day.isoformat(), "last_price": last,
                "change_pct": (last / previous - 1) * 100, "source": "fuyao_daily"}
    return None


def read_index_closes(symbols: list[str]) -> dict[str, dict]:
    """Fill remaining gaps with a bounded number of recent daily-bar requests."""
    day = cn_today()
    try:
        provider = custom.get_provider("fuyao")
        records = _index_close_work.run_many(
            [(provider, day, symbol) for symbol in symbols[:12]],
            lambda keys: {key: _catalog_daily_close(provider, key[2], day) for key in keys},
            ttl_s=900,
        )
    except _SOURCE_ERRORS:
        return {}
    return {key[2]: row for key, row in records.items() if row is not None}
