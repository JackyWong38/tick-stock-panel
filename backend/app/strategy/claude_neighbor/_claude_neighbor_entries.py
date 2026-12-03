"""Causal daily entry variants distilled from the recorded stock-selection notes.

These matrix strategies intentionally emit entry/add signals only. Position sizing,
trade execution, and exit handling stay with the enclosing strategy contract.
"""

from __future__ import annotations

import numpy as np

from app.backtest.matrix import (
    MarketDataMatrix,
    SignalMatrix,
    make_signal_matrix,
    matrix_feature,
    valid_rolling_max,
    valid_rolling_mean,
    valid_rolling_min,
)
from app.backtest.matrix import (
    valid_shift as shift,
)


def _rolling_extreme(values: np.ndarray, bars: int, *, high: bool) -> np.ndarray:
    """Return the prior-only rolling extreme; current bar is always excluded."""
    prior = shift(values, 1)
    reducer = valid_rolling_max if high else valid_rolling_min
    return reducer(prior, np.isfinite(prior), bars)


def _signals(
    market: MarketDataMatrix,
    entry: np.ndarray,
    signal_id: str,
    exit_: np.ndarray,
    exit_id: str,
    score: np.ndarray | None = None,
) -> SignalMatrix:
    entry = np.asarray(entry & np.isfinite(market.close), dtype=bool)
    return make_signal_matrix(
        market.shape,
        entry=entry.astype(np.uint8),
        exit=exit_.astype(np.uint8),
        score=(np.zeros(market.shape, dtype=np.float32) if score is None else score),
        entry_signal_code=np.where(entry, 0, -1).astype(np.int16),
        exit_signal_code=np.where(exit_, 0, -1).astype(np.int16),
        entry_signal_ids=(signal_id,),
        exit_signal_ids=(exit_id,),
    )


def _trend_exit(market):
    return (market.close < matrix_feature(market, "ma10")) & (
        (market.close < market.open) | (market.close < shift(market.low, 1))
    )


class BreakoutRiseEntryMatrixStrategy:
    """Low-base, compressed-range breakout with expanding volume (section 3)."""

    def required_fields(self) -> frozenset[str]:
        return frozenset({"open", "high", "low", "close", "volume", "vol_ratio_5d"})

    def required_warmup_bars(self, params: dict) -> int:
        return max(65, int(params.get("base_days", 10)) + 2)

    def compute_signals(self, market: MarketDataMatrix, params: dict) -> SignalMatrix:
        base_days = max(5, min(int(params.get("base_days", 10)), 30))
        range_max = float(params.get("base_range_max", 0.18))
        low_zone_max = float(params.get("low_zone_max", 1.35))
        vol_ratio_min = float(params.get("vol_ratio_min", 1.5))

        prior_high = _rolling_extreme(market.high, base_days, high=True)
        prior_low = _rolling_extreme(market.low, base_days, high=False)
        prior_low_60 = _rolling_extreme(market.low, 60, high=False)
        range_ratio = prior_high / np.maximum(prior_low, 1e-8) - 1.0
        near_60d_base = prior_low <= prior_low_60 * low_zone_max
        entry = (
            (market.close > prior_high)
            & (market.close > market.open)
            & (range_ratio <= range_max)
            & near_60d_base
            & (matrix_feature(market, "vol_ratio_5d") >= vol_ratio_min)
        )
        score = np.where(np.isfinite(range_ratio), -range_ratio, 0).astype(np.float32)
        return _signals(
            market,
            entry,
            "signal_neighbor_breakout_entry",
            _trend_exit(market),
            "signal_neighbor_breakout_stop",
            score,
        )


class NPatternRetestAddMatrixStrategy:
    """Buyable continuation after a brief, volume-contracting breakout retest."""

    def required_fields(self) -> frozenset[str]:
        return frozenset({"open", "high", "low", "close", "volume", "vol_ratio_5d"})

    def required_warmup_bars(self, params: dict) -> int:
        return 20

    def compute_signals(self, market: MarketDataMatrix, params: dict) -> SignalMatrix:
        base_days = max(5, min(int(params.get("base_days", 10)), 20))
        vol_ratio_min = float(params.get("breakout_vol_ratio_min", 1.4))
        max_pullback_depth = float(params.get("max_pullback_depth", 0.04))

        prior_high = _rolling_extreme(market.high, base_days, high=True)
        breakout = (
            (market.close > prior_high)
            & (market.close > market.open)
            & (matrix_feature(market, "vol_ratio_5d") >= vol_ratio_min)
        )
        add = np.zeros(market.shape, dtype=bool)
        for breakout_age in (2, 3, 4):
            prior_breakout = shift(breakout, breakout_age, np.isfinite(market.close)) == 1
            breakout_close = shift(market.close, breakout_age)
            pullback_low = market.low.copy()
            for offset in range(1, breakout_age):
                low = shift(market.low, offset)
                pullback_low = np.fmin(pullback_low, low)
            pullback_held = pullback_low >= breakout_close * (1.0 - max_pullback_depth)
            # Every intermediate pullback bar must trade less than the breakout bar;
            # the current confirmation bar may expand again.
            pullback_volume = np.fmax.reduce(
                [shift(market.volume, offset) for offset in range(1, breakout_age)]
            )
            volume_contracts = pullback_volume < shift(market.volume, breakout_age)
            resumes = (market.close > shift(market.high, 1)) & (market.close > market.open)
            add |= prior_breakout & pullback_held & volume_contracts & resumes

        return _signals(
            market,
            add,
            "signal_neighbor_breakout_add",
            _trend_exit(market),
            "signal_neighbor_breakout_stop",
        )


