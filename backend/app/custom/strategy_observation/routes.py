"""Compare independently selected conditions with the installed strategy rules."""

from __future__ import annotations

import hashlib
from datetime import date, time
from pathlib import Path

import numpy as np
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from app.api.auth import COOKIE_NAME
from app.backtest.matrix import build_basic_filter_mask
from app.backtest.strategy import _basic_filter_for_asset
from app.market_time import cn_now
from app.services import preferences, screener_work, strategy_run_queue
from app.services.screener import ScreenerService
from app.services.shared_work import WorkBusyError
from app.services.workload import admit_request
from app.strategy import config as strategy_config

from .rules import PROBES

router = APIRouter(prefix="/api/custom/strategy-observation", tags=["strategy-observation"])

# Each probe mirrors one version of an installed formula. An edited formula
# requires a matching probe before we can say it missed exactly one condition.
_SUPPORTED = {
    "long_leg": "739fa3a255984111f4573ee9421404d6bf2454a8fd5f6daab25267e7b7997cbe",
    "upper_reclaim": "4944444b66c7f411b5d8c3985af6cdbce2dd566455999d4fa50bded257221087",
    "bull_engulf": "63625b7973714d2f78ebe7eac8835a3fa55759fbcb543f7938edb322909908dd",
    "n_reclaim": "adb2017f1877f9ab2060e4d7dda63750e3733ffae7e0ce2add94fc059f77eb2a",
    "gap_retest": "3067af9a30aff817ffa0baa2cfa5bcfba70f5ab8552b7ebe47f04ce1d99b373f",
}
_PREFIX = "custom_douyin335_"


class ObservationRequest(BaseModel):
    as_of: date | None = None
    strategy_id: str | None = Field(default=None, max_length=100)


def _engine(request: Request):
    engine = getattr(request.app.state, "strategy_engine", None)
    if engine is None:
        raise HTTPException(503, "策略引擎尚未就绪")
    return engine


def _available(engine):
    return {
        meta["id"]: meta["name"]
        for meta in engine.list_strategies()
        if meta["id"].startswith(_PREFIX) and meta["id"].removeprefix(_PREFIX) in _SUPPORTED
    }


def _supported_source(strategy, slug: str) -> str | None:
    if strategy.execution_backend != "matrix_native" or strategy.file_path is None:
        return None
    try:
        source = strategy.file_path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError):
        return None
    return source if hashlib.sha256(source.encode()).hexdigest() == _SUPPORTED[slug] else None


def _near_gate(probe, filter_mask, official):
    actual, threshold = np.broadcast_arrays(probe.actual, probe.threshold)
    gap = actual - threshold if probe.comparison == "lte" else threshold - actual
    misses = gap >= 0 if probe.comparison == "gt" else gap > 0
    margin = 10.0 if probe.unit == "percent" else np.abs(threshold) * 0.005
    mask = (
        probe.eligible
        & filter_mask
        & ~official.astype(bool)
        & np.isfinite(actual)
        & np.isfinite(threshold)
        & misses
        & (gap <= margin)
    )
    return np.flatnonzero(mask), actual, threshold, gap


@router.get("/strategies")
def observation_strategies(request: Request) -> dict:
    return {
        "strategies": [
            {"strategy_id": sid, "name": name} for sid, name in _available(_engine(request)).items()
        ]
    }


