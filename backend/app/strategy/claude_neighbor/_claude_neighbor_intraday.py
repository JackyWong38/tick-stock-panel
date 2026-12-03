"""Minute-based candidates for level touches, repairs and late-session buying."""

import polars as pl


def _session(df):
    if (
        df is None
        or df.is_empty()
        or not {"symbol", "datetime", "open", "high", "low", "close", "volume", "amount"}.issubset(
            df.columns
        )
    ):
        return pl.DataFrame()
    ts = pl.col("datetime")
    minute = ts.dt.hour().cast(pl.Int16) * 60 + ts.dt.minute()
    return (
        df.filter(ts.dt.date() == df["datetime"].max().date())
        .with_columns(minute.alias("minute"))
        .filter(
            (pl.col("minute").is_between(571, 690) | pl.col("minute").is_between(781, 900))
            & (pl.col("close") > 0)
            & (pl.col("volume") >= 0)
        )
        .sort("symbol", "datetime")
    )


def _prior(daily, day):
    required = {"symbol", "date", "open", "close", "raw_close", "ma20", "ma60", "amount"}
    if daily is None or not required.issubset(daily.columns):
        return pl.DataFrame()
    past = daily.filter(pl.col("date").cast(pl.Date) < day).sort("symbol", "date")
    if past.is_empty():
        return pl.DataFrame()
    return (
        past.group_by("symbol")
        .agg(
            pl.col("date").last().alias("previous_date"),
            pl.col("raw_close").last().alias("prior_raw"),
            pl.col("close").last().alias("prior_close"),
            pl.col("ma20").last(),
            pl.col("ma60").last(),
            pl.col("amount").tail(5).mean().alias("prior_amount"),
            (pl.col("amount") / pl.col("amount").rolling_mean(5).shift())
            .tail(3)
            .max()
            .alias("prior_amount_surge"),
            (
                (pl.col("close").shift(4) < pl.col("close").shift(6) * 0.98)
                & (pl.col("close").shift(2) > pl.col("close").shift(4) * 1.02)
                & (pl.col("close") < pl.col("close").shift(4))
                & (pl.col("close") < pl.col("open"))
            )
            .last()
            .alias("abc_pullback"),
            (pl.col("open") / pl.col("close") * pl.col("raw_close")).last().alias("prior_raw_open"),
        )
        .filter((pl.col("previous_date") == past["date"].max()) & (pl.col("prior_raw") > 0))
    )


def _with_limit(frame, daily, name):
    if frame.is_empty() or daily is None or not {"symbol", "date", name}.issubset(daily.columns):
        return pl.DataFrame()
    day = frame["datetime"].max().date()
    limit = daily.filter(pl.col("date").cast(pl.Date) == day).select(
        "symbol", pl.col(name).alias("board_price")
    )
    return frame.join(limit.filter(pl.col("board_price") > 0), on="symbol", how="inner")


def filter_limit_down_rebound(bars, params, *, daily=None):
    frame = _with_limit(_session(bars), daily, "limit_down_price")
    if frame.is_empty():
        return pl.DataFrame()
    prior = _prior(daily, frame["datetime"].max().date())
    if prior.is_empty():
        return pl.DataFrame()
    frame = frame.join(
        prior.filter(pl.col("prior_amount") >= 300_000_000).select("symbol"),
        on="symbol",
        how="semi",
    )
    minute = pl.col("minute")
    at_limit = pl.col("close") <= pl.col("board_price")
    close, amount, volume = pl.col("close"), pl.col("amount"), pl.col("volume")
    return (
        frame.group_by("symbol")
        .agg(
            minute.filter(at_limit).max().alias("last_touch"),
            minute.filter(at_limit).n_unique().alias("locked_minutes"),
            minute.max().alias("last_minute"),
            pl.col("datetime").last().alias("last_datetime"),
            pl.col("board_price").first(),
            close.last(),
            amount.sum(),
            volume.sum(),
        )
        .filter(
            (pl.col("last_minute") >= 885)
            & (pl.col("last_touch") >= 870)
            & (pl.col("last_minute") - pl.col("last_touch") >= 3)
            & (pl.col("locked_minutes") >= 15)
            & (close >= pl.col("board_price") * 1.025)
            & (volume > 0)
            & (close > amount / (volume * 100))
        )
        .select(
            "symbol",
            "close",
            "amount",
            "volume",
            "last_datetime",
            (close / pl.col("board_price") - 1).alias("score"),
        )
    )


def filter_board_reclaim(bars, params, *, daily=None):
    frame = _with_limit(_session(bars), daily, "limit_up_price")
    if frame.is_empty():
        return pl.DataFrame()
    minute, high, close, limit = (
        pl.col("minute"),
        pl.col("high"),
        pl.col("close"),
        pl.col("board_price"),
    )
    frame = frame.with_columns(
        minute.filter(high >= limit).min().over("symbol").alias("first_touch")
    )
    reopened = (minute > pl.col("first_touch")) & (high < limit)
    return (
        frame.group_by("symbol")
        .agg(
            pl.col("first_touch").first(),
            minute.filter(reopened).max().alias("last_reopened"),
            close.tail(2).min().alias("last_two_close"),
            limit.first(),
            minute.max().alias("last_minute"),
            pl.col("datetime").last().alias("last_datetime"),
            close.last(),
            pl.col("volume").sum(),
            pl.col("amount").sum(),
        )
        .filter(
            (pl.col("first_touch") <= 810)
            & (pl.col("last_reopened") <= pl.col("last_minute") - 2)
            & (pl.col("last_two_close") >= limit)
            & (pl.col("volume") > 0)
        )
        .select("symbol", "close", "amount", "volume", "last_datetime")
    )