class MainRiseNecklineEntryMatrixStrategy:
    """First entry on a long-base breakout in an established medium-term trend."""

    def required_fields(self) -> frozenset[str]:
        return frozenset({"open", "high", "low", "close", "volume", "ma20", "ma60", "vol_ratio_5d"})

    def required_warmup_bars(self, params: dict) -> int:
        return 65

    def compute_signals(self, market: MarketDataMatrix, params: dict) -> SignalMatrix:
        base_days = max(20, min(int(params.get("base_days", 40)), 60))
        breakout_days = max(10, min(int(params.get("breakout_days", 20)), 40))
        max_base_range = float(params.get("base_range_max", 0.30))
        vol_ratio_min = float(params.get("vol_ratio_min", 1.5))

        base_high = _rolling_extreme(market.high, base_days, high=True)
        base_low = _rolling_extreme(market.low, base_days, high=False)
        neckline = _rolling_extreme(market.high, breakout_days, high=True)
        compressed_base = base_high / np.maximum(base_low, 1e-8) - 1.0 <= max_base_range
        trend = matrix_feature(market, "ma20") > matrix_feature(market, "ma60")
        entry = (
            compressed_base
            & trend
            & (market.close > np.maximum(neckline, base_high))
            & (market.close > market.open)
            & (matrix_feature(market, "vol_ratio_5d") >= vol_ratio_min)
        )
        return _signals(
            market,
            entry,
            "signal_neighbor_mainrise_entry",
            _trend_exit(market),
            "signal_neighbor_mainrise_stop",
        )


class MainRisePullbackAddMatrixStrategy:
    """Add on a shallow, quiet retest that resumes above the prior day's high."""

    def required_fields(self) -> frozenset[str]:
        return frozenset(
            {"open", "high", "low", "close", "volume", "ma5", "ma20", "ma60", "vol_ratio_5d"}
        )

    def required_warmup_bars(self, params: dict) -> int:
        return 65

    def compute_signals(self, market: MarketDataMatrix, params: dict) -> SignalMatrix:
        vol_ratio_max = float(params.get("pullback_vol_ratio_max", 1.0))
        min_20d_return = float(params.get("min_20d_return", 0.15))
        max_5d_return = float(params.get("max_5d_return", 0.25))

        ma5 = matrix_feature(market, "ma5")
        ma20 = matrix_feature(market, "ma20")
        ma60 = matrix_feature(market, "ma60")
        close_20d_ago = shift(market.close, 20)
        close_5d_ago = shift(market.close, 5)
        recent_pullback = (shift(market.close, 1) < shift(market.close, 2)) | (
            shift(market.close, 2) < shift(market.close, 3)
        )
        add = (
            (ma20 > ma60)
            & (market.close > ma20)
            & (market.low >= ma20 * 0.97)
            & (market.close > shift(market.high, 1))
            & (market.close > market.open)
            & recent_pullback
            & (matrix_feature(market, "vol_ratio_5d") <= vol_ratio_max)
            & (market.close / np.maximum(close_20d_ago, 1e-8) - 1.0 >= min_20d_return)
            & (market.close / np.maximum(close_5d_ago, 1e-8) - 1.0 <= max_5d_return)
            & (market.close >= ma5)
        )
        return _signals(
            market,
            add,
            "signal_neighbor_mainrise_add",
            _trend_exit(market),
            "signal_neighbor_mainrise_stop",
        )


