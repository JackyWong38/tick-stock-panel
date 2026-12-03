"""Next-session limit-up probability and outcomes for the Panel extension."""

from __future__ import annotations

from datetime import date as trading_date

from fastapi import APIRouter, HTTPException, Query, Request

from app.extensions import BACKEND_EXTENSION_API_VERSION, BackendExtensionRegistrar

EXTENSION_ID = "tsp.limit-forecast"
EXTENSION_API_VERSION = BACKEND_EXTENSION_API_VERSION
_router = APIRouter(prefix="/api/custom/limit-forecast")


def setup(registrar: BackendExtensionRegistrar) -> None:
    registrar.include_router(_router)


def _runtime(request: Request):
    service = getattr(request.app.state, "limit_forecast", None)
    if service is None:
        raise HTTPException(503, detail="涨停预测调度器尚未就绪")
    return service


@_router.get("/live")
def live(request: Request, symbols: str = Query("", max_length=12_000)) -> dict:
    return _runtime(request).active_view({symbol for symbol in symbols.split(",") if symbol})


@_router.get("/review")
def review(request: Request, date: trading_date | None = None, previous: bool = False) -> dict:
    return _runtime(request).review(date, previous=previous)
