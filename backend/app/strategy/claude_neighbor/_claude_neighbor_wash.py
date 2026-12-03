"""Portable matrix-native helpers for the neighbor washout strategy family.

All signals use daily OHLCV and only current/past bars. Numeric cutoffs below
are implementation assumptions where the source describes a shape
qualitatively. Intraday wash uses a daily-bar proxy for next-session reclaim;
same-session intraday sequencing requires minute data and is not inferred.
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
    valid_rolling_sum,
    valid_shift,
)

WASH_VARIANTS = {
    "intraday": {
        "name": "日内洗盘·次日反包观察",
        "description": (
            "用日线观察放量大振幅阴线后的次日反包，要求日均成交至少2亿元且两根K线最低价均守住MA5；"
            "不能识别同一交易日的分钟内先跌后拉顺序。"
        ),
        "entry_signal": "signal_claude_wash_intraday_reclaim",
        "exit_signal": "signal_claude_wash_intraday_ma5_fail",
        "stop_loss": -0.07,
        "max_hold_days": 3,
    },
    "structure": {
        "name": "技术结构洗盘·箱体突破",
        "description": (
            "观察低位收敛横盘、阴少阳多及回调缩量，收盘放量突破近7日箱体；"
            "30%位置以近60日低点作为成本区代理。"
        ),
        "entry_signal": "signal_claude_wash_structure_breakout",
        "exit_signal": "signal_claude_wash_structure_floor_break",
        "stop_loss": -0.07,
        "max_hold_days": 10,
    },
    "second_wave": {
        "name": "二浪洗盘·箱体启动",
        "description": (
            "观察至少30%一浪后的约二分之一回撤、缩量箱体及收盘向上突破；"
            "一浪起点以回看低点代理，信号不代表成交。"
        ),
        "entry_signal": "signal_claude_wash_second_wave_breakout",
        "exit_signal": "signal_claude_wash_second_wave_retrace_fail",
        "stop_loss": -0.07,
        "max_hold_days": 10,
    },
    "air_pocket": {
        "name": "空中加油·七日平台突破",
        "description": (
            "观察相对近60日低点上涨至少50%后的7日强势收敛平台，阳线较多且缩量，"
            "平台上沿收盘突破时给出信号。"
        ),
        "entry_signal": "signal_claude_wash_air_pocket_breakout",
        "exit_signal": "signal_claude_wash_air_pocket_floor_break",
        "stop_loss": -0.07,
        "max_hold_days": 8,
    },
    "golden_pit": {
        "name": "黄金坑·坑底大阳观察",
        "description": (
            "观察此前上涨后回撤10%至20%、未跌破近60日低点代理的坑底放量阳线；"
            "主要成本、连续吃货及任务时限无法由日线矩阵精确确认。"
        ),
        "entry_signal": "signal_claude_wash_golden_pit_reclaim",
        "exit_signal": "signal_claude_wash_golden_pit_floor_break",
        "stop_loss": -0.07,
        "max_hold_days": 5,
    },
}


class NeighborWashMatrixStrategy:
    """Compute one washout candidate and its source-structure invalidation."""

    def __init__(self, variant: str) -> None:
        if variant not in WASH_VARIANTS:
            raise ValueError(f"unknown neighbor wash variant: {variant}")
        self.variant = variant
        self._meta = WASH_VARIANTS[variant]

    def required_fields(self) -> frozenset[str]:
        return frozenset({"amount"}) if self.variant == "intraday" else frozenset()

    def required_warmup_bars(self, params: dict) -> int:
        del params
        return 65

    def compute_signals(self, market: MarketDataMatrix, params: dict) -> SignalMatrix:
        del params
        entry = np.zeros(market.shape, dtype=bool)
        exit_ = np.zeros(market.shape, dtype=bool)

        valid = (
            np.isfinite(market.open)
            & np.isfinite(market.high)
            & np.isfinite(market.low)
            & np.isfinite(market.close)
            & np.isfinite(market.volume)
            & (market.open > 0)
            & (market.high > 0)
            & (market.low > 0)
            & (market.close > 0)
            & (market.volume > 0)
        )
        open_ = market.open
        high = market.high
        low = market.low
        close = market.close
        volume = market.volume
        ma5 = matrix_feature(market, "ma5")

        def shift(values: np.ndarray, bars: int = 1) -> np.ndarray:
            return valid_shift(
                np.asarray(values, dtype=np.float32),
                bars,
                valid,
                bar_index=market.valid_bars,
            )

        def roll_min(values: np.ndarray, bars: int) -> np.ndarray:
            values = np.asarray(values, dtype=np.float32)
            return valid_rolling_min(
                values,
                valid & np.isfinite(values),
                bars,
                bar_index=market.valid_bars,
            )

        def roll_max(values: np.ndarray, bars: int) -> np.ndarray:
            values = np.asarray(values, dtype=np.float32)
            return valid_rolling_max(
                values,
                valid & np.isfinite(values),
                bars,
                bar_index=market.valid_bars,
            )

        def roll_mean(values: np.ndarray, bars: int) -> np.ndarray:
            values = np.asarray(values, dtype=np.float32)
            return valid_rolling_mean(
                values,
                valid & np.isfinite(values),
                bars,
                bar_index=market.valid_bars,
            )

        def roll_sum(values: np.ndarray, bars: int) -> np.ndarray:
            values = np.asarray(values, dtype=np.float32)
            return valid_rolling_sum(
                values,
                valid & np.isfinite(values),
                bars,
                bar_index=market.valid_bars,
            )

        def ratio(numerator: np.ndarray, denominator: np.ndarray) -> np.ndarray:
            out = np.full(market.shape, np.nan, dtype=np.float32)
            np.divide(
                numerator,
                denominator,
                out=out,
                where=np.isfinite(numerator) & np.isfinite(denominator) & (denominator > 0),
            )
            return out

        def ready(*values: np.ndarray) -> np.ndarray:
            result = valid.copy()
            for value in values:
                result &= np.isfinite(value)
            return result

        prior_close = shift(close)
        prior_open = shift(open_)
        prior_high7 = roll_max(shift(high), 7)
        prior_low7 = roll_min(shift(low), 7)
        prior_volume7 = roll_mean(shift(volume), 7)
        prior_volume10 = roll_mean(shift(volume), 10)
        prior_volume20 = roll_mean(shift(volume), 20)
        prior_floor60 = roll_min(shift(low), 60)
        prior_bull_volume20 = roll_max(shift(np.where(close > open_, volume, 0)), 20)

        if self.variant == "intraday":
            # Operational proxy: >=8% daily range and >=1.5x prior 20-bar
            # volume on a red bar; next daily close reclaims its open.
            amplitude = ratio(high - low, prior_close)
            prior_volume20 = roll_mean(shift(volume), 20)
            amount = market.fields.get("amount")
            liquid = (
                roll_mean(shift(amount), 20) >= 2e8
                if amount is not None
                else np.zeros(market.shape, dtype=bool)
            )
            shock = (
                valid
                & np.isfinite(ma5)
                & np.isfinite(amplitude)
                & np.isfinite(prior_volume20)
                & (close < open_)
                & (amplitude >= 0.08)
                & (volume >= prior_volume20 * 1.5)
                & liquid
                & (low >= ma5)
            )
            previous_shock = shift(shock.astype(np.float32)) >= 0.5
            entry = (
                valid
                & previous_shock
                & np.isfinite(prior_open)
                & np.isfinite(ma5)
                & (close > open_)
                & (close > prior_open)
                & (low >= ma5)
            )
            exit_ = valid & np.isfinite(ma5) & (close < ma5)

        elif self.variant == "structure":
            box_width = ratio(prior_high7 - prior_low7, prior_low7)
            base_gain = ratio(prior_high7 - prior_floor60, prior_floor60)
            prior_green = roll_sum(shift((close > open_).astype(np.float32)), 7)
            dryup = (prior_volume7 <= prior_volume20 * 0.8) & (
                prior_volume7 <= prior_bull_volume20 / 3.0
            )
            entry = (
                ready(
                    prior_high7,
                    prior_low7,
                    prior_volume7,
                    prior_volume20,
                    prior_bull_volume20,
                    prior_floor60,
                    box_width,
                    base_gain,
                    prior_green,
                    ma5,
                )
                & (box_width <= 0.10)
                & (base_gain >= 0.0)
                & (base_gain <= 0.30)
                & (prior_green >= 3)
                & dryup
                & (close > prior_high7)
                & (close > open_)
                & (close > ma5)
                & (volume >= prior_volume7)
            )
            exit_ = valid & np.isfinite(prior_low7) & (close < prior_low7)

        elif self.variant == "second_wave":
            # Evaluate the retracement on yesterday's close, then require
            # today's causal breakout above the preceding five-bar box.
            wave_origin = prior_floor60
            wave_peak = roll_max(shift(high), 60)
            wave_range = wave_peak - wave_origin
            prior_retracement = ratio(wave_peak - prior_close, wave_range)
            prior_high5 = roll_max(shift(high), 5)
            prior_low5 = roll_min(shift(low), 5)
            box_width = ratio(prior_high5 - prior_low5, prior_low5)
            prior_pullback_volume = roll_mean(shift(volume), 5)
            wave_bull_volume60 = roll_max(shift(np.where(close > open_, volume, 0)), 60)
            prior_green5 = roll_sum(shift((close > open_).astype(np.float32)), 5)
            prior_runup = ratio(wave_peak - wave_origin, wave_origin)
            entry = (
                ready(
                    wave_origin,
                    wave_peak,
                    prior_close,
                    wave_range,
                    prior_retracement,
                    prior_high5,
                    prior_low5,
                    box_width,
                    prior_pullback_volume,
                    wave_bull_volume60,
                    prior_green5,
                    prior_runup,
                    ma5,
                )
                & (prior_runup >= 0.30)
                & (prior_retracement >= 0.45)
                & (prior_retracement <= 0.55)
                & (prior_pullback_volume <= wave_bull_volume60 / 3.0)
                & (box_width <= 0.08)
                & (prior_green5 >= 2)
                & (prior_low5 >= wave_origin)
                & (low >= wave_origin)
                & (close > prior_high5)
                & (close > open_)
                & (close > ma5)
                & (volume >= prior_pullback_volume)
            )
            current_retracement = ratio(wave_peak - close, wave_range)
            exit_ = (
                valid
                & np.isfinite(wave_origin)
                & np.isfinite(wave_peak)
                & np.isfinite(current_retracement)
                & ((close < wave_origin) | (current_retracement > 0.55))
            )

        elif self.variant == "air_pocket":
            box_width = ratio(prior_high7 - prior_low7, prior_low7)
            prior_green7 = roll_sum(shift((close > open_).astype(np.float32)), 7)
            entry = (
                ready(
                    prior_floor60,
                    prior_high7,
                    prior_low7,
                    prior_volume7,
                    prior_volume20,
                    prior_green7,
                    box_width,
                    ma5,
                )
                & (ratio(prior_high7 - prior_floor60, prior_floor60) >= 0.50)
                & (box_width <= 0.08)
                & (prior_green7 >= 4)
                & (prior_volume7 <= prior_volume20 * 0.8)
                & (prior_low7 >= prior_floor60)
                & (low >= prior_floor60)
                & (close > prior_high7)
                & (close > open_)
                & (close > ma5)
                & (volume >= prior_volume7)
            )
            exit_ = valid & np.isfinite(prior_low7) & (close < prior_low7)

        else:  # golden_pit
            rim = roll_max(shift(high), 15)
            pit_drawdown = ratio(rim - low, rim)
            pre_rise = ratio(rim - prior_floor60, prior_floor60)
            prior_low5 = roll_min(shift(low), 5)
            body_pct = ratio(close - open_, open_)
            entry = (
                ready(
                    rim, pit_drawdown, pre_rise, prior_floor60, prior_low5, prior_volume10, body_pct
                )
                & (pre_rise >= 0.10)
                & (pit_drawdown >= 0.10)
                & (pit_drawdown <= 0.20)
                & (low >= prior_floor60)
                & (low <= prior_low5 * 1.02)
                & (body_pct >= 0.03)
                & (volume >= prior_volume10 * 1.2)
            )
            exit_ = valid & np.isfinite(prior_floor60) & (close < prior_floor60)

        entry &= valid
        exit_ &= valid
        entry_code = np.where(entry, 0, -1).astype(np.int16)
        exit_code = np.where(exit_, 0, -1).astype(np.int16)
        return make_signal_matrix(
            market.shape,
            entry=entry.astype(np.uint8),
            exit=exit_.astype(np.uint8),
            score=entry.astype(np.float32),
            entry_signal_code=entry_code,
            exit_signal_code=exit_code,
            entry_signal_ids=(self._meta["entry_signal"],),
            exit_signal_ids=(self._meta["exit_signal"],),
        )
