"""Pure screening rule shared by the TSP strategy resources."""
from datetime import datetime, time, timedelta
from typing import NamedTuple

import polars as pl

FIRST_BAR = time(9, 31)
LAST_ENTRY = time(10, 15)


class Setup(NamedTuple):
    gap_min: float
    gap_max: float
    amount_ratio_min: float


DEFAULTS = {1: Setup(2.0, 6.0, 2.0), 2: Setup(3.0, 7.0, 3.0)}


def screen(minutes: pl.DataFrame, params: dict, *, boards: int) -> pl.DataFrame:
    required = {"prior_boards", "auction_gap_pct", "auction_amount_ratio_pct", "auction_price", "auction_at",
                "entry_limit_price", "rank", "limit_up_count", "member", "symbol", "datetime", "open", "high", "low", "close"}
    if not required <= set(minutes.columns):
        return pl.DataFrame()
    setup = DEFAULTS[boards]
    eligible = minutes.filter(
        (pl.col("prior_boards") == boards)
        & pl.col("auction_gap_pct").is_between(params.get("gap_min", setup.gap_min), params.get("gap_max", setup.gap_max))
        & pl.col("auction_amount_ratio_pct").is_between(params.get("amount_ratio_min", setup.amount_ratio_min), 15.0)
    )
    results = []
    for group in eligible.sort(["symbol", "datetime"]).partition_by("symbol"):
        first = group.row(0, named=True)
        expected = datetime.combine(first["datetime"].date(), FIRST_BAR)
        opened_below = first["open"] < first["entry_limit_price"] if first["open"] is not None else False
        if not opened_below or expected <= first["auction_at"]:
            continue
        for row in group.iter_rows(named=True):
            prices = [row[key] for key in ("open", "high", "low", "close")]
            if row["datetime"] != expected or not all(x is not None and (-float("inf") < x < float("inf")) and x > 0 for x in prices):
                break
            open_, high, low, close = prices
            limit = row["entry_limit_price"]
            if not low <= min(open_, close) <= max(open_, close) <= high <= limit:
                break
            if low < row["auction_price"] * 0.98:
                break  # Loss of auction support before confirmation.
            expected += timedelta(minutes=1)
            if round(close * 100) == round(limit * 100):
                score = (15 * (4 - row["rank"]) + 5 * min(row["limit_up_count"], 5)
                         + 2 * min(row["auction_amount_ratio_pct"], 10) + row["auction_gap_pct"])
                observation = (
                    f"{row['member']} · 竞价高开 {row['auction_gap_pct']:.2f}% · "
                    f"竞价额占昨额 {row['auction_amount_ratio_pct']:.2f}% · "
                    f"{row['datetime']:%H:%M} 分钟封板 · 涨停参考 {limit:.2f} 元 · 排队待核验"
                )
                results.append({**row, "last_datetime": row["datetime"], "score": score,
                                "observation": observation,
                                "observation_status": "已观察到分钟封板，排队与成交待核验"})
                break
    if not results:
        return pl.DataFrame()
    return pl.DataFrame(results).sort(["score", "last_datetime", "symbol"], descending=[True, False, False])
