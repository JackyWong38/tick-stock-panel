"""Daily candidate selectors for the five 龙头战法 setups.

These selectors deliberately produce end-of-day candidates. Auction, minute
support, sector-wide leadership, order-book, news, and trader-flow evidence is
not present in ``MarketDataMatrix`` and is not inferred here.
"""

from __future__ import annotations

import numpy as np

from app.backtest.matrix import (
    MarketDataMatrix,
    SignalMatrix,
    make_signal_matrix,
    matrix_feature,
    valid_shift,
)

THEME_RANK_FIELD = "ext_tsp_concept_mainline_leaders_rank"
THEME_BREADTH_FIELD = "ext_tsp_concept_mainline_leaders_limit_up_count"

VARIANT_METADATA = {
    "one_to_two": {
        "name": "1进2确认板",
        "description": "昨日及今日收盘涨停、形成2连板且当日有换手的盘后候选；不含竞价、板块助攻或盘中承接确认。",
        "stop_loss": -0.05,
        "max_hold_days": 1,
        "key_limitations": (
            "daily_close_candidate",
            "auction_strength_unavailable",
            "intraday_support_unavailable",
            "theme_leadership_unverified_without_optional_fields",
        ),
        "turnover_min_default": 5.0,
        "turnover_max_default": 30.0,
        "warmup_bars": 12,
    },
    "reseal": {
        "name": "分歧转一致/烂板回封",
        "description": "昨日最高价接近板价但未收涨停、今日收盘涨停且有换手的盘后回封候选；日线不能确认盘中回封路径或大单承接。",
        "stop_loss": -0.05,
        "max_hold_days": 2,
        "key_limitations": (
            "daily_close_candidate",
            "intraday_reseal_path_unavailable",
            "large_order_support_unavailable",
            "theme_leadership_unverified_without_optional_fields",
        ),
        "turnover_min_default": 10.0,
        "turnover_max_default": 30.0,
        "warmup_bars": 4,
    },
    "first_dip": {
        "name": "龙头首阴/龙回头候选",
        "description": "此前出现过至少2连板，随后首次大阴且量缩至历史涨停日一半以内，并回踩MA5/MA10后收回其上；仍需次日确认。",
        "stop_loss": -0.07,
        "max_hold_days": 3,
        "key_limitations": (
            "daily_close_candidate",
            "true_market_leader_unverified_without_optional_fields",
            "next_day_reclaim_unavailable",
            "wave_half_retracement_level_unavailable",
        ),
        "warmup_bars": 22,
    },
    "n_reclaim": {
        "name": "N字反包/二波确认候选",
        "description": "当前收盘涨停突破此前3–7个交易日回调区间，回调期未跌破MA10且量能低于此前涨停日的盘后候选；不确认题材共振或游资接力。",
        "stop_loss": -0.07,
        "max_hold_days": 15,
        "key_limitations": (
            "daily_close_candidate",
            "first_wave_structure_approximate",
            "theme_leadership_unverified_without_optional_fields",
            "minute_confirmation_unavailable",
        ),
        "warmup_bars": 22,
    },
    "ice_repair": {
        "name": "冰点转修复试错候选",
        "description": "上个交易日出现低连板高度、低涨停占比和负溢价，今天涨停家数回升且跌停不增，筛选有换手的首板和二连板；新题材需额外数据确认。",
        "stop_loss": -0.05,
        "max_hold_days": 2,
        "key_limitations": (
            "daily_close_candidate",
            "market_breadth_requires_broad_matrix",
            "matrix_symbol_count_does_not_prove_full_coverage",
            "new_theme_unverified_without_optional_fields",
            "ice_point_thresholds_are_explicit_proxies",
        ),
        "max_limit_up_ratio_default": 0.01,
        "max_board_height_default": 3,
        "minimum_matrix_symbols_default": 1000,
        "turnover_min_default": 5.0,
        "turnover_max_default": 30.0,
        "warmup_bars": 3,
    },
}


