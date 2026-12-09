"""Build complete A-share 60-minute bars from end-stamped 1-minute bars."""
from __future__ import annotations

from datetime import datetime

import polars as pl

_MINUTE_COLUMNS = {"symbol", "datetime", "open", "high", "low", "close", "volume", "amount"}
_BAR_SCHEMA = {
    "symbol": pl.String,
    "date": pl.Date,
    "datetime": pl.Datetime("us"),
    "open": pl.Float64,
    "high": pl.Float64,
    "low": pl.Float64,
    "close": pl.Float64,
    "volume": pl.Float64,
    "amount": pl.Float64,
    "minute_count": pl.UInt32,
    "complete": pl.Boolean,
}
_EXT_SCHEMA = {
    "symbol": pl.String,
    "date": pl.Date,
    "bpa_s11_60m_open": pl.Float64,
    "bpa_s11_60m_high": pl.Float64,
    "bpa_s11_60m_low": pl.Float64,
    "bpa_s11_60m_close": pl.Float64,
    "bpa_s11_60m_volume": pl.Float64,
    "bpa_s11_60m_amount": pl.Float64,
    "bpa_s11_60m_datetime": pl.Datetime("us"),
    "bpa_s11_60m_as_of": pl.Datetime("us"),
    "bpa_s11_60m_minute_count": pl.UInt32,
    "bpa_s11_60m_complete": pl.Boolean,
}


def _empty_bars() -> pl.DataFrame:
    return pl.DataFrame(schema=_BAR_SCHEMA)


def _empty_ext() -> pl.DataFrame:
    return pl.DataFrame(schema=_EXT_SCHEMA)


def aggregate_1m_to_60m(minute: pl.DataFrame, as_of: datetime) -> pl.DataFrame:
    """Aggregate one target session, marking partial or gapped bars incomplete.

    Input timestamps are naive Beijing wall-clock minute end times, for example
    09:31 through 11:30 and 13:01 through 15:00. Each 60-minute window is
    counted inside its own continuous trading session, so lunch is never
    included in a bar. ``as_of`` is an explicit naive Beijing target time.
    """
    if (
        not isinstance(as_of, datetime)
        or as_of.tzinfo is not None
        or minute is None
        or minute.is_empty()
        or not _MINUTE_COLUMNS.issubset(minute.columns)
    ):
        return _empty_bars()

    timestamp_type = minute.schema["datetime"]
    if timestamp_type.base_type() is not pl.Datetime or timestamp_type.time_zone is not None:
        return _empty_bars()
    if any(not minute.schema[name].is_numeric() for name in ("open", "high", "low", "close", "volume", "amount")):
        return _empty_bars()

    minute_of_day = (
        pl.col("datetime").dt.hour().cast(pl.Int32) * 60
        + pl.col("datetime").dt.minute().cast(pl.Int32)
    )
    morning = minute_of_day.is_between(9 * 60 + 31, 11 * 60 + 30, closed="both")
    afternoon = minute_of_day.is_between(13 * 60 + 1, 15 * 60, closed="both")
    ordinal = (
        pl.when(morning)
        .then(minute_of_day - (9 * 60 + 31))
        .when(afternoon)
        .then(120 + minute_of_day - (13 * 60 + 1))
        .otherwise(None)
    )
    scoped = (
        minute.filter(
            (pl.col("datetime").dt.date() == as_of.date())
            & (pl.col("datetime") <= pl.lit(as_of))
            & pl.col("symbol").is_not_null()
        )
        .with_columns([
            pl.col("symbol").cast(pl.String),
            pl.col("datetime").dt.date().alias("_pa_date"),
            ordinal.alias("_pa_session_minute"),
        ])
        .filter(pl.col("_pa_session_minute").is_not_null())
        .with_columns((pl.col("_pa_session_minute") / 60).floor().cast(pl.Int8).alias("_pa_slot"))
    )
    if scoped.is_empty():
        return _empty_bars()

    grouped = scoped.group_by(["symbol", "_pa_date", "_pa_slot"]).agg([
        pl.len().alias("_pa_rows"),
        pl.col("datetime").n_unique().alias("_pa_unique_minutes"),
        pl.col("open").is_finite().sum().alias("_pa_open_count"),
        pl.col("high").is_finite().sum().alias("_pa_high_count"),
        pl.col("low").is_finite().sum().alias("_pa_low_count"),
        pl.col("close").is_finite().sum().alias("_pa_close_count"),
        pl.col("volume").is_finite().sum().alias("_pa_volume_count"),
        pl.col("amount").is_finite().sum().alias("_pa_amount_count"),
        pl.col("datetime").max().cast(pl.Datetime("us")).alias("datetime"),
        pl.col("open").sort_by("datetime").first().cast(pl.Float64).alias("open"),
        pl.col("high").max().cast(pl.Float64).alias("high"),
        pl.col("low").min().cast(pl.Float64).alias("low"),
        pl.col("close").sort_by("datetime").last().cast(pl.Float64).alias("close"),
        pl.col("volume").sum().cast(pl.Float64).alias("volume"),
        pl.col("amount").sum().cast(pl.Float64).alias("amount"),
    ])
    complete = (
        (pl.col("_pa_rows") == 60)
        & (pl.col("_pa_unique_minutes") == 60)
        & (pl.col("_pa_open_count") == 60)
        & (pl.col("_pa_high_count") == 60)
        & (pl.col("_pa_low_count") == 60)
        & (pl.col("_pa_close_count") == 60)
        & (pl.col("_pa_volume_count") == 60)
        & (pl.col("_pa_amount_count") == 60)
    )
    return (
        grouped.with_columns([
            pl.col("_pa_date").alias("date"),
            pl.col("_pa_rows").cast(pl.UInt32).alias("minute_count"),
            complete.alias("complete"),
        ])
        .select(list(_BAR_SCHEMA))
        .sort(["symbol", "datetime"])
    )


