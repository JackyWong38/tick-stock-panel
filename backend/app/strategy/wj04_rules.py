from __future__ import annotations

import numpy as np

from app.backtest.matrix import MarketDataMatrix, make_signal_matrix, matrix_feature, valid_shift

EXECUTION_BACKEND = "matrix_native"

# True → required_fields() 追加 ext_wj* 别名（TSP 矩阵回测用）；开启前必须把列出的全部 ext 名注册为时序扩展字段，
# 否则 load_market_data_matrix_for_backtest 会显式 ValueError（见文件头 1）。实时 screener 不需要它。
ENABLE_EXT_BACKTEST = False



def _field(market: MarketDataMatrix, name: str) -> np.ndarray:
    value = market.fields.get(name)
    if value is None:
        return np.full(market.shape, np.nan, dtype=np.float32)
    return np.asarray(value, dtype=np.float32)


def _mf(market: MarketDataMatrix, name: str) -> np.ndarray:
    try:
        return np.asarray(matrix_feature(market, name), dtype=np.float32)
    except Exception:  # noqa: BLE001 — 字段不可用 → NaN → gate fail-closed
        return _field(market, name)


def _wf(market: MarketDataMatrix, name: str) -> np.ndarray:
    """hook 字段：实时矩阵读 `wjXX_*`；TSP 矩阵回测读注册为 ext_ 时序的 `ext_wjXX_*`。"""
    value = market.fields.get(name)
    if value is None:
        value = market.fields.get("ext_" + name)
    if value is None:
        return np.full(market.shape, np.nan, dtype=np.float32)
    return np.asarray(value, dtype=np.float32)


def _clip01(x: np.ndarray) -> np.ndarray:
    return np.clip(x, 0.0, 1.0)


def _row_percentile(x: np.ndarray) -> np.ndarray:
    """按行求截面百分位（0..1）。NaN 不参与排名，返回 NaN；平值用稳定排序（按列序）。"""
    finite = np.isfinite(x)
    n = finite.sum(axis=1, keepdims=True).astype(np.float32)
    filled = np.where(finite, x, np.inf)
    order = np.argsort(filled, axis=1, kind="stable")
    ranks = np.empty_like(order)
    rows = np.arange(x.shape[0])[:, None]
    ranks[rows, order] = np.arange(x.shape[1])[None, :]
    pct = ranks.astype(np.float32) / np.maximum(n - 1.0, 1.0)
    pct = np.where(finite, pct, np.nan)
    return np.clip(pct, 0.0, 1.0)


