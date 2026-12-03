"""Accumulation, distribution and market-risk rules from the strategy reports."""

from datetime import date, timedelta

import numpy as np
import polars as pl

from app.backtest.matrix import (
    make_signal_matrix,
    matrix_feature,
    valid_rolling_max,
    valid_rolling_mean,
    valid_rolling_min,
    valid_shift,
)
from app.strategy.market_data import get_index_daily


def _distribution(market, valid):
    close, high, low, open_, volume = (
        market.close,
        market.high,
        market.low,
        market.open,
        market.volume,
    )
    prior_close = valid_shift(close, 1, valid)
    prior_open = valid_shift(open_, 1, valid)
    prior_high = valid_shift(high, 1, valid)
    recent_max = valid_rolling_max(prior_high, valid, 14)
    base = valid_rolling_min(valid_shift(low, 1, valid), valid, 60)
    elevated = prior_close >= base * 1.50
    liquid = volume >= valid_rolling_mean(valid_shift(volume, 1, valid), valid, 10) * 1.50

    # A prior test of the same ceiling must actually precede today's failed test.
    repeated_ceiling = (high >= recent_max * 0.98) & (high <= recent_max * 1.01)
    bearish_engulf = (prior_close > prior_open) & (open_ >= prior_close) & (close <= prior_open)
    second_top = elevated & repeated_ceiling & bearish_engulf & liquid

    gain = matrix_feature(market, "change_pct")
    fast_rise = prior_close >= valid_shift(close, 4, valid) * 1.15
    acceleration_failure = elevated & fast_rise & (close < open_) & (gain <= -0.02)
    upper_wick = high - np.maximum(close, open_)
    stalled = elevated & liquid & (upper_wick >= (high - low) * 0.55) & (gain < 0.03)
    bear = close <= open_ * 0.95
    consecutive_decline = elevated & bear & (valid_shift(bear.astype(float), 1, valid) == 1)
    return valid & (second_top | acceleration_failure | stalled | consecutive_decline)


def _index_risk(market):
    days = [date.fromisoformat(label[:10]) for label in market.timestamp_labels]
    if not days:
        return np.zeros(market.shape, dtype=bool)
    index = get_index_daily(
        "000300.SH", days[0] - timedelta(days=45), days[-1], ["date", "open", "close"]
    )
    if index.is_empty() or not {"date", "open", "close"}.issubset(index.columns):
        return np.zeros(market.shape, dtype=bool)
    close, open_ = pl.col("close"), pl.col("open")
    bad = (close <= open_ * 0.988) & (close < close.shift())
    marked = index.sort("date").filter(
        (bad.cast(pl.Int8).rolling_sum(3) >= 2)
        & (close < close.rolling_mean(20))
        & (close < close.shift(3) * 0.97)
    )
    risk_days = set(marked["date"].cast(pl.Date).to_list())
    risk = np.array([day in risk_days for day in days], dtype=bool)
    return np.broadcast_to(risk[:, None], market.shape)


CONTEXT_SIGNALS = {
    "base_breakout": ("signal_claude_base_breakout", "signal_claude_base_breakout_fail"),
    "distribution": (None, "signal_claude_distribution_exit"),
    "market_risk": (None, "signal_claude_market_risk_exit"),
}


class NeighborContextMatrixStrategy:
    def __init__(self, variant):
        self.variant = variant

    def required_fields(self):
        return frozenset()

    def required_warmup_bars(self, params):
        return {"base_breakout": 101, "distribution": 65, "market_risk": 1}[self.variant]

    def compute_signals(self, market, params):
        close, high, low, volume = market.close, market.high, market.low, market.volume
        valid = np.isfinite(close) & (close > 0) & np.isfinite(volume) & (volume > 0)
        entry = np.zeros(market.shape, dtype=bool)
        if self.variant == "base_breakout":
            prior_high = valid_shift(high, 1, valid)
            prior_low = valid_shift(low, 1, valid)
            ceiling = valid_rolling_max(prior_high, valid, 30)
            floor = valid_rolling_min(prior_low, valid, 30)
            earlier_peak = valid_rolling_max(prior_high, valid, 100)
            prior_volume = valid_rolling_mean(valid_shift(volume, 1, valid), valid, 10)
            entry = valid & (ceiling <= floor * 1.20) & (ceiling <= earlier_peak * 0.50)
            entry &= (
                (close > ceiling) & (close >= market.open * 1.04) & (volume >= prior_volume * 1.50)
            )
            entry &= np.isfinite(valid_shift(close, 100, valid))
            exit_ = (close < matrix_feature(market, "ma10")) | _distribution(market, valid)
        elif self.variant == "distribution":
            exit_ = _distribution(market, valid)
        else:
            exit_ = _index_risk(market)
        entry_id, exit_id = CONTEXT_SIGNALS[self.variant]
        exit_mask = valid & exit_
        return make_signal_matrix(
            market.shape,
            entry=entry.astype(np.uint8),
            exit=exit_mask.astype(np.uint8),
            entry_signal_code=np.where(entry, 0, -1).astype(np.int16),
            exit_signal_code=np.where(exit_mask, 0, -1).astype(np.int16),
            entry_signal_ids=(entry_id,) if entry_id else (),
            exit_signal_ids=(exit_id,),
        )
