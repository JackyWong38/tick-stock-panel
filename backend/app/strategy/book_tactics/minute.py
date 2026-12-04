"""C2 and C3 minute filters using normalized A-share minute bars."""

from __future__ import annotations

import polars as pl

_MINUTE_COLUMNS = {"symbol", "datetime", "open", "high", "low", "close"}
_DAILY_COLUMNS = {"symbol", "date", "close"}
_EMPTY_SCHEMA = {
    "symbol": pl.Utf8,
    "close": pl.Float64,
    "score": pl.Float64,
    "last_datetime": pl.Datetime,
}
_C1MIN = 9 * 60 + 30
_AM_END = 11 * 60 + 30
_PM_START = 13 * 60


def _empty() -> pl.DataFrame:
    return pl.DataFrame(schema=_EMPTY_SCHEMA)


def _session_bars(df: pl.DataFrame) -> pl.DataFrame:
    """Add a continuous trading-minute index, omitting the lunch break."""
    if df.is_empty() or not _MINUTE_COLUMNS.issubset(df.columns):
        return pl.DataFrame()
    minute_of_day = (
        pl.col("datetime").dt.hour().cast(pl.Int16) * 60
        + pl.col("datetime").dt.minute().cast(pl.Int16)
    )
    indexed = (
        df.with_columns(
            _session_date=pl.col("datetime").dt.date(),
            _minute_of_day=minute_of_day,
        )
        .filter(
            ((pl.col("_minute_of_day") > _C1MIN) & (pl.col("_minute_of_day") <= _AM_END))
            | ((pl.col("_minute_of_day") > _PM_START) & (pl.col("_minute_of_day") <= 15 * 60))
        )
        .with_columns(
            _trade_minute=pl.when(pl.col("_minute_of_day") <= _AM_END)
            .then(pl.col("_minute_of_day") - _C1MIN)
            .otherwise(pl.col("_minute_of_day") - 11 * 60)
        )
        .sort(["symbol", "_session_date", "_trade_minute", "datetime"])
    )
    return indexed.filter(
        pl.len().over(["symbol", "_session_date", "_trade_minute"]) == 1
    )


def _previous_close(daily: pl.DataFrame | None, sessions: pl.DataFrame) -> pl.DataFrame:
    """Match QFQ minute prices to the last daily close on the same basis."""
    if daily is None or daily.is_empty() or not _DAILY_COLUMNS.issubset(daily.columns):
        return pl.DataFrame(
            schema={"symbol": pl.Utf8, "_session_date": pl.Date, "_previous_close": pl.Float64}
        )
    sessions = sessions.select("symbol", "_session_date").unique()
    return (
        sessions.join(
            daily.select("symbol", "date", "close"),
            on="symbol",
            how="inner",
        )
        .filter(
            (pl.col("date") < pl.col("_session_date"))
            & pl.col("close").is_finite()
            & (pl.col("close") > 0)
        )
        .group_by(["symbol", "_session_date"])
        .agg(pl.col("close").sort_by("date").last().alias("_previous_close"))
    )


def _latest_per_symbol(df: pl.DataFrame) -> pl.DataFrame:
    if df.is_empty():
        return _empty()
    return (
        df.sort(["_session_date", "last_datetime"])
        .group_by("symbol", maintain_order=True)
        .agg(
            pl.col("close").last(),
            pl.col("score").last(),
            pl.col("last_datetime").last(),
            *[
                pl.col(column).last()
                for column in (
                    "trigger_price",
                    "protection_price",
                    "opening_gap_pct",
                    "gap_retrace_pct",
                    "range_pct",
                )
                if column in df.columns
            ],
        )
    )


