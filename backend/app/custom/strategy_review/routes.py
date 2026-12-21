"""Read-only API and the lifecycle of the review worker."""

from __future__ import annotations

import logging
import sqlite3
import threading
from contextlib import asynccontextmanager, closing
from datetime import date as trading_date
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Query

from app.market_time import cn_now

from .service import ReviewService
from .store import ReviewStore

logger = logging.getLogger(__name__)


def build_router() -> APIRouter:
    service: ReviewService | None = None
    wake: threading.Event | None = None

    @asynccontextmanager
    async def lifespan(app):
        nonlocal service, wake
        stopping = threading.Event()
        requested = threading.Event()
        thread = None
        try:
            repo = app.state.repo
            store = ReviewStore(Path(repo.store.data_dir), cn_now().date())
            active = ReviewService(repo, app.state.strategy_engine, store, stopping)
            service = active
            wake = requested

            def run():
                # Only one collector scans the market, even with multiple serving processes.
                with closing(sqlite3.connect(store.root / "collector.sqlite3", timeout=0)) as lease:
                    acquired = False
                    try:
                        while not stopping.is_set():
                            if not acquired:
                                try:
                                    lease.execute("BEGIN EXCLUSIVE")
                                except sqlite3.OperationalError:
                                    requested.wait(90)
                                    requested.clear()
                                    continue
                                acquired = True
                            try:
                                quotes = getattr(app.state, "quote_service", None)
                                active.tick(cn_now(), quotes.status() if quotes else {})
                            except Exception:
                                logger.exception("strategy review worker failed")
                            requested.wait(90)
                            requested.clear()
                    finally:
                        if acquired:
                            lease.rollback()

            thread = threading.Thread(target=run, name="strategy-review", daemon=True)
            thread.start()
        except Exception:
            logger.exception("strategy review extension unavailable")
        try:
            yield
        finally:
            stopping.set()
            requested.set()
            if thread is not None:
                thread.join(timeout=3)
            service = None
            wake = None

    router = APIRouter(
        prefix="/api/custom/strategy-review", tags=["strategy-review"], lifespan=lifespan
    )

    def get_service() -> ReviewService:
        if service is None:
            raise HTTPException(503, "策略复盘尚未就绪，请检查后端日志")
        return service

    @router.get("/strategies")
    def strategies() -> dict:
        return get_service().summaries()

    @router.post("/refresh")
    def refresh() -> dict:
        get_service()
        if wake is None:
            raise HTTPException(503, "策略复盘采集器尚未就绪")
        wake.set()
        return {"status": "queued"}

    @router.get("/picks")
    def picks(
        strategy_id: str | None = Query(None, max_length=120),
        signal_date: trading_date | None = None,
        status: Literal["pending", "observing", "closed", "unfilled"] | None = None,
        limit: int = Query(50, ge=1, le=200),
        offset: int = Query(0, ge=0, le=10_000_000),
        sort_by: Literal[
            "signal_date",
            "strategy_name",
            "stock",
            "status",
            "entry_date",
            "return_pct",
            "stop_price",
            "target_price",
            "hold_days",
        ] = "signal_date",
        sort_dir: Literal["asc", "desc"] = "desc",
    ) -> dict:
        return get_service().store.picks(
            strategy_id,
            signal_date,
            status,
            limit,
            offset,
            sort_by=sort_by,
            sort_dir=sort_dir,
        )

    @router.get("/picks/{pick_id}/observations")
    def observations(pick_id: int) -> dict:
        items = get_service().store.observations(pick_id)
        if items is None:
            raise HTTPException(404, "找不到这条入选记录")
        return {"items": items}

    return router
