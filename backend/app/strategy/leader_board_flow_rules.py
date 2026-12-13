"""Point-in-time first-seal and reseal rules for the observation cards."""
from datetime import datetime, time, timedelta
from typing import NamedTuple

import polars as pl


class FlowSetup(NamedTuple):
    auction_floor_pct: float
    peak_drawdown_pct: float
    above_vwap_pct: float
    same_time_volume_min: float
    seal_amount_min_pct: float
    max_reseal_minutes: int
    reclaim_volume_min: float
    active_delta_min: float


FLOW_DEFAULTS = {
    1: FlowSetup(1.5, 3.0, 65.0, 1.45, 0.5, 4, 1.20, 10.0),
    2: FlowSetup(1.2, 2.5, 75.0, 1.65, 0.8, 3, 1.30, 15.0),
}
GAP_DEFAULTS = {1: (2.0, 6.0, 2.0), 2: (3.0, 7.0, 3.0)}
FIRST_BAR = time(9, 31)
LAST_BAR = time(10, 15)


def _valid_bar(row: dict, limit: float) -> bool:
    keys = ("open", "high", "low", "close", "volume", "amount")
    if not all(row[key] is not None and 0 < row[key] < float("inf") for key in keys):
        return False
    open_, high, low, close, lots, amount = (row[key] for key in keys)
    return (low <= min(open_, close) <= max(open_, close) <= high <= limit + 0.0001
            and low - 0.011 <= amount / (lots * 100) <= high + 0.011)


def _confirmation(group: pl.DataFrame, params: dict, setup: FlowSetup) -> dict | None:
    first = group.row(0, named=True)
    expected = datetime.combine(first["datetime"].date(), FIRST_BAR)
    limit = first["entry_limit_price"]
    auction = first["auction_price"]
    if not _valid_bar(first, limit) or first["open"] >= limit or expected <= first["auction_at"]:
        return None

    money, lots, above_vwap, peak, max_drawdown = 0.0, 0.0, 0, first["open"], 0.0
    sealed = False
    first_open_after_seal = None
    break_low = None
    break_lots, break_bars = 0.0, 0
    for index, row in enumerate(group.iter_rows(named=True), start=1):
        stamp = row["datetime"]
        if stamp != expected or stamp.time() > LAST_BAR or not _valid_bar(row, limit):
            break
        expected += timedelta(minutes=1)
        if row["low"] < auction * (1 - setup.auction_floor_pct / 100):
            break
        # Only highs from completed preceding bars may precede this bar's low.
        max_drawdown = max(max_drawdown, (1 - row["low"] / peak) * 100)
        if max_drawdown > setup.peak_drawdown_pct:
            break
        peak = max(peak, row["high"])
        lots += row["volume"]
        money += row["amount"]
        vwap = money / (lots * 100)
        above_vwap += row["close"] >= vwap - 0.005
        at_limit = round(row["close"] * 100) == round(limit * 100)
        if not at_limit:
            if sealed:
                first_open_after_seal = first_open_after_seal or stamp
                break_low = row["low"] if break_low is None else min(break_low, row["low"])
                break_lots += row["volume"]
                break_bars += 1
            continue
        reseal = first_open_after_seal is not None
        if sealed and not reseal:
            continue
        sealed = True
        if index < 6 and not reseal:
            continue
        reclaim_volume_ratio = None
        if reseal:
            elapsed = (stamp - first_open_after_seal).total_seconds() / 60
            reclaim_volume_ratio = row["volume"] / (break_lots / break_bars)
            if (elapsed > params.get("max_reseal_minutes", setup.max_reseal_minutes) or break_low < vwap * 0.99
                    or reclaim_volume_ratio < setup.reclaim_volume_min):
                return None

        typical = row.get("historical_cum_lots")
        if typical is None or typical <= 0:
            if reseal:
                return None
            continue
        relative = lots / typical
        vwap_support = 100 * above_vwap / index
        seal_amount = row["amount"] / row["prior_amount"] * 100
        recent_flow = row.get("active_delta_pct")
        last_flow = row.get("active_last_minute_delta_pct")
        absorbed = (reseal and recent_flow is not None and -35.0 <= recent_flow < -10.0
                    and last_flow is not None and last_flow >= setup.active_delta_min + 5)
        active_buy = recent_flow is not None and recent_flow >= setup.active_delta_min
        orderflow_pass = (active_buy or absorbed if params.get("require_orderflow", False)
                          else absorbed or recent_flow is None or recent_flow >= -10.0)
        if (index >= 6 and relative >= params.get("same_time_volume_min", setup.same_time_volume_min)
                and vwap_support >= params.get("above_vwap_pct", setup.above_vwap_pct)
                and seal_amount >= setup.seal_amount_min_pct and money / row["prior_amount"] <= 0.65
                and orderflow_pass):
            path = "回封" if reseal else "首封"
            if absorbed:
                flow_text = f"卖压后回封，末分钟主动差 {last_flow:+.1f}%"
            else:
                flow_text = f"主动买卖差 {recent_flow:+.1f}%" if recent_flow is not None else "逐笔方向待核验"
            peers = row.get("peer_above_auction_pct")
            # Limit each contribution so an extreme print cannot dominate the ranking.
            score = (20 + 5 * (4 - row["rank"]) + vwap_support / 5 + 5 * min(relative, 4)
                     + 10 * max(0.0, 1 - max_drawdown / setup.peak_drawdown_pct)
                     + (6 if absorbed else min(max(recent_flow or 0.0, 0.0), 30.0) / 3) + (peers or 0.0) / 20)
            return {
                **row, "last_datetime": stamp, "entry_path": path, "score": round(score, 6),
                "same_time_volume_ratio": round(relative, 4), "vwap_support_pct": round(vwap_support, 2),
                "session_vwap": round(vwap, 4), "peak_drawdown_pct": round(max_drawdown, 4),
                "trigger_amount_prior_pct": round(seal_amount, 4),
                "reclaim_volume_ratio": None if reclaim_volume_ratio is None else round(reclaim_volume_ratio, 4),
                "sell_pressure_recovery": absorbed,
                "observation": (f"{row['member']} · {path} {stamp:%H:%M} · 同时段量 {relative:.2f} 倍 · "
                                f"均价上方 {vwap_support:.0f}% · 回撤 {max_drawdown:.2f}% · {flow_text}"),
            }
        if reseal:
            return None
    return None


def screen_flow(minutes: pl.DataFrame, params: dict, *, boards: int) -> pl.DataFrame:
    required = {"prior_boards", "auction_gap_pct", "auction_amount_ratio_pct", "auction_price", "auction_at", "prior_amount",
                "entry_limit_price", "rank", "member", "symbol", "datetime", "open", "high", "low", "close", "volume", "amount",
                "historical_cum_lots"}
    if not required <= set(minutes.columns):
        return pl.DataFrame()
    gap_min, gap_max, auction_min = GAP_DEFAULTS[boards]
    eligible = minutes.filter(
        (pl.col("prior_boards") == boards)
        & pl.col("auction_gap_pct").is_between(params.get("gap_min", gap_min), params.get("gap_max", gap_max))
        & pl.col("auction_amount_ratio_pct").is_between(params.get("amount_ratio_min", auction_min), 15.0)
    )
    results = []
    for group in eligible.sort(["symbol", "datetime"]).partition_by("symbol"):
        result = _confirmation(group, params, FLOW_DEFAULTS[boards])
        if result is not None:
            results.append(result)
    if not results:
        return pl.DataFrame()
    return pl.DataFrame(results).sort(["score", "last_datetime", "symbol"], descending=[True, False, False])
