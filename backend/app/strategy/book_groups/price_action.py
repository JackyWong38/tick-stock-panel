"""Strategy-group six resources: daily price-action candidates for A shares.

The returned files are self-contained custom-strategy resources.  Their daily
signals are end-of-day observations; they do not claim intraday execution or
replace event, permissions, and exchange-limit checks that are absent from the
daily history input.
"""
from __future__ import annotations

from pprint import pformat

GROUP_NAME = "价格行为选股体系"


_RULES_SOURCE = r'''"""Shared rules for the price-action strategy group."""
import polars as pl


_REQUIRED = {"symbol", "date", "open", "high", "low", "close", "volume", "amount"}


def _rolling(column, size, operation="mean", offset=0):
    if operation == "max":
        expr = pl.col(column).rolling_max(window_size=size, min_samples=size)
    elif operation == "min":
        expr = pl.col(column).rolling_min(window_size=size, min_samples=size)
    else:
        expr = pl.col(column).rolling_mean(window_size=size, min_samples=size)
    if offset:
        expr = expr.shift(offset)
    return expr.over("symbol")


def _false_if_null(expr):
    return expr.fill_null(False)


def _empty(frame):
    return frame.head(0)


def _limit_columns(frame):
    return {"raw_open", "raw_high", "raw_low", "raw_close", "limit_up_price", "limit_down_price"}.issubset(frame.columns)


def _make_features(frame, params):
    frame = frame.sort(["symbol", "date"])
    box_days = max(20, int(params.get("box_days", 20)))
    data = frame.with_columns([
        _rolling("close", 20).alias("_pa_ma20"),
        _rolling("close", 60).alias("_pa_ma60"),
        _rolling("close", 120).alias("_pa_ma120"),
        _rolling("close", 60, "max").alias("_pa_close_high60"),
        _rolling("close", 60, "min").alias("_pa_close_low60"),
        _rolling("high", 60, "max").alias("_pa_high60"),
        _rolling("high", 20, "max").alias("_pa_high20"),
        _rolling("low", 20, "min").alias("_pa_low20"),
        _rolling("low", 20, "min", 1).alias("_pa_low20_prior"),
        _rolling("volume", 20).alias("_pa_vol20"),
        _rolling("volume", 20, offset=1).alias("_pa_vol20_prior"),
        _rolling("amount", 20).alias("_pa_amount20"),
        _rolling("high", box_days, "max", 1).alias("_pa_box_high"),
        _rolling("low", box_days, "min", 1).alias("_pa_box_low"),
        pl.col("close").shift(1).over("symbol").alias("_pa_prev_close"),
        pl.col("open").shift(1).over("symbol").alias("_pa_prev_open"),
        pl.col("high").shift(1).over("symbol").alias("_pa_prev_high"),
        pl.col("low").shift(1).over("symbol").alias("_pa_prev_low"),
        pl.col("volume").shift(1).over("symbol").alias("_pa_prev_volume"),
        pl.col("close").shift(5).over("symbol").alias("_pa_close_5"),
        pl.col("close").shift(60).over("symbol").alias("_pa_close_60"),
        pl.col("close").rolling_std(window_size=20, min_samples=20, ddof=0).over("symbol").alias("_pa_sd20"),
        _rolling("close", 20).alias("_pa_bb_mid"),
        pl.col("close").cum_count().over("symbol").alias("_pa_bars"),
    ])
    data = data.with_columns([
        ((pl.col("_pa_high20") - pl.col("_pa_low20")) / pl.col("_pa_low20")).alias("_pa_amp20"),
        ((pl.col("_pa_box_high") - pl.col("_pa_box_low")) / ((pl.col("_pa_box_high") + pl.col("_pa_box_low")) / 2.0)).alias("_pa_box_width"),
        (pl.col("_pa_bb_mid") + 2.0 * pl.col("_pa_sd20")).alias("_pa_bb_up"),
        (pl.col("_pa_bb_mid") - 2.0 * pl.col("_pa_sd20")).alias("_pa_bb_low"),
        pl.col("_pa_ma60").shift(5).over("symbol").alias("_pa_ma60_5"),
        pl.col("_pa_close_low60").shift(0).over("symbol").alias("_pa_swing_low"),
        pl.col("_pa_close_high60").shift(0).over("symbol").alias("_pa_swing_high"),
        _rolling("low", 10, "min").alias("_pa_swing_low_a"),
        _rolling("low", 10, "min", 10).alias("_pa_swing_low_b"),
        _rolling("low", 10, "min", 20).alias("_pa_swing_low_c"),
    ])
    data = data.with_columns([
        (
            (pl.col("close") > pl.col("_pa_ma20"))
            & (pl.col("_pa_ma20") > pl.col("_pa_ma60"))
            & (pl.col("_pa_ma60") > pl.col("_pa_ma120"))
            & (pl.col("_pa_ma60") > pl.col("_pa_ma60_5"))
            & (pl.col("close") / pl.col("_pa_high60") >= 0.90)
            & (pl.col("close") / pl.col("_pa_close_low60") <= 1.35)
            & (pl.col("_pa_amp20") < 0.25)
            & (pl.col("_pa_bars") >= 120)
        ).alias("_pa_s1"),
        (
            (pl.col("close") >= pl.col("_pa_box_high") * (1.0 + float(params.get("breakout_min_ratio", 0.01))))
            & (pl.col("close") <= pl.col("_pa_box_high") * (1.0 + float(params.get("breakout_max_ratio", 0.02))))
            & (pl.col("_pa_box_width") <= (
                pl.when(pl.col("symbol").str.starts_with("30") | pl.col("symbol").str.starts_with("68") | pl.col("symbol").str.ends_with(".BJ"))
                .then(max(float(params.get("max_box_width_ratio", 0.18)), 0.25))
                .otherwise(float(params.get("max_box_width_ratio", 0.18)))
            ))
            & (pl.col("volume") >= pl.col("_pa_vol20_prior") * float(params.get("volume_ratio_min", 1.5)))
        ).alias("_pa_s2_raw"),
        (
            (pl.col("low") < pl.col("open"))
            & ((pl.col("open") - pl.col("low")) >= float(params.get("shadow_body_ratio", 2.0)) * (pl.col("close") - pl.col("open")).abs())
            & ((pl.col("high") - pl.max_horizontal("open", "close")) <= (pl.col("close") - pl.col("open")).abs())
            & (pl.col("close") >= pl.col("low") + (pl.col("high") - pl.col("low")) * (2.0 / 3.0))
        ).alias("_pa_pin"),
        (
            (pl.col("close") > pl.col("open"))
            & (pl.col("_pa_prev_close") < pl.col("_pa_prev_open"))
            & (pl.col("close") >= pl.col("_pa_prev_open"))
            & (pl.col("open") <= pl.col("_pa_prev_close"))
        ).alias("_pa_engulf"),
    ])
    data = data.with_columns(
        _false_if_null(pl.col("_pa_s1") & pl.col("_pa_s2_raw")).alias("_pa_s2")
    )
    return data


def _weekly_filter(frame):
    # Only completed prior weeks are used. The current week's partial close is
    # deliberately unavailable to the weekly filter.
    week = pl.col("date").dt.truncate("1w").alias("_pa_week")
    weekly = (
        frame.with_columns(week)
        .group_by(["symbol", "_pa_week"])
        .agg(pl.col("close").sort_by("date").last().alias("_pa_week_close"))
        .sort(["symbol", "_pa_week"])
        .with_columns([
            pl.col("_pa_week_close").rolling_mean(window_size=20, min_samples=20).over("symbol").alias("_pa_week_ma20"),
            pl.col("_pa_week_close").rolling_mean(window_size=60, min_samples=60).over("symbol").alias("_pa_week_ma60"),
        ])
        .with_columns(
            (
                (pl.col("_pa_week_close") > pl.col("_pa_week_ma20"))
                & (pl.col("_pa_week_ma20") > pl.col("_pa_week_ma60"))
                & (pl.col("_pa_week_ma60") > pl.col("_pa_week_ma60").shift(5).over("symbol"))
            ).alias("_pa_week_ok_current")
        )
        .with_columns(pl.col("_pa_week_ok_current").shift(1).over("symbol").alias("_pa_week_ok"))
        .select(["symbol", "_pa_week", "_pa_week_ok"])
    )
    return frame.with_columns(week).join(weekly, on=["symbol", "_pa_week"], how="left")


def _one_word(frame):
    if not _limit_columns(frame):
        return None
    return (
        (pl.col("raw_open") == pl.col("raw_high"))
        & (pl.col("raw_high") == pl.col("raw_low"))
        & (pl.col("raw_low") == pl.col("raw_close"))
        & (
            (pl.col("raw_close") >= pl.col("limit_up_price"))
            | (pl.col("raw_close") <= pl.col("limit_down_price"))
        )
    )


def _down_limit(frame):
    if not _limit_columns(frame):
        return None
    return pl.col("raw_close") <= pl.col("limit_down_price")


def _board_stop_cap():
    return (
        pl.when(pl.col("symbol").str.ends_with(".BJ") | pl.col("symbol").str.starts_with("8") | pl.col("symbol").str.starts_with("4"))
        .then(0.15)
        .when(pl.col("symbol").str.starts_with("30") | pl.col("symbol").str.starts_with("68"))
        .then(0.12)
        .otherwise(0.08)
    )


def _finalize(frame, mask, pattern, trigger, stop, status):
    if {"raw_close", "total_shares"}.issubset(frame.columns):
        market_cap = pl.col("raw_close") * pl.col("total_shares")
        market_cap_floor = (
            pl.when(pl.col("symbol").str.ends_with(".BJ"))
            .then(1_000_000_000.0)
            .otherwise(3_000_000_000.0)
        )
        market_cap_ok = market_cap >= market_cap_floor
        market_cap_status = pl.when(market_cap_ok).then(pl.lit("通过" )).otherwise(pl.lit("低于建议门槛"))
    else:
        market_cap_ok = pl.lit(True)
        market_cap_status = pl.lit("无法核验：缺少未复权收盘价或总股本")
    amount_floor = (
        pl.when(pl.col("symbol").str.ends_with(".BJ"))
        .then(20_000_000.0)
        .otherwise(100_000_000.0)
    )
    liquidity_ok = pl.col("_pa_amount20") >= amount_floor
    frame = frame.with_columns([
        pl.lit(pattern).alias("pa_pattern"),
        trigger.alias("pa_entry_trigger"),
        stop.alias("pa_invalidation_price"),
        pl.lit(status).alias("pa_candidate_status"),
        pl.lit("需人工核验ST/退市标记、停牌/上市状态、公司事件、板块权限、市场环境、委托可成交性和T+1限制").alias("pa_manual_checks"),
        pl.lit("历史前复权价用于形态与结构位；涨跌停仅在原始价列可用时核验").alias("pa_price_basis_note"),
        market_cap_status.alias("pa_market_cap_check"),
        pl.when(liquidity_ok).then(pl.lit("20日均成交额达标")).otherwise(pl.lit("20日均成交额低于门槛或数据不足")).alias("pa_liquidity_check"),
        pl.lit("100分卡未计算：市场宽度、板块相对强度和事件输入不在单股日线数据中").alias("pa_scorecard_status"),
        pl.lit("市场A/B/C/D环境未计算；需指数、市场宽度与板块强度数据后人工定仓").alias("pa_market_regime_status"),
        pl.lit("股数/资金风险额未计算；按账户权益、环境系数、结构止损和T+1隔夜缓冲另行核算").alias("pa_position_sizing_status"),
    ])
    frame = frame.with_columns(
        ((pl.col("pa_entry_trigger") - pl.col("pa_invalidation_price")) / pl.col("pa_entry_trigger")).alias("pa_risk_ratio")
    )
    frame = frame.with_columns(
        pl.when(pl.col("pa_risk_ratio") > 0)
        .then(pl.col("pa_entry_trigger") + 2.0 * (pl.col("pa_entry_trigger") - pl.col("pa_invalidation_price")))
        .otherwise(None)
        .alias("pa_reference_2r_price")
    )
    risk_ok = pl.lit(True) if pattern == "S1" else (
        (pl.col("pa_risk_ratio") > 0) & (pl.col("pa_risk_ratio") <= _board_stop_cap())
    )
    mask = _false_if_null(mask & risk_ok & liquidity_ok & market_cap_ok)
    result = frame.filter(mask)
    internal = [column for column in result.columns if column.startswith("_pa_") and column != "_pa_daily_pattern"]
    return result.drop(internal) if internal else result


def run_pattern(history, params, pattern):
    if history.is_empty() or not _REQUIRED.issubset(history.columns):
        return _empty(history)
    data = _make_features(history, params)
    if pattern == "S1":
        return _finalize(
            data,
            pl.col("_pa_s1"),
            "S1",
            pl.lit(None, dtype=pl.Float64),
            pl.col("_pa_ma60"),
            "趋势观察池；S1 是过滤器，不单独构成买入触发",
        )

    one_word = _one_word(data)
    if one_word is None:
        no_one_word = pl.lit(True)
        limit_note = "缺少原始价/涨跌停价，必须人工核对一字板和涨跌停状态"
    else:
        no_one_word = ~one_word.fill_null(True)
        limit_note = "已按原始价核验一字板；仍需人工复核交易所状态"

    max_change = (
        pl.when(pl.col("symbol").str.ends_with(".BJ"))
        .then(0.22)
        .when(pl.col("symbol").str.starts_with("30") | pl.col("symbol").str.starts_with("68"))
        .then(0.15)
        .otherwise(0.07)
    )
    if "change_pct" in data.columns:
        price_not_near_limit = pl.col("change_pct") < max_change
        eligible_breakout = pl.col("_pa_s2") & (pl.col("change_pct") < max_change)
    else:
        price_not_near_limit = pl.lit(False)
        eligible_breakout = pl.lit(False)
    if one_word is not None:
        eligible_breakout &= no_one_word

    ma20, ma60 = pl.col("_pa_ma20"), pl.col("_pa_ma60")
    trigger, stop = pl.col("high"), pl.col("low")
    status = "盘后形态候选；次交易日按触发价与失效价观察，非实时买入信号"
    if pattern == "S2":
        mask = eligible_breakout & no_one_word
        if "change_pct" in data.columns:
            mask &= pl.col("change_pct") < max_change
        else:
            mask &= pl.lit(False)
        trigger = pl.col("high")
        stop = pl.col("_pa_box_high")
    elif pattern == "S3":
        breakout_levels = []
        breakout_volumes = []
        recent_breakout = []
        for lag in range(3, 16):
            recent_breakout.append(eligible_breakout.shift(lag).over("symbol").fill_null(False))
            breakout_levels.append(pl.when(eligible_breakout.shift(lag).over("symbol")).then(pl.col("_pa_box_high").shift(lag).over("symbol")))
            breakout_volumes.append(pl.when(eligible_breakout.shift(lag).over("symbol")).then(pl.col("volume").shift(lag).over("symbol")))
        level = pl.coalesce(breakout_levels)
        break_volume = pl.coalesce(breakout_volumes)
        reversal = pl.col("_pa_pin") | pl.col("_pa_engulf")
        mask = (
            pl.any_horizontal(recent_breakout)
            & (pl.col("low") <= pl.max_horizontal(level * 1.02, ma20 * 1.02))
            & (pl.col("close") >= level)
            & (pl.col("close") >= ma20 * 0.98)
            & (pl.col("volume") < break_volume * float(params.get("pullback_volume_ratio", 0.5)))
            & reversal
            & no_one_word
        )
        stop = pl.min_horizontal(level, ma20)
    elif pattern == "S4":
        near_ma = (pl.col("low") <= ma20 * (1.0 + float(params.get("near_ma_ratio", 0.03)))) | (pl.col("low") <= ma60 * (1.0 + float(params.get("near_ma_ratio", 0.03))))
        rising_lows = (pl.col("_pa_swing_low_a") > pl.col("_pa_swing_low_b")) & (pl.col("_pa_swing_low_b") > pl.col("_pa_swing_low_c"))
        mask = pl.col("_pa_s1") & rising_lows & near_ma & (pl.col("_pa_pin") | pl.col("_pa_engulf")) & no_one_word
        stop = pl.min_horizontal(ma20, pl.col("_pa_swing_low_a")) * 0.97
        status = "通道回踩近似候选；需人工核验三次触线、通道宽度与趋势线斜率"
    elif pattern == "S5":
        support = (pl.col("low") <= ma20 * 1.02) | (pl.col("low") <= ma60 * 1.02) | (pl.col("low") <= pl.col("_pa_low20_prior") * 1.02)
        mask = pl.col("_pa_s1") & pl.col("_pa_pin") & support & no_one_word
        down = _down_limit(data)
        if down is not None:
            mask &= ~down.fill_null(True) & ~down.shift(1).over("symbol").fill_null(True)
        else:
            status = "针形线候选；缺少原始跌停状态，核验后等待次日突破信号高点"
        stop = pl.col("low")
    elif pattern == "S6":
        support = (pl.col("low") <= ma20 * 1.02) | (pl.col("low") <= ma60 * 1.02) | (pl.col("low") <= pl.col("_pa_low20_prior") * 1.02)
        mask = pl.col("_pa_s1") & pl.col("_pa_engulf") & support & (pl.col("volume") >= pl.col("_pa_vol20_prior") * float(params.get("volume_ratio_min", 1.0))) & no_one_word
        down = _down_limit(data)
        if down is not None:
            mask &= ~down.fill_null(True) & ~down.shift(1).over("symbol").fill_null(True)
        else:
            status = "吞没候选；缺少原始跌停状态，核验后等待次日突破信号高点"
        stop = pl.col("low")
    elif pattern == "S7":
        mother_high = pl.col("_pa_prev_high").shift(1).over("symbol")
        mother_low = pl.col("_pa_prev_low").shift(1).over("symbol")
        mother_open = pl.col("_pa_prev_open").shift(1).over("symbol")
        mother_close = pl.col("_pa_prev_close").shift(1).over("symbol")
        inside = (pl.col("_pa_prev_high") < mother_high) & (pl.col("_pa_prev_low") > mother_low)
        mother_range = (mother_high - mother_low) / mother_close
        mask = pl.col("_pa_s1") & inside & (mother_range >= float(params.get("mother_range_ratio", 0.03))) & (pl.col("close") > mother_high) & (pl.col("volume") >= pl.col("_pa_vol20_prior") * float(params.get("volume_ratio_min", 1.5))) & no_one_word
        stop = mother_low
    elif pattern == "S8":
        near_ma = (pl.col("low") <= ma20 * (1.0 + float(params.get("near_ma_ratio", 0.02)))) | (pl.col("low") <= ma60 * (1.0 + float(params.get("near_ma_ratio", 0.02))))
        mask = (ma20 > ma60) & (ma60 > pl.col("_pa_ma120")) & (ma60 > pl.col("_pa_ma60_5")) & near_ma & (pl.col("close") >= ma20) & (pl.col("_pa_pin") | pl.col("_pa_engulf")) & no_one_word
        stop = ma60
    elif pattern == "S9":
        swing_low, swing_high = pl.col("_pa_swing_low"), pl.col("_pa_swing_high")
        impulse = swing_high / swing_low - 1.0
        retrace = (swing_high - pl.col("close")) / (swing_high - swing_low)
        support = (pl.col("close") >= ma20 * 0.98) | (pl.col("close") >= ma60 * 0.98)
        mask = pl.col("_pa_s1") & (impulse >= float(params.get("min_impulse_ratio", 0.20))) & (retrace >= float(params.get("retrace_min", 0.382))) & (retrace <= float(params.get("retrace_max", 0.618))) & support & (pl.col("_pa_pin") | pl.col("_pa_engulf")) & no_one_word
        stop = swing_high - (swing_high - swing_low) * float(params.get("invalidation_retrace", 0.786))
        status = "斐波那契候选；上涨腿按60日收盘极值近似，需人工核验波段起止"
    elif pattern == "S10":
        width = (pl.col("_pa_bb_up") - pl.col("_pa_bb_low")) / pl.col("_pa_bb_mid")
        squeeze_days = int(params.get("squeeze_days", 120))
        low_width = width.rolling_min(window_size=squeeze_days, min_samples=squeeze_days).over("symbol").shift(1).over("symbol")
        volume_ok = pl.col("volume") >= pl.col("_pa_vol20_prior") * float(params.get("volume_ratio_min", 1.5))
        prior_near_mid = pl.col("_pa_prev_close").is_between(pl.col("_pa_bb_mid") * 0.97, pl.col("_pa_bb_mid") * 1.03)
        mask = pl.col("_pa_s1") & (width <= low_width * float(params.get("squeeze_low_multiple", 1.2))) & prior_near_mid & (pl.col("close") > pl.col("_pa_bb_up")) & volume_ok & price_not_near_limit & no_one_word
        stop = pl.col("_pa_bb_mid")
    elif pattern == "S11":
        data = _weekly_filter(data)
        # S11 preserves any supported S2–S10 daily pattern. The host supplies
        # no 60-minute panel to python_history_legacy strategies, so this is an
        # observation awaiting that check rather than a confirmed entry.
        support = (pl.col("low") <= ma20 * 1.02) | (pl.col("low") <= ma60 * 1.02) | (pl.col("low") <= pl.col("_pa_low20_prior") * 1.02)
        reversal = pl.col("_pa_pin") | pl.col("_pa_engulf")
        recent_breakout = []
        breakout_volumes = []
        for lag in range(3, 16):
            recent_breakout.append(eligible_breakout.shift(lag).over("symbol").fill_null(False))
            breakout_volumes.append(pl.when(eligible_breakout.shift(lag).over("symbol")).then(pl.col("volume").shift(lag).over("symbol")))
        s3 = pl.any_horizontal(recent_breakout) & (pl.col("volume") < pl.coalesce(breakout_volumes) * 0.5) & reversal & support
        s4 = (
            (pl.col("_pa_swing_low_a") > pl.col("_pa_swing_low_b"))
            & (pl.col("_pa_swing_low_b") > pl.col("_pa_swing_low_c"))
            & support
            & reversal
        )
        s7_mother_high = pl.col("_pa_prev_high").shift(1).over("symbol")
        s7_mother_low = pl.col("_pa_prev_low").shift(1).over("symbol")
        s7_mother_close = pl.col("_pa_prev_close").shift(1).over("symbol")
        s7 = (
            (pl.col("_pa_prev_high") < s7_mother_high)
            & (pl.col("_pa_prev_low") > s7_mother_low)
            & ((s7_mother_high - s7_mother_low) / s7_mother_close >= 0.03)
            & (pl.col("close") > s7_mother_high)
            & (pl.col("volume") >= pl.col("_pa_vol20_prior") * 1.5)
        )
        fib_retrace = (pl.col("_pa_swing_high") - pl.col("close")) / (pl.col("_pa_swing_high") - pl.col("_pa_swing_low"))
        s9 = (
            (pl.col("_pa_swing_high") / pl.col("_pa_swing_low") - 1.0 >= 0.20)
            & (fib_retrace >= 0.382)
            & (fib_retrace <= 0.618)
            & ((pl.col("close") >= ma20 * 0.98) | (pl.col("close") >= ma60 * 0.98))
            & reversal
        )
        band_width = (pl.col("_pa_bb_up") - pl.col("_pa_bb_low")) / pl.col("_pa_bb_mid")
        band_floor = band_width.rolling_min(window_size=120, min_samples=120).over("symbol").shift(1).over("symbol")
        prior_near_mid = pl.col("_pa_prev_close").is_between(pl.col("_pa_bb_mid") * 0.97, pl.col("_pa_bb_mid") * 1.03)
        s10 = (
            (band_width <= band_floor * 1.2)
            & prior_near_mid
            & (pl.col("close") > pl.col("_pa_bb_up"))
            & (pl.col("volume") >= pl.col("_pa_vol20_prior") * 1.5)
            & price_not_near_limit
        )
        s5 = pl.col("_pa_pin") & support
        s6 = pl.col("_pa_engulf") & support & (pl.col("volume") >= pl.col("_pa_vol20_prior"))
        down = _down_limit(data)
        if down is not None:
            s5 &= ~down.fill_null(True) & ~down.shift(1).over("symbol").fill_null(True)
            s6 &= ~down.fill_null(True) & ~down.shift(1).over("symbol").fill_null(True)
        shape_masks = [
            eligible_breakout,
            pl.col("_pa_s1") & s3,
            pl.col("_pa_s1") & s4,
            pl.col("_pa_s1") & s5,
            pl.col("_pa_s1") & s6,
            pl.col("_pa_s1") & s7,
            (ma20 > ma60) & (ma60 > pl.col("_pa_ma120")) & (ma60 > pl.col("_pa_ma60_5")) & support & (pl.col("close") >= ma20) & reversal,
            pl.col("_pa_s1") & s9,
            pl.col("_pa_s1") & s10,
        ]
        shape_labels = ["S2", "S3", "S4", "S5", "S6", "S7", "S8", "S9", "S10"]
        data = data.with_columns(
            pl.coalesce([
                pl.when(mask).then(pl.lit(label))
                for mask, label in zip(shape_masks, shape_labels, strict=True)
            ]).alias("_pa_today_pattern")
        )
        data = data.with_columns([
            pl.col("_pa_today_pattern").shift(1).over("symbol").alias("_pa_daily_pattern"),
            pl.col("high").shift(1).over("symbol").alias("_pa_s11_trigger"),
            no_one_word.shift(1).over("symbol").fill_null(False).alias("_pa_s11_signal_day_ok"),
        ])
        ext_columns = {
            "bpa_s11_60m_close",
            "bpa_s11_60m_datetime",
            "bpa_s11_60m_as_of",
            "bpa_s11_60m_minute_count",
            "bpa_s11_60m_complete",
        }
        if not ext_columns.issubset(data.columns):
            return _empty(data)
        if (
            data.schema["bpa_s11_60m_complete"] != pl.Boolean
            or not data.schema["bpa_s11_60m_minute_count"].is_integer()
            or data.schema["bpa_s11_60m_datetime"].base_type() is not pl.Datetime
            or data.schema["bpa_s11_60m_datetime"].time_zone is not None
            or data.schema["bpa_s11_60m_as_of"].base_type() is not pl.Datetime
            or data.schema["bpa_s11_60m_as_of"].time_zone is not None
            or not data.schema["bpa_s11_60m_close"].is_numeric()
        ):
            return _empty(data)
        hourly_complete = (
            pl.col("bpa_s11_60m_complete").fill_null(False)
            & (pl.col("bpa_s11_60m_minute_count") == 60)
            & pl.col("bpa_s11_60m_close").is_not_null()
            & pl.col("bpa_s11_60m_datetime").is_not_null()
            & pl.col("bpa_s11_60m_as_of").is_not_null()
            & (pl.col("bpa_s11_60m_datetime").dt.date() == pl.col("date"))
            & (pl.col("bpa_s11_60m_as_of").dt.date() == pl.col("date"))
            & (pl.col("bpa_s11_60m_datetime") <= pl.col("bpa_s11_60m_as_of"))
        )
        any_shape = pl.col("_pa_daily_pattern").is_not_null()
        mask = (
            any_shape
            & pl.col("_pa_s11_signal_day_ok")
            & pl.col("_pa_week_ok").fill_null(False)
            & hourly_complete
            & (pl.col("bpa_s11_60m_close") > pl.col("_pa_s11_trigger"))
            & (pl.col("bpa_s11_60m_close") > ma60)
        )
        trigger = pl.col("_pa_s11_trigger")
        stop = ma60
        status = "周线趋势、前一交易日日线形态与完整60分钟收盘突破均已确认；仍需复核委托可成交性和T+1限制"
    else:
        return _empty(data)

    result = _finalize(data, mask, pattern, trigger, stop, status)
    if not result.is_empty():
        result = result.with_columns(pl.lit(limit_note).alias("pa_limit_check"))
        if pattern == "S11":
            result = result.with_columns([
                pl.col("_pa_daily_pattern").alias("pa_daily_pattern"),
                pl.col("bpa_s11_60m_close").alias("pa_s11_60m_close"),
                pl.col("bpa_s11_60m_datetime").alias("pa_s11_60m_datetime"),
                pl.col("bpa_s11_60m_minute_count").alias("pa_s11_60m_minute_count"),
            ]).drop("_pa_daily_pattern")
    return result
'''


