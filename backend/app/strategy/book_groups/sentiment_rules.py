"""Quantified sentiment, theme, leader, and daily-signal rules for book group 7."""

from __future__ import annotations

from collections.abc import Mapping

import numpy as np
import polars as pl

from app.backtest.matrix import (
    MarketDataMatrix,
    SignalMatrix,
    make_signal_matrix,
    valid_rolling_min,
    valid_shift,
)

THEME_RANK_FIELD = "ext_tsp_concept_mainline_leaders_rank"
THEME_BREADTH_FIELD = "ext_tsp_concept_mainline_leaders_limit_up_count"
SENTIMENT_FIELD = "ext_tsp_book_sentiment_market_score"
THEME_SCORE_FIELD = "ext_tsp_book_sentiment_theme_score"
LEADER_SCORE_FIELD = "ext_tsp_book_sentiment_leader_score"
INDEX_STATE_FIELD = "ext_tsp_book_sentiment_index_state"
INDEX_NOT_NEW_LOW_FIELD = "ext_tsp_book_sentiment_index_not_new_low"
THEME_NOVELTY_FIELD = "ext_tsp_book_sentiment_theme_novelty"
YESTERDAY_PREMIUM_FIELD = "ext_tsp_book_sentiment_yesterday_limit_up_premium_pct"
ICE_OCCURRENCES_FIELD = "ext_tsp_book_sentiment_ice_occurrences"
FIRST_SEAL_RANK_FIELD = "ext_tsp_book_sentiment_first_seal_rank"
SEAL_STRENGTH_FIELD = "ext_tsp_book_sentiment_seal_strength_vs_old_leader"
OLD_LEADER_OK_FIELD = "ext_tsp_book_sentiment_old_leader_ok"
BLACK_SWAN_FIELD = "ext_tsp_book_sentiment_black_swan"
SCORE_CHANGE_3D_FIELD = "ext_tsp_book_sentiment_score_change_3d"
PRIMARY_LEADER_SCORE_FIELD = "ext_tsp_book_sentiment_primary_leader_score"
PRIMARY_LEADER_HEIGHT_FIELD = "ext_tsp_book_sentiment_primary_leader_height_equiv"
RISK_ALERT_FIELD = "ext_tsp_book_sentiment_risk_alert_level"
RETREAT_FIELD = "ext_tsp_book_sentiment_retreat"

_SENTIMENT_KEYS = (
    "limit_up_count",
    "limit_down_count",
    "seal_rate",
    "yesterday_limit_up_premium_pct",
    "highest_board_equiv",
    "consecutive_limit_up_count",
    "advance_decline_ratio",
    "turnover_vs_20d",
)


def _number(values: Mapping, key: str) -> float | None:
    value = values.get(key)
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if np.isfinite(number) else None


def score_market_sentiment(metrics: Mapping[str, float | int | None]) -> int | None:
    """Return the document's 0–100 S score; incomplete market inputs stay unknown."""
    values = {key: _number(metrics, key) for key in _SENTIMENT_KEYS}
    if any(value is None for value in values.values()):
        return None
    limit_ups = values["limit_up_count"]
    limit_downs = values["limit_down_count"]
    seal_rate = values["seal_rate"]
    premium = values["yesterday_limit_up_premium_pct"]
    highest = values["highest_board_equiv"]
    consecutive = values["consecutive_limit_up_count"]
    breadth_ratio = values["advance_decline_ratio"]
    turnover_ratio = values["turnover_vs_20d"]
    if seal_rate < 0 or seal_rate > 1:
        return None

    score = (
        (
            0
            if limit_ups < 30
            else 5
            if limit_ups < 50
            else 10
            if limit_ups < 70
            else 15
            if limit_ups < 100
            else 20
        )
        + (
            0
            if limit_downs > 20
            else 4
            if limit_downs > 10
            else 8
            if limit_downs > 5
            else 12
            if limit_downs > 2
            else 15
        )
        + (
            0
            if seal_rate < 0.50
            else 4
            if seal_rate < 0.60
            else 8
            if seal_rate < 0.70
            else 12
            if seal_rate < 0.80
            else 15
        )
        + (
            0
            if premium < -1
            else 4
            if premium < 0
            else 8
            if premium < 1
            else 12
            if premium < 3
            else 15
        )
        + (
            0
            if highest <= 2
            else 3
            if highest < 4
            else 6
            if highest < 5
            else 8
            if highest < 6
            else 10
        )
        + (
            0
            if consecutive < 4
            else 3
            if consecutive < 8
            else 6
            if consecutive < 12
            else 8
            if consecutive < 20
            else 10
        )
        + (
            0
            if breadth_ratio < 0.5
            else 3
            if breadth_ratio < 1
            else 6
            if breadth_ratio < 1.5
            else 8
            if breadth_ratio < 2
            else 10
        )
        + (
            0
            if turnover_ratio < 0.85
            else 2
            if turnover_ratio < 1
            else 4
            if turnover_ratio < 1.15
            else 5
        )
    )
    return int(score)


