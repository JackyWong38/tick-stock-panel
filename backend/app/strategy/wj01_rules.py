"""WJ01 strongest-core research scoring for TSP matrix screens.

All numeric fields prefixed with wj_ are joined by the parent screener from
point-in-time regime, mainline, security and membership data.
"""
from __future__ import annotations

import numpy as np

from app.backtest.matrix import MarketDataMatrix, make_signal_matrix, matrix_feature


def _field(market: MarketDataMatrix, name: str) -> np.ndarray:
    value = market.fields.get(name)
    if value is None:
        return np.full(market.shape, np.nan, dtype=np.float32)
    return np.asarray(value, dtype=np.float32)


def _computed(market: MarketDataMatrix, name: str) -> np.ndarray:
    try:
        return np.asarray(matrix_feature(market, name), dtype=np.float32)
    except (KeyError, ValueError):
        return _field(market, name)


def _clip(values: np.ndarray) -> np.ndarray:
    return np.clip(values, 0.0, 1.0)


def _row_percentile(values: np.ndarray) -> np.ndarray:
    finite = np.isfinite(values)
    count = finite.sum(axis=1, keepdims=True)
    order = np.argsort(np.where(finite, values, np.inf), axis=1, kind="stable")
    rank = np.empty_like(order)
    rank[np.arange(values.shape[0])[:, None], order] = np.arange(values.shape[1])[None, :]
    percentile = rank.astype(np.float32) / np.maximum(count - 1, 1)
    return np.where(finite, np.clip(percentile, 0.0, 1.0), np.nan)