_SPECS: tuple[dict, ...] = (
    {
        "number": 1, "id": "book_price_action_s01_trend", "name": "S1 趋势模板",
        "description": "收盘>MA20>MA60>MA120、MA60上行、距60日高点不超过10%、20日振幅<25%的盘后观察池；仅作过滤器，不单独买入。上市交易历史不足120根日线时不确认。",
        "lookback": 120, "pattern": "S1", "params": [],
    },
    {
        "number": 2, "id": "book_price_action_s02_box_breakout", "name": "S2 箱体突破",
        "description": "突破前20日箱体宽度≤18%（创业板/科创板/北交所按25%上限观察），收盘高于箱顶1%—2%、量≥前20日均量1.5倍；近涨停和一字板不追。只输出盘后候选，次日执行需复核。",
        "lookback": 120, "pattern": "S2", "params": [
            ("box_days", "箱体交易日数", "int", 20, 20, 40, 1),
            ("max_box_width_ratio", "箱体宽度上限（比例）", "float", 0.18, 0.05, 0.25, 0.01),
            ("breakout_min_ratio", "收盘高于箱顶下限（比例）", "float", 0.01, 0.005, 0.05, 0.005),
            ("breakout_max_ratio", "收盘高于箱顶上限（比例）", "float", 0.02, 0.01, 0.08, 0.005),
            ("volume_ratio_min", "突破量/前20日均量下限", "float", 1.5, 1.0, 5.0, 0.1),
        ],
    },
    {
        "number": 3, "id": "book_price_action_s03_breakout_retest", "name": "S3 突破回踩",
        "description": "寻找3—15个交易日前的S2放量突破，回踩突破位/MA20附近、回踩量低于突破量50%，并出现针形线或看涨吞没。结构位下破则失效。当前策略仅用日线收盘数据。",
        "lookback": 140, "pattern": "S3", "params": [("pullback_volume_ratio", "回踩量/突破日量上限", "float", 0.5, 0.2, 0.8, 0.05)],
    },
    {
        "number": 4, "id": "book_price_action_s04_channel_retest", "name": "S4 通道回踩观察",
        "description": "以三段抬高的10日低点近似上升通道下轨，叠加MA20/60附近反转K线；此为日线代理筛选，趋势线三次触点、通道宽度与斜率须人工看图确认。跌破结构下轨约3%失效。",
        "lookback": 140, "pattern": "S4", "params": [("near_ma_ratio", "均线附近容差（比例）", "float", 0.03, 0.01, 0.06, 0.005)],
    },
    {
        "number": 5, "id": "book_price_action_s05_pin_bar", "name": "S5 针形线",
        "description": "S1趋势内、支撑附近下影≥2倍实体、上影≤实体且收盘在振幅上1/3的日线针形线候选；核验当日和前日未跌停，次日突破信号K高点才考虑触发，跌破信号低点失效。",
        "lookback": 120, "pattern": "S5", "params": [("shadow_body_ratio", "下影/实体最小倍数", "float", 2.0, 1.5, 5.0, 0.25)],
    },
    {
        "number": 6, "id": "book_price_action_s06_bullish_engulfing", "name": "S6 看涨吞没",
        "description": "S1趋势内支撑附近，阳线实体吞没前一根阴线实体，且当日量不低于前20日均量；核验前日/当日跌停状态后，次日突破吞没K高点观察，跌破低点失效。",
        "lookback": 120, "pattern": "S6", "params": [("volume_ratio_min", "形态日量/前20日均量下限", "float", 1.0, 0.5, 3.0, 0.1)],
    },
    {
        "number": 7, "id": "book_price_action_s07_inside_break", "name": "S7 内包线突破",
        "description": "S1趋势内，母线振幅≥3%、前一日为内包线、当日收盘突破母线高点且量≥前20日均量1.5倍；母线低点为结构失效位。财报/重组等事件前需人工排除。",
        "lookback": 120, "pattern": "S7", "params": [
            ("mother_range_ratio", "母线最小振幅（比例）", "float", 0.03, 0.01, 0.1, 0.005),
            ("volume_ratio_min", "突破量/前20日均量下限", "float", 1.5, 1.0, 5.0, 0.1),
        ],
    },
    {
        "number": 8, "id": "book_price_action_s08_ma_retest", "name": "S8 均线回踩",
        "description": "MA20>MA60>MA120且MA60上行，日线低点回踩MA20/60容差内、收盘重新站上MA20并出现针形线或吞没。收盘跌破MA60失效。",
        "lookback": 120, "pattern": "S8", "params": [("near_ma_ratio", "均线回踩容差（比例）", "float", 0.02, 0.005, 0.06, 0.005)],
    },
    {
        "number": 9, "id": "book_price_action_s09_fibonacci_retest", "name": "S9 斐波那契回撤共振",
        "description": "S1趋势内按最近60日收盘高低近似上涨腿，涨幅≥20%，回撤处于38.2%—61.8%，与MA20/60支撑及反转K共振；回撤位需人工核验波段起止，失效参考78.6%回撤或腿起点。",
        "lookback": 120, "pattern": "S9", "params": [
            ("min_impulse_ratio", "上涨腿最小涨幅（比例）", "float", 0.2, 0.1, 0.6, 0.02),
            ("retrace_min", "最小回撤比例", "float", 0.382, 0.25, 0.5, 0.01),
            ("retrace_max", "最大新开仓回撤比例", "float", 0.618, 0.5, 0.7, 0.01),
            ("invalidation_retrace", "结构失效回撤比例", "float", 0.786, 0.7, 0.9, 0.01),
        ],
    },
    {
        "number": 10, "id": "book_price_action_s10_bollinger_squeeze", "name": "S10 布林收口突破",
        "description": "S1趋势内20日均线±2倍标准差布林带宽处于过去120日低位1.2倍内，收盘突破上轨、仍靠近中轨且量≥前20日均量1.5倍；回到中轨下方失效。",
        "lookback": 240, "pattern": "S10", "params": [
            ("squeeze_days", "带宽低位观察交易日数", "int", 120, 60, 180, 10),
            ("squeeze_low_multiple", "相对带宽低点倍数", "float", 1.2, 1.0, 2.0, 0.1),
            ("volume_ratio_min", "突破量/前20日均量下限", "float", 1.5, 1.0, 5.0, 0.1),
        ],
    },
    {
        "number": 11, "id": "book_price_action_s11_multitimeframe", "name": "S11 多周期共振过滤",
        "description": "使用已完成周线收盘计算周MA20>MA60且周MA60上行，再要求前一交易日日线S2—S10形态；目标日完整60分钟K线收盘突破形态日高点且仍站在日MA60上方才确认。缺少完整60分钟扩展字段时不输出候选。",
        "lookback": 340, "pattern": "S11", "params": [],
    },
)


