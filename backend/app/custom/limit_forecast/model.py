"""Cohort probabilities fitted to completed, adjacent trading sessions."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import date

import polars as pl

THRESHOLD = 0.20
LEGACY_THRESHOLD = 0.40
MIN_SAMPLES = 30
VARIANTS = ("cohort", "streak", "streak-shrunk", "breadth", "playbook")
CONTEXT_COLUMNS = ("market", "turnover_band", "prior_cohort")
FEATURE_COLUMNS = [
    "symbol",
    "date",
    "raw_close",
    "raw_high",
    "limit_up_price",
    "volume",
    "consecutive_limit_ups",
    "change_pct",
    "quote_ts",
    "turnover_rate",
]
_REQUIRED = {"symbol", "date", "raw_close", "raw_high", "limit_up_price", "volume"}
_BASE_REASONS = {
    "sealed": "当前价格达到涨停判定价",
    "opened": "本交易日触过涨停，当前低于涨停价",
    "near": "当前价格距涨停价不超过 2.5%",
    "rising": "当前涨幅至少 3%，尚未接近涨停",
    "falling": "当前跌幅至少 3%",
    "other": "当前未处于触板或强势上涨形态",
}
_MARKET_NAMES = {"strong": "封板较强", "mixed": "封板分化", "weak": "封板偏弱"}


def features(frame: pl.DataFrame) -> pl.DataFrame:
    if not _REQUIRED.issubset(frame.columns):
        return pl.DataFrame()
    raw, high, limit = (pl.col(name) for name in ("raw_close", "raw_high", "limit_up_price"))
    streak = (
        pl.col("consecutive_limit_ups").fill_null(0)
        if "consecutive_limit_ups" in frame.columns
        else pl.lit(0)
    )
    gain = pl.col("change_pct").fill_null(0) if "change_pct" in frame.columns else pl.lit(0.0)
    turnover = (
        pl.col("turnover_rate").cast(pl.Float64)
        if "turnover_rate" in frame.columns
        else pl.lit(None, dtype=pl.Float64)
    )
    positive = raw >= limit
    state = (
        pl.when(positive)
        .then(pl.lit("sealed"))
        .when(high >= limit)
        .then(pl.lit("opened"))
        .when(raw / limit >= 0.975)
        .then(pl.lit("near"))
        .when(gain >= 0.03)
        .then(pl.lit("rising"))
        .when(gain <= -0.03)
        .then(pl.lit("falling"))
        .otherwise(pl.lit("other"))
    )
    band = (
        pl.when(turnover.is_null() | ~turnover.is_finite() | (turnover <= 0))
        .then(pl.lit("unknown"))
        .when(turnover < 5)
        .then(pl.lit("light"))
        .when(turnover < 20)
        .then(pl.lit("active"))
        .otherwise(pl.lit("heavy"))
        .fill_null("unknown")
    )
    # The same price-limit and tradability checks are used for training and review.
    observed = (
        frame.filter(
            pl.col("symbol").is_not_null()
            & raw.is_finite()
            & high.is_finite()
            & limit.is_finite()
            & (raw > 0)
            & (limit > 0)
            & (pl.col("volume") > 0),
        )
        .select(
            "symbol",
            pl.col("date").cast(pl.Date),
            positive.alias("limit_up"),
            state.alias("cohort"),
            pl.when(positive)
            .then(streak.clip(1, 4))
            .otherwise(pl.lit(0))
            .cast(pl.UInt8)
            .alias("streak"),
            band.alias("turnover_band"),
            turnover.alias("turnover"),
        )
        .unique(["symbol", "date"], keep="last")
    )
    breadth = (
        observed.group_by("date")
        .agg(
            pl.len().alias("market_covered"),
            pl.col("limit_up").sum().alias("market_sealed"),
            (pl.col("cohort") == "opened").sum().alias("market_opened"),
        )
        .with_columns(
            (pl.col("market_opened") / (pl.col("market_sealed") + pl.col("market_opened"))).alias(
                "opened_ratio"
            )
        )
    )
    breadth = breadth.with_columns(
        pl.when(pl.col("market_covered") < 500)
        .then(pl.lit("unknown"))
        .when((pl.col("market_sealed") < 15) | (pl.col("opened_ratio") >= 0.45))
        .then(pl.lit("weak"))
        .when((pl.col("market_sealed") >= 40) & (pl.col("opened_ratio") <= 0.25))
        .then(pl.lit("strong"))
        .otherwise(pl.lit("mixed"))
        .alias("market"),
    )
    return observed.join(breadth, on="date")


def examples(frame: pl.DataFrame, next_days: dict[date, date]) -> pl.DataFrame:
    observed = features(frame)
    if observed.is_empty() or not next_days:
        return pl.DataFrame()
    mapping = pl.DataFrame({"date": list(next_days), "target": list(next_days.values())})
    actual = observed.select(
        "symbol", pl.col("date").alias("target"), pl.col("limit_up").alias("actual")
    )
    prior = observed.select(
        "symbol", pl.col("date").alias("prior_date"), pl.col("cohort").alias("prior_cohort")
    )
    previous_days = mapping.select(
        pl.col("target").alias("date"), pl.col("date").alias("prior_date")
    )
    return (
        observed.join(mapping, on="date")
        .join(actual, on=["symbol", "target"])
        .join(previous_days, on="date", how="left")
        .join(prior, on=["symbol", "prior_date"], how="left")
        .with_columns(pl.col("prior_cohort").fill_null("unknown"))
    )


@dataclass(frozen=True)
class CohortModel:
    broad: dict[str, tuple[int, int]]
    detailed: dict[tuple[str, int], tuple[int, int]]
    prior: float
    variant: str
    breadth: dict[tuple, tuple[int, int]] = field(default_factory=dict)
    playbook: dict[tuple, tuple[int, int]] = field(default_factory=dict)

    def estimate(
        self,
        cohort: str,
        streak: int,
        market: str = "unknown",
        turnover: str = "unknown",
        prior: str = "unknown",
    ) -> tuple[float, int, tuple[str, ...]] | None:
        count, hits = self.broad.get(cohort, (0, 0))
        if count < MIN_SAMPLES:
            return None
        probability = (hits + 20 * self.prior) / (count + 20)
        used = ["cohort"]
        if self.variant != "cohort" and cohort == "sealed":
            fine_count, fine_hits = self.detailed.get((cohort, streak), (0, 0))
            if fine_count >= MIN_SAMPLES:
                shrinkage = 40 if self.variant == "streak" else 120
                probability = (fine_hits + shrinkage * probability) / (fine_count + shrinkage)
                count = fine_count
                used.append("streak")
        if self.variant in ("breadth", "playbook") and market != "unknown":
            refined_count, refined_hits = self.breadth.get((cohort, streak, market), (0, 0))
            if refined_count >= 60:
                probability = (refined_hits + 120 * probability) / (refined_count + 120)
                count = refined_count
                used.append("breadth")
        if self.variant == "playbook" and turnover != "unknown" and prior != "unknown":
            refined_count, refined_hits = self.playbook.get(
                (cohort, streak, turnover, prior), (0, 0)
            )
            if refined_count >= 60:
                probability = (refined_hits + 120 * probability) / (refined_count + 120)
                count = refined_count
                used.append("playbook")
        return probability, count, tuple(used)

    def predict(self, cohort: str, streak: int) -> tuple[float, int] | None:
        estimate = self.estimate(cohort, streak)
        return (estimate[0], estimate[1]) if estimate is not None else None


def reasons(row: dict, used: tuple[str, ...], count: int) -> list[str]:
    cohort, streak = row["cohort"], row["streak"]
    result = [_BASE_REASONS[cohort]]
    if "streak" in used:
        result.append(f"按{'4 板及以上' if streak == 4 else f'{streak} 板'}历史表现估算")
    if row["market"] in _MARKET_NAMES:
        action = "参与概率" if "breadth" in used else "观察"
        result.append(
            f"市场{_MARKET_NAMES[row['market']]}（{action}）：{row['market_sealed']} 只封板，{row['market_opened']} 只触板回落"
        )
    if "playbook" in used:
        prior = {"sealed": "上一交易日封板", "opened": "上一交易日触板未封"}.get(
            row["prior_cohort"], "上一交易日未触板"
        )
        result.append(f"{prior}，当前换手 {row['turnover']:.1f}%（参与概率）")
    elif row["prior_cohort"] == "opened" and cohort == "sealed":
        result.append("上一交易日触板未封，本交易日封板（观察）")
    result.append(f"估算使用 {count} 条已核验的历史同类样本")
    return result


def fit(data: pl.DataFrame, variant: str) -> CohortModel:
    broad = data.group_by("cohort").agg(pl.len().alias("n"), pl.col("actual").sum().alias("hits"))
    detail = data.group_by("cohort", "streak").agg(
        pl.len().alias("n"), pl.col("actual").sum().alias("hits")
    )

    def group_counts(keys: tuple[str, ...]) -> dict[tuple, tuple[int, int]]:
        if not set(keys).issubset(data.columns):
            return {}
        groups = data.group_by(*keys).agg(pl.len(), pl.col("actual").sum())
        return {tuple(row[:-2]): (row[-2], row[-1]) for row in groups.iter_rows()}

    return CohortModel(
        {cohort: (n, hits) for cohort, n, hits in broad.iter_rows()},
        {(cohort, streak): (n, hits) for cohort, streak, n, hits in detail.iter_rows()},
        float(data["actual"].mean() or 0.0),
        variant,
        group_counts(("cohort", "streak", "market")),
        group_counts(("cohort", "streak", "turnover_band", "prior_cohort")),
    )


def scores(incumbent: CohortModel, candidate: CohortModel, data: pl.DataFrame) -> dict | None:
    squared_base = squared_new = 0.0
    hits_base = picks_base = hits_new = picks_new = positives = count = 0
    context = [
        pl.col(name) if name in data.columns else pl.lit("unknown").alias(name)
        for name in CONTEXT_COLUMNS
    ]
    for cohort, streak, actual, *fields in data.select(
        "cohort", "streak", "actual", *context
    ).iter_rows():
        baseline = incumbent.estimate(cohort, streak, *fields)
        proposed = candidate.estimate(cohort, streak, *fields)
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
        "samples": count,
        "positives": positives,
        "brier": squared_new / count,
        "baseline_brier": squared_base / count,
        "hits": hits_new,
        "picks": picks_new,
        "baseline_hits": hits_base,
        "baseline_picks": picks_base,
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
        result = scores(active, replace(active, variant=option), selection)
        if result is not None:
            ranked.append((result["brier"], option))
    if not ranked:
        return None
    option = min(ranked, key=lambda pair: (pair[0], VARIANTS.index(pair[1])))[1]
    stats = scores(active, replace(active, variant=option), final)
    if stats is None:
        return None
    precision = stats["hits"] / max(1, stats["picks"])
    baseline_precision = stats["baseline_hits"] / max(1, stats["baseline_picks"])
    adopted = (
        option != variant
        and stats["samples"] >= 500
        and stats["positives"] >= 20
        and stats["brier"] < stats["baseline_brier"] - 0.00001
        and precision >= baseline_precision
        and stats["hits"] >= stats["baseline_hits"]
    )
    return {
        **stats,
        "candidate": option,
        "variant": option if adopted else variant,
        "adopted": adopted,
    }