def latest_complete_60m_ext(minute: pl.DataFrame, as_of: datetime) -> pl.DataFrame:
    """Return the latest ended, complete 60-minute bar per symbol for ``as_of``.

    The returned columns are the ``bpa_s11_60m_*`` projection contract. A
    symbol with no complete bar has no row and therefore cannot confirm S11.
    """
    if not isinstance(as_of, datetime) or as_of.tzinfo is not None:
        return _empty_ext()
    bars = aggregate_1m_to_60m(minute, as_of)
    complete = bars.filter(pl.col("complete"))
    if complete.is_empty():
        return _empty_ext()

    latest = complete.group_by("symbol").agg([
        pl.col("date").last(),
        pl.col("open").sort_by("datetime").last(),
        pl.col("high").sort_by("datetime").last(),
        pl.col("low").sort_by("datetime").last(),
        pl.col("close").sort_by("datetime").last(),
        pl.col("volume").sort_by("datetime").last(),
        pl.col("amount").sort_by("datetime").last(),
        pl.col("datetime").max(),
        pl.col("minute_count").sort_by("datetime").last(),
    ]).with_columns([
        pl.col("open").alias("bpa_s11_60m_open"),
        pl.col("high").alias("bpa_s11_60m_high"),
        pl.col("low").alias("bpa_s11_60m_low"),
        pl.col("close").alias("bpa_s11_60m_close"),
        pl.col("volume").alias("bpa_s11_60m_volume"),
        pl.col("amount").alias("bpa_s11_60m_amount"),
        pl.col("datetime").cast(pl.Datetime("us")).alias("bpa_s11_60m_datetime"),
        pl.lit(as_of).cast(pl.Datetime("us")).alias("bpa_s11_60m_as_of"),
        pl.col("minute_count").cast(pl.UInt32).alias("bpa_s11_60m_minute_count"),
        pl.lit(True).alias("bpa_s11_60m_complete"),
    ]).select(list(_EXT_SCHEMA))
    return latest.sort("symbol")