def filter_opening_gap_30m(
    df: pl.DataFrame, params: dict, *, daily: pl.DataFrame | None = None
) -> pl.DataFrame:
    """C2: full 09:31–10:00 range, then the first later break above its high."""
    bars = _session_bars(df)
    if bars.is_empty():
        return _empty()
    gap_min_pct = min(20.0, max(0.0, float(params.get("gap_min_pct", 4.0))))
    max_gap_retrace_pct = min(
        100.0, max(0.0, float(params.get("max_gap_retrace_pct", 60.0)))
    )
    buffer = min(2.0, max(0.01, float(params.get("breakout_buffer_pct", 0.1)))) / 100

    opening = (
        bars.filter(pl.col("_trade_minute") <= 30)
        .group_by(["symbol", "_session_date"])
        .agg(
            pl.len().alias("_opening_count"),
            pl.col("_trade_minute").n_unique().alias("_opening_unique"),
            pl.col("_trade_minute").min().alias("_opening_first"),
            pl.col("_trade_minute").max().alias("_opening_last"),
            pl.col("open").sort_by("_trade_minute").first().alias("_session_open"),
            pl.col("high").max().alias("_opening_high"),
        )
        .filter(
            (pl.col("_opening_count") == 30)
            & (pl.col("_opening_unique") == 30)
            & (pl.col("_opening_first") == 1)
            & (pl.col("_opening_last") == 30)
        )
        .join(_previous_close(daily, bars), on=["symbol", "_session_date"], how="inner")
        .join(
            bars.filter(pl.col("_trade_minute").is_between(10, 20))
            .group_by(["symbol", "_session_date"])
            .agg(pl.col("low").min().alias("_opening_pullback_low")),
            on=["symbol", "_session_date"],
            how="inner",
        )
        .with_columns(
            _gap_pct=(pl.col("_session_open") / pl.col("_previous_close") - 1.0) * 100.0,
            _gap_retrace_pct=(
                (pl.col("_session_open") - pl.col("_opening_pullback_low"))
                / (pl.col("_session_open") - pl.col("_previous_close"))
                * 100.0
            ).clip(lower_bound=0.0),
        )
        .filter(
            (pl.col("_session_open") > pl.col("_previous_close"))
            & (pl.col("_gap_pct") >= gap_min_pct)
            & (pl.col("_gap_retrace_pct") < max_gap_retrace_pct)
        )
    )
    if opening.is_empty():
        return _empty()

    triggers = (
        bars.with_columns(
            pl.col("low").cum_min().over(["symbol", "_session_date"]).alias("_running_low")
        )
        .filter(pl.col("_trade_minute") > 30)
        .join(opening, on=["symbol", "_session_date"], how="inner")
        .filter(
            pl.col("high") + 1e-8
            >= pl.col("_opening_high") * (1.0 + buffer)
        )
        .sort(["symbol", "_session_date", "_trade_minute"])
        .group_by(["symbol", "_session_date"], maintain_order=True)
        .agg(
            pl.col("close").first(),
            ((pl.col("high").first() / pl.col("_opening_high").first()) - 1.0).alias("score"),
            pl.col("datetime").first().alias("last_datetime"),
            (pl.col("_opening_high").first() * (1.0 + buffer)).alias("trigger_price"),
            pl.col("_gap_pct").first().alias("opening_gap_pct"),
            pl.col("_gap_retrace_pct").first().alias("gap_retrace_pct"),
            (pl.col("_running_low").first() * (1.0 - buffer)).alias("protection_price"),
        )
    )
    return _latest_per_symbol(triggers)


def filter_tail_breakout(
    df: pl.DataFrame, params: dict, *, daily: pl.DataFrame | None = None
) -> pl.DataFrame:
    """C3: break a narrow prior 90 actual trading-minute range after 14:15."""
    bars = _session_bars(df)
    if bars.is_empty():
        return _empty()
    max_range_pct = min(15.0, max(0.0, float(params.get("max_range_pct", 2.0))))
    near_high_pct = min(10.0, max(0.0, float(params.get("near_high_pct", 1.0))))
    buffer = min(2.0, max(0.01, float(params.get("breakout_buffer_pct", 0.1)))) / 100
    keys = ["symbol", "_session_date"]

    session_open = (
        bars.filter(pl.col("_trade_minute") == 1)
        .group_by(keys)
        .agg(pl.col("open").first().alias("_session_open"))
    )
    previous_close = _previous_close(daily, bars)
    if session_open.is_empty() or previous_close.is_empty():
        return _empty()

    sequenced = bars.with_columns(
        _prior_high=pl.col("high").rolling_max(window_size=90, min_samples=90)
        .shift(1)
        .over(keys),
        _prior_low=pl.col("low").rolling_min(window_size=90, min_samples=90)
        .shift(1)
        .over(keys),
        _slot_90_ago=pl.col("_trade_minute").shift(90).over(keys),
        _session_high=pl.col("high").cum_max().over(keys),
    )
    prepared = sequenced.join(session_open, on=keys, how="inner").join(
        previous_close, on=keys, how="inner"
    )
    candidates = prepared.filter(
        (pl.col("_trade_minute") >= 195)
        & (pl.col("_trade_minute") <= 240)
        & ((pl.col("_trade_minute") - pl.col("_slot_90_ago")) == 90)
        & pl.col("_prior_high").is_not_null()
        & pl.col("_prior_low").is_not_null()
        & (pl.col("_prior_low") > 0)
        & (((pl.col("_prior_high") / pl.col("_prior_low") - 1.0) * 100.0) <= max_range_pct)
        & (pl.col("high") + 1e-8 >= pl.col("_prior_high") * (1.0 + buffer))
        & (pl.col("close") > pl.col("_previous_close"))
        & (pl.col("close") >= pl.col("_session_open"))
        & (pl.col("close") >= pl.col("_session_high") * (1.0 - near_high_pct / 100.0))
    )
    if candidates.is_empty():
        return _empty()

    triggers = (
        candidates.sort(["symbol", "_session_date", "_trade_minute"])
        .group_by(keys, maintain_order=True)
        .agg(
            pl.col("close").first(),
            ((pl.col("high").first() / pl.col("_prior_high").first()) - 1.0).alias("score"),
            pl.col("datetime").first().alias("last_datetime"),
            (pl.col("_prior_high").first() * (1.0 + buffer)).alias("trigger_price"),
            (pl.col("_prior_low").first() * (1.0 - buffer)).alias("protection_price"),
            ((pl.col("_prior_high").first() / pl.col("_prior_low").first() - 1.0) * 100.0).alias("range_pct"),
        )
    )
    return _latest_per_symbol(triggers)
