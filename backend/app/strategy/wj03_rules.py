"""WJ03, the 乌江望月 recent-listing research screen."""
from __future__ import annotations

import numpy as np

from app.backtest.matrix import make_signal_matrix, matrix_feature


class WJ03IpoEffect:
    def required_fields(self) -> frozenset[str]:
        return frozenset({
            "raw_high", "raw_low", "amount", "turnover_rate",
            "wj03_data_ready", "wj03_listed_days", "wj03_tech_grade", "wj03_float_cap",
            "wj03_ipo_heat_score", "wj03_ipo_heat_ok", "wj03_high_close_since_listing",
        })

    def required_warmup_bars(self, params: dict) -> int:
        del params
        return 120

    def compute_signals(self, market, params: dict):
        del params

        def field(name):
            value = market.fields.get(name)
            return np.asarray(value) if value is not None else np.full(market.shape, np.nan)

        age = field("wj03_listed_days")
        grade = field("wj03_tech_grade")
        cap = field("wj03_float_cap")
        heat = field("wj03_ipo_heat_score")
        listing_high = field("wj03_high_close_since_listing")
        amount = field("amount")
        turnover = field("turnover_rate")
        raw_high = field("raw_high")
        raw_low = field("raw_low")
        close = market.close
        change = matrix_feature(market, "change_pct")
        eligible = (
            (field("wj03_data_ready") == 1) & (age >= 6) & (age <= 60) & (grade >= 1)
            & (cap >= 1e9) & (field("wj03_ipo_heat_ok") == 1) & (heat >= 50)
            & (amount >= 8e8) & (turnover >= 10) & (turnover <= 70)
            & (raw_low > 0) & np.isfinite(raw_high) & (raw_high > raw_low)
            & (change >= 0.04) & (listing_high > 0) & (close >= listing_high * 0.99)
            & (close > market.open)
        )
        change_points = np.select(
            [change >= 0.095, change >= 0.06, change >= 0.04], [100.0, 85.0, 70.0], default=40.0,
        )
        high_points = np.select(
            [close >= listing_high * 0.999, close >= listing_high * 0.97], [100.0, 75.0], default=50.0,
        )
        strength = 0.6 * change_points + 0.4 * high_points
        tech = np.where(grade >= 2, 100.0, 80.0)
        amount_points = np.select(
            [amount >= 3e9, amount >= 1.5e9, amount >= 8e8, amount >= 5e8],
            [100.0, 85.0, 70.0, 50.0], default=30.0,
        )
        turnover_points = np.select(
            [
                (turnover >= 15) & (turnover <= 50),
                ((turnover >= 10) & (turnover < 15)) | ((turnover > 50) & (turnover <= 65)),
                ((turnover >= 5) & (turnover < 10)) | ((turnover > 65) & (turnover <= 70)),
            ],
            [100.0, 80.0, 60.0], default=30.0,
        )
        liquidity = 0.6 * amount_points + 0.4 * turnover_points
        score = 0.30 * heat + 0.25 * tech + 0.25 * strength + 0.20 * liquidity
        entry = eligible & np.isfinite(score) & (score >= 55.0)
        return make_signal_matrix(
            market.shape, entry=entry.astype(np.uint8),
            score=np.where(entry, score, 0.0).astype(np.float32),
        )
