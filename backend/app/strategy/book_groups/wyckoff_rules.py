"""OHLCV-only rules for the Wyckoff 2.0 strategy resource group.

The book is discretionary. This module implements only observable daily-bar
setups and explicit risk hints; it does not infer volume profiles or order flow.
"""

from __future__ import annotations

import numpy as np

from app.backtest.matrix import (
    MarketDataMatrix,
    SignalMatrix,
    make_signal_matrix,
    valid_rolling_max,
    valid_rolling_mean,
    valid_rolling_min,
    valid_shift,
)

W_IDS = tuple(f"w{i:02d}" for i in range(1, 31))


class WyckoffMatrixStrategy:
    """Compute a single W-rule candidate or risk hint from causal OHLCV bars."""

    def __init__(self, variant: str):
        if variant not in W_IDS:
            raise ValueError(f"unknown Wyckoff rule: {variant}")
        self.variant = variant

    def required_fields(self) -> frozenset[str]:
        return frozenset({"open", "high", "low", "close", "volume"})

    def required_warmup_bars(self, params: dict) -> int:
        return max(
            62 if self.variant == "w13" else 22,
            min(60, int(params.get("range_days", 20))) + 2,
            min(60, int(params.get("volume_days", 20))) + 2,
        )

    def compute_signals(self, market: MarketDataMatrix, params: dict) -> SignalMatrix:
        variant = self.variant
        shape = market.shape
        open_, high, low, close, volume = (
            market.open,
            market.high,
            market.low,
            market.close,
            market.volume,
        )
        valid = (
            np.isfinite(open_)
            & np.isfinite(high)
            & np.isfinite(low)
            & np.isfinite(close)
            & np.isfinite(volume)
            & (close > 0)
            & (volume > 0)
            & (high >= low)
        )
        range_days = max(10, min(60, int(params.get("range_days", 20))))
        volume_days = max(5, min(60, int(params.get("volume_days", 20))))
        volume_multiple = max(1.0, min(4.0, float(params.get("volume_multiple", 1.5))))

        prior_highs = valid_shift(high, 1, valid)
        prior_lows = valid_shift(low, 1, valid)
        prior_closes = valid_shift(close, 1, valid)
        prior_volumes = valid_shift(volume, 1, valid)
        ceiling = valid_rolling_max(prior_highs, np.isfinite(prior_highs), range_days)
        floor = valid_rolling_min(prior_lows, np.isfinite(prior_lows), range_days)
        avg_volume = valid_rolling_mean(prior_volumes, np.isfinite(prior_volumes), volume_days)
        relative_volume = volume / np.maximum(avg_volume, 1e-8)
        candle_range = np.maximum(high - low, 1e-8)
        close_location = (close - low) / candle_range
        green = close > open_
        red = close < open_
        high_volume = relative_volume >= volume_multiple
        in_range = (ceiling > 0) & (floor > 0) & (ceiling / floor <= 1.30)
        upper_break = close > ceiling
        lower_break = close < floor
        upper_third = close_location >= 2.0 / 3.0
        lower_third = close_location <= 1.0 / 3.0
        ready = valid & np.isfinite(ceiling) & np.isfinite(floor) & np.isfinite(avg_volume)

        entry = np.zeros(shape, dtype=bool)
        exit_ = np.zeros(shape, dtype=bool)

        if variant == "w01":
            # Background observer: report loss of a previously established range.
            exit_ = in_range & lower_break
        elif variant == "w02":
            # Range boundaries are observable OHLC extremes, not profile nodes.
            exit_ = in_range & (close < floor)
        elif variant == "w03":
            # Checklist risk hint: high-volume rejection near the upper range edge.
            near_ceiling = high >= ceiling * 0.98
            exit_ = in_range & near_ceiling & red & high_volume & lower_third
        elif variant in {"w04", "w10"}:
            # A breakout followed by a close back inside is a failed-structure exit.
            prior_ceiling = valid_shift(ceiling, 1, valid)
            prior_break = valid_shift((close > ceiling).astype(float), 1, valid) == 1
            recent_break = prior_break.copy()
            for lag in (2, 3):
                recent_break |= valid_shift((close > ceiling).astype(float), lag, valid) == 1
            failed = recent_break & (high >= prior_ceiling) & (close < prior_ceiling)
            exit_ = failed & (red | lower_third)
        elif variant == "w05":
            # Sloping structures need discretionary trendline selection; flag a
            # confirmed downside break of the trailing channel as a risk hint.
            exit_ = lower_break
        elif variant == "w06":
            # OHLCV candle-body proxy for shortening pushes; not swing-wave analysis.
            bodies = np.abs(close - open_)
            b1 = valid_shift(bodies, 1, valid)
            b2 = valid_shift(bodies, 2, valid)
            b3 = valid_shift(bodies, 3, valid)
            falling_pushes = (close < prior_closes) & (prior_closes < valid_shift(close, 2, valid))
            shortening = (b1 < b2) & (b2 < b3)
            effort_no_result = high_volume & (candle_range <= valid_shift(candle_range, 1, valid))
            exit_ = falling_pushes & shortening & effort_no_result
        elif variant == "w07":
            # Spring candidate: sweep established support, reclaim it, and finish
            # with a strong high-volume SOS-like bar. All tests use completed bars.
            swept_and_reclaimed = (low < floor) & (close > floor)
            entry = in_range & swept_and_reclaimed & green & upper_third & high_volume
            exit_ = close < floor
        elif variant == "w08":
            # First low-interest retest 2-4 bars after an upside breakout.
            for age in (2, 3, 4):
                breakout_level = valid_shift(ceiling, age, valid)
                had_breakout = valid_shift((close > ceiling).astype(float), age, valid) == 1
                low_interest = volume <= avg_volume * 0.90
                retest = (low <= breakout_level * 1.02) & (low >= breakout_level * 0.97)
                entry |= had_breakout & retest & (close >= breakout_level) & green & low_interest
            exit_ = close < floor
        elif variant == "w09":
            prior_range = high - low
            average_range = valid_rolling_mean(
                valid_shift(prior_range, 1, valid),
                np.isfinite(valid_shift(prior_range, 1, valid)),
                10,
            )
            sos = (
                upper_break
                & green
                & upper_third
                & high_volume
                & (prior_range >= average_range * 1.2)
            )
            entry = sos
            exit_ = close < floor
        elif variant == "w11":
            # UT/UTAD is surfaced as a long-side exit warning; no A-share short.
            rejection = (high > ceiling) & (close < ceiling) & red & lower_third & high_volume
            exit_ = in_range & rejection
        elif variant == "w12":
            # SOW breakdown: risk/exit hint for a long book, never a short order.
            exit_ = lower_break & red & lower_third & high_volume
        elif variant == "w13":
            prior_low_60 = valid_rolling_min(prior_lows, np.isfinite(prior_lows), 60)
            elevated = prior_closes >= prior_low_60 * 1.15
            upper_wick = high - np.maximum(open_, close)
            distribution = elevated & high_volume & red & (upper_wick >= candle_range * 0.40)
            exit_ = distribution
        elif variant == "w14":
            # Daily-bar effort/result proxy: unusually high volume with little
            # progress after an advance. It is not a Weis Wave reconstruction.
            advanced = prior_closes > valid_shift(close, 5, valid)
            little_result = np.abs(close - prior_closes) / np.maximum(prior_closes, 1e-8) <= 0.005
            exit_ = advanced & (relative_volume >= volume_multiple * 1.5) & little_result
        elif variant == "w15":
            upper_rejection = (high >= ceiling * 0.98) & red & lower_third
            wide_bar = (
                candle_range
                >= valid_rolling_mean(
                    valid_shift(candle_range, 1, valid),
                    np.isfinite(valid_shift(candle_range, 1, valid)),
                    10,
                )
                * 1.5
            )
            exit_ = in_range & upper_rejection & high_volume & wide_bar
        elif variant == "w16":
            # Cause gate proxy: a compressed 20-session OHLC range precedes a
            # high-volume accepted breakout; the range is not projected forward.
            compressed = (ceiling / np.maximum(floor, 1e-8)) <= 1.20
            entry = compressed & upper_break & green & upper_third & high_volume
            exit_ = close < floor
        elif variant in {"w17", "w18", "w19", "w21", "w22", "w23", "w24", "w25", "w29"}:
            # Required profile bins / bid-ask aggressor trades are not in OHLCV.
            pass
        elif variant == "w20":
            # Daily OHLCV value-center proxy, not VPOC/VAH/VAL. Reversal of the
            # proxy after an advance warns against adding to a long position.
            typical = (high + low + close) / 3.0
            weighted_price = typical * volume
            sum_weighted = valid_rolling_mean(weighted_price, valid, 5)
            sum_volume = valid_rolling_mean(volume, valid, 5)
            proxy = sum_weighted / np.maximum(sum_volume, 1e-8)
            prior_proxy = valid_shift(proxy, 1, valid)
            prior_proxy2 = valid_shift(proxy, 2, valid)
            had_up_migration = (prior_proxy > valid_shift(proxy, 3, valid)) & (
                prior_proxy2 > valid_shift(proxy, 4, valid)
            )
            exit_ = had_up_migration & (proxy < prior_proxy) & (close < proxy)
        elif variant == "w26":
            # 20-day OHLCV weighted-typical-price proxy for anchored VWAP.
            # Daily bars cannot provide a true session/week/month VWAP.
            weighted_price = ((high + low + close) / 3.0) * volume
            numerator = valid_rolling_mean(weighted_price, valid, range_days)
            denominator = valid_rolling_mean(volume, valid, range_days)
            proxy_vwap = numerator / np.maximum(denominator, 1e-8)
            prior_proxy_vwap = valid_shift(proxy_vwap, 1, valid)
            established_above = valid_shift(close > proxy_vwap, 1, valid) == 1
            exit_ = established_above & (close < proxy_vwap) & (close < prior_proxy_vwap)
        elif variant == "w27":
            # Automated data cannot answer What/Where/Scenario/Trigger; only flag
            # an objective invalidation of the recent support area.
            exit_ = lower_break
        elif variant == "w28":
            # Structural stop warning: close below the prior 10-session low.
            stop_floor = valid_rolling_min(prior_lows, np.isfinite(prior_lows), 10)
            exit_ = close < stop_floor
        elif variant == "w30":
            # Non-chasing breakout candidate with a modest, configurable gap cap.
            prior_close = np.maximum(prior_closes, 1e-8)
            gap_pct = open_ / prior_close - 1.0
            max_gap = max(0.0, min(0.10, float(params.get("no_chase_gap_pct", 0.02))))
            entry = upper_break & green & upper_third & high_volume & (gap_pct <= max_gap)
            exit_ = close < floor

        entry &= ready
        exit_ &= ready
        entry_signal_ids = (
            (f"signal_book_wyckoff_{variant}_entry",)
            if variant in {"w07", "w08", "w09", "w16", "w30"}
            else ()
        )
        exit_signal_ids = (
            (f"signal_book_wyckoff_{variant}_exit",)
            if variant
            in {
                "w01",
                "w02",
                "w03",
                "w04",
                "w05",
                "w06",
                "w07",
                "w08",
                "w09",
                "w10",
                "w11",
                "w12",
                "w13",
                "w14",
                "w15",
                "w16",
                "w20",
                "w26",
                "w27",
                "w28",
                "w30",
            }
            else ()
        )
        return make_signal_matrix(
            shape,
            entry=entry.astype(np.uint8),
            exit=exit_.astype(np.uint8),
            entry_signal_code=np.where(entry, 0, -1).astype(np.int16),
            exit_signal_code=np.where(exit_, 0, -1).astype(np.int16),
            entry_signal_ids=entry_signal_ids,
            exit_signal_ids=exit_signal_ids,
        )