def _param_meta(params: list[tuple]) -> list[dict]:
    result = []
    for param_id, label, kind, default, minimum, maximum, step in params:
        result.append({
            "id": param_id,
            "label": label,
            "type": kind,
            "default": default,
            "min": minimum,
            "max": maximum,
            "step": step,
        })
    return result


def _strategy_source(spec: dict) -> str:
    meta = {
        "id": spec["id"],
        "name": spec["name"],
        "description": spec["description"],
        "tags": [GROUP_NAME, "价格行为", f"S{spec['number']:02d}"],
        "asset_types": ["stock"],
        "screener_only": spec["number"] in (1, 11),
        "timeframes": ["1d"],
        "basic_filter": {
            "price_min": 2.0,
            "exclude_st": True,
        },
        "params": _param_meta(spec["params"]),
        "scoring": {"momentum_20d": 0.5, "vol_ratio_5d": 0.5},
        "order_by": "score",
        "descending": True,
        "limit": 100,
    }
    return (
        '"""' + spec["description"] + '"""\n'
        "from _book_price_action_rules import run_pattern\n\n"
        "META = " + pformat(meta, sort_dicts=False, width=100) + "\n"
        f"LOOKBACK_DAYS = {spec['lookback']}\n"
        "STOP_LOSS = None  # Use the candidate's pa_invalidation_price; no fixed stop is assumed.\n"
        "MAX_HOLD_DAYS = 15\n\n"
        "def filter_history(df, params):\n"
        f"    return run_pattern(df, params or {{}}, {spec['pattern']!r})\n"
    )


def resources() -> dict[str, str]:
    """Return every ZIP-ready Python source for this strategy group."""
    result = {"_book_price_action_rules.py": _RULES_SOURCE}
    for spec in _SPECS:
        result[f"{spec['id']}.py"] = _strategy_source(spec)
    return result
