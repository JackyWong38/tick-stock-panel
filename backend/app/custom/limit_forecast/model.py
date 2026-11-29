"""Cohort probabilities fitted to completed, adjacent trading sessions."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date

import polars as pl

THRESHOLD = 0.40
MIN_SAMPLES = 30
VARIANTS = ("cohort", "streak", "streak-shrunk")
FEATURE_COLUMNS = [
    "symbol", "date", "raw_close", "raw_high", "limit_up_price", "volume",
    "consecutive_limit_ups", "change_pct", "quote_ts",
]
_REQUIRED = {"symbol", "date", "raw_close", "raw_high", "limit_up_price", "volume"}


def features(frame: pl.DataFrame) -> pl.DataFrame:
    if not _REQUIRED.issubset(frame.columns):
        return pl.DataFrame()
    raw, high, limit = (pl.col(name) for name in ("raw_close", "raw_high", "limit_up_price"))
    streak = pl.col("consecutive_limit_ups").fill_null(0) if "consecutive_limit_ups" in frame.columns else pl.lit(0)
    gain = pl.col("change_pct").fill_null(0) if "change_pct" in frame.columns else pl.lit(0.0)
    positive = raw >= limit
    state = (
        pl.when(positive).then(pl.lit("sealed"))
        .when(high >= limit).then(pl.lit("opened"))
        .when(raw / limit >= 0.975).then(pl.lit("near"))
        .when(gain >= 0.03).then(pl.lit("rising"))
        .when(gain <= -0.03).then(pl.lit("falling"))
        .otherwise(pl.lit("other"))
    )
    # The same price-limit and tradability checks are used for training and review.
    return frame.filter(
        pl.col("symbol").is_not_null() & raw.is_finite() & high.is_finite()
        & limit.is_finite() & (raw > 0) & (limit > 0) & (pl.col("volume") > 0),
    ).select(
        "symbol", pl.col("date").cast(pl.Date), positive.alias("limit_up"), state.alias("cohort"),
        pl.when(positive).then(streak.clip(1, 4)).otherwise(pl.lit(0)).cast(pl.UInt8).alias("streak"),
    ).unique(["symbol", "date"], keep="last")


def examples(frame: pl.DataFrame, next_days: dict[date, date]) -> pl.DataFrame:
    observed = features(frame)
    if observed.is_empty() or not next_days:
        return pl.DataFrame()
    mapping = pl.DataFrame({"date": list(next_days), "target": list(next_days.values())})
    actual = observed.select("symbol", pl.col("date").alias("target"), pl.col("limit_up").alias("actual"))
    return observed.join(mapping, on="date").join(actual, on=["symbol", "target"])


@dataclass(frozen=True)
class CohortModel:
    broad: dict[str, tuple[int, int]]
    detailed: dict[tuple[str, int], tuple[int, int]]
    prior: float
    variant: str

    def predict(self, cohort: str, streak: int) -> tuple[float, int] | None:
        count, hits = self.broad.get(cohort, (0, 0))
        if count < MIN_SAMPLES:
            return None
        broad = (hits + 20 * self.prior) / (count + 20)
        if self.variant == "cohort" or cohort != "sealed":
            return broad, count
        fine_count, fine_hits = self.detailed.get((cohort, streak), (0, 0))
        if fine_count < MIN_SAMPLES:
            return broad, count
        shrinkage = 40 if self.variant == "streak" else 120
        return (fine_hits + shrinkage * broad) / (fine_count + shrinkage), fine_count


def fit(data: pl.DataFrame, variant: str) -> CohortModel:
    broad = data.group_by("cohort").agg(pl.len().alias("n"), pl.col("actual").sum().alias("hits"))
    detail = data.group_by("cohort", "streak").agg(pl.len().alias("n"), pl.col("actual").sum().alias("hits"))
    return CohortModel(
        {cohort: (n, hits) for cohort, n, hits in broad.iter_rows()},
        {(cohort, streak): (n, hits) for cohort, streak, n, hits in detail.iter_rows()},
        float(data["actual"].mean() or 0.0), variant,
    )


def scores(incumbent: CohortModel, candidate: CohortModel, data: pl.DataFrame) -> dict | None:
    squared_base = squared_new = 0.0
    hits_base = picks_base = hits_new = picks_new = positives = count = 0
    for cohort, streak, actual in data.select("cohort", "streak", "actual").iter_rows():
        baseline = incumbent.predict(cohort, streak)
        proposed = candidate.predict(cohort, streak)
        if baseline is None or proposed is None:
            continue
        count += 1
        base, new = baseline[0], proposed[0]
        squared_base += (base - actual) ** 2
        squared_new += (new - actual) ** 2
        positives += bool(actual)
        picks_base += base > THRESHOLD
        picks_new += new > THRESHOLD
        hits_base += bool(actual) and base > THRESHOLD
        hits_new += bool(actual) and new > THRESHOLD
    if not count:
        return None
    return {
        "samples": count, "positives": positives, "brier": squared_new / count,
        "baseline_brier": squared_base / count, "hits": hits_new, "picks": picks_new,
        "baseline_hits": hits_base, "baseline_picks": picks_base,
    }


def weekly_candidate(data: pl.DataFrame, variant: str) -> dict | None:
    days = data["target"].unique().sort().to_list()
    if len(days) < 24:
        return None
    # Earlier window fits the return frequencies, the middle window picks a variant,
    # and the latest five completed sessions are held out until the final comparison.
    training = data.filter(pl.col("target") < days[-10])
    selection = data.filter(pl.col("target").is_between(days[-10], days[-6]))
    final = data.filter(pl.col("target") >= days[-5])
    active = fit(training, variant)
    ranked = []
    for option in VARIANTS:
        result = scores(active, fit(training, option), selection)
        if result is not None:
            ranked.append((result["brier"], option))
    if not ranked:
        return None
    option = min(ranked)[1]
    stats = scores(active, fit(training, option), final)
    if stats is None:
        return None
    precision = stats["hits"] / max(1, stats["picks"])
    baseline_precision = stats["baseline_hits"] / max(1, stats["baseline_picks"])
    adopted = (
        option != variant and stats["samples"] >= 500 and stats["positives"] >= 20
        and stats["brier"] < stats["baseline_brier"] - 0.00001
        and precision >= baseline_precision and stats["hits"] >= stats["baseline_hits"]
    )
    return {**stats, "candidate": option, "variant": option if adopted else variant, "adopted": adopted}