def index_state_from_moving_averages(
    indices: list[Mapping[str, float | None]],
) -> int | None:
    """Compute I from the three documented index close/MA20/MA60 snapshots."""
    if len(indices) != 3:
        return None
    above_20 = 0
    above_60 = 0
    below_all_60 = 0
    for index in indices:
        close = _number(index, "close")
        ma20 = _number(index, "ma20")
        ma60 = _number(index, "ma60")
        if close is None or ma20 is None or ma60 is None:
            return None
        above_20 += close > ma20
        above_60 += close > ma60
        below_all_60 += close < ma60
    if below_all_60 == 3:
        return -1
    if above_20 < 2:
        return 0
    return 1 if above_60 < 2 else 2


def retreat_trigger(
    *,
    score: float | None,
    peak_score_3d: float | None,
    score_hit_86_this_cycle: bool | None,
    market_leader_down: bool | None,
    theme_limit_up_count: int | None,
    red_alert: bool = False,
    orange_alert: bool = False,
) -> bool | None:
    """Evaluate the documented retreat triggers from point-in-time state inputs."""
    if red_alert:
        return True
    if score is None or not np.isfinite(float(score)):
        return None
    score = float(score)
    if orange_alert and score < 60:
        return True
    if any(
        value is None
        for value in (
            peak_score_3d,
            score_hit_86_this_cycle,
            market_leader_down,
            theme_limit_up_count,
        )
    ):
        return None
    if peak_score_3d >= 70 and score <= peak_score_3d - 12:
        return True
    if score_hit_86_this_cycle and score < 86 and market_leader_down and theme_limit_up_count < 3:
        return True
    return bool(score < 60 and market_leader_down)


def count_ice_occurrences(scores: list[float | None]) -> int | None:
    """Count entries into S≤25 in a caller-selected cycle window."""
    if any(score is None or not np.isfinite(float(score)) for score in scores):
        return None
    return sum(
        float(score) <= 25 and (index == 0 or float(scores[index - 1]) > 25)
        for index, score in enumerate(scores)
    )


def classify_sentiment(
    score: float | None,
    index_state: int | None,
    *,
    ice_occurrences: int | None = None,
    three_day_change: float | None = None,
    red_alert: bool = False,
    red_alert_sessions_remaining: int = 0,
    orange_alert: bool = False,
    retreat: bool = False,
) -> str | None:
    """Classify one observed session; cycle latches must be supplied by the caller."""
    if red_alert or red_alert_sessions_remaining > 0 or retreat:
        return "退潮"
    if score is None or index_state is None or not np.isfinite(float(score)):
        return None
    score = float(score)
    if orange_alert and score < 60:
        return "退潮"
    if score <= 25:
        if ice_occurrences is None:
            return None
        return "首冰" if ice_occurrences <= 1 else "再冰"
    if score >= 86:
        return "高潮"
    if score >= 71:
        return "亢奋"
    if score >= 56 and index_state >= 1:
        return "升温"
    if score >= 41 and three_day_change is not None and three_day_change >= 8:
        return "复苏"
    return "低迷"


