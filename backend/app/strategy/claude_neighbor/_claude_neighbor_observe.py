"""Minute observations that require manual confirmation before execution."""

import polars as pl


def _prior_daily(bars, daily):
    # Minute prices are raw; only compare them against the previous raw close.
    if daily is None or not {
        "symbol",
        "date",
        "raw_close",
        "high",
        "low",
        "close",
        "amount",
    }.issubset(daily.columns):
        return pl.DataFrame()
    day = bars["datetime"].max().date()
    previous = daily.filter(pl.col("date").cast(pl.Date) < day).sort("symbol", "date")
    if previous.is_empty():
        return pl.DataFrame()
    return (
        previous.group_by("symbol")
        .agg(
            pl.col("date").last().alias("last_date"),
            pl.col("raw_close").last().alias("prior_raw"),
            pl.col("close").last().alias("prior_close"),
            pl.col("high").tail(20).max().alias("base_high"),
            pl.col("low").tail(20).min().alias("base_low"),
            pl.col("close").tail(20).mean().alias("ma20"),
            pl.col("close").tail(60).mean().alias("ma60"),
            pl.col("amount").tail(5).mean().alias("daily_amount"),
            ((pl.col("high") - pl.col("low")) / pl.col("close")).tail(5).mean().alias("amplitude"),
            pl.col("close").count().alias("days"),
        )
        .filter((pl.col("last_date") == previous["date"].max()) & (pl.col("prior_raw") > 0))
    )


def _session(bars):
    if bars.is_empty() or not {
        "symbol",
        "datetime",
        "open",
        "high",
        "low",
        "close",
        "volume",
    }.issubset(bars.columns):
        return pl.DataFrame()
    ts = pl.col("datetime")
    minutes = ts.dt.hour().cast(pl.Int16) * 60 + ts.dt.minute()
    return (
        bars.filter(ts.dt.date() == bars["datetime"].max().date())
        .with_columns(minutes.alias("minute"))
        .filter(
            (pl.col("minute").is_between(571, 690) | pl.col("minute").is_between(781, 900))
            & (pl.col("close") > 0)
            & (pl.col("volume") >= 0)
        )
        .sort("symbol", "datetime")
    )


def filter_trial_reclaim(bars, params, *, daily=None):
    frame = _session(bars)
    if frame.is_empty() or frame["minute"].max() < 880:
        return pl.DataFrame()
    prior = _prior_daily(frame, daily)
    if prior.is_empty():
        return pl.DataFrame()
    base = prior.filter(
        (pl.col("days") >= 20)
        & (pl.col("base_high") <= pl.col("base_low") * 1.18)
        & (pl.col("prior_close") >= pl.col("base_low") * 1.02)
    )
    frame = frame.join(
        base.select(
            "symbol",
            "prior_raw",
            (pl.col("base_high") / pl.col("prior_close") - 1).alias("base_ceiling"),
        ),
        on="symbol",
        how="inner",
    )
    t = pl.col("minute")
    r = pl.col("close") / pl.col("prior_raw") - 1
    # A morning spike must precede a stable mid-morning retreat and a separate tail pickup.
    return (
        frame.group_by("symbol")
        .agg(
            (pl.col("high") / pl.col("prior_raw") - 1).filter(t <= 600).max().alias("trial_high"),
            pl.col("base_ceiling").first(),
            r.filter(t.is_between(610, 630)).min().alias("floor"),
            r.filter(t.is_between(610, 630)).max().alias("ceiling"),
            t.filter(t.is_between(610, 630)).n_unique().alias("held_minutes"),
            pl.col("close").filter(t.is_between(860, 870)).last().alias("before_tail"),
            pl.col("volume").filter(t.is_between(850, 870)).mean().alias("before_volume"),
            pl.col("volume").filter(t >= 871).mean().alias("tail_volume"),
            t.filter(t >= 871).n_unique().alias("tail_minutes"),
            pl.col("close").last(),
            pl.col("datetime").last().alias("last_datetime"),
        )
        .filter(
            pl.col("trial_high").is_between(0.08, 0.10)
            & (pl.col("trial_high") > pl.col("base_ceiling"))
            & (pl.col("floor") >= 0.025)
            & (pl.col("ceiling") <= 0.06)
            & (pl.col("held_minutes") >= 18)
            & (pl.col("tail_minutes") >= 10)
            & (pl.col("close") >= pl.col("before_tail") * 1.015)
            & (pl.col("tail_volume") >= pl.col("before_volume") * 1.30)
        )
        .select("symbol", "close", "last_datetime", pl.col("trial_high").alias("score"))
    )


def filter_intraday_t(bars, params, *, daily=None):
    frame = _session(bars)
    if frame.is_empty():
        return pl.DataFrame()
    prior = _prior_daily(frame, daily)
    if prior.is_empty():
        return pl.DataFrame()
    prior = prior.filter(
        (pl.col("days") >= 60)
        & (pl.col("ma20") > pl.col("ma60"))
        & ((pl.col("daily_amount") >= 200_000_000) | (pl.col("amplitude") >= 0.03))
    )
    candle = (
        frame.filter(pl.col("minute") <= 690)
        .with_columns(((pl.col("minute") + 4) // 5 * 5).alias("bar_end"))
        .group_by("symbol", "bar_end")
        .agg(
            pl.col("minute").n_unique().alias("bars"),
            pl.col("open").first(),
            pl.col("high").max(),
            pl.col("low").min(),
            pl.col("close").last(),
            pl.col("datetime").last().alias("last_datetime"),
        )
        .filter(pl.col("bars") == 5)
        .sort("symbol", "bar_end")
    )
    ticker = "symbol"
    open_at_start = pl.col("open").filter(pl.col("bar_end") == 575).first().over(ticker)
    breadth = (
        candle.with_columns((pl.col("close") / open_at_start - 1).alias("morning_return"))
        .filter(pl.col("morning_return").is_finite())
        .group_by("bar_end")
        .agg(pl.col("morning_return").median().alias("median"), pl.len().alias("coverage"))
        .sort("bar_end")
        .filter(pl.col("coverage") >= 500)
        .with_columns(pl.col("median").shift().alias("previous_median"))
        .filter(
            (pl.col("previous_median") <= -0.007)
            & (pl.col("median") >= pl.col("previous_median") + 0.002)
        )
        .select("bar_end")
    )
    candle = candle.join(prior.select(ticker, "prior_raw"), on=ticker, how="inner")
    low, high, close = pl.col("low"), pl.col("high"), pl.col("close")
    first_low = low.shift(3).over(ticker)
    second_low = low.shift().over(ticker)
    neckline = high.shift(2).over(ticker)
    return (
        candle.with_columns(
            ((pl.col("bar_end") - pl.col("bar_end").shift(4).over(ticker)) == 20).alias(
                "contiguous"
            ),
            (first_low / pl.col("prior_raw") - 1).alias("drop"),
            (second_low / first_low).alias("double_bottom"),
            ((neckline >= first_low * 1.006) & (neckline > second_low) & (close > neckline)).alias(
                "confirmed"
            ),
            (first_low < low.shift(4).over(ticker)).alias("first_trough"),
        )
        .join(breadth, on="bar_end", how="semi")
        .filter(
            pl.col("contiguous")
            & pl.col("first_trough")
            & pl.col("confirmed")
            & (pl.col("drop") <= -0.02)
            & pl.col("double_bottom").is_between(0.995, 1.02)
        )
        .sort("last_datetime")
        .unique(subset=[ticker], keep="first")
        .select(ticker, "close", "last_datetime", (-pl.col("drop")).alias("score"))
    )
