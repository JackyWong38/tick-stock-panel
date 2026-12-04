"""Public-data-only read and optional AI commentary endpoints."""
from __future__ import annotations

import json
import re
from typing import Annotated

import anyio
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.api.auth import require_management
from app.services import ai_provider

from .futu_research import get_research
from .service import evaluate_symbol, frameworks_payload

_SYMBOL = re.compile(r"^\d{6}\.(?:SH|SZ|BJ)$")
_SYSTEM_PROMPT = """你根据给定的公开行情与已公告财务证据，为用户写约 300 字的中立分析说明。
只复述证据、说明证据分歧和缺失，不补充未提供的市场事实，不预测价格，不输出买入、卖出、仓位、止损止盈或其他交易操作建议。
这些是受书籍观点启发的原创检查清单；不得模仿作者文风，不要编造或引用原书内容。"""


class CommentaryInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    symbol: str = Field(min_length=9, max_length=9)
    supplement: bool = False

    @field_validator("symbol")
    @classmethod
    def valid_symbol(cls, value: str) -> str:
        value = value.strip().upper()
        if not _SYMBOL.fullmatch(value):
            raise ValueError("symbol 必须是六位代码加 .SH、.SZ 或 .BJ")
        return value


def _symbol(value: str) -> str:
    normalized = value.strip().upper()
    if not _SYMBOL.fullmatch(normalized):
        raise HTTPException(422, "symbol 必须是六位代码加 .SH、.SZ 或 .BJ")
    return normalized


def build_router() -> APIRouter:
    router = APIRouter(prefix="/api/custom/investment-review", tags=["investment-review"])

    def repo_for(request: Request):
        repo = getattr(request.app.state, "repo", None)
        if repo is None or getattr(repo, "store", None) is None:
            raise HTTPException(503, "行情数据仓库尚未就绪")
        return repo

    @router.get("/frameworks")
    def get_frameworks() -> dict:
        return frameworks_payload()

    @router.get("/research")
    def research(
        symbol: Annotated[str, Query(min_length=5, max_length=20)],
    ) -> dict:
        try:
            return get_research(symbol)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @router.get("/evaluate")
    def evaluate(
        request: Request,
        symbol: Annotated[str, Query(min_length=9, max_length=9)],
    ) -> dict:
        try:
            return evaluate_symbol(repo_for(request), _symbol(symbol))
        except HTTPException:
            raise
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @router.post("/supplement", dependencies=[Depends(require_management)])
    def supplement(request: Request, body: CommentaryInput) -> dict:
        try:
            return evaluate_symbol(repo_for(request), body.symbol, supplement=True,
                                   capset=getattr(request.app.state, "capabilities", None))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @router.post("/commentary", dependencies=[Depends(require_management)])
    async def commentary(request: Request, body: CommentaryInput) -> dict:
        if not ai_provider.ai_configured():
            raise HTTPException(503, "请先配置 TSP 当前使用的 AI 服务")
        try:
            report = await anyio.to_thread.run_sync(
                lambda: evaluate_symbol(repo_for(request), body.symbol, supplement=body.supplement,
                                        capset=getattr(request.app.state, "capabilities", None))
            )
        except HTTPException:
            raise
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        public_evidence = {
            "symbol": report["symbol"],
            "name": report["name"],
            "as_of": report["as_of"],
            "financial_as_of": report["financial_as_of"],
            "financial_source": report["financial_source"],
            "price_basis": report["price_basis"],
            "frameworks": report["frameworks"],
            "disclaimer": report["disclaimer"],
        }
        try:
            text = await ai_provider.generate_ai_text(
                [
                    {"role": "system", "content": _SYSTEM_PROMPT},
                    {"role": "user", "content": json.dumps(public_evidence, ensure_ascii=False)},
                ],
                max_tokens=None,
                timeout=90,
            )
        except Exception as exc:
            raise HTTPException(503, "当前 AI 服务暂时无法生成分析说明") from exc
        commentary_text = str(text or "").strip()
        if not commentary_text:
            raise HTTPException(502, "当前 AI 服务返回了空点评，请重试或检查模型输出设置")
        return {
            "symbol": report["symbol"],
            "commentary": commentary_text,
            "evaluated_at": report["evaluated_at"],
            "as_of": report["as_of"],
        }

    return router
