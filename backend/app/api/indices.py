"""指数与场内 ETF 的目录、行情与同步。"""

from __future__ import annotations

import re
import threading
import time
from datetime import date, timedelta
from typing import Annotated, Literal

import polars as pl
from fastapi import APIRouter, HTTPException, Query, Request

from app.api.intraday import index_quotes as cached_index_quotes
from app.indicators.pipeline import compute_enriched
from app.market_time import cn_now, cn_today
from app.services import (
    index_sync,
    kline_sync,
    market_catalog,
    preferences,  # noqa: F401
    trading_day,
)
from app.tickflow.capabilities import Cap

router = APIRouter(prefix="/api/index", tags=["index"])

# 指数分钟结果进程内缓存: 吸收板块切换卡片/指数页轮询与重挂载的重复请求
_INDEX_MINUTE_CACHE_TTL = 10.0
_INDEX_MINUTE_CACHE_MAX = 32
_index_minute_cache: dict[tuple[str, str, str, str], tuple[float, pl.DataFrame]] = {}
_index_minute_cache_lock = threading.Lock()


def _index_info(repo, symbol: str, asset_type: str = "index") -> dict:
    df = repo.get_etf_instruments() if asset_type == "etf" else repo.get_index_instruments()
    if df.is_empty() or "symbol" not in df.columns:
        return {}
    hit = df.filter(pl.col("symbol") == symbol).head(1)
    if hit.is_empty():
        return {}
    return hit.to_dicts()[0]


@router.get("/catalog")
def get_market_catalog(request: Request, asset_type: Literal["index", "etf"] = "index"):
    return market_catalog.read_catalog(request.app.state.repo, asset_type)


@router.get("/quotes")
def get_catalog_quotes(request: Request, symbols: str = Query(..., max_length=440)) -> dict:
    """Get quotes for one visible page without subscribing to the entire catalog."""
    page = list(dict.fromkeys(code.strip().upper() for code in symbols.split(",") if code.strip()))
    if not 1 <= len(page) <= 32 or any(not re.fullmatch(r"[0-9]{6}\.(SH|SZ|BJ|TI|CSI)", code) for code in page):
        raise HTTPException(422, detail="请提供最多 32 个有效的指数代码")
    quotes = market_catalog.read_index_quotes(page)
    missing = [symbol for symbol in page if symbol not in quotes]
    if missing:
        for row in cached_index_quotes(request, ",".join(missing))["rows"]:
            quotes.setdefault(row["symbol"], row)
        pending = [symbol for symbol in missing if quotes.get(symbol, {}).get("change_pct") is None]
        if pending:
            quotes.update(market_catalog.read_index_closes(pending))
    return {"rows": [quotes[symbol] for symbol in page if symbol in quotes]}


@router.get("/daily")
def get_index_daily(
    request: Request,
    symbol: str = Query(..., description="指数代码, 如 000001.SH"),
    days: int = Query(120, ge=10, le=2000),
    start_date: str | None = Query(None, description="起始日期 YYYY-MM-DD, 优先于 days"),
    end_date: str | None = Query(None, description="截止日期 YYYY-MM-DD, 默认今天"),
    asset_type: Literal["index", "etf"] = "index",
):
    """读取指数或 ETF 日线，每个响应使用单一来源与价格口径。"""
    repo = request.app.state.repo
    # 未传 end_date 时用北京今天。实时注入只在内存缓存命中时补当日 K,
    # 缓存冷时 parquet 当日行能否进结果取决于这个窗口右端。
    try:
        end = date.fromisoformat(end_date) if end_date else cn_today()
        start = date.fromisoformat(start_date) if start_date else end - timedelta(days=days)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="日期格式应为 YYYY-MM-DD") from exc
    info = _index_info(repo, symbol, asset_type)
    if start > end:
        raise HTTPException(status_code=422, detail="开始日期不能晚于结束日期")

    if asset_type == "etf":
        remote = market_catalog.read_daily(symbol, start, end, asset_type)
        if not remote.is_empty():
            return {"symbol": symbol, "name": info.get("name"), "index_info": info,
                    "rows": remote.to_dicts(), "source": "fuyao_forward"}
        df = repo.get_etf_daily(symbol, start, end)
    else:
        df = repo.get_index_daily(symbol, start, end)
    if not df.is_empty():
        from app.api.kline import _maybe_inject_live_candle
        rows = _maybe_inject_live_candle(request, symbol, df.to_dicts(), asset_type)
        return {"symbol": symbol, "name": info.get("name"), "index_info": info,
                "rows": rows, "source": f"{asset_type}_enriched"}

    if asset_type == "index":
        remote = market_catalog.read_daily(symbol, start, end, asset_type)
        if not remote.is_empty():
            return {"symbol": symbol, "name": info.get("name"), "index_info": info,
                    "rows": remote.to_dicts(), "source": "fuyao"}

    capset = request.app.state.capabilities
    if asset_type == "etf" or symbol.endswith((".TI", ".CSI")) or not capset.has(Cap.KLINE_DAILY_BATCH):
        return {"symbol": symbol, "name": info.get("name"), "index_info": info, "rows": [], "source": "none"}

    try:
        raw = kline_sync.sync_daily_batch([symbol], count=days + 150)
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"TickFlow fetch failed: {e}") from e
    if raw.is_empty():
        return {"symbol": symbol, "name": info.get("name"), "index_info": info, "rows": [], "source": "none"}

    enriched = compute_enriched(raw, factors=None, instruments=None)
    rows = enriched.filter((pl.col("date") >= start) & (pl.col("date") <= end)).to_dicts()
    return {"symbol": symbol, "name": info.get("name"), "index_info": info, "rows": rows, "source": "live"}