def sentiment_entry_coefficient(phase: str | None) -> float:
    return {
        "退潮": 0.0,
        "首冰": 0.0,
        "再冰": 0.3,
        "高潮": 0.0,
        "亢奋": 0.3,
        "升温": 1.0,
        "复苏": 0.7,
        "低迷": 0.1,
    }.get(phase, 0.0)


def score_theme(
    *,
    novelty_points: float | None,
    level_points: float | None,
    imagination_points: float | None,
    limit_up_count: int | None,
    index_above_ma20: bool | None,
    turnover_vs_20d: float | None,
) -> int | None:
    """Score T with documented hard caps; missing evidence is not a zero score."""
    parts = (novelty_points, level_points, imagination_points, limit_up_count)
    if any(value is None for value in parts):
        return None
    if index_above_ma20 is None or (index_above_ma20 and turnover_vs_20d is None):
        return None
    count = int(limit_up_count)
    if count < 0:
        return None
    if not (
        0 <= novelty_points <= 25 and 0 <= level_points <= 25 and 0 <= imagination_points <= 20
    ):
        return None
    board_points = 0 if count == 0 else 6 if count <= 2 else 14 if count <= 4 else 20
    strength_bonus = 0
    if count > 0:
        volume_confirms = turnover_vs_20d is not None and turnover_vs_20d > 1.2
        strength_bonus = (
            10
            if index_above_ma20 and volume_confirms
            else 5
            if index_above_ma20 or volume_confirms
            else 0
        )
    raw = sum(float(part) for part in parts[:3]) + board_points + strength_bonus
    if not np.isfinite(raw):
        return None
    if count == 0:
        raw = min(raw, 40)
    elif count < 3:
        raw = min(raw, 55)
    return max(0, min(100, round(raw)))


def theme_grade(score: float | None) -> str | None:
    if score is None or not np.isfinite(float(score)):
        return None
    return "A" if score >= 80 else "B" if score >= 65 else "C" if score >= 50 else "D"


def score_leader(
    *,
    position_rank: int | None,
    lead_to_second_equiv: float | None,
    first_seal_rank: int | None,
    theme_limit_up_count: int | None,
    index_down_day: bool | None,
    stock_change: float | None,
    index_change: float | None,
    stock_limit_up: bool | None,
    turnover_pct: float | None,
    theme_purity_points: int | None,
    one_word_or_seconds_board: bool | None,
) -> int | None:
    """Score L; time ordering, theme purity and exact board status need real inputs."""
    required = (
        position_rank,
        lead_to_second_equiv,
        first_seal_rank,
        theme_limit_up_count,
        index_down_day,
        stock_change,
        index_change,
        stock_limit_up,
        turnover_pct,
        theme_purity_points,
        one_word_or_seconds_board,
    )
    if any(value is None for value in required):
        return None
    if not all(
        np.isfinite(float(value))
        for value in (lead_to_second_equiv, stock_change, index_change, turnover_pct)
    ):
        return None
    if position_rank < 1 or theme_limit_up_count < 0:
        return None
    if position_rank > 1 or theme_limit_up_count < 3 or theme_purity_points <= 2:
        return 0
    position = (
        20 if position_rank == 1 and lead_to_second_equiv >= 1 else 12 if position_rank == 1 else 0
    )
    first = 20 if first_seal_rank == 1 else 14 if first_seal_rank <= 3 else 6
    breadth = (
        20
        if theme_limit_up_count >= 5
        else 14
        if theme_limit_up_count >= 3
        else 6
        if theme_limit_up_count >= 1
        else 0
    )
    relative = (
        15
        if index_down_day and stock_limit_up
        else 10
        if index_down_day and stock_change > 0
        else 5
        if not index_down_day and stock_change < index_change
        else 0
    )
    turnover = (
        15
        if 10 <= turnover_pct < 30
        else 10
        if 5 <= turnover_pct < 10 or 30 <= turnover_pct < 40
        else 5
        if turnover_pct < 5
        else 3
    )
    purity = max(0, min(10, int(theme_purity_points)))
    score = position + first + breadth + relative + turnover + purity
    if position_rank == 1 and lead_to_second_equiv < 1:
        score = min(score, 75)
    if one_word_or_seconds_board:
        score = min(score, 75)
    return int(score)


