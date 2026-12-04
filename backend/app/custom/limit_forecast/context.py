"""Forecast signals that are observable by the feature session."""
from __future__ import annotations

from datetime import date

import polars as pl

FACTORS = ("sentiment", "rotation", "strength", "support")


def enrich(
    observed: pl.DataFrame, previous: dict[date, date], membership: pl.DataFrame | None,
) -> pl.DataFrame:
    if observed.is_empty():
        return observed
    sessions = pl.DataFrame({
        "date": list(previous), "previous": list(previous.values()),
    }, schema={"date": pl.Date, "previous": pl.Date})
    market = observed.group_by("date").agg(
        pl.col("gain").median().alias("market_gain"),
        pl.col("gain").count().alias("gain_count"),
        (pl.col("gain") > 0).mean().alias("advancing"),
        pl.col("opened_ratio").first().alias("opened"),
        (pl.col("market_sealed") + pl.col("market_opened")).first().alias("touches"),
    ).with_columns(
        pl.when(pl.col("gain_count") >= 500).then(pl.col("market_gain")).alias("market_gain"),
        pl.when(pl.col("gain_count") >= 500).then(pl.col("advancing")).alias("advancing"),
        pl.when((pl.col("gain_count") >= 500) & (pl.col("touches") >= 15)).then(pl.col("opened")).alias("opened"),
    )
    baseline = market.select(
        pl.col("date").alias("previous"), pl.col("advancing").alias("prior_advancing"),
        pl.col("opened").alias("prior_opened"), pl.col("market_gain").alias("prior_market_gain"),
    )
    market = market.join(sessions, on="date", how="left").join(baseline, on="previous", how="left")
    rows = observed.join(market, on="date", how="left").with_columns(
        (pl.col("advancing") - pl.col("prior_advancing")).alias("advance_delta"),
        (pl.col("opened") - pl.col("prior_opened")).alias("open_delta"),
        (pl.col("gain") - pl.col("market_gain")).alias("relative_gain"),
    )
    advance, opened = pl.col("advance_delta"), pl.col("open_delta")
    relative, location, volume = pl.col("relative_gain"), pl.col("range_position"), pl.col("volume_ratio")
    rows = rows.with_columns(
        pl.when(advance.is_null()).then(pl.lit("unknown"))
        .when((advance >= 0.08) & (opened.fill_null(0) < 0.10)).then(pl.lit("warming"))
        .when((advance <= -0.08) & (opened.fill_null(0) > -0.10)).then(pl.lit("cooling"))
        .when(opened >= 0.15).then(pl.lit("diverging"))
        .otherwise(pl.lit("steady")).alias("sentiment"),
        pl.when(relative.is_null()).then(pl.lit("unknown"))
        .when(relative >= 0.03).then(pl.lit("leading"))
        .when(relative <= -0.03).then(pl.lit("lagging"))
        .otherwise(pl.lit("aligned")).alias("strength"),
        pl.when(location.is_null() | volume.is_null() | pl.col("gain").is_null()).then(pl.lit("unknown"))
        .when(volume < 1.2).then(pl.lit("light"))
        .when((location >= 0.75) & (pl.col("gain") > 0)).then(pl.lit("absorbing"))
        .when((location <= 0.40) & ((pl.col("cohort") == "opened") | (pl.col("gain") < 0))).then(pl.lit("fading"))
        .otherwise(pl.lit("divided")).alias("support"),
    )
    if membership is None or membership.is_empty():
        return rows.with_columns(pl.lit("unknown").alias("rotation"))

    gains = observed.select("symbol", "date", "gain").drop_nulls("gain")
    enrolled = membership.join(sessions, on="date", how="left")
    sectors = (
        enrolled.join(gains, on=["date", "symbol"])
        .join(gains.rename({"date": "previous", "gain": "previous_gain"}), on=["previous", "symbol"])
        .group_by("date", "sector").agg(
            pl.len().alias("sector_sample"), pl.col("gain").median().alias("sector_gain"),
            pl.col("previous_gain").median().alias("prior_sector_gain"),
        )
        .filter(pl.col("sector_sample") >= 8)
    )
    rows = rows.join(membership, on=["date", "symbol"], how="left").join(sectors, on=["date", "sector"], how="left")
    rows = rows.with_columns(
        (pl.col("sector_gain") - pl.col("market_gain")).alias("sector_excess"),
        (pl.col("prior_sector_gain") - pl.col("prior_market_gain")).alias("sector_prior_excess"),
    ).with_columns((pl.col("sector_excess") - pl.col("sector_prior_excess")).alias("sector_delta"))
    excess, delta = pl.col("sector_excess"), pl.col("sector_delta")
    return rows.with_columns(
        pl.when(delta.is_null()).then(pl.lit("unknown"))
        .when((excess >= 0) & (delta >= 0.015)).then(pl.lit("rotating_in"))
        .when((excess <= 0) & (delta <= -0.015)).then(pl.lit("rotating_out"))
        .when(excess >= 0.01).then(pl.lit("firm"))
        .when(excess <= -0.01).then(pl.lit("soft"))
        .otherwise(pl.lit("stable")).alias("rotation"),
    )


def reasons(row: dict, used: tuple[str, ...]) -> list[str]:
    result = []
    if (delta := row.get("advance_delta")) is not None:
        state = {"warming": "升温", "cooling": "降温", "diverging": "分歧加大", "steady": "相对平稳"}[row["sentiment"]]
        opened = row.get("open_delta")
        opened_text = f"，炸板率变化 {opened * 100:+.1f} 个百分点" if opened is not None else ""
        action = "参与概率" if "sentiment" in used else "观察"
        result.append(f"市场情绪{state}（{action}），较上一交易日上涨家数占比变化 {delta * 100:+.1f} 个百分点{opened_text}")
    if (sector_delta := row.get("sector_delta")) is not None:
        action = "参与概率" if "rotation" in used else "观察"
        result.append(
            f"{row['sector']}轮动（{action}），较全市场中位涨跌幅 {row['sector_excess'] * 100:+.1f} 个百分点"
            f"，相对强度较前一交易日变化 {sector_delta * 100:+.1f} 个百分点"
        )
    if (relative := row.get("relative_gain")) is not None:
        action = "参与概率" if "strength" in used else "观察"
        result.append(f"个股强度（{action}），较全市场中位涨跌幅 {relative * 100:+.1f} 个百分点")
    if row.get("support", "unknown") != "unknown":
        state = {"absorbing": "活跃成交、价格靠近日内高位", "fading": "活跃成交、价格回落至区间下部",
                 "light": "成交量比偏低", "divided": "量价表现分化"}[row["support"]]
        action = "参与概率" if "support" in used else "观察"
        result.append(
            f"量价承接代理（{action}），{state}，量比 {row['volume_ratio']:.2f}，"
            f"价格在日内区间的 {row['range_position'] * 100:.0f}% 位置"
        )
    return result