def _valid_mask(market: MarketDataMatrix) -> np.ndarray:
    return np.isfinite(market.close) & (market.volume > 0)


def _lag(values: np.ndarray, periods: int, valid: np.ndarray) -> np.ndarray:
    values = np.asarray(values, dtype=np.float32)
    values = np.where(valid, values, np.nan).astype(np.float32, copy=False)
    return valid_shift(values, periods, valid)


def _limit_streak(market: MarketDataMatrix, valid: np.ndarray) -> np.ndarray:
    flags = market.limit_up_locked.astype(bool) & valid
    streak = np.zeros(market.shape, dtype=np.float32)
    previous = np.zeros(market.shape[1], dtype=np.float32)
    for row in range(market.shape[0]):
        previous = np.where(valid[row], np.where(flags[row], previous + 1.0, 0.0), previous)
        streak[row] = np.where(valid[row], previous, 0.0)
    return streak


def _rolling_count(values: np.ndarray, window: int, valid: np.ndarray) -> np.ndarray:
    result = np.zeros(values.shape, dtype=np.float32)
    source = np.asarray(values, dtype=bool)
    for lag in range(window):
        shifted = _lag(source.astype(np.float32), lag, valid)
        result += np.isfinite(shifted) & (shifted > 0)
    return result


def _rolling_max_where(
    values: np.ndarray,
    condition: np.ndarray,
    window: int,
    valid: np.ndarray,
    *,
    first_lag: int = 0,
) -> np.ndarray:
    result = np.full(values.shape, np.nan, dtype=np.float32)
    # Shift by bars, not by the number of prior matches to the condition.
    masked = np.where(condition, values, 0).astype(np.float32, copy=False)
    for lag in range(first_lag, first_lag + window):
        result = np.fmax(result, _lag(masked, lag, valid))
    return np.where(result > 0, result, np.nan)


def _mean_lags(values: np.ndarray, start_lag: int, stop_lag: int, valid: np.ndarray) -> np.ndarray:
    total = np.zeros(values.shape, dtype=np.float32)
    count = np.zeros(values.shape, dtype=np.float32)
    for lag in range(start_lag, stop_lag + 1):
        shifted = _lag(values, lag, valid)
        available = np.isfinite(shifted)
        total += np.where(available, shifted, 0.0)
        count += available
    result = np.full(values.shape, np.nan, dtype=np.float32)
    np.divide(total, count, out=result, where=count > 0)
    return result


def _field_or_nan(market: MarketDataMatrix, name: str) -> np.ndarray:
    value = market.fields.get(name)
    if value is None:
        return np.full(market.shape, np.nan, dtype=np.float32)
    return np.asarray(value, dtype=np.float32)


def _theme_confirmation(market: MarketDataMatrix) -> np.ndarray:
    """Optional same-date mainline evidence; missing columns stay unconfirmed."""
    rank = _field_or_nan(market, THEME_RANK_FIELD)
    breadth = _field_or_nan(market, THEME_BREADTH_FIELD)
    return (
        np.isfinite(rank) & np.isfinite(breadth) & (rank >= 1.0) & (rank <= 3.0) & (breadth >= 3.0)
    )


def _turnover_in_range(
    market: MarketDataMatrix,
    params: dict,
    *,
    minimum: float,
    maximum: float,
) -> np.ndarray:
    # Enriched turnover_rate uses percentage units (5 means 5%), not a ratio.
    rate = _field_or_nan(market, "turnover_rate")
    minimum = float(params.get("turnover_min", minimum))
    maximum = float(params.get("turnover_max", maximum))
    return np.isfinite(rate) & (rate >= minimum) & (rate <= maximum)


def _one_to_two(
    market: MarketDataMatrix, params: dict, valid: np.ndarray, streak: np.ndarray
) -> np.ndarray:
    turnover = _turnover_in_range(
        market,
        params,
        minimum=VARIANT_METADATA["one_to_two"]["turnover_min_default"],
        maximum=VARIANT_METADATA["one_to_two"]["turnover_max_default"],
    )
    non_one_price = market.high > market.low
    return valid & market.limit_up_locked.astype(bool) & (streak == 2.0) & non_one_price & turnover