def effective_10pct_boards(cumulative_return: float | None) -> float | None:
    if (
        cumulative_return is None
        or not np.isfinite(float(cumulative_return))
        or cumulative_return <= -1
    ):
        return None
    return float(np.log1p(float(cumulative_return)) / np.log1p(0.10))


def effective_boards_from_limits(limit_percentages: list[float | None]) -> float | None:
    """Sum exchange-rule board increments, including 20%/30% rules."""
    if not limit_percentages or any(value is None for value in limit_percentages):
        return None
    values = [float(value) for value in limit_percentages]
    if any(not np.isfinite(value) or value <= 0 or value >= 1 for value in values):
        return None
    return float(sum(np.log1p(value) for value in values) / np.log1p(0.10))


def stop_loss_for_limit_pct(limit_pct: float | None) -> float | None:
    """Return the strategy's price stop as a decimal loss fraction."""
    if limit_pct is None or not np.isfinite(float(limit_pct)):
        return None
    if limit_pct <= 0.15:
        return -0.05
    if limit_pct <= 0.25:
        return -0.10
    return -0.15


def target_position_pct(
    *,
    setup: str,
    phase: str | None,
    theme: str | None,
    leader_score: float | None,
    limit_pct: float | None,
    risk_budget_pct: float = 1.5,
    gap_buffer_pct: float | None = None,
) -> float:
    """Calculate a portfolio fraction, with document caps and volatility budget."""
    base = {
        "E1": 20,
        "E2": 40,
        "E3": 20,
        "E4": 30,
        "E5": 20,
        "E6": 15,
        "E7": 20,
        "E8": 10,
        "E9": 15,
        "E10": 15,
        "E11": 10,
    }.get(setup.upper(), 0) / 100
    theme_factor = {"A": 1.0, "B": 0.7, "C": 0.4, "D": 0.0}.get(theme, 0.0)
    leader_factor = (
        1.0
        if leader_score is not None and leader_score >= 80
        else 0.7
        if leader_score is not None and leader_score >= 65
        else 0.4
        if leader_score is not None and leader_score >= 50
        else 0.0
    )
    limit = float(limit_pct) if limit_pct is not None and np.isfinite(float(limit_pct)) else 0.10
    stop = abs(stop_loss_for_limit_pct(limit) or 0.05)
    gap = (
        (5.0 if limit > 0.15 else 2.0)
        if gap_buffer_pct is None
        else max(0.0, float(gap_buffer_pct))
    )
    risk_cap = (risk_budget_pct / 100) / (stop + gap / 100)
    single_cap = 0.10 if limit > 0.15 else 0.20
    return max(
        0.0,
        min(
            base * sentiment_entry_coefficient(phase) * theme_factor * leader_factor,
            risk_cap,
            single_cap,
            0.60,
        ),
    )


def exit_plan(signals: Mapping[str, bool], *, sellable_today: bool) -> dict[str, object]:
    """Order X-rules by priority and explicitly defer unsellable T+1 positions."""
    priority = ("X4", "X11", "X9", "X1", "X2", "X3", "X7", "X8", "X5", "X6", "X10")
    triggered = tuple(code for code in priority if signals.get(code, False))
    return {
        "triggered": triggered,
        "primary": triggered[0] if triggered else None,
        "sell_today": bool(triggered) and sellable_today,
        "deferred_by_t_plus_one": bool(triggered) and not sellable_today,
    }


def _field(market: MarketDataMatrix, name: str) -> np.ndarray:
    value = market.fields.get(name)
    if value is None:
        return np.full(market.shape, np.nan, dtype=np.float32)
    return np.asarray(value, dtype=np.float32)


