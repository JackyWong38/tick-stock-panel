"""WJ05 intraday opening-range breakout screen.

This helper is self-contained so the strategy installer can embed it as a
private resource alongside the minute_filter strategy.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import polars as pl

EMPTY_SCHEMA = {
    "symbol": pl.String,
    "close": pl.Float64,
    "score": pl.Float64,
    "last_datetime": pl.Datetime,
    "trigger_price": pl.Float64,
    "protection_price": pl.Float64,
    "opening_gap_pct": pl.Float64,
    "range_pct": pl.Float64,
    "observation_status": pl.String,
    "observation": pl.String,
}
OPENING_MINUTE = 9 * 60 + 30
MORNING_CLOSE_MINUTE = 11 * 60 + 30
AFTERNOON_OPEN_MINUTE = 13 * 60
AFTERNOON_CLOSE_MINUTE = 15 * 60
BEIJING = timezone(timedelta(hours=8))
REQUIRED_MINUTE_COLUMNS = frozenset({
    "symbol", "datetime", "open", "high", "low", "close", "volume", "amount",
})


def _empty() -> pl.DataFrame:
    return pl.DataFrame(schema=EMPTY_SCHEMA)


def _parameters(params: dict) -> dict[str, float | int]:
    values = dict(params or {})
    if values.get("opening_minutes") is not None:
        opening_minutes = values["opening_minutes"]
        if isinstance(opening_minutes, bool) or not isinstance(opening_minutes, (int, float)) or not float(opening_minutes).is_integer():
            raise ValueError("WJ05 opening_minutes 必须是整数")
        opening_minutes = int(opening_minutes)
    else:
        opening_minutes = _legacy_trade_minute(values.get("opening_window_end", "09:45"), 15)

    if values.get("scan_end_minutes") is not None:
        scan_end_minutes = values["scan_end_minutes"]
        if isinstance(scan_end_minutes, bool) or not isinstance(scan_end_minutes, (int, float)) or not float(scan_end_minutes).is_integer():
            raise ValueError("WJ05 scan_end_minutes 必须是整数")
        scan_end_minutes = int(scan_end_minutes)
    else:
        scan_end_minutes = _legacy_trade_minute(values.get("scan_end", "10:30"), 60)

    if not 5 <= opening_minutes <= 30:
        raise ValueError("WJ05 opening_minutes 需在 [5, 30]")
    if not 16 <= scan_end_minutes <= 120:
        raise ValueError("WJ05 scan_end_minutes 需在 [16, 120]")
    if scan_end_minutes <= opening_minutes:
        raise ValueError("WJ05 scan_end_minutes 必须晚于开盘区间")

    result: dict[str, float | int] = {
        "opening_minutes": opening_minutes,
        "scan_end_minutes": scan_end_minutes,
    }
    for key, default in (
        ("open_gap_min", 0.0),
        ("open_gap_max", 0.05),
        ("breakout_buffer", 0.002),
        ("vol_mult", 1.5),
        ("min_gain", 0.02),
        ("max_gain", 0.09),
    ):
        value = values.get(key, default)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not -float("inf") < value < float("inf"):
            raise ValueError(f"WJ05 {key} 必须为有限数值")
        result[key] = float(value)
    if not (
        -0.2 <= result["open_gap_min"] <= result["open_gap_max"] <= 0.2
        and 0.0 <= result["breakout_buffer"] <= 0.05
        and 1.0 <= result["vol_mult"] <= 10.0
        and 0.0 <= result["min_gain"] <= result["max_gain"] <= 0.2
    ):
        raise ValueError("WJ05 gap、突破缓冲、放量倍数或涨幅参数超出范围")
    return result


def _legacy_trade_minute(value: object, fallback: int) -> int:
    try:
        hour_text, minute_text = str(value).split(":")[:2]
        return int(hour_text) * 60 + int(minute_text) - OPENING_MINUTE
    except (TypeError, ValueError):
        return fallback


def _market_session_minutes(df: pl.DataFrame) -> pl.DataFrame:
    if df.is_empty() or not REQUIRED_MINUTE_COLUMNS.issubset(df.columns):
        return pl.DataFrame()
    timestamp = pl.col("datetime")
    if df.schema["datetime"].time_zone is not None:
        timestamp = timestamp.dt.convert_time_zone("Asia/Shanghai").dt.replace_time_zone(None)
    now = datetime.now(BEIJING).replace(tzinfo=None, second=0, microsecond=0)
    bars = (
        df.select(
            pl.col("symbol").cast(pl.String, strict=False),
            timestamp.alias("datetime"),
            *[
                pl.col(column).cast(pl.Float64, strict=False).alias(column)
                for column in ("open", "high", "low", "close", "volume", "amount")
            ],
        )
        .drop_nulls(["symbol", "datetime"])
        .filter(pl.col("datetime") < now)
    )
    if bars.is_empty():
        return pl.DataFrame()

    minute_of_day = pl.col("datetime").dt.hour().cast(pl.Int32) * 60 + pl.col("datetime").dt.minute().cast(pl.Int32)
    bars = bars.with_columns(
        _session_date=pl.col("datetime").dt.date(),
        _minute_of_day=minute_of_day,
    ).filter(
        ((pl.col("_minute_of_day") > OPENING_MINUTE) & (pl.col("_minute_of_day") <= MORNING_CLOSE_MINUTE))
        | ((pl.col("_minute_of_day") > AFTERNOON_OPEN_MINUTE) & (pl.col("_minute_of_day") <= AFTERNOON_CLOSE_MINUTE))
    )
    if bars.is_empty():
        return pl.DataFrame()
    bars = bars.with_columns(
        _trade_minute=pl.when(pl.col("_minute_of_day") <= MORNING_CLOSE_MINUTE)
        .then(pl.col("_minute_of_day") - OPENING_MINUTE)
        .otherwise(pl.col("_minute_of_day") - 11 * 60)
    ).sort(["symbol", "_session_date", "_trade_minute", "datetime"])
    # An ambiguous duplicate timestamp fails the minute contract for that slot.
    bars = bars.filter(pl.len().over(["symbol", "_session_date", "_trade_minute"]) == 1)
    if bars.is_empty():
        return pl.DataFrame()
    most_recent_session = bars["_session_date"].max()
    return bars.filter(pl.col("_session_date") == most_recent_session)


def _previous_close(daily: pl.DataFrame | None, sessions: pl.DataFrame) -> pl.DataFrame:
    schema = {"symbol": pl.String, "_session_date": pl.Date, "_previous_close": pl.Float64}
    if daily is None or daily.is_empty() or not {"symbol", "date", "close"}.issubset(daily.columns):
        return pl.DataFrame(schema=schema)
    previous = (
        daily.select(
            pl.col("symbol").cast(pl.String, strict=False),
            pl.col("date").cast(pl.Date, strict=False),
            pl.col("close").cast(pl.Float64, strict=False),
        )
        .filter(pl.col("close").is_finite() & (pl.col("close") > 0))
    )
    if previous.is_empty():
        return pl.DataFrame(schema=schema)
    return (
        sessions.select("symbol", "_session_date").unique()
        .join(previous, on="symbol", how="inner")
        .filter(pl.col("date") < pl.col("_session_date"))
        .group_by(["symbol", "_session_date"])
        .agg(pl.col("close").sort_by("date").last().alias("_previous_close"))
    )


def _opening_ranges(bars: pl.DataFrame, params: dict) -> pl.DataFrame:
    opening_minutes = int(params["opening_minutes"])
    keys = ["symbol", "_session_date"]
    opening = (
        bars.filter(pl.col("_trade_minute") <= opening_minutes)
        .group_by(keys)
        .agg(
            pl.len().alias("_opening_count"),
            pl.col("_trade_minute").n_unique().alias("_opening_unique"),
            pl.col("_trade_minute").min().alias("_opening_first"),
            pl.col("_trade_minute").max().alias("_opening_last"),
            pl.col("high").max().alias("_opening_high"),
            pl.col("low").min().alias("_opening_low"),
            pl.col("volume").mean().alias("_opening_avg_vol"),
            pl.col("open").sort_by("_trade_minute").first().alias("_first_open"),
        )
        .filter(
            (pl.col("_opening_count") == opening_minutes)
            & (pl.col("_opening_unique") == opening_minutes)
            & (pl.col("_opening_first") == 1)
            & (pl.col("_opening_last") == opening_minutes)
            & pl.col("_opening_avg_vol").is_finite()
            & (pl.col("_opening_avg_vol") > 0)
            & pl.col("_opening_high").is_finite()
            & (pl.col("_opening_high") > 0)
            & pl.col("_opening_low").is_finite()
            & (pl.col("_opening_low") > 0)
            & pl.col("_first_open").is_finite()
            & (pl.col("_first_open") > 0)
        )
    )
    return opening


def filter_minute_history(
    df: pl.DataFrame,
    params: dict,
    *,
    daily: pl.DataFrame | None = None,
) -> pl.DataFrame:
    """Return each symbol's first causal opening-range breakout in the scan window."""
    values = _parameters(params)
    bars = _market_session_minutes(df)
    if bars.is_empty():
        return _empty()
    keys = ["symbol", "_session_date"]
    opening = (
        _opening_ranges(bars, values)
        .join(_previous_close(daily, bars), on=keys, how="inner", suffix="_daily")
        .with_columns(
            _open_gap=pl.col("_first_open") / pl.col("_previous_close") - 1.0,
            _range_pct=(pl.col("_opening_high") - pl.col("_opening_low")) / pl.col("_previous_close") * 100.0,
        )
        .filter(
            (pl.col("_open_gap") >= values["open_gap_min"])
            & (pl.col("_open_gap") <= values["open_gap_max"])
            & ((pl.col("_opening_high") / pl.col("_previous_close") - 1.0) < values["max_gain"])
        )
    )
    if opening.is_empty():
        return _empty()

    # Include completed earlier session bars in intraday VWAP, but never a future
    # row relative to its candidate minute.
    vwap = (
        bars.sort([*keys, "_trade_minute"])
        .with_columns(
            _cum_vol=pl.col("volume").cum_sum().over(keys),
            _cum_amt=(pl.col("close") * pl.col("volume")).cum_sum().over(keys),
        )
        .with_columns(_cum_vwap=pl.col("_cum_amt") / pl.col("_cum_vol"))
    )
    candidates = (
        vwap.filter(
            (pl.col("_trade_minute") > values["opening_minutes"])
            & (pl.col("_trade_minute") <= values["scan_end_minutes"])
        )
        .join(opening, on=keys, how="inner")
        .with_columns(_return=pl.col("close") / pl.col("_previous_close") - 1.0)
        .filter(
            pl.col("close").is_finite()
            & pl.col("volume").is_finite()
            & pl.col("amount").is_finite()
            & (pl.col("volume") > 0)
            & (pl.col("_cum_vol") > 0)
            & (pl.col("close") > pl.col("_opening_high") * (1.0 + values["breakout_buffer"]))
            & (pl.col("close") > pl.col("_cum_vwap"))
            & (pl.col("volume") >= pl.col("_opening_avg_vol") * values["vol_mult"])
            & (pl.col("_return") >= values["min_gain"])
            & (pl.col("_return") <= values["max_gain"])
        )
    )
    if candidates.is_empty():
        return _empty()

    return (
        candidates.sort(["symbol", "_session_date", "_trade_minute"])
        .group_by(keys, maintain_order=True)
        .agg(
            pl.col("close").first(),
            (
                100.0 * (pl.col("close").first() / pl.col("_opening_high").first() - 1.0)
                + 100.0 * (pl.col("close").first() / pl.col("_cum_vwap").first() - 1.0)
            ).alias("score"),
            pl.col("datetime").first().alias("last_datetime"),
            pl.col("close").first().alias("trigger_price"),
            (pl.col("_opening_high").first() * 0.99).alias("protection_price"),
            (pl.col("_open_gap").first() * 100.0).alias("opening_gap_pct"),
            pl.col("_range_pct").first().alias("range_pct"),
            pl.lit("trigger").alias("observation_status"),
        )
        .with_columns(
            pl.format(
                "首次突破 {} · 触发价 {} · 保护参考 {}",
                pl.col("last_datetime").dt.strftime("%H:%M"),
                pl.col("trigger_price").round(3),
                pl.col("protection_price").round(3),
            ).alias("observation")
        )
        .sort(["score", "symbol"], descending=[True, False])
        .select(list(EMPTY_SCHEMA))
    )
