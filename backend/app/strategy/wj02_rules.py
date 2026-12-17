from __future__ import annotations

import numpy as np

from app.backtest.matrix import MarketDataMatrix, make_signal_matrix, matrix_feature

EXECUTION_BACKEND = "matrix_native"

# True → required_fields() 追加 ext_wj* 别名（TSP 矩阵回测用）；开启前必须把列出的全部 ext 名注册为时序扩展字段，
# 否则 load_market_data_matrix_for_backtest 会显式 ValueError（见文件头 3）。实时 screener 不需要它。
ENABLE_EXT_BACKTEST = False



def _field(market: MarketDataMatrix, name: str) -> np.ndarray:
    value = market.fields.get(name)
    if value is None:
        return np.full(market.shape, np.nan, dtype=np.float32)
    return np.asarray(value, dtype=np.float32)


def _mf(market: MarketDataMatrix, name: str) -> np.ndarray:
    """矩阵计算字段（change_pct / prev_close / momentum_5d / limit_up_count_60d ...）。"""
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


class WJ02PanicReversal:
    def required_fields(self) -> frozenset[str]:
        """物理列 + hook 字段（ENABLE_EXT_BACKTEST=True 时追加 ext_wj* 别名，供 TSP 矩阵回测注入 ext 时序）。

        `change_pct` / `prev_close` / `momentum_5d` / `limit_up_count_60d` 是 matrix_feature 计算字段，
        不在此列出（TSP enriched 存储列里没有 change_pct）。所有 wj* 必须是数值类型。
        """
        hook = (
            "wj02_data_ready", "wj02_limit_touch", "wj02_close_at_limit_down", "wj02_panic_event",
            "wj02_was_theme_leader_20d", "wj02_amount_top10_days_20d",
            "wj24_listed_days", "wj24_max_board_60d",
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
        return 60   # limit_up_count_60d 是满窗 rolling sum

    def compute_signals(self, market: MarketDataMatrix, params: dict):
        del params
        # ---------------- 价格：信号用复权价；raw_* 只用于一字判断 ----------------
        open_ = np.asarray(market.open, dtype=np.float32)
        high = np.asarray(market.high, dtype=np.float32)
        low = np.asarray(market.low, dtype=np.float32)
        close = np.asarray(market.close, dtype=np.float32)
        raw_close = _field(market, "raw_close")
        raw_high = _field(market, "raw_high")
        raw_low = _field(market, "raw_low")

        amount = _field(market, "amount")
        turnover = _field(market, "turnover_rate")      # 百分数（50.92 = 50.92%）
        change_pct = _mf(market, "change_pct")           # 复权 close 的 1 日收益（小数）
        prev_close = _mf(market, "prev_close")
        momentum_5d = _mf(market, "momentum_5d")
        lu_count_60d = _mf(market, "limit_up_count_60d")

        # ---------------- hook 字段 ----------------
        data_ready_raw = _wf(market, "wj02_data_ready")
        limit_touch_raw = _wf(market, "wj02_limit_touch")
        close_at_ld_raw = _wf(market, "wj02_close_at_limit_down")
        panic_event_raw = _wf(market, "wj02_panic_event")
        was_leader_raw = _wf(market, "wj02_was_theme_leader_20d")
        top10_days = _wf(market, "wj02_amount_top10_days_20d")
        listed_days = _wf(market, "wj24_listed_days")
        max_board_60d = _wf(market, "wj24_max_board_60d")

        data_ready = data_ready_raw > 0.5
        limit_touch = limit_touch_raw > 0.5
        close_at_ld = close_at_ld_raw > 0.5
        panic_event = panic_event_raw > 0.5
        was_leader = was_leader_raw > 0.5

        # ---------------- 有效性 & 硬闸门 ----------------
        valid = (
            np.isfinite(close) & np.isfinite(high) & np.isfinite(low) & np.isfinite(open_)
            & np.isfinite(raw_close) & np.isfinite(raw_high) & np.isfinite(raw_low)
            & (close > 0) & (high > 0) & (low > 0) & (raw_close > 0) & (high >= low)
        )
        prev_ok = np.isfinite(prev_close) & (prev_close > 0)
        recovery_pos = (close - low) / np.maximum(high - low, 1e-9)   # (3.28−3.08)/(3.67−3.08)=0.339
        lower_shadow = np.where(prev_ok, (close - low) / np.where(prev_ok, prev_close, 1.0), np.nan)

        listed_gate = np.isfinite(listed_days) & (listed_days >= 60)
        prior_core = (max_board_60d >= 2) | (lu_count_60d >= 3) | was_leader | (top10_days >= 3)
        recovery_gate = np.isfinite(recovery_pos) & (recovery_pos >= 0.25)
        amount_gate = np.isfinite(amount) & (amount >= 1e9)
        turnover_gate = np.isfinite(turnover) & (turnover >= 10.0) & (turnover <= 80.0)
        not_one_word = np.isfinite(raw_high) & np.isfinite(raw_low) & (raw_high > raw_low)
        calm_close = np.isfinite(change_pct) & (change_pct <= 0.05)
        trend_ok = np.isfinite(momentum_5d) & (momentum_5d <= 0.30)

        # fail-closed：任一必需输入 NaN → 不入池（与 reference None→None 一致；含反向闸门 close_at_ld）
        required_finite = (
            prev_ok & np.isfinite(change_pct) & np.isfinite(momentum_5d) & np.isfinite(lu_count_60d)
            & np.isfinite(max_board_60d) & np.isfinite(top10_days) & np.isfinite(was_leader_raw)
            & np.isfinite(listed_days) & np.isfinite(limit_touch_raw) & np.isfinite(close_at_ld_raw)
            & np.isfinite(panic_event_raw) & np.isfinite(amount) & np.isfinite(turnover)
        )
        base_gate = (
            valid & data_ready & required_finite & panic_event & (~close_at_ld) & recovery_gate
            & listed_gate & prior_core & amount_gate & turnover_gate & not_one_word
            & calm_close & trend_ok
        )

        # ---------------- 子分（与 wj02_score_reference 对齐） ----------------
        board_mem = np.select(
            [max_board_60d >= 4, max_board_60d >= 3, max_board_60d >= 2, max_board_60d >= 1],
            [100.0, 85.0, 70.0, 45.0],
            default=20.0,
        )
        limit_mem = _clip01(lu_count_60d / 5.0) * 100.0
        core_bonus = np.where(was_leader, 100.0, _clip01(top10_days / 3.0) * 100.0)
        leader_memory = 0.45 * board_mem + 0.35 * limit_mem + 0.20 * core_bonus

        recovery_pts = np.select(
            [recovery_pos >= 0.50, recovery_pos >= 0.35, recovery_pos >= 0.25], [100.0, 80.0, 60.0], default=30.0
        )
        lift_pts = np.select(
            [limit_touch & (close > low), close > low], [100.0, 60.0], default=0.0
        )
        shadow_pts = _clip01(lower_shadow / 0.05) * 100.0
        reversal_quality = 0.45 * recovery_pts + 0.35 * lift_pts + 0.20 * shadow_pts

        panic_intensity = np.select(
            [limit_touch, change_pct <= -0.09, change_pct <= -0.07, change_pct <= -0.05],
            [100.0, 85.0, 70.0, 50.0],
            default=30.0,
        )

        amount_safe = np.nan_to_num(amount, nan=0.0)
        turnover_safe = np.nan_to_num(turnover, nan=0.0)
        amount_pts = np.select(
            [amount_safe >= 50e8, amount_safe >= 30e8, amount_safe >= 20e8, amount_safe >= 10e8, amount_safe >= 5e8],
            [100.0, 85.0, 70.0, 50.0, 30.0],
            default=10.0,
        )
        turnover_pts = np.select(
            [
                (turnover_safe >= 15.0) & (turnover_safe <= 60.0),
                ((turnover_safe >= 10.0) & (turnover_safe < 15.0)) | ((turnover_safe > 60.0) & (turnover_safe <= 70.0)),
                ((turnover_safe >= 5.0) & (turnover_safe < 10.0)) | ((turnover_safe > 70.0) & (turnover_safe <= 80.0)),
            ],
            [100.0, 80.0, 60.0],
            default=30.0,
        )
        liquidity = 0.6 * amount_pts + 0.4 * turnover_pts

        score_raw = (
            0.35 * leader_memory + 0.35 * reversal_quality + 0.15 * panic_intensity + 0.15 * liquidity
        ).astype(np.float32)
        entry = base_gate & np.isfinite(score_raw) & (score_raw >= 55.0)

        # Research-only screener: no fabricated T+2 exit lifecycle.
        exit_ = np.zeros(market.shape, dtype=np.uint8)

        score = np.where(entry, np.nan_to_num(score_raw, nan=0.0), 0.0).astype(np.float32)

        return make_signal_matrix(
            market.shape,
            entry=entry.astype(np.uint8),
            exit=exit_.astype(np.uint8),
            score=score,
            entry_signal_code=np.where(entry, 0, -1).astype(np.int16),
            exit_signal_code=np.where(exit_, 0, -1).astype(np.int16),
            entry_signal_ids=("signal_wj02_panic_reversal",),
            exit_signal_ids=(),
        )


MATRIX_STRATEGY = WJ02PanicReversal()
