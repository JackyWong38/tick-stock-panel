"""Management-authenticated API for screenshot review and confirmed holdings."""
from __future__ import annotations

import logging
import math
from datetime import date
from pathlib import Path
from typing import Annotated

import anyio
from fastapi import APIRouter, Depends, File, HTTPException, Request, Response, UploadFile
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.api.auth import require_management
from app.market_time import cn_today
from app.services import preferences, webhook_adapter

from .ocr import ocr_status, recognize_image
from .service import HoldingsStore, deliver_feishu_notification, validate_account_id

logger = logging.getLogger(__name__)
MAX_UPLOAD_BYTES = 12 * 1024 * 1024
OCR_LIMITER = anyio.CapacityLimiter(2)
_UPLOAD_CHUNK_BYTES = 1024 * 1024


async def _read_upload_capped(file: UploadFile) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await file.read(_UPLOAD_CHUNK_BYTES)
        if not chunk:
            return b"".join(chunks)
        total += len(chunk)
        if total > MAX_UPLOAD_BYTES:
            raise HTTPException(413, "截图文件不能超过 12 MiB")
        chunks.append(chunk)


class PositionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    symbol: str = Field(min_length=6, max_length=10)
    name: str | None = Field(default=None, max_length=80)
    quantity: int = Field(strict=True, gt=0, le=1_000_000_000)
    cost_price: float | None = Field(default=None, ge=-1_000_000, le=1_000_000)
    market_price: float | None = Field(default=None, gt=0, le=1_000_000)

    @field_validator("cost_price", "market_price", mode="before")
    @classmethod
    def finite_price(cls, value):
        if value is not None and (isinstance(value, bool) or not math.isfinite(float(value))):
            raise ValueError("价格须为有限数字")
        return value


class ClosedPositionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    symbol: str = Field(min_length=6, max_length=10)
    name: str | None = Field(default=None, max_length=80)
    daily_pnl: float | None = None
    daily_return_pct: float | None = None

    @field_validator("daily_pnl", "daily_return_pct", mode="before")
    @classmethod
    def finite_daily_value(cls, value):
        if value is not None and (isinstance(value, bool) or not math.isfinite(float(value))):
            raise ValueError("盈亏和收益率须为有限数字")
        return value


class AccountSummaryInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    equity: float | None = Field(default=None, ge=0)
    daily_pnl: float | None = None
    daily_return_pct: float | None = None
    market_value: float | None = Field(default=None, ge=0)
    position_pct: float | None = Field(default=None, ge=0)
    floating_pnl: float | None = None
    available_cash: float | None = Field(default=None, ge=0)
    withdrawable_cash: float | None = Field(default=None, ge=0)

    @field_validator(
        "equity", "daily_pnl", "daily_return_pct", "market_value", "position_pct",
        "floating_pnl", "available_cash", "withdrawable_cash", mode="before",
    )
    @classmethod
    def finite_summary_value(cls, value):
        if value is None:
            return None
        try:
            if not isinstance(value, bool) and math.isfinite(float(value)):
                return value
        except (TypeError, ValueError, OverflowError):
            pass
        raise ValueError("账户资产、盈亏和比例须为有限数字")


class ConfirmSnapshotInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    positions: list[PositionInput] = Field(max_length=500)
    closed_positions: list[ClosedPositionInput] = Field(default_factory=list, max_length=500)
    account_summary: AccountSummaryInput | None = None
    confirmation_note: str | None = Field(default=None, max_length=500)