class SentimentMatrixStrategy:
    """Daily close candidate rules; unavailable intraday evidence fails closed."""

    _SETUPS = frozenset(f"E{i:02d}" for i in range(1, 12))

    def __init__(self, setup: str) -> None:
        setup = setup.upper()
        if setup not in self._SETUPS:
            raise ValueError(f"unsupported sentiment setup: {setup}")
        self.setup = setup
        self.observation_signal_id = f"signal_book_sentiment_{setup.lower()}_observation"
        self.confirmed_signal_id = f"signal_book_sentiment_{setup.lower()}_confirmed"

    def required_fields(self) -> frozenset[str]:
        return frozenset(
            {
                "open",
                "high",
                "low",
                "close",
                "volume",
                "turnover_rate",
                "price_limit_pct",
                THEME_RANK_FIELD,
                THEME_BREADTH_FIELD,
                SENTIMENT_FIELD,
                THEME_SCORE_FIELD,
                LEADER_SCORE_FIELD,
                INDEX_STATE_FIELD,
                INDEX_NOT_NEW_LOW_FIELD,
                THEME_NOVELTY_FIELD,
                YESTERDAY_PREMIUM_FIELD,
                ICE_OCCURRENCES_FIELD,
                FIRST_SEAL_RANK_FIELD,
                SEAL_STRENGTH_FIELD,
                OLD_LEADER_OK_FIELD,
                BLACK_SWAN_FIELD,
                SCORE_CHANGE_3D_FIELD,
                PRIMARY_LEADER_SCORE_FIELD,
                PRIMARY_LEADER_HEIGHT_FIELD,
                RISK_ALERT_FIELD,
                RETREAT_FIELD,
            }
        )

    def required_warmup_bars(self, params: dict) -> int:
        del params
        return 60 if self.setup == "E08" else 3

    def compute_signals(self, market: MarketDataMatrix, params: dict) -> SignalMatrix:
        del params
        close, high, low, open_, volume = (
            market.close,
            market.high,
            market.low,
            market.open,
            market.volume,
        )
        valid = (
            np.isfinite(close)
            & (close > 0)
            & np.isfinite(high)
            & np.isfinite(low)
            & np.isfinite(open_)
        )
        prior_close = valid_shift(close, 1, valid)
        prior_high = valid_shift(high, 1, valid)
        prior_open = valid_shift(open_, 1, valid)
        prior_volume = valid_shift(volume, 1, valid)
        prior_limit = valid_shift(market.limit_up_locked.astype(np.float32), 1, valid) > 0.5
        limit_up = market.limit_up_locked.astype(bool) & valid
        limit_pct = _field(market, "price_limit_pct")
        turnover = _field(market, "turnover_rate")
        score = _field(market, SENTIMENT_FIELD)
        prior_score = valid_shift(score, 1, np.isfinite(score))
        theme = _field(market, THEME_SCORE_FIELD)
        leader = _field(market, LEADER_SCORE_FIELD)
        breadth = _field(market, THEME_BREADTH_FIELD)
        rank = _field(market, THEME_RANK_FIELD)
        index_state = _field(market, INDEX_STATE_FIELD)
        novelty = _field(market, THEME_NOVELTY_FIELD)
        premium = _field(market, YESTERDAY_PREMIUM_FIELD)
        ice_count = _field(market, ICE_OCCURRENCES_FIELD)
        seal_rank = _field(market, FIRST_SEAL_RANK_FIELD)
        seal_strength = _field(market, SEAL_STRENGTH_FIELD)
        old_leader_ok = _field(market, OLD_LEADER_OK_FIELD)
        no_new_low = _field(market, INDEX_NOT_NEW_LOW_FIELD)
        score_change_3d = _field(market, SCORE_CHANGE_3D_FIELD)
        primary_leader_score = _field(market, PRIMARY_LEADER_SCORE_FIELD)
        primary_leader_height = _field(market, PRIMARY_LEADER_HEIGHT_FIELD)
        risk_alert = _field(market, RISK_ALERT_FIELD)
        retreat = _field(market, RETREAT_FIELD)
        black_swan = (_field(market, BLACK_SWAN_FIELD) > 0.5) | (risk_alert >= 3)

        streak = np.zeros(market.shape[1], dtype=np.float32)
        equivalent_streak = np.zeros(market.shape[1], dtype=np.float32)
        streak_history = np.zeros(market.shape, dtype=np.float32)
        equivalent_streak_history = np.zeros(market.shape, dtype=np.float32)
        allowed_limit = np.isfinite(limit_pct) & (limit_pct > 0) & (limit_pct <= 0.25)
        for row in range(market.shape[0]):
            board = limit_up[row] & allowed_limit[row]
            streak = np.where(board, streak + 1.0, 0.0)
            increment = np.zeros(market.shape[1], dtype=np.float32)
            np.log1p(
                limit_pct[row],
                out=increment,
                where=np.isfinite(limit_pct[row]) & (limit_pct[row] > 0),
            )
            increment /= np.log1p(0.10)
            equivalent_streak = np.where(board, equivalent_streak + increment, 0.0)
            equivalent_streak = np.where(valid[row], equivalent_streak, 0.0)
            streak_history[row] = streak
            equivalent_streak_history[row] = equivalent_streak
        streak = streak_history
        equivalent_streak = equivalent_streak_history

        recent_low = valid_rolling_min(low, valid, 60)
        distance_from_low = close / recent_low - 1.0
        gap = close / prior_close - 1.0
        open_gap = open_ / prior_close - 1.0
        volume_ratio = volume / prior_volume
        mainline_leader = np.isfinite(rank) & (rank == 1) & np.isfinite(breadth) & (breadth >= 3)
        strong_market = (
            np.isfinite(score)
            & (score >= 56)
            & (score <= 70)
            & np.isfinite(index_state)
            & (index_state >= 1)
        )
        phase_or_recovery = (
            (score >= 56) & (score <= 70) & np.isfinite(index_state) & (index_state >= 1)
        ) | ((score >= 41) & (score <= 55) & (score_change_3d >= 8))
        risk_clear = (
            np.isfinite(risk_alert) & (risk_alert == 0) & np.isfinite(retreat) & (retreat == 0)
        )
        board_first = limit_up & (streak == 1)
        buy = np.zeros(market.shape, dtype=bool)
        observe = np.zeros(market.shape, dtype=bool)

        if self.setup == "E01":
            breadth_confirmed = (breadth >= 3) & (theme >= 65)
            preview_only = (breadth >= 1) & (breadth <= 2) & (theme >= 50) & (theme <= 55)
            observe = board_first
            buy = (
                board_first
                & (score <= 25)
                & (prior_score <= 25)
                & (ice_count >= 2)
                & (breadth_confirmed | preview_only)
                & (novelty <= 1)
                & (no_new_low > 0.5)
            )
        elif self.setup == "E02":
            observe = limit_up
            buy = limit_up & phase_or_recovery & (theme >= 70) & mainline_leader & (leader >= 80)
        elif self.setup == "E03":
            observe = (limit_up & (gap > 0)) | (
                (low / prior_close - 1.0 >= -0.03) & (close > prior_high) & (volume > prior_volume)
            )
            buy = (
                observe
                & phase_or_recovery
                & (theme >= 65)
                & mainline_leader
                & (leader >= 65)
                & (premium >= 2)
            )
        elif self.setup == "E04":
            second_or_third = ((limit_pct <= 0.15) & ((streak == 2) | (streak == 3))) | (
                (limit_pct > 0.15)
                & (limit_pct <= 0.25)
                & (equivalent_streak >= 2.0)
                & (equivalent_streak <= 4.3)
            )
            observe = limit_up & second_or_third
            buy = (
                limit_up
                & phase_or_recovery
                & (theme >= 65)
                & mainline_leader
                & (leader >= 65)
                & second_or_third
            )
        elif self.setup == "E05":
            ordinary = (limit_pct <= 0.15) & (open_gap >= 0.02) & (open_gap <= 0.05)
            wide = (
                (limit_pct > 0.15) & (limit_pct <= 0.25) & (open_gap >= 0.04) & (open_gap <= 0.10)
            )
            previous_weak = (
                np.isfinite(prior_close)
                & np.isfinite(prior_open)
                & (prior_close <= prior_open * 1.03)
            )
            observe = limit_up & (ordinary | wide) & previous_weak & (volume_ratio <= 2.0)
            buy = (
                limit_up
                & (ordinary | wide)
                & previous_weak
                & (volume_ratio <= 2.0)
                & phase_or_recovery
                & (rank == 1)
                & (breadth >= 3)
                & (premium >= 1)
            )
        elif self.setup == "E06":
            prior_bear = np.isfinite(prior_open) & (prior_close < prior_open)
            engulf = limit_up & prior_bear & (close > prior_open) & (close > prior_high)
            prior_board_lag = (
                (valid_shift(market.limit_up_locked.astype(np.float32), 2, valid) > 0.5)
                | (valid_shift(market.limit_up_locked.astype(np.float32), 3, valid) > 0.5)
                | (valid_shift(market.limit_up_locked.astype(np.float32), 4, valid) > 0.5)
            )
            observe = engulf & prior_board_lag
            buy = (
                observe
                & np.isfinite(score)
                & (score >= 56)
                & (score <= 85)
                & (rank == 1)
                & (breadth >= 3)
                & (turnover >= 10)
                & (turnover <= 25)
            )
        elif self.setup == "E07":
            disagreement = (open_ < prior_close) | ((high - low) / prior_close >= 0.08)
            observe = limit_up & disagreement & (turnover >= 15) & (turnover <= 35)
            buy = (
                observe
                & strong_market
                & (rank == 1)
                & (breadth >= 3)
                & (turnover >= 15)
                & (turnover <= 35)
                & (leader >= 65)
            )
        elif self.setup == "E08":
            observe = board_first & (distance_from_low <= 0.30)
            buy = observe & (theme >= 50) & (leader <= 50) & (novelty <= 1) & (breadth < 3)
        elif self.setup == "E09":
            observe = limit_up & (rank > 1)
            primary_still_strong = (
                np.isfinite(primary_leader_score)
                & (primary_leader_score >= 65)
                & np.isfinite(primary_leader_height)
                & (primary_leader_height >= 5)
                & np.isfinite(breadth)
                & (breadth >= 3)
            )
            buy = (
                limit_up
                & strong_market
                & (rank > 1)
                & primary_still_strong
                & (equivalent_streak <= 2.1)
                & (theme >= 65)
            )
        elif self.setup == "E11":
            # First-seal order and comparison with the old leader require intraday/depth data.
            observe = limit_up & (rank > 1)
            buy = (
                observe
                & strong_market
                & (theme >= 65)
                & (breadth >= 3)
                & (rank > 1)
                & (seal_rank == 1)
                & (seal_strength > 1)
                & (old_leader_ok > 0.5)
            )
        # E10 remains observation-only: daily bars cannot confirm auction, VWAP, or intraday turns.

        buy &= valid & allowed_limit & risk_clear
        observe &= valid & allowed_limit & ~black_swan
        observation_entry = observe & ~buy
        entry = observation_entry | buy
        row_score = np.where(
            buy,
            np.nan_to_num(leader, nan=0.0),
            np.where(observation_entry, np.nan_to_num(equivalent_streak, nan=0.0), 0.0),
        )
        x1 = valid & prior_limit & ~limit_up & (close < prior_close)
        x3 = valid & np.isfinite(breadth) & (breadth < 3)
        x4 = valid & black_swan
        x5 = valid & np.isfinite(score) & (score >= 86)
        exits = x1 | x3 | x4 | x5
        return make_signal_matrix(
            market.shape,
            entry=entry.astype(np.uint8),
            exit=exits.astype(np.uint8),
            score=row_score.astype(np.float32),
            entry_signal_code=np.where(buy, 1, np.where(observation_entry, 0, -1)).astype(np.int16),
            exit_signal_code=np.where(
                x4, 2, np.where(x5, 3, np.where(x3, 1, np.where(x1, 0, -1)))
            ).astype(np.int16),
            entry_signal_ids=(self.observation_signal_id, self.confirmed_signal_id)
            if self.setup != "E10"
            else (),
            exit_signal_ids=(
                "signal_book_sentiment_x1_board_failure",
                "signal_book_sentiment_x3_theme_weakening",
                "signal_book_sentiment_x4_black_swan",
                "signal_book_sentiment_x5_climax",
            ),
        )


