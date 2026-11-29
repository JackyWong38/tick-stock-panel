"""Read and update the local market news and events archive."""
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, HttpUrl, StringConstraints

from app.market_time import cn_now
from app.services import market_events

router = APIRouter(prefix="/api/market-events", tags=["market-events"])
Direction = Literal["positive", "negative", "neutral"]


class EventInput(BaseModel):
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    symbol: Annotated[str, StringConstraints(strip_whitespace=True, to_upper=True, pattern=r"^([0-9]{6}\.(SH|SZ|BJ))?$")] = ""
    direction: Direction = "neutral"
    url: HttpUrl | None = None


@router.get("")
def list_events(
    request: Request,
    kind: Literal["", "notice", "news", "manual"] = "",
    direction: Literal["", "positive", "negative", "neutral"] = "",
    source: Literal["", "eastmoney", "sina", "cninfo", "ths", "manual"] = "",
    search: str = Query("", max_length=100),
    page: int = Query(1, ge=1, le=10000),
):
    return market_events.browse(request.app.state.repo, kind=kind, direction=direction, search=search.strip(),
                                page=page, source=source)


@router.post("/sync")
def sync_events(request: Request, history: bool = False):
    return market_events.sync(request.app.state.repo.store.data_dir, history=history)


@router.post("", status_code=201)
def add_event(request: Request, event: EventInput):
    event_id = uuid4().hex
    market_events.add_manual(request.app.state.repo.store.data_dir, (
        event_id, event.symbol, "", event.title, cn_now().strftime("%Y-%m-%dT%H:%M:%S"),
        "manual", event.direction, "", str(event.url) if event.url else "",
    ))
    return {"id": event_id}