def _reseal(market: MarketDataMatrix, params: dict, valid: np.ndarray) -> np.ndarray:
    price_limit_pct = _field_or_nan(market, "price_limit_pct")
    if not np.isfinite(price_limit_pct).any():
        return np.zeros(market.shape, dtype=bool)
    prev_high = _lag(market.high, 1, valid)
    prev_close = _lag(market.close, 1, valid)
    prev_prev_close = _lag(market.close, 2, valid)
    prev_limit_pct = _lag(price_limit_pct, 1, valid)
    prev_limit_locked = _lag(market.limit_up_locked.astype(np.float32), 1, valid) > 0.5
    prev_high_return = np.full(market.shape, np.nan, dtype=np.float32)
    np.divide(prev_high, prev_prev_close, out=prev_high_return, where=prev_prev_close > 0)
    prev_high_return -= 1.0
    # The daily high can identify a near-limit failed board, not the intraday
    # break/reseal sequence. The half-percentage-point buffer is a candidate
    # threshold; the exchange close-limit judgment itself remains the core flag.
    touch_tolerance = float(params.get("touch_tolerance_pct", 0.5)) / 100.0
    prior_touched = (
        np.isfinite(prev_high_return)
        & np.isfinite(prev_limit_pct)
        & (prev_high_return >= prev_limit_pct - touch_tolerance)
        & ~prev_limit_locked
    )
    turnover = _turnover_in_range(
        market,
        params,
        minimum=VARIANT_METADATA["reseal"]["turnover_min_default"],
        maximum=VARIANT_METADATA["reseal"]["turnover_max_default"],
    )
    non_one_price = market.high > market.low
    return (
        valid
        & market.limit_up_locked.astype(bool)
        & prior_touched
        & (prev_close > 0)
        & non_one_price
        & turnover
    )


def _first_dip(market: MarketDataMatrix, params: dict, valid: np.ndarray) -> np.ndarray:
    change = matrix_feature(market, "change_pct")
    lu = market.limit_up_locked.astype(bool) & valid
    consecutive = lu & (_lag(lu, 1, valid) == 1)
    previous_run = _rolling_count(consecutive, 21, valid) - consecutive.astype(np.float32)
    large_red = np.isfinite(change) & (change <= -0.03)
    prior_large_red_count = _rolling_count(large_red, 6, valid) - large_red.astype(np.float32)
    prior_lu_volume = _rolling_max_where(market.volume, lu, 20, valid, first_lag=1)
    volume_fraction = float(params.get("max_volume_fraction", 0.5))
    volume_shrink = (
        np.isfinite(prior_lu_volume)
        & (prior_lu_volume > 0)
        & (market.volume <= prior_lu_volume * volume_fraction)
    )

    ma5 = matrix_feature(market, "ma5")
    ma10 = matrix_feature(market, "ma10")
    tolerance = float(params.get("support_tolerance_pct", 2.0)) / 100.0
    support5 = (
        (market.low >= ma5 * (1.0 - tolerance))
        & (market.low <= ma5 * (1.0 + tolerance))
        & (market.close >= ma5)
    )
    support10 = (
        (market.low >= ma10 * (1.0 - tolerance))
        & (market.low <= ma10 * (1.0 + tolerance))
        & (market.close >= ma10)
    )
    support_reclaim = (np.isfinite(ma5) & support5) | (np.isfinite(ma10) & support10)

    decline = float(params.get("min_first_dip_pct", 5.0)) / 100.0
    return (
        valid
        & ~lu
        & np.isfinite(change)
        & (change <= -decline)
        & (previous_run >= 1)
        & (prior_large_red_count == 0)
        & volume_shrink
        & support_reclaim
    )


