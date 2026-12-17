"""Compose dated inputs for the 乌江望月 daily screens."""
from __future__ import annotations

from datetime import datetime, time, timedelta, timezone

import polars as pl

from app.strategy import wj_ids


def attach_daily_wj_features(repo, current: pl.DataFrame, history: pl.DataFrame, as_of, strategy_ids):
    now = datetime.now(timezone(timedelta(hours=8)))
    if as_of > now.date() or (as_of == now.date() and now.time() < time(15, 5)):
        return current, history, {sid: ["乌江望月日线策略等待目标交易日收盘数据"] for sid in strategy_ids}
    notes: dict[str, list[str]] = {}
    if wj_ids.WJ01 in strategy_ids:
        from app.strategy.wj01_context import attach_wj01_features

        current, history, notes[wj_ids.WJ01] = attach_wj01_features(repo, current, history, as_of)
    if wj_ids.WJ03 in strategy_ids:
        from app.strategy.wj03_inputs import attach_wj03_features

        current, history, notes[wj_ids.WJ03] = attach_wj03_features(repo, current, history, as_of)
    related_ids = {wj_ids.WJ02, wj_ids.WJ04}.intersection(strategy_ids)
    if related_ids:
        from app.strategy.wj02_04_inputs import attach_wj02_04_features

        current, history, related_notes = attach_wj02_04_features(repo, current, history, as_of, related_ids)
        notes.update({sid: list(related_notes) for sid in related_ids})
    return current, history, notes