PATTERNS = {
    "long_leg": (
        "突破起涨·次日大长腿",
        "低位放量突破后的下一交易日，盘中下探后收阳、下影线占振幅至少45%，守住突破阳线低点。日线仅确认收盘形态。",
    ),
    "upper_reclaim": (
        "突破起涨·试盘上影收复",
        "低位窄幅箱体后出现盘中拉升至少6%的长上影试盘，下一交易日放量收阳并收复上影高点。",
    ),
    "bull_engulf": (
        "突破起涨·低位阳包阴",
        "低位紧凑箱体后出现阴线，下一交易日放量阳包前一根阴线实体，并守住其最低点。",
    ),
    "red_soldiers": (
        "突破起涨·红三兵",
        "低位连续三根实体和成交量接近的阳线，收盘逐步抬高，最后一根站上启动前箱顶。",
    ),
    "three_bullish": (
        "突破起涨·三阳确认",
        "低位三根放量大阳线后仍收高，突破近20日上沿。用于区分连续大阳后的进一步走强。",
    ),
    "cost_zone": (
        "成本区·放量颈线突破",
        "20日窄幅平台至少两次放量测试颈线且阳量大于阴量，收盘放量突破。成本区是量价代理。",
    ),
}


class NeighborEntryPattern:
    def __init__(self, variant):
        self.variant = variant

    def required_fields(self):
        return frozenset()

    def required_warmup_bars(self, params):
        return 66

    def compute_signals(self, market, params):
        high, low, close, open_, volume = (
            market.high,
            market.low,
            market.close,
            market.open,
            market.volume,
        )
        valid = np.isfinite(close) & (close > 0) & np.isfinite(volume) & (volume > 0)

        def lag(values, bars=1):
            return shift(values, bars, valid)

        min60 = _rolling_extreme(low, 60, high=False)
        box_top = _rolling_extreme(high, 20, high=True)
        box_low = _rolling_extreme(low, 20, high=False)
        prior_box_top, prior_box_low = lag(box_top), lag(box_low)
        low_zone = (close <= min60 * 1.35) & np.isfinite(lag(close, 60))
        early_base = prior_box_top <= prior_box_low * 1.18
        previous_volume = lag(volume)
        recent_volume = valid_rolling_mean(previous_volume, valid, 10)
        previous_open, previous_close, previous_high = lag(open_), lag(close), lag(high)
        previous_low = lag(low)
        bullish = close > open_

        if self.variant == "long_leg":
            lower_wick = np.minimum(open_, close) - low
            entry = (
                early_base
                & (previous_close > prior_box_top)
                & (previous_close >= previous_open * 1.035)
                & (previous_volume >= lag(recent_volume) * 1.50)
                & (low >= previous_low)
                & (lower_wick >= (high - low) * 0.45)
                & (low <= previous_close * 0.975)
                & bullish
                & (close >= previous_close)
            )
        elif self.variant == "upper_reclaim":
            upper_wick = previous_high - np.maximum(previous_open, previous_close)
            entry = (
                early_base
                & (previous_high >= lag(close, 2) * 1.06)
                & (upper_wick >= (previous_high - previous_low) * 0.45)
                & (volume >= recent_volume * 1.2)
                & bullish
                & (close > previous_high)
            )
        elif self.variant == "bull_engulf":
            entry = (
                early_base
                & (previous_close < previous_open)
                & (open_ <= previous_close)
                & (close > previous_open)
                & (low >= previous_low)
                & (volume >= previous_volume * 1.2)
            )
        elif self.variant == "red_soldiers":
            body = close - open_
            prior_body, second_body = lag(body), lag(body, 2)
            biggest = np.maximum(np.maximum(body, prior_body), second_body)
            smallest = np.minimum(np.minimum(body, prior_body), second_body)
            biggest_volume = np.maximum(np.maximum(volume, previous_volume), lag(volume, 2))
            smallest_volume = np.minimum(np.minimum(volume, previous_volume), lag(volume, 2))
            entry = (
                (smallest > 0)
                & (biggest <= smallest * 1.5)
                & (biggest_volume <= smallest_volume * 1.5)
            )
            entry &= (
                (close > previous_close)
                & (previous_close > lag(close, 2))
                & (close > lag(box_top, 2))
            )
        elif self.variant == "three_bullish":
            expansion = (close >= open_ * 1.035) & (volume >= recent_volume * 1.25)
            entry = bullish & (close > previous_high) & (close > box_top)
            for period in (1, 2, 3):
                entry &= lag(expansion, period) == 1
        else:
            recent_floor = lag(box_top, 5)
            tested = (
                (high >= recent_floor * 0.97)
                & (close <= recent_floor)
                & (volume >= recent_volume * 1.2)
            )
            tests = sum(lag(tested, period) == 1 for period in range(1, 6))
            signed = np.where(bullish, volume, -volume)
            entry = (box_top <= box_low * 1.20) & (tests >= 2) & (close > box_top) & bullish
            entry &= (valid_rolling_mean(lag(signed), valid, 10) > 0) & (
                volume >= recent_volume * 1.50
            )
        return _signals(
            market,
            valid & low_zone & entry,
            f"signal_claude_pattern_{self.variant}",
            _trend_exit(market),
            "signal_neighbor_breakout_stop",
        )