def _n_reclaim(market: MarketDataMatrix, params: dict, valid: np.ndarray) -> np.ndarray:
    lu = market.limit_up_locked.astype(bool) & valid
    ma10 = matrix_feature(market, "ma10")
    volume = market.volume.astype(np.float32)
    prior_wave_lu_volume = _rolling_max_where(volume, lu, 13, valid, first_lag=8)
    non_one_price = market.high > market.low
    setup = np.zeros(market.shape, dtype=bool)

    # Require a limit-up in the earlier wave (8–20 bars ago), then a 3–7 bar
    # limit-up-free pullback that held MA10 and contracted volume, followed by
    # a current limit-up close above the pullback's highest high.
    wave_count = np.zeros(market.shape, dtype=np.float32)
    for lag in range(8, 21):
        shifted = _lag(lu.astype(np.float32), lag, valid)
        wave_count += np.isfinite(shifted) & (shifted > 0)
    wave_present = wave_count > 0

    for length in range(3, 8):
        pullback_lu_count = _rolling_count(lu, length + 1, valid) - lu.astype(np.float32)
        recent_high = _rolling_max_where(market.high, valid, length, valid, first_lag=1)
        pullback_volume = _mean_lags(volume, 1, length, valid)
        low_held_ma10 = np.ones(market.shape, dtype=bool)
        bearish_count = np.zeros(market.shape, dtype=np.float32)
        for lag in range(1, length + 1):
            low = _lag(market.low, lag, valid)
            ma = _lag(ma10, lag, valid)
            low_held_ma10 &= np.isfinite(low) & np.isfinite(ma) & (low >= ma * 0.98)
            open_ = _lag(market.open, lag, valid)
            close = _lag(market.close, lag, valid)
            bearish_count += np.isfinite(open_) & np.isfinite(close) & (close < open_)
        pullback = (
            (pullback_lu_count == 0)
            & (bearish_count > 0)
            & low_held_ma10
            & np.isfinite(pullback_volume)
            & np.isfinite(prior_wave_lu_volume)
            & (pullback_volume < prior_wave_lu_volume)
            & (market.volume > pullback_volume)
        )
        setup |= (
            valid
            & market.limit_up_locked.astype(bool)
            & non_one_price
            & wave_present
            & pullback
            & np.isfinite(recent_high)
            & (market.close > recent_high)
        )
    _ = params  # Numeric pullback bounds follow the source text's fixed 3–7 days.
    return setup


def _ice_repair(
    market: MarketDataMatrix,
    params: dict,
    valid: np.ndarray,
    streak: np.ndarray,
) -> np.ndarray:
    minimum_symbols = int(
        params.get(
            "minimum_matrix_symbols",
            VARIANT_METADATA["ice_repair"]["minimum_matrix_symbols_default"],
        )
    )
    if len(market.symbols) < minimum_symbols:
        return np.zeros(market.shape, dtype=bool)

    valid_count = valid.sum(axis=1).astype(np.float32)
    limit_up_count = (market.limit_up_locked.astype(bool) & valid).sum(axis=1).astype(np.float32)
    limit_down = market.limit_down_locked.astype(bool) & valid
    limit_down_count = limit_down.sum(axis=1).astype(np.float32)
    max_height = np.max(np.where(valid, streak, 0.0), axis=1)
    up_ratio = np.full(valid_count.shape, np.nan, dtype=np.float32)
    np.divide(limit_up_count, valid_count, out=up_ratio, where=valid_count > 0)

    change = matrix_feature(market, "change_pct")
    previous_limit_up = (
        _lag(market.limit_up_locked.astype(np.float32), 1, np.isfinite(market.close)) > 0.5
    )
    previous_limit_up &= valid
    previous_count = previous_limit_up.sum(axis=1).astype(np.float32)
    previous_premium = np.full(valid_count.shape, np.nan, dtype=np.float32)
    weighted_change = np.where(previous_limit_up & np.isfinite(change), change, 0.0).sum(axis=1)
    np.divide(weighted_change, previous_count, out=previous_premium, where=previous_count > 0)

    previous_down_count = np.full(limit_down_count.shape, np.nan, dtype=np.float32)
    if limit_down_count.size > 1:
        previous_down_count[1:] = limit_down_count[:-1]

    max_height_allowed = int(
        params.get("max_board_height", VARIANT_METADATA["ice_repair"]["max_board_height_default"])
    )
    max_up_ratio = float(
        params.get(
            "max_limit_up_ratio", VARIANT_METADATA["ice_repair"]["max_limit_up_ratio_default"]
        )
    )
    ice_day = (
        (valid_count >= minimum_symbols)
        & (max_height <= max_height_allowed)
        & np.isfinite(up_ratio)
        & (up_ratio <= max_up_ratio)
        & np.isfinite(previous_premium)
        & (previous_premium < 0.0)
        & np.isfinite(previous_down_count)
        & (limit_down_count <= previous_down_count)
    )
    repair = np.zeros(ice_day.shape, dtype=bool)
    repair[1:] = (
        ice_day[:-1]
        & (valid_count[1:] >= minimum_symbols)
        & (limit_up_count[1:] > limit_up_count[:-1])
        & (limit_down_count[1:] <= limit_down_count[:-1])
    )

    turnover = _turnover_in_range(
        market,
        params,
        minimum=VARIANT_METADATA["ice_repair"]["turnover_min_default"],
        maximum=VARIANT_METADATA["ice_repair"]["turnover_max_default"],
    )
    first_or_second = (streak == 1.0) | (streak == 2.0)
    non_one_price = market.high > market.low
    return (
        valid
        & repair[:, None]
        & market.limit_up_locked.astype(bool)
        & first_or_second
        & non_one_price
        & turnover
    )


