"""Management routes for the independent long-form market recap."""
from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from app.api.auth import require_management
from app.services import market_recap_long_push
from app.services.market_recap_long import LongReviewError, MarketRecapLong, Schedule, get_schedule

router = APIRouter(prefix="/long-form", dependencies=[Depends(require_management)])


def _service(request: Request) -> MarketRecapLong:
    service = getattr(request.app.state, "market_recap_long", None)
    if service is None:
        raise HTTPException(503, "长图复盘任务尚未就绪")
    return service


class GenerateRequest(BaseModel):
    as_of: date | None = None


class FeishuAppRequest(BaseModel):
    app_id: str = Field(max_length=128)
    app_secret: str | None = Field(None, max_length=512)


@router.get("")
def list_long_reviews(request: Request) -> dict:
    service = _service(request)
    return {
        "reports": service.list_reports(),
        "settings": get_schedule(),
        "scheduler_ready": getattr(request.app.state, "scheduler", None) is not None,
        "channels": market_recap_long_push.channels_status(),
        "feishu_app": market_recap_long_push.feishu_app_status(),
        "generation": service.generation,
    }


@router.post("/generate", status_code=202)
async def generate_long_review(request: Request, body: GenerateRequest) -> dict:
    try:
        return await _service(request).start(body.as_of)
    except LongReviewError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.put("/settings")
def update_long_review_schedule(request: Request, body: Schedule) -> Schedule:
    scheduler = getattr(request.app.state, "scheduler", None)
    if body.enabled and scheduler is None:
        raise HTTPException(503, "后台调度器未就绪，无法启用自动生成")
    return _service(request).save_schedule(scheduler, body)


@router.put("/feishu-app")
def update_feishu_app(body: FeishuAppRequest) -> dict:
    return {"feishu_app": market_recap_long_push.set_feishu_app(body.app_id, body.app_secret)}


@router.get("/{as_of}/image")
def get_long_review_image(request: Request, as_of: date):
    path = _service(request).image_path(as_of)
    if not path.is_file():
        raise HTTPException(404, "找不到这份长图复盘")
    return FileResponse(path, media_type="image/png", headers={"Cache-Control": "private, no-cache"})


@router.post("/{as_of}/push")
def push_long_review(request: Request, as_of: date) -> dict:
    try:
        return {"report": _service(request).push(as_of)}
    except FileNotFoundError as exc:
        raise HTTPException(404, "找不到这份长图复盘") from exc
    except LongReviewError as exc:
        raise HTTPException(409, str(exc)) from exc
