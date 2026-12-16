"""Read-only views of the publisher's Bagholder 50 index."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
from collections.abc import Callable
from datetime import date as trading_date
from datetime import datetime, time, timedelta, timezone
from time import monotonic
from typing import Generic, Literal, TypeVar

import httpx
from fastapi import APIRouter, HTTPException
from pydantic import AwareDatetime, BaseModel, Field, FiniteFloat, model_validator

from app.custom._bagholder50_api import router as research_router
from app.extensions import BACKEND_EXTENSION_API_VERSION, BackendExtensionRegistrar

EXTENSION_ID = "tsp.bagholder50"
EXTENSION_API_VERSION = BACKEND_EXTENSION_API_VERSION
SOURCE_ROOT = "https://indices-toocoldcc.pages.dev/data"
FEED_URL = f"{SOURCE_ROOT}/agent/bagholder50.json"
HISTORY_URL = f"{SOURCE_ROOT}/bagholder50.json"
BEIJING = timezone(timedelta(hours=8))
MARKET_CLOSE = time(15)
MAX_BYTES = 1024 * 1024
CACHE_SECONDS = 120
ViewName = Literal["holdings_today", "avoid_tomorrow"]

_router = APIRouter(prefix="/api/custom/bagholder50")
_logger = logging.getLogger(__name__)


class _Constituent(BaseModel):
    ts_code: str = Field(pattern=r"^[0-9]{6}\.(SH|SZ|BJ)$")
    name: str = Field(min_length=1, max_length=80)
    today_return: FiniteFloat
    bagholder_rank: int = Field(strict=True, ge=1, le=50)
    bagholder_score: FiniteFloat = Field(ge=0, le=1)


class _View(BaseModel):
    status: Literal["ready", "not_ready"]
    signal_date: trading_date | None
    trade_date: trading_date | None
    items: list[_Constituent] = Field(max_length=50)

    @model_validator(mode="after")
    def check_rows(self):
        if self.status == "not_ready":
            if self.items:
                raise ValueError("a pending list must be empty")
            return self
        if not self.signal_date or not self.trade_date or not self.signal_date < self.trade_date:
            raise ValueError("the signal date must precede the trade date")
        if [row.bagholder_rank for row in self.items] != list(range(1, 51)):
            raise ValueError("expected 50 constituents ordered by published rank")
        if len({row.ts_code for row in self.items}) != 50:
            raise ValueError("duplicate constituent symbols")
        scores = [row.bagholder_score for row in self.items]
        if scores != sorted(scores, reverse=True):
            raise ValueError("scores do not match the published order")
        return self


class _Calendar(BaseModel):
    source: Literal["tushare.trade_cal"]
    coverage_start: trading_date
    coverage_end: trading_date
    open_dates: list[trading_date] = Field(min_length=1, max_length=1500)
    sha256: str

    @model_validator(mode="after")
    def check_calendar(self):
        if self.open_dates != sorted(set(self.open_dates)):
            raise ValueError("calendar dates must be sorted and unique")
        if not self.coverage_start <= self.open_dates[0] <= self.open_dates[-1] <= self.coverage_end:
            raise ValueError("calendar dates fall outside the published range")
        contract = self.model_dump(mode="json", exclude={"sha256"})
        encoded = json.dumps(contract, ensure_ascii=False, separators=(",", ":")).encode()
        if self.sha256 != hashlib.sha256(encoded).hexdigest():
            raise ValueError("calendar digest mismatch")
        return self


class _Policy(BaseModel):
    timezone: Literal["UTC+08:00"]
    market_close: time
    expected_update_time: time
    calendar: _Calendar


class _Return(BaseModel):
    value: FiniteFloat | None = Field(alias="return")


class _Summary(BaseModel):
    latest_date: trading_date
    latest_point: FiniteFloat = Field(ge=0)
    annualized_return: FiniteFloat | None
    recent_returns: dict[str, _Return | None]


class _Index(BaseModel):
    data_end_date: trading_date
    constituent_count: Literal[50]
    summary: _Summary


class _Feed(BaseModel):
    schema_version: Literal[1]
    data_product: Literal["bagholder50_agent_feed"]
    canonical_url: str
    generated_at_utc: AwareDatetime
    index: _Index
    selection_policy: _Policy
    views: dict[ViewName, _View]

    @model_validator(mode="after")
    def check_publication(self):
        policy = self.selection_policy
        if self.canonical_url != FEED_URL or policy.market_close != MARKET_CLOSE:
            raise ValueError("unexpected canonical URL or market close")
        if self.index.summary.latest_date != self.index.data_end_date:
            raise ValueError("inconsistent selection policy or index date")
        if self.views.keys() != {"holdings_today", "avoid_tomorrow"}:
            raise ValueError("missing published view")
        if any(view.signal_date and view.signal_date > self.index.data_end_date for view in self.views.values()):
            raise ValueError("signal date is newer than the published index")
        return self


class _HistoryPoint(BaseModel):
    date: trading_date = Field(validation_alias="time")
    close: FiniteFloat = Field(ge=0)


class _HistoryMeta(BaseModel):
    post_publication_start_date: trading_date | None = None


class _History(BaseModel):
    meta: _HistoryMeta
    ohlc: list[_HistoryPoint] = Field(min_length=1, max_length=12_000)

    @model_validator(mode="after")
    def check_order(self):
        dates = [row.date for row in self.ohlc]
        if dates != sorted(set(dates)):
            raise ValueError("history needs one ordered point per trading date")
        return self


def _matching_view(target: trading_date | None, *views: _View) -> _View:
    if target is not None:
        for view in views:
            if view.status == "ready" and view.trade_date == target:
                return view
    return _View(status="not_ready", trade_date=target, signal_date=None, items=[])


def _current_snapshot(feed: _Feed, now: datetime) -> dict:
    local_now = now.astimezone(BEIJING)
    today = local_now.date()
    policy = feed.selection_policy
    calendar = policy.calendar
    if not calendar.coverage_start <= today <= calendar.coverage_end:
        raise HTTPException(503, detail="官方交易日历尚未覆盖当前日期")
    today_is_open = today in calendar.open_dates
    upcoming = next((day for day in calendar.open_dates if day > today), None)
    today_holdings = feed.views["holdings_today"]
    next_avoid = feed.views["avoid_tomorrow"]
    summary = feed.index.summary
    recent_returns = {period: summary.recent_returns.get(period) for period in ("1d", "5d", "20d")}
    return {
        "latest_date": summary.latest_date,
        "latest_point": summary.latest_point,
        "annualized_return": summary.annualized_return,
        "recent_returns": {period: entry.value if entry else None for period, entry in recent_returns.items()},
        "published_at": feed.generated_at_utc,
        "expected_update_time": policy.expected_update_time,
        "selected_view": "holdings_today" if today_is_open and local_now.time() < policy.market_close else "avoid_tomorrow",
        "views": {
            "holdings_today": _matching_view(today if today_is_open else None, next_avoid, today_holdings),
            "avoid_tomorrow": _matching_view(upcoming, next_avoid),
        },
    }


async def _download(url: str) -> bytes:
    proxy = os.environ.get("TSP_BAGHOLDER50_PROXY", "http://127.0.0.1:10808") or None
    async with (
        asyncio.timeout(12),
        httpx.AsyncClient(proxy=proxy, trust_env=False, follow_redirects=False, timeout=8) as client,
        client.stream("GET", url, headers={"Accept": "application/json"}) as response,
    ):
        response.raise_for_status()
        body = bytearray()
        async for chunk in response.aiter_bytes():
            body.extend(chunk)
            if len(body) > MAX_BYTES:
                raise ValueError("publication is too large")
        return bytes(body)


T = TypeVar("T", bound=BaseModel)


class _Publication(Generic[T]):
    def __init__(self, url: str, parse: Callable[[bytes], T]):
        self.url = url
        self.parse = parse
        self.ready: T | None = None
        self.expires_at = 0.0
        self.pending: asyncio.Task[T | None] | None = None

    async def _refresh(self) -> T | None:
        try:
            value = self.parse(await _download(self.url))
            self.ready = value
            self.expires_at = monotonic() + CACHE_SECONDS
            return value
        except (httpx.HTTPError, OSError, TimeoutError, ValueError) as exc:
            _logger.warning("Bagholder 50 publication unavailable (%s)", type(exc).__name__)
            return None
        finally:
            self.pending = None

    async def get(self) -> T:
        if self.ready is not None and monotonic() < self.expires_at:
            return self.ready
        if self.pending is None:
            self.pending = asyncio.create_task(self._refresh())
        value = await asyncio.shield(self.pending)
        if value is None:
            raise HTTPException(502, detail="暂时无法读取韭菜50官方数据，请稍后重试")
        return value


_feed = _Publication(FEED_URL, _Feed.model_validate_json)
_history = _Publication(HISTORY_URL, _History.model_validate_json)


def setup(registrar: BackendExtensionRegistrar) -> None:
    registrar.include_router(_router)
    registrar.include_router(research_router)


@_router.get("")
async def snapshot() -> dict:
    return _current_snapshot(await _feed.get(), datetime.now(BEIJING))


@_router.get("/history")
async def history() -> dict:
    publication = await _history.get()
    return {"points": publication.ohlc, "publication_start": publication.meta.post_publication_start_date}