class WJ01StrongestCore:
    """Research-only T-close strongest-theme-core screen."""

    def required_fields(self) -> frozenset[str]:
        return frozenset({
            "raw_high", "raw_low", "raw_close", "amount", "turnover_rate", "consecutive_limit_ups",
            "wj_data_ready", "wj_env_ok", "wj_listed_days", "wj_float_cap", "wj_is_st",
            "wj_theme_rank", "wj_theme_limit_up_count", "wj_theme_ge2_count", "wj_theme_max_boards",
            "wj_theme_rungs_filled", "wj_theme_persistence", "wj_theme_novelty",
            "wj_theme_member_count", "wj_leader_rank_in_theme", "wj_amount_rank_in_theme",
            "wj_is_theme_head", "wj_max_board_60d", "wj_hot_rank", "wj_lhb_light",
        })

    def required_warmup_bars(self, params: dict) -> int:
        del params
        return 120

    def compute_signals(self, market: MarketDataMatrix, params: dict):
        del params
        close = np.asarray(market.close, dtype=np.float32)
        high = np.asarray(market.high, dtype=np.float32)
        low = np.asarray(market.low, dtype=np.float32)
        raw_close = _field(market, "raw_close")
        raw_high = _field(market, "raw_high")
        raw_low = _field(market, "raw_low")
        amount = _field(market, "amount")
        turnover = _field(market, "turnover_rate")
        consecutive = _field(market, "consecutive_limit_ups")

        change_pct = _computed(market, "change_pct")
        high_60d = _computed(market, "high_60d")
        volume_ratio = _computed(market, "vol_ratio_5d")
        momentum_5d = _computed(market, "momentum_5d")
        ma5 = _computed(market, "ma5")
        ma10 = _computed(market, "ma10")
        ma20 = _computed(market, "ma20")
        limit_up_count_60d = _computed(market, "limit_up_count_60d")

        data_ready = _field(market, "wj_data_ready") == 1
        env_ok = _field(market, "wj_env_ok") == 1
        listed_days = _field(market, "wj_listed_days")
        float_cap = _field(market, "wj_float_cap")
        is_st = _field(market, "wj_is_st") == 1
        theme_rank = _field(market, "wj_theme_rank")
        limit_up_count = _field(market, "wj_theme_limit_up_count")
        ge2_count = _field(market, "wj_theme_ge2_count")
        max_boards = _field(market, "wj_theme_max_boards")
        rungs_filled = _field(market, "wj_theme_rungs_filled")
        persistence = _field(market, "wj_theme_persistence")
        novelty = _field(market, "wj_theme_novelty")
        member_count = _field(market, "wj_theme_member_count")
        leader_rank = _field(market, "wj_leader_rank_in_theme")
        amount_rank = _field(market, "wj_amount_rank_in_theme")
        is_theme_head = _field(market, "wj_is_theme_head")
        max_board_60d = _field(market, "wj_max_board_60d")
        hot_rank = _field(market, "wj_hot_rank")
        lhb_light = _field(market, "wj_lhb_light")

        valid = (
            np.isfinite(close) & np.isfinite(high) & np.isfinite(low)
            & np.isfinite(raw_close) & np.isfinite(raw_high) & np.isfinite(raw_low)
            & (close >= 2.0) & (close <= 500.0) & (raw_close > 0) & (high >= low)
        )
        symbols = np.asarray([symbol.split(".", 1)[0] for symbol in market.symbols], dtype=str)
        allowed_board = np.asarray([
            code.startswith(("60", "00", "30", "68")) for code in symbols
        ], dtype=bool)[None, :]

        required = (
            np.isfinite(high_60d) & np.isfinite(volume_ratio) & np.isfinite(momentum_5d)
            & np.isfinite(ma5) & np.isfinite(ma10) & np.isfinite(ma20)
            & np.isfinite(limit_up_count_60d) & np.isfinite(max_board_60d)
            & np.isfinite(data_ready) & np.isfinite(env_ok) & np.isfinite(listed_days)
            & np.isfinite(float_cap) & np.isfinite(is_st)
            & np.isfinite(theme_rank) & np.isfinite(limit_up_count) & np.isfinite(ge2_count)
            & np.isfinite(max_boards) & np.isfinite(rungs_filled) & np.isfinite(persistence)
            & np.isfinite(novelty) & np.isfinite(member_count) & np.isfinite(leader_rank)
            & np.isfinite(amount_rank) & np.isfinite(is_theme_head)
        )

        theme_score = 100.0 * (
            0.25 * _clip(limit_up_count / 12.0)
            + 0.20 * _clip(max_boards / 5.0)
            + 0.15 * _clip(rungs_filled / 3.0)
            + 0.20 * _clip(persistence)
            + 0.20 * _clip(novelty)
        )
        confirmed = (theme_rank <= 5) & (limit_up_count >= 3)
        new_theme = (theme_rank <= 30) & (limit_up_count >= 4) & (ge2_count >= 1) & (max_boards >= 2)
        theme_gate = (confirmed | new_theme) & (theme_score >= 30.0)

        leader_gate = (leader_rank <= 3) | (amount_rank <= 2)
        amount_gate = np.isfinite(amount) & (amount >= 1e9)
        turnover_gate = np.isfinite(turnover) & (turnover >= 3.0) & (turnover <= 30.0)
        float_cap_gate = float_cap >= 2e9
        strong_gate = (
            (consecutive >= 1)
            | ((change_pct >= 0.04) & (close >= high_60d * 0.99))
        )
        board_gate = np.isfinite(consecutive) & (consecutive <= 7)
        momentum_gate = momentum_5d <= 0.80
        hard_gate = (
            valid & allowed_board & data_ready & env_ok & ~is_st & required
            & (listed_days >= 20) & float_cap_gate & theme_gate & leader_gate
            & amount_gate & turnover_gate & (raw_high > raw_low)
            & strong_gate & board_gate & momentum_gate
        )

        rank_points = np.select(
            [leader_rank == 1, leader_rank == 2, leader_rank == 3],
            [45.0, 30.0, 18.0], default=0.0,
        )
        height_points = 25.0 * _clip(consecutive / np.maximum(max_boards, 1.0))
        amount_points = 20.0 * np.clip(
            1.0 - (amount_rank - 1.0) / np.maximum(member_count - 1.0, 1.0), 0.0, 1.0,
        )
        leader_score = rank_points + height_points + amount_points + np.where(is_theme_head == 1, 10.0, 0.0)

        amount_points = np.select(
            [amount >= 50e8, amount >= 30e8, amount >= 20e8, amount >= 10e8, amount >= 5e8],
            [100.0, 85.0, 70.0, 50.0, 30.0], default=10.0,
        )
        turnover_points = np.select(
            [
                (turnover >= 5.0) & (turnover <= 15.0),
                ((turnover >= 3.0) & (turnover < 5.0)) | ((turnover > 15.0) & (turnover <= 25.0)),
                (turnover > 25.0) & (turnover <= 30.0),
            ],
            [100.0, 80.0, 60.0], default=30.0,
        )
        amount_score = 0.8 * amount_points + 0.2 * turnover_points

        amount_percentile = _row_percentile(amount)
        hot_points = np.select(
            [hot_rank <= 10, hot_rank <= 20, hot_rank <= 30],
            [100.0, 80.0, 60.0], default=40.0,
        )
        hot_points = np.where(
            np.isfinite(hot_rank), hot_points,
            np.where(np.isfinite(amount_percentile), 100.0 * amount_percentile, 50.0),
        )
        memory_points = _clip(limit_up_count_60d / 5.0) * 100.0
        board_points = _clip(max_board_60d / 3.0) * 100.0
        attention_score = 0.6 * hot_points + 0.4 * (0.5 * memory_points + 0.5 * board_points)

        breakout_points = np.select(
            [close >= high_60d * 0.99, close >= high_60d * 0.95],
            [40.0, 20.0], default=0.0,
        )
        close_position = (close - low) / np.maximum(high - low, 1e-9)
        close_points = np.select(
            [close_position >= 0.8, close_position >= 0.6],
            [25.0, 15.0], default=5.0,
        )
        volume_points = np.select(
            [volume_ratio >= 1.2, volume_ratio >= 1.0],
            [15.0, 8.0], default=0.0,
        )
        trend_points = np.select(
            [(close > ma5) & (ma5 > ma10) & (ma10 > ma20), close > ma20],
            [20.0, 10.0], default=0.0,
        )
        shape_score = breakout_points + close_points + volume_points + trend_points
        lhb_score = np.where(np.isfinite(lhb_light), lhb_light, 50.0)

        score = (
            0.25 * theme_score + 0.25 * leader_score + 0.15 * amount_score
            + 0.15 * attention_score + 0.10 * shape_score + 0.10 * lhb_score
        )
        penalty = np.where(momentum_5d > 0.50, 0.85, 1.0)
        penalty = np.where(consecutive > 5, penalty * 0.90, penalty)
        score = score * penalty
        entry = hard_gate & np.isfinite(score) & (score >= 55.0)
        # This strategy is screener-only. Exit behavior is deliberately left to
        # a future, independently reviewed paper execution contract.
        no_exit = np.zeros(market.shape, dtype=np.uint8)
        return make_signal_matrix(
            market.shape,
            entry=entry.astype(np.uint8),
            exit=no_exit,
            score=np.where(entry, score, 0.0).astype(np.float32),
            entry_signal_code=np.where(entry, 0, -1).astype(np.int16),
            exit_signal_code=np.full(market.shape, -1, dtype=np.int16),
            entry_signal_ids=("signal_book_sentiment_wj01_strongest_core",),
            exit_signal_ids=(),
        )
