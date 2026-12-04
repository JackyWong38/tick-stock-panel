"""Daily matrix implementation for C1 keypoint buys."""

from __future__ import annotations

import numpy as np

from app.backtest.matrix import (
    MarketDataMatrix,
    SignalMatrix,
    make_signal_matrix,
    valid_rolling_max,
    valid_shift,
)

C1_SIGNAL_ID = "signal_book_tactics_c1_keypoint"


class KeypointBuyMatrixStrategy:
    """Find a recent breakout, three declining highs, then a keypoint reclaim."""

    def required_fields(self) -> frozenset[str]:
        return frozenset({"open", "high", "close"})

    def required_warmup_bars(self, params: dict) -> int:
        return 17

    def compute_signals(self, market: MarketDataMatrix, params: dict) -> SignalMatrix:
        buffer_pct = min(2.0, max(0.0, float(params.get("breakout_buffer_pct", 0.1))))
        high = market.high
        valid = np.isfinite(high) & np.isfinite(market.close)

        previous_highs = [valid_shift(high, lag, valid) for lag in range(1, 9)]
        previous_closes = [valid_shift(market.close, lag, valid) for lag in range(1, 5)]
        recent_peak = valid_rolling_max(
            previous_highs[0], np.isfinite(previous_highs[0]), window=8
        )
        earlier_peak_source = valid_shift(high, 9, valid)
        earlier_peak = valid_rolling_max(
            earlier_peak_source, np.isfinite(earlier_peak_source), window=8
        )
        # A peak 4–8 effective sessions ago leaves at least three declining
        # highs before today's attempted break.
        peak_in_window = np.zeros(market.shape, dtype=bool)
        for lag in range(4, 9):
            peak_in_window |= np.isclose(previous_highs[lag - 1], recent_peak, rtol=0, atol=1e-6)

        lower_highs = (
            (previous_highs[0] < previous_highs[1])
            & (previous_highs[1] < previous_highs[2])
            & (previous_highs[2] < previous_highs[3])
        )
        lower_closes = (
            (previous_closes[0] < previous_closes[1])
            & (previous_closes[1] < previous_closes[2])
            & (previous_closes[2] < previous_closes[3])
        )
        prior_close = valid_shift(market.close, 1, valid)
        no_gap_up = market.open <= prior_close
        crossed_keypoint = high >= previous_highs[0] * (1.0 + buffer_pct / 100.0)
        fresh_advance_peak = recent_peak > earlier_peak
        entry = (
            valid
            & peak_in_window
            & fresh_advance_peak
            & lower_highs
            & lower_closes
            & no_gap_up
            & crossed_keypoint
        )

        entry_u8 = entry.astype(np.uint8)
        return make_signal_matrix(
            market.shape,
            entry=entry_u8,
            exit=np.zeros(market.shape, dtype=np.uint8),
            score=np.zeros(market.shape, dtype=np.float32),
            entry_signal_code=np.where(entry, 0, -1).astype(np.int16),
            exit_signal_code=np.full(market.shape, -1, dtype=np.int16),
            entry_signal_ids=(C1_SIGNAL_ID,),
        )