@router.post("/scan")
def scan_observations(body: ObservationRequest, request: Request) -> dict:
    repo = request.app.state.repo
    engine = _engine(request)
    available = _available(engine)
    if body.strategy_id is not None and body.strategy_id not in available:
        raise HTTPException(404, "没有找到可观察的策略")
    ids = [body.strategy_id] if body.strategy_id else list(available)
    if not ids:
        raise HTTPException(400, "当前策略库没有已接入条件观察的策略")

    admit_request(request, COOKIE_NAME)
    screener = ScreenerService(repo)
    today = cn_now()
    schedule = preferences.get_pipeline_schedule()
    cutoff = max(time(15, 40), time(schedule["hour"], schedule["minute"]))
    day = body.as_of or screener.latest_date()
    if body.as_of is None and day == today.date() and today.time() < cutoff:
        day = next(iter(screener._prior_partition_dates(day, 1)), None)
    if day is None or day > today.date():
        raise HTTPException(400, "没有可用的历史日线日期")
    if day == today.date() and today.time() < cutoff:
        raise HTTPException(400, "当天日线尚未收盘确认，可选择上一交易日")
    quotes = getattr(request.app.state, "quote_service", None)
    if day == today.date() and quotes and quotes.status().get("paused"):
        raise WorkBusyError("等待盘后行情同步完成")

    data_dir = Path(repo.store.data_dir)
    summaries = {sid: {"strategy_id": sid, "name": available[sid], "count": 0} for sid in ids}
    rows = []
    with strategy_run_queue.MANAGER.execution():
        overrides, params, sources, selected = {}, {}, {}, []
        for sid in ids:
            if not engine.has(sid):
                summaries[sid]["issue"] = "策略已移出策略库"
                continue
            strategy = engine.get(sid)
            slug = sid.removeprefix(_PREFIX)
            source = _supported_source(strategy, slug)
            if source is None:
                summaries[sid]["issue"] = "此版本公式暂未接入条件观察"
                continue
            override = strategy_config.load_override(data_dir, sid)
            if override.get("overlay_filter"):
                summaries[sid]["issue"] = "此策略配置了额外叠加条件，暂无法核验近门槛结果"
                continue
            overrides[sid] = override
            params[sid] = engine.resolve_params(strategy, overrides=override)
            sources[sid] = source
            selected.append((sid, strategy))
        if not selected:
            return {"as_of": str(day), "strategies": list(summaries.values()), "rows": []}

        identity = screener_work.identity_for_inputs(
            repo, engine, "stock", overrides, normalized_inputs=True
        )
        generation = screener_work.source_version(repo, "stock", "1d", day)
        context = screener.build_strategy_context(
            engine,
            day,
            [sid for sid, _ in selected],
            params_map=params,
            overrides_map=overrides,
        )
        market = engine.build_shared_matrix(context, selected, params, overrides)
        current = context.current
        if market is None or current is None or current.is_empty():
            raise HTTPException(409, "所选日期没有可观察的日线行情")
        target = len(market.timestamp_labels) - 1
        if (
            target < 0
            or market.timestamp_labels[target][:10] != str(day)
            or current["date"].min() != day
            or current["date"].max() != day
        ):
            raise HTTPException(409, "所选日期的日线行情尚未同步")

        for sid, strategy in selected:
            probe = PROBES[sid.removeprefix(_PREFIX)](
                strategy, sources[sid], market, params[sid], target
            )
            basic_filter = _basic_filter_for_asset(
                dict(strategy.basic_filter or {}) | (overrides[sid].get("basic_filter") or {}),
                "stock",
            )
            basic_mask = build_basic_filter_mask(market, basic_filter)[target]
            official = strategy.matrix_strategy.compute_signals(market, params[sid]).entry[target]
            matched, actual, threshold, gap = _near_gate(probe, basic_mask, official)
            summaries[sid]["count"] = len(matched)
            for index in sorted(matched, key=lambda index: (gap[index], market.symbols[index])):
                rows.append(
                    {
                        "symbol": market.symbols[index],
                        "name": market.names[index],
                        "strategy_id": sid,
                        "strategy_name": available[sid],
                        "condition": probe.condition,
                        "actual": float(actual[index]),
                        "threshold": float(threshold[index]),
                        "unit": probe.unit,
                        "comparison": probe.comparison,
                    }
                )
        screener_work.assert_current(repo, engine, "stock", identity)
        if screener_work.source_version(repo, "stock", "1d", day) != generation:
            raise WorkBusyError("行情刚刚更新，请重新观察")
    return {"as_of": str(day), "strategies": list(summaries.values()), "rows": rows}