def filter_three_six_board(bars, params, *, daily=None):
    frame = _with_limit(_session(bars), daily, "limit_up_price")
    if frame.is_empty():
        return pl.DataFrame()
    # The three/six pattern is specified for main-board 10% sessions. Reject
    # days where yesterday's raw close disagrees with the board reference.
    prior = _prior(daily, frame["datetime"].max().date())
    if prior.is_empty():
        return pl.DataFrame()
    frame = frame.join(
        prior.filter(pl.col("ma20") > pl.col("ma60")).select("symbol", "prior_raw"),
        on="symbol",
        how="inner",
    ).filter((pl.col("board_price") - pl.col("prior_raw") * 1.10).abs() <= 0.011)
    close, minute = pl.col("close"), pl.col("minute")
    move = close / pl.col("prior_raw") - 1
    frame = frame.with_columns(
        minute.filter(move.is_between(0.025, 0.039)).min().over("symbol").alias("first_pause")
    )
    frame = frame.with_columns(
        minute.filter(move.is_between(0.055, 0.069) & (minute >= pl.col("first_pause") + 5))
        .min()
        .over("symbol")
        .alias("second_pause")
    )
    first = move.is_between(0.025, 0.039) & minute.is_between(
        pl.col("first_pause"), pl.col("first_pause") + 6
    )
    second = move.is_between(0.055, 0.069) & minute.is_between(
        pl.col("second_pause"), pl.col("second_pause") + 6
    )
    return (
        frame.group_by("symbol")
        .agg(
            minute.filter(first).n_unique().alias("first_minutes"),
            minute.filter(second).n_unique().alias("second_minutes"),
            minute.filter(close >= pl.col("board_price")).min().alias("first_board"),
            pl.col("second_pause").first(),
            (close.last() >= pl.col("board_price").first()).alias("sealed"),
            pl.col("datetime").last().alias("last_datetime"),
            close.last(),
            pl.col("amount").sum(),
            pl.col("volume").sum(),
        )
        .filter(
            (pl.col("first_minutes") >= 4)
            & (pl.col("second_minutes") >= 4)
            & (pl.col("first_board") >= pl.col("second_pause") + 4)
            & (pl.col("first_board") <= 810)
            & pl.col("sealed")
        )
        .select("symbol", "close", "amount", "volume", "last_datetime")
    )


def filter_tail_volume(bars, params, *, daily=None):
    frame = _session(bars)
    if frame.is_empty() or frame["minute"].max() < 885:
        return pl.DataFrame()
    prior = _prior(daily, frame["datetime"].max().date())
    if prior.is_empty():
        return pl.DataFrame()
    trend = prior.filter(
        (pl.col("ma20") > pl.col("ma60")) & (pl.col("prior_close") > pl.col("ma20"))
    )
    minute, close, amount = pl.col("minute"), pl.col("close"), pl.col("amount")
    tail = minute >= 870
    morning = minute <= 600
    middle = minute.is_between(660, 840)
    frame = frame.join(
        trend.select("symbol", "prior_raw", "prior_amount_surge", "abc_pullback", "prior_raw_open"),
        on="symbol",
        how="inner",
    )
    result = (
        frame.group_by("symbol")
        .agg(
            amount.sum(),
            amount.filter(tail).sum().alias("tail_amount"),
            amount.filter(morning).sum().alias("early_amount"),
            close.filter(tail).first().alias("tail_first"),
            close.filter(morning).max().alias("early_high"),
            close.filter(middle).min().alias("middle_low"),
            close.filter(middle).max().alias("middle_high"),
            minute.max().alias("last_minute"),
            pl.col("datetime").last().alias("last_datetime"),
            close.last(),
            pl.col("prior_raw").first(),
            pl.col("prior_amount_surge").first(),
            pl.col("abc_pullback").first(),
            pl.col("prior_raw_open").first(),
            pl.col("open").first().alias("market_open"),
            pl.col("volume").sum(),
        )
        .with_columns(
            (pl.col("tail_amount") / amount).alias("tail_amount_ratio"),
            (close / pl.col("prior_raw") - 1).alias("day_change_pct"),
        )
    )
    base = (
        (pl.col("last_minute") >= 885) & (amount > 0) & pl.col("day_change_pct").is_between(0, 0.06)
    )
    consolidated = (
        (pl.col("prior_amount_surge") >= 1.5)
        & (pl.col("middle_high") <= pl.col("middle_low") * 1.025)
        & (close > pl.col("middle_high"))
    )
    two_ends = (
        (pl.col("early_amount") >= amount * 0.25)
        & (pl.col("early_high") >= pl.col("prior_raw") * 1.02)
        & (close >= pl.col("tail_first") * 1.015)
    )
    accumulated = (pl.col("tail_amount_ratio") >= 0.20) & (close >= pl.col("tail_first") * 0.99)
    c_reclaim = (
        pl.col("abc_pullback")
        & (pl.col("market_open") <= pl.col("prior_raw"))
        & (close > pl.col("prior_raw_open"))
        & (close >= pl.col("tail_first") * 1.015)
        & (pl.col("tail_amount_ratio") >= 0.20)
    )
    return result.filter(base & (accumulated | consolidated | two_ends | c_reclaim)).select(
        "symbol",
        "close",
        "amount",
        "volume",
        "last_datetime",
        pl.col("tail_amount_ratio").alias("score"),
    )