class NeighborLeaderMatrixStrategy:
    """Daily, point-in-time candidate selector for one source buy setup."""

    _SETUP_IDS = frozenset(VARIANT_METADATA)

    def __init__(self, setup_id: str) -> None:
        if setup_id not in self._SETUP_IDS:
            raise ValueError(f"unsupported neighbor leader setup: {setup_id}")
        self.setup_id = setup_id
        self.entry_signal_ids = (
            f"signal_neighbor_leader_{setup_id}_candidate",
            f"signal_neighbor_leader_{setup_id}_theme_confirmed",
        )

    def required_fields(self) -> frozenset[str]:
        fields = {"close", "volume"}
        if self.setup_id in {"one_to_two", "reseal", "ice_repair"}:
            fields.add("turnover_rate")
        if self.setup_id == "reseal":
            fields.add("price_limit_pct")
        return frozenset(fields)

    def required_fields_for_params(self, params: dict) -> frozenset[str]:
        fields = set(self.required_fields())
        if params.get("require_theme_confirmation", False):
            fields.update({THEME_RANK_FIELD, THEME_BREADTH_FIELD})
        return frozenset(fields)

    def required_warmup_bars(self, params: dict) -> int:
        del params
        return int(VARIANT_METADATA[self.setup_id]["warmup_bars"])

    def compute_signals(self, market: MarketDataMatrix, params: dict) -> SignalMatrix:
        valid = _valid_mask(market)
        streak = _limit_streak(market, valid)
        if self.setup_id == "one_to_two":
            entry = _one_to_two(market, params, valid, streak)
        elif self.setup_id == "reseal":
            entry = _reseal(market, params, valid)
        elif self.setup_id == "first_dip":
            entry = _first_dip(market, params, valid)
        elif self.setup_id == "n_reclaim":
            entry = _n_reclaim(market, params, valid)
        else:
            entry = _ice_repair(market, params, valid, streak)

        theme_confirmed = _theme_confirmation(market)
        if params.get("require_theme_confirmation", False):
            entry &= theme_confirmed
        signal_code = np.full(market.shape, -1, dtype=np.int16)
        signal_code[entry] = 0
        signal_code[entry & theme_confirmed] = 1
        return make_signal_matrix(
            market.shape,
            entry=entry.astype(np.uint8),
            entry_signal_code=signal_code,
            entry_signal_ids=self.entry_signal_ids,
        )