def filter_e10_observation(bars: pl.DataFrame, params: dict, *, daily=None) -> pl.DataFrame:
    """Observe an opening-range reclaim without inferring auction or order-flow data."""
    del params, daily
    required = {"symbol", "datetime", "high", "close", "volume"}
    if bars.is_empty() or not required.issubset(bars.columns):
        return pl.DataFrame()
    session = bars.filter(
        pl.col("datetime").dt.time().is_between(pl.time(9, 31), pl.time(10, 30))
        & pl.col("high").is_finite() & (pl.col("high") > 0)
        & pl.col("close").is_finite() & (pl.col("close") > 0)
        & pl.col("volume").is_finite() & (pl.col("volume") >= 0)
    ).unique(["symbol", "datetime"], keep="last").sort(["symbol", "datetime"])
    opening = session.filter(pl.col("datetime").dt.time() <= pl.time(9, 40)).group_by("symbol").agg(
        pl.len().alias("_opening_bars"),
        pl.col("high").max().alias("_opening_high"),
        pl.col("volume").mean().alias("_opening_average"),
    ).filter(pl.col("_opening_bars") >= 5)
    cumulative_amount = pl.lit(None, dtype=pl.Float64)
    if "amount" in session.columns:
        amount = pl.when(pl.col("amount").is_finite() & (pl.col("amount") >= 0)).then(pl.col("amount"))
        all_reported = amount.is_not_null().cum_min().over("symbol")
        cumulative_amount = pl.when(all_reported).then(amount.cum_sum().over("symbol"))
    candidates = session.with_columns(
        pl.col("volume").cum_sum().over("symbol").alias("_volume"),
        (pl.col("close") * pl.col("volume")).cum_sum().over("symbol").alias("_weighted_price"),
        cumulative_amount.alias("_amount"),
    ).join(opening, on="symbol", how="inner").filter(
        (pl.col("datetime").dt.time() > pl.time(9, 40))
        & (pl.col("close") > pl.col("_opening_high"))
        & (pl.col("_volume") > 0)
        # The feed stores volume in lots. Use a weighted-close proxy on the
        # same price basis, independently of the amount column and price adjustment.
        & (pl.col("close") > pl.col("_weighted_price") / pl.col("_volume"))
        & (pl.col("volume") >= pl.col("_opening_average"))
    ).sort(["symbol", "datetime"]).unique("symbol", keep="first")
    auction_fields = [
        name for name in (
            "auction_snapshot_at", "auction_price", "auction_pct", "auction_volume",
            "auction_amount", "auction_yesterday_ratio_pct", "e10_entry_confirmed",
        ) if name in candidates.columns
    ]
    status = pl.lit("分钟开盘区间与加权收价上破观察，竞价、题材和盘口仍需确认")
    if "auction_volume" in auction_fields:
        status = pl.when(pl.col("auction_volume").is_not_null()).then(
            pl.lit("已附同日真实竞价量价；开盘确认及情绪条件仍需核对")
        ).otherwise(status)
    return candidates.select(
        "symbol", "close", pl.col("_volume").alias("volume"), pl.col("_amount").alias("amount"),
        pl.col("datetime").alias("last_datetime"),
        (pl.col("close") / pl.col("_opening_high") - 1).alias("score"),
        status.alias("observation_status"), *auction_fields,
    )