def build_router() -> APIRouter:
    router = APIRouter(
        prefix="/api/custom/real-holdings",
        tags=["custom-real-holdings"],
        dependencies=[Depends(require_management)],
    )

    def store_for(request: Request) -> HoldingsStore:
        repo = getattr(request.app.state, "repo", None)
        store = getattr(repo, "store", None)
        data_dir = getattr(store, "data_dir", None)
        if data_dir is None:
            raise HTTPException(503, "真实持仓模块尚未连接数据目录")
        return HoldingsStore(Path(data_dir))

    def feishu_is_configured() -> bool:
        try:
            return webhook_adapter.is_valid_feishu_url(preferences.get_feishu_webhook_url())
        except (OSError, ValueError, TypeError):
            logger.exception("could not read Feishu configuration for real holdings")
            return False

    def safe_ocr_status() -> dict:
        try:
            result = ocr_status()
        except (OSError, RuntimeError, ValueError):
            logger.exception("could not inspect local OCR availability")
            result = {"available": False, "provider": None}
        if not result.get("available"):
            result = {
                **result,
                "message": "未发现可用的本机 OCR；请安装 Tesseract 或启用 Windows 中文 OCR 语言包。",
            }
        return result

    @router.get("/status")
    def get_status(request: Request) -> dict:
        store = store_for(request)
        return {
            "ocr": safe_ocr_status(),
            "accounts": store.accounts(),
            "feishu_configured": feishu_is_configured(),
        }

    @router.post("/ocr")
    async def recognize(request: Request, file: Annotated[UploadFile, File()]) -> dict:
        try:
            content = await _read_upload_capped(file)
            if not content:
                raise HTTPException(400, "请上传非空的持仓截图")
            repo = getattr(request.app.state, "repo", None)
            data_dir = getattr(getattr(repo, "store", None), "data_dir", None)
            result = await anyio.to_thread.run_sync(
                lambda: recognize_image(content, Path(data_dir) if data_dir is not None else None),
                limiter=OCR_LIMITER,
            )
            if not isinstance(result, dict) or not isinstance(result.get("rows"), list):
                raise ValueError("OCR 返回格式无效")
            response = {"text": str(result.get("text") or ""), "rows": result["rows"]}
            if "closed_candidates" in result:
                candidates = HoldingsStore.sanitize_ocr_closed_candidates(result["closed_candidates"])
                if candidates is not None:
                    response["closed_candidates"] = candidates
            if "account_summary" in result:
                summary = HoldingsStore.sanitize_ocr_account_summary(result["account_summary"])
                if summary is not None:
                    response["account_summary"] = summary
            if result.get("layout") == "ths_mobile":
                response.update(layout="ths_mobile", warnings=result.get("warnings", []))
            return response
        except HTTPException:
            raise
        except RuntimeError as exc:
            raise HTTPException(
                503,
                "本机 OCR 未就绪；请安装 Tesseract 或启用 Windows 中文 OCR 语言包，也可改为手动录入。",
            ) from exc
        except (ValueError, OSError) as exc:
            raise HTTPException(422, "无法读取或识别截图，请上传清晰、完整的持仓列表图片") from exc
        finally:
            await file.close()

    @router.get("/snapshots")
    def list_snapshots(request: Request, account_id: str | None = None) -> dict:
        if account_id is not None:
            try:
                account_id = validate_account_id(account_id)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
        return {"account_id": account_id, "snapshots": store_for(request).list_snapshots(account_id)}

    @router.get("/latest")
    def get_latest_accounts(request: Request, response: Response) -> dict:
        response.headers["Cache-Control"] = "no-store"
        return {"accounts": store_for(request).latest_accounts()}

    @router.get("/snapshots/{account_id}/{snapshot_date}")
    def get_snapshot(request: Request, account_id: str, snapshot_date: date) -> dict:
        try:
            account_id = validate_account_id(account_id)
            if snapshot_date > cn_today():
                raise ValueError("持仓日期不能晚于今天")
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        store = store_for(request)
        detail = store.get_snapshot(account_id, snapshot_date)
        if detail is None:
            raise HTTPException(404, "未找到该账户日期的已确认持仓快照")
        state = store.notification_state(account_id, snapshot_date)
        detail["notification"] = {
            "status": "unknown" if state is None else ("queued" if state == "pending" else state),
            "policy": "first_confirmation_per_account_date_only",
        }
        return detail

    @router.put("/snapshots/{account_id}/{snapshot_date}")
    def confirm_snapshot(
        request: Request,
        account_id: str,
        snapshot_date: date,
        body: ConfirmSnapshotInput,
    ) -> dict:
        try:
            account_id = validate_account_id(account_id)
            if snapshot_date > cn_today():
                raise ValueError("持仓日期不能晚于今天")
            result = store_for(request).confirm_snapshot(
                account_id,
                snapshot_date,
                [position.model_dump() for position in body.positions],
                body.confirmation_note,
                closed_positions=[position.model_dump() for position in body.closed_positions],
                account_summary=body.account_summary.model_dump(exclude_unset=True) if body.account_summary else None,
                closed_positions_provided="closed_positions" in body.model_fields_set,
                account_summary_provided="account_summary" in body.model_fields_set,
                feishu_configured=feishu_is_configured(),
            )
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except OSError as exc:
            logger.exception("real holdings snapshot could not be saved")
            raise HTTPException(503, "持仓快照无法保存，请检查本地数据目录") from exc
        except Exception as exc:
            logger.exception("real holdings snapshot failed")
            raise HTTPException(503, "持仓快照保存失败") from exc

        should_dispatch = result.pop("should_dispatch", False)
        if should_dispatch:
            data_dir = Path(request.app.state.repo.store.data_dir)
            try:
                from app.services.quote_service import submit_webhook

                submit_webhook(
                    deliver_feishu_notification, data_dir, account_id, snapshot_date
                )
            except (RuntimeError, OSError):
                logger.exception("real holdings Feishu task could not be queued")
                store_for(request).set_notification_state(account_id, snapshot_date, "failed")
                result["notification"] = {
                    "status": "failed",
                    "policy": "first_confirmation_per_account_date_only",
                }
        return result

    return router