@router.get("/minute")
def get_index_minute(
    request: Request,
    symbol: str = Query(..., description="指数代码, 如 000001.SH"),
    trade_date: Annotated[date | None, Query(alias="date", description="交易日期，休市时默认最近本地交易日")] = None,
    asset_type: Literal["index", "etf"] = "index",
):
    """实时读取指数分钟 K。不写入股票分钟 parquet。

    历史深度由当前分钟源决定, 显式日期不会因空数据而替换。
    未指定日期且确认休市时使用最近本地指数日 K 的日期。
    结果带 10s 进程内缓存, 不同指数、日期和分钟源分别缓存。
    """
    repo = request.app.state.repo
    capset = request.app.state.capabilities
    info = _index_info(repo, symbol, asset_type)
    today = cn_today()
    day = trade_date or today
    if trade_date is None and trading_day.is_trading_day() is False:
        read_daily = repo.get_etf_daily if asset_type == "etf" else repo.get_index_daily
        daily = read_daily(symbol, today - timedelta(days=366), today, columns=["date"])
        if not daily.is_empty():
            day = daily["date"].max() or today
    if day > today:
        return {
            "symbol": symbol,
            "name": info.get("name"),
            "index_info": info,
            "date": str(day),
            "rows": [],
            "source": "future",
        }
    cache_key = (asset_type, symbol, day.isoformat(), kline_sync._selected_minute_provider_name())
    now = time.monotonic()
    with _index_minute_cache_lock:
        hit = _index_minute_cache.get(cache_key)
    if hit is not None and now - hit[0] < _INDEX_MINUTE_CACHE_TTL:
        df = hit[1]
    else:
        options = {"raw_basis": True} if asset_type == "etf" else {}
        df = kline_sync.fetch_minute_single(symbol, day, asset_type=asset_type, capset=capset, **options)
        with _index_minute_cache_lock:
            _index_minute_cache[cache_key] = (time.monotonic(), df)
            while len(_index_minute_cache) > _INDEX_MINUTE_CACHE_MAX:
                oldest = min(_index_minute_cache, key=lambda k: _index_minute_cache[k][0])
                del _index_minute_cache[oldest]
    return {
        "symbol": symbol,
        "name": info.get("name"),
        "index_info": info,
        "date": str(day),
        "rows": df.to_dicts(),
        "source": "live" if not df.is_empty() else "none",
    }


@router.post("/sync_instruments")
def sync_index_instruments(request: Request):
    """同步 CN_Index 指数标的列表。"""
    repo = request.app.state.repo
    count = index_sync.sync_index_instruments(repo)
    return {"status": "ok", "count": count}


@router.post("/sync_daily")
def sync_index_daily(
    request: Request,
    days: int = Query(365, ge=30, le=5000),
    retry_gaps: bool = Query(False),
):
    """同步指数日K到独立 parquet。"""
    repo = request.app.state.repo
    capset = request.app.state.capabilities
    if not index_sync.daily_source_available(capset, "index"):
        raise HTTPException(status_code=403, detail="请配置可用的指数日K数据源")
    end = cn_now()
    start = end - timedelta(days=days)
    count = index_sync.sync_index_instruments(repo, pull_index=True, pull_etf=False)
    try:
        coverage = {}
        rows = index_sync.sync_and_persist_index_daily(
            repo, capset, start_date=start, end_date=end,
            coverage=coverage, retry_gaps=retry_gaps,
        )
    except kline_sync.ProviderRequestError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    status = coverage.get("status") or ("ok" if rows else "empty")
    if status == "full":
        status = "ok"
    return {"status": status, "index_count": count, "rows_written": rows, "coverage": coverage or None}
