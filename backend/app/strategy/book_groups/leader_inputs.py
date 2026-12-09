"""Dated, end-of-session confirmation evidence for the E02 execution variant."""
from __future__ import annotations

import logging
from datetime import date, datetime, time
from pathlib import Path

import httpx
import polars as pl

from app.market_time import CN_TZ, cn_now
from app.services.shared_work import SharedWork, WorkBusyError

from .scan_inputs import join_dated
from .sentiment_rules import (
    INDEX_STATE_FIELD,
    SENTIMENT_FIELD,
    THEME_BREADTH_FIELD,
    THEME_RANK_FIELD,
)

logger = logging.getLogger(__name__)
STRATEGY_ID = "book_sentiment_e02_close_confirmation"
_POOL = SharedWork("book_leader.limit_pool", max_entries=8, max_pending=2, wait_timeout_s=8)
_PAGE_SIZE = 200
_MAX_PAGES = 30


def _read_limit_up_pool(client, day: date) -> list[dict]:
    stamp = int(datetime.combine(day, time(), CN_TZ).timestamp() * 1000)
    rows: list[dict] = []
    expected_total = None
    for page in range(1, _MAX_PAGES + 1):
        payload = client._get(
            "/api/a-share/special-data/limit-up-pool",
            {"date_ms": stamp, "page": page, "size": _PAGE_SIZE},
        )
        if not isinstance(payload, dict):
            raise ValueError("invalid limit-up pool envelope")
        details = payload.get("pagination")
        items = payload.get("item")
        if not isinstance(details, dict) or not isinstance(items, list):
            raise ValueError("invalid limit-up pool envelope")
        total = details.get("total")
        if type(total) is not int or not 0 <= total <= _PAGE_SIZE * _MAX_PAGES or details.get("page") != page:
            raise ValueError("invalid limit-up pool pagination")
        if expected_total is not None and total != expected_total:
            raise ValueError("limit-up pool changed during pagination")
        expected_total = total
        rows.extend(items)
        if len(rows) >= total:
            if len(rows) != total or len({row["thscode"] for row in rows}) != total:
                raise ValueError("incomplete or duplicated limit-up pool")
            return rows
        if not items:
            raise ValueError("missing limit-up pool page")
    raise ValueError("limit-up pool exceeds scan scope")


def _fetch_pool(data_dir: Path, day: date) -> list[dict] | None:
    from app.plugins.fuyao.client import FuyaoClient, FuyaoError
    from app.plugins.fuyao.provider import get_api_key

    key = get_api_key()
    if not key:
        return None

    def load():
        client = FuyaoClient(api_key=key, timeout=httpx.Timeout(4, connect=1.5))
        try:
            return _read_limit_up_pool(client, day)
        finally:
            client.close()

    try:
        return _POOL.run((data_dir.resolve(), day), load, ttl_s=30)
    except (FuyaoError, WorkBusyError, httpx.HTTPError, OSError, TypeError, ValueError, KeyError) as exc:
        logger.info("leader confirmation pool unavailable for %s: %s", day, type(exc).__name__)
        return None


def close_confirmation_features(
    repo, current: pl.DataFrame, sentiment: pl.DataFrame, day: date,
) -> tuple[pl.DataFrame, list[str]]:
    fields = ("symbol", "date", "raw_close", "signal_limit_up")
    if not set(fields) <= set(current.columns):
        return sentiment.with_columns(pl.lit(False).alias("blc_inputs_ready")), ["原始收盘价或涨停字段未就绪"]

    now = cn_now()
    market_ready = (
        not sentiment.is_empty()
        and {SENTIMENT_FIELD, INDEX_STATE_FIELD, THEME_RANK_FIELD, THEME_BREADTH_FIELD} <= set(sentiment.columns)
        and sentiment.select(
            pl.all_horizontal(pl.col(name).is_not_null() for name in (
                SENTIMENT_FIELD, INDEX_STATE_FIELD, THEME_RANK_FIELD, THEME_BREADTH_FIELD,
            )).any(),
        ).item()
    )
    if day > now.date() or (day == now.date() and now.time() < time(15, 5)):
        warnings = ["收盘确认策略在 15:05 后读取当日涨停池和封单"]
    elif not market_ready:
        warnings = ["收盘情绪评分、指数状态或题材成分不完整，等待确认数据"]
    else:
        pool = _fetch_pool(Path(repo.store.data_dir), day)
        if pool is not None:
            exact = current.select(fields).filter(pl.col("date") == day)
            source = pl.DataFrame([
                {"symbol": row["thscode"], "source_close": row.get("last_price"),
                 "blc_seal_money": row.get("seal_money"), "is_st": row.get("is_st")}
                for row in pool
            ], schema={"symbol": pl.String, "source_close": pl.Float64, "blc_seal_money": pl.Float64, "is_st": pl.Boolean},
                strict=False)
            facts = exact.join(source, on="symbol", how="left").select(
                "symbol", "date", "blc_seal_money",
                (pl.col("blc_seal_money").is_finite() & (pl.col("blc_seal_money") >= 50_000_000))
                .fill_null(False).alias("blc_seal_ok"),
                (
                    pl.col("signal_limit_up").fill_null(False)
                    & ~pl.col("is_st")
                    & pl.col("raw_close").is_finite()
                    & pl.col("source_close").is_finite()
                    & ((pl.col("raw_close") - pl.col("source_close")).abs() < 0.005)
                ).fill_null(False).alias("blc_limit_up_verified"),
            )
            verified = facts["blc_limit_up_verified"].sum()
            # A nonempty vendor list must reconcile with the date-pinned local bar set.
            if not pool or verified:
                score = sentiment[SENTIMENT_FIELD].drop_nulls()[0]
                index_state = sentiment[INDEX_STATE_FIELD].drop_nulls()[0]
                market_notes = [] if 56 <= score <= 70 and index_state >= 1 else [
                    f"市场情绪 S={score:g}，指数状态 I={index_state:g}；本策略只在 S 56–70 且 I≥1 时开仓"
                ]
                return join_dated(sentiment, facts).with_columns(
                    pl.lit(True).alias("blc_inputs_ready"),
                ), market_notes
            warnings = ["涨停池未能与目标日原始收盘价核对，等待日线同步"]
        else:
            warnings = ["暂未取得扶摇目标日涨停池和封单数据"]
    return sentiment.with_columns(pl.lit(False).alias("blc_inputs_ready")), warnings