class WJ04FoldReversal:
    def required_fields(self) -> frozenset[str]:
        """物理列 + hook 字段（含 ext_ 别名）。change_pct/prev_close/momentum_5d/limit_up_count_* 为计算字段。"""
        hook = (
            "wj04_data_ready", "wj04_touched_limit_up", "wj04_reverse_count_60d",
            "wj24_listed_days", "wj24_max_board_60d", "wj24_hot_rank", "wj24_lhb_light",
        )
        fields = {
            "raw_close", "raw_high", "raw_low",
            "amount", "turnover_rate", "consecutive_limit_ups",
            *hook,
        }
        if ENABLE_EXT_BACKTEST:
            fields |= {"ext_" + name for name in hook}
        return frozenset(fields)

    def required_warmup_bars(self, params: dict) -> int:
        del params
        return 60   # limit_up_count_20d / 60d 是满窗 rolling sum

    def compute_signals(self, market: MarketDataMatrix, params: dict):
        del params
        open_ = np.asarray(market.open, dtype=np.float32)
        high = np.asarray(market.high, dtype=np.float32)
        low = np.asarray(market.low, dtype=np.float32)
        close = np.asarray(market.close, dtype=np.float32)
        raw_close = _field(market, "raw_close")
        raw_high = _field(market, "raw_high")
        raw_low = _field(market, "raw_low")

        amount = _field(market, "amount")
        turnover = _field(market, "turnover_rate")      # 百分数（37.00 = 37.00%）
        consec = _field(market, "consecutive_limit_ups")
        change_pct = _mf(market, "change_pct")
        prev_close = _mf(market, "prev_close")
        momentum_5d = _mf(market, "momentum_5d")
        lu_count_20d = _mf(market, "limit_up_count_20d")
        lu_count_60d = _mf(market, "limit_up_count_60d")

        data_ready_raw = _wf(market, "wj04_data_ready")
        touched_raw = _wf(market, "wj04_touched_limit_up")
        reverse_raw = _wf(market, "wj04_reverse_count_60d")
        listed_days = _wf(market, "wj24_listed_days")
        max_board_60d = _wf(market, "wj24_max_board_60d")
        hot_rank = _wf(market, "wj24_hot_rank")           # 可选，NaN → 用 amount 百分位代理
        lhb_light = _wf(market, "wj24_lhb_light")         # 可选，NaN → 50 中性

        data_ready = data_ready_raw > 0.5
        touched = touched_raw > 0.5

        # ---------------- 有效性 & 硬闸门 ----------------
        valid = (
            np.isfinite(close) & np.isfinite(high) & np.isfinite(low) & np.isfinite(open_)
            & np.isfinite(raw_close) & np.isfinite(raw_high) & np.isfinite(raw_low)
            & (close > 0) & (high > 0) & (low > 0) & (raw_close > 0) & (high >= low)
        )
        prev_ok = np.isfinite(prev_close) & (prev_close > 0)
        prev_consec = valid_shift(consec, 1, valid)       # T−1 日的 consecutive_limit_ups
        upper_shadow = np.where(
            prev_ok, (high - close) / np.where(prev_ok, prev_close, 1.0), np.nan
        )                                                   # 荣联：(11.09−10.41)/10.08 = 0.0675

        listed_gate = np.isfinite(listed_days) & (listed_days >= 60)
        prior_strength = (prev_consec >= 1) | (lu_count_20d >= 2)
        fold_shape = (
            (touched | (np.isfinite(upper_shadow) & (upper_shadow >= 0.05)))
            & np.isfinite(upper_shadow) & (upper_shadow >= 0.04)
            & (close < open_)
        )
        turnover_gate = np.isfinite(turnover) & (turnover >= 20.0) & (turnover <= 70.0)
        amount_gate = np.isfinite(amount) & (amount >= 1e9)
        not_one_word = np.isfinite(raw_high) & np.isfinite(raw_low) & (raw_high > raw_low)
        band_gate = np.isfinite(change_pct) & (change_pct >= -0.05) & (change_pct <= 0.09)
        trend_ok = np.isfinite(momentum_5d) & (momentum_5d <= 0.60)
        character = (reverse_raw >= 1) | (lu_count_60d >= 3)

        # fail-closed：任一必需输入 NaN → 不入池
        required_finite = (
            prev_ok & np.isfinite(prev_consec) & np.isfinite(change_pct) & np.isfinite(momentum_5d)
            & np.isfinite(lu_count_20d) & np.isfinite(lu_count_60d) & np.isfinite(max_board_60d)
            & np.isfinite(listed_days) & np.isfinite(touched_raw) & np.isfinite(reverse_raw)
            & np.isfinite(data_ready_raw) & np.isfinite(amount) & np.isfinite(turnover)
        )
        base_gate = (
            valid & required_finite & data_ready & listed_gate & prior_strength & fold_shape
            & turnover_gate & amount_gate & not_one_word & band_gate & trend_ok & character
        )

        # ---------------- 子分（与 wj04_score_reference 对齐） ----------------
        amount_safe = np.nan_to_num(amount, nan=0.0)
        turnover_safe = np.nan_to_num(turnover, nan=0.0)
        touched_pts = np.where(touched, 100.0, 40.0)
        shadow_pts = _clip01(np.nan_to_num(upper_shadow, nan=0.0) / 0.06) * 100.0
        yin_pts = np.where(close < open_, 100.0, 40.0)
        turnover_pts = _clip01(turnover_safe / 40.0) * 100.0
        amount_pts = _clip01(amount_safe / 20e8) * 100.0
        fold_v = 0.25 * touched_pts + 0.20 * shadow_pts + 0.15 * yin_pts + 0.20 * turnover_pts + 0.20 * amount_pts

        amount_pct = _row_percentile(amount)
        hot_bands = np.select([hot_rank <= 10, hot_rank <= 20, hot_rank <= 30], [100.0, 80.0, 60.0], default=40.0)
        attention_v = np.where(
            np.isfinite(hot_rank), hot_bands, np.where(np.isfinite(amount_pct), 100.0 * amount_pct, 50.0)
        )

        rev_pts = np.select([reverse_raw >= 3, reverse_raw >= 2, reverse_raw >= 1], [100.0, 85.0, 65.0], default=20.0)
        mem_pts = _clip01(lu_count_60d / 5.0) * 100.0
        reverse_v = 0.6 * rev_pts + 0.4 * mem_pts

        lhb_v = np.where(np.isfinite(lhb_light), lhb_light, 50.0)

        prev_pts = np.select(
            [prev_consec >= 4, prev_consec >= 3, prev_consec >= 2, prev_consec >= 1],
            [100.0, 85.0, 70.0, 50.0],
            default=30.0,
        )
        height_pts = _clip01(max_board_60d / 4.0) * 100.0
        prior_v = 0.6 * prev_pts + 0.4 * height_pts

        score_raw = (
            0.35 * fold_v + 0.20 * attention_v + 0.20 * reverse_v + 0.15 * lhb_v + 0.10 * prior_v
        ).astype(np.float32)
        entry = base_gate & np.isfinite(score_raw) & (score_raw >= 55.0)

        # Research-only screener: no fabricated exit lifecycle.
        exit_ = np.zeros(market.shape, dtype=np.uint8)

        score = np.where(entry, np.nan_to_num(score_raw, nan=0.0), 0.0).astype(np.float32)

        return make_signal_matrix(
            market.shape,
            entry=entry.astype(np.uint8),
            exit=exit_.astype(np.uint8),
            score=score,
            entry_signal_code=np.where(entry, 0, -1).astype(np.int16),
            exit_signal_code=np.where(exit_, 0, -1).astype(np.int16),
            entry_signal_ids=("signal_wj04_fold_reversal",),
            exit_signal_ids=(),
        )


MATRIX_STRATEGY = WJ04FoldReversal()
