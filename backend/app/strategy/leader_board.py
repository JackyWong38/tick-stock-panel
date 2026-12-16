"""Time-pinned screening and exit decisions for two A-share promotion setups."""
from __future__ import annotations

import math
from datetime import date, datetime, time, timedelta
from functools import lru_cache

import polars as pl

from app.market_time import CN_TZ, cn_now
from app.price_limits import polars_limit_price
from app.services.minute_adjust import minute_basis_is_raw
from app.strategy.book_groups.sentiment_context import _final_auction_ready, load_auction_snapshot
from app.strategy.leader_board_rules import FIRST_BAR, LAST_ENTRY

STRATEGIES = {"leader_board_1_to_2": 1, "leader_board_2_to_3": 2}
FLOW_STRATEGIES = {"leader_board_1_to_2_flow": 1, "leader_board_2_to_3_flow": 2}
STRATEGY_IDS = (*STRATEGIES, *FLOW_STRATEGIES)
AUCTION_START = time(9, 25)
OPEN = time(9, 30)
THEMES = "tsp_concept_mainline_leaders"
STOP_LOSS_RATIO = 0.96
WEAK_OPEN_RATIO = 0.97
TRAILING_ACTIVATE_RATIO = 1.05
TRAILING_DRAWDOWN_RATIO = 0.975
MAX_HOLD_START = time(14, 50)
UNPROMOTED_START = time(10, 30)


@lru_cache(maxsize=32)
def _published_sessions(day: date) -> frozenset[date]:
    from tivelo_contracts.errors import TiveloError
    from tivelo_market_cn.calendar import CNCalendar
    from tivelo_market_cn.presets import compile_calendar, installed_calendar_presets

    start = day - timedelta(days=21)
    as_of = datetime.combine(day, AUCTION_START, CN_TZ)
    for preset in installed_calendar_presets():
        try:
            version = compile_calendar(preset, venue_id="XSHG", start=start, end=day)
            sessions = CNCalendar(version).trading_days(start, day, as_of=as_of)
        except TiveloError:
            continue
        return frozenset(session.trading_date for session in sessions)
    return frozenset()


def trading_sessions(day: date) -> set[date] | frozenset[date]:
    from app.services.data_integrity import _trading_calendar

    calendar = _trading_calendar()
    if calendar and min(calendar) <= day <= max(calendar):
        return calendar
    # The provider's rolling list can be unavailable or end before the live session.
    # A versioned exchange calendar can still prove the immediately preceding session.
    return _published_sessions(day)


def prior_pool(daily: pl.DataFrame, themes: pl.DataFrame, previous: date) -> pl.DataFrame:
    required = {"date", "symbol", "name", "consecutive_limit_ups", "raw_high", "raw_low", "raw_close",
                "amount", "turnover_rate", "limit_up_price", "limit_down_price"}
    if not required <= set(daily.columns) or not {"symbol", "rank", "limit_up_count", "member"} <= set(themes.columns):
        return pl.DataFrame()
    market = daily.filter(
        (pl.col("date") == previous)
        & pl.col("symbol").str.contains(r"^(?:60\d{4}\.SH|00\d{4}\.SZ)$")
        & pl.col("name").is_not_null()
        & ~pl.col("name").str.contains(r"(?i)ST|退")
        & pl.col("limit_up_price").is_finite() & pl.col("limit_down_price").is_finite()
        & pl.col("raw_high").is_finite() & pl.col("raw_low").is_finite()
        & pl.col("raw_close").is_finite() & (pl.col("raw_low") > 0)
        & pl.col("raw_close").is_between(pl.col("raw_low"), pl.col("raw_high"))
    )
    up = pl.col("raw_close") >= pl.col("limit_up_price")
    down = pl.col("raw_close") <= pl.col("limit_down_price")
    touched = pl.col("raw_high") >= pl.col("limit_up_price")
    closes, declines, touches = market.select(
        up.sum().alias("up"), down.sum().alias("down"), touched.sum().alias("touched"),
    ).row(0)
    if not touches or closes <= declines or closes / touches < 0.55:
        return pl.DataFrame()
    leaders = themes.filter(
        (pl.col("rank") <= 3) & (pl.col("rank") >= 1) & (pl.col("limit_up_count") >= 2)
        & pl.col("member").is_not_null() & (pl.col("member").str.len_chars() > 0)
    ).sort(["rank", "limit_up_count", "member"], descending=[False, True, False]).unique("symbol", keep="first")
    return market.filter(
        up & pl.col("consecutive_limit_ups").is_in([1, 2])
        & (pl.col("raw_high") > pl.col("raw_low"))
        & pl.col("amount").is_finite() & (pl.col("amount") >= 100_000_000)
        & pl.col("turnover_rate").is_finite() & pl.col("turnover_rate").is_between(3.0, 35.0)
    ).select(
        "symbol", "name", pl.col("consecutive_limit_ups").alias("prior_boards"),
        pl.col("raw_close").alias("prior_close"), pl.col("amount").alias("prior_amount"),
        pl.col("turnover_rate").alias("prior_turnover_pct"),
    ).join(leaders.select("symbol", "rank", "limit_up_count", "member"), on="symbol", how="inner")


def auction_features(pool: pl.DataFrame, payload: dict, day: date, cutoff: datetime) -> pl.DataFrame:
    if pool.is_empty() or payload.get("trade_date") != day.isoformat():
        return pl.DataFrame()
    allowed = set(pool["symbol"].to_list())
    rows = []
    for wrapper in payload.get("items", []):
        if not isinstance(wrapper, dict) or not _final_auction_ready(wrapper.get("auction_phase"), wrapper.get("data_status")):
            continue
        item = wrapper.get("item") or {}
        if not isinstance(item, dict):
            continue
        symbol = item.get("thscode")
        name = item.get("name")
        if not isinstance(symbol, str) or symbol not in allowed or not isinstance(name, str) or not name.strip():
            continue
        if "ST" in name.upper() or "退" in name:
            continue
        try:
            source_at = datetime.fromtimestamp(int(wrapper["timestamp"]) / 1000, CN_TZ).replace(tzinfo=None)
            received = datetime.fromisoformat(wrapper["received_at"])
            if received.tzinfo is None:
                continue
            stamp = received.astimezone(CN_TZ).replace(tzinfo=None)
            price, reference, amount = (float(item[key]) for key in ("auction_price", "pre_close_price", "auction_amount"))
        except (KeyError, ValueError, TypeError, OSError, OverflowError):
            continue
        if (source_at.date() != day or stamp.date() != day or not AUCTION_START <= source_at.time() < OPEN
                or not AUCTION_START <= stamp.time() < OPEN or stamp > cutoff
                or abs(stamp - source_at) > timedelta(seconds=30)):
            continue
        if not all(math.isfinite(value) and value > 0 for value in (price, reference, amount)):
            continue
        rows.append({"symbol": symbol, "auction_at": stamp, "auction_price": price,
                     "auction_reference": reference, "auction_amount": amount})
    if not rows:
        return pl.DataFrame()
    return pool.join(pl.DataFrame(rows).unique("symbol", keep="none"), on="symbol", how="inner").filter(
        # Corporate actions and reference mismatches need a separate execution path.
        (pl.col("auction_reference") - pl.col("prior_close")).abs() < 0.005
    ).with_columns(
        ((pl.col("auction_price") / pl.col("auction_reference") - 1) * 100).round(6).alias("auction_gap_pct"),
        (pl.col("auction_amount") / pl.col("prior_amount") * 100).round(6).alias("auction_amount_ratio_pct"),
        polars_limit_price(pl.col("auction_reference"), pl.lit(0.10), up=True).alias("entry_limit_price"),
    ).filter(pl.col("auction_price") < pl.col("entry_limit_price"))


def prepare_auction(repo, daily: pl.DataFrame | None, day: date, now: datetime) -> tuple[pl.DataFrame, str]:
    cutoff = min(now, datetime.combine(day, time(15)))
    if cutoff < datetime.combine(day, AUCTION_START) or daily is None or daily.is_empty() or "date" not in daily.columns:
        return pl.DataFrame(), "等待前收日线或目标日 09:25 竞价终态"
    prior = daily.filter(pl.col("date") < day)["date"].max()
    if prior is None:
        return pl.DataFrame(), "缺少上一交易日截面"
    calendar = trading_sessions(day)
    if not calendar or day not in calendar or max((d for d in calendar if d < day), default=None) != prior:
        return pl.DataFrame(), "无法核对上一交易日或日线截面滞后"
    data_dir = repo.store.data_dir
    path = data_dir / "ext_data" / THEMES / "timeseries" / f"date={prior}" / "part.parquet"
    try:
        themes = pl.read_parquet(path, glob=False)
        themes = themes.filter(pl.col("trade_date").cast(pl.String) == prior.isoformat())
    except (OSError, pl.exceptions.PolarsError):
        return pl.DataFrame(), "缺少上一交易日同日题材主线归档"
    pool = prior_pool(daily, themes, prior)
    if pool.is_empty():
        return pl.DataFrame(), "前收连板、换手、主线或市场宽度条件未满足"
    if pool.height > 100:
        return pl.DataFrame(), "竞价来源覆盖上限 100 只，等待完整候选池数据"
    allow_request = day == now.date() and AUCTION_START <= now.time() < OPEN
    payload = load_auction_snapshot(data_dir, target_trade_date=day, candidate_symbols=pool["symbol"].to_list(),
                                    allow_request=allow_request)
    if allow_request:
        cutoff = cn_now().replace(tzinfo=None)
    auction = auction_features(pool, payload, day, cutoff)
    if auction.is_empty():
        return pl.DataFrame(), "无目标日 09:25–09:30 可用竞价终态，或昨收参考价不一致"
    if auction.height != pool.height:
        return pl.DataFrame(), f"竞价终态或有效基准仅覆盖 {auction.height}/{pool.height} 只，本次筛选暂停"
    return auction, f"已核对 {auction.height} 只前收与竞价终态，仅输出选股观察"


def prepare_scan(repo, daily: pl.DataFrame | None, day: date, *, minute_loader=None) -> tuple[pl.DataFrame, str]:
    now = cn_now().replace(tzinfo=None)
    cutoff = min(now, datetime.combine(day, time(15)))
    auction, note = prepare_auction(repo, daily, day, now)
    if auction.is_empty():
        return auction, note
    if cutoff.time() < FIRST_BAR:
        return pl.DataFrame(), f"已采集 {auction.height} 只竞价终态，等待 09:31 首根完整分钟线"
    symbols = sorted(auction["symbol"].to_list())
    minutes = minute_loader(symbols) if minute_loader is not None else pl.DataFrame()
    if minutes.is_empty():
        if not minute_basis_is_raw(repo.store.data_dir):
            return pl.DataFrame(), "缺少已标记为原始价格的目标日分钟数据"
        minutes = repo.get_minute_for_backtest(symbols, [day])
    if minutes.is_empty():
        return minutes, "等待目标日未复权分钟 K 线"
    # Use only the confirmed minute prefix. 09:30 is commonly an opening snapshot.
    minutes = minutes.filter(
        (pl.col("datetime").dt.date() == day) & (pl.col("datetime") <= cutoff)
        & pl.col("datetime").dt.time().is_between(FIRST_BAR, LAST_ENTRY)
    )
    return minutes.join(auction, on="symbol", how="inner"), note


def exit_decision(*, as_of: datetime, first_sell_day: date, sellable_qty: int, forced_exit_pending: bool,
                  mark: float, entry_price: float, peak_since_sellable: float, prior_close: float | None,
                  entry_day_sealed: bool | None, session_age: int, current_limit: float,
                  entry_day_close: float | None = None, entry_limit: float | None = None) -> dict | None:
    """Return the original exit rule and its evaluated threshold as one decision."""
    if as_of.date() < first_sell_day or sellable_qty <= 0 or not (
        OPEN <= as_of.time() < time(11, 30) or time(13) <= as_of.time() < time(14, 57)
    ):
        return None
    if not all(math.isfinite(x) and x > 0 for x in (mark, entry_price, peak_since_sellable, current_limit)):
        return None
    if forced_exit_pending:
        return {"reason": "续报未完成退出", "threshold": {"kind": "pending_exit"}}
    stop_price = entry_price * STOP_LOSS_RATIO
    if mark <= stop_price:
        return {"reason": "保护止损", "threshold": {
            "kind": "price", "operator": "<=", "price": stop_price,
            "basis_price": entry_price, "ratio": STOP_LOSS_RATIO,
        }}
    weak_price = prior_close * WEAK_OPEN_RATIO if (
        prior_close is not None and math.isfinite(prior_close) and prior_close > 0
    ) else None
    weak_open = weak_price is not None and mark <= weak_price
    if session_age == 1 and (entry_day_sealed is False or weak_open):
        return {"reason": "买入日炸板或次日转弱", "threshold": {
            "kind": "weak_exit", "weak_open_price": weak_price,
            "weak_open_ratio": WEAK_OPEN_RATIO,
            "entry_day_sealed": entry_day_sealed,
            "entry_day_close": entry_day_close,
            "entry_limit": entry_limit,
            "prior_close": prior_close,
            "weak_open_triggered": weak_open,
        }}
    activation_price = entry_price * TRAILING_ACTIVATE_RATIO
    trailing_price = peak_since_sellable * TRAILING_DRAWDOWN_RATIO
    if peak_since_sellable >= activation_price and mark <= trailing_price:
        return {"reason": "盈利回撤", "threshold": {
            "kind": "trailing_price", "operator": "<=", "price": trailing_price,
            "activation_price": activation_price, "peak_price": peak_since_sellable,
            "activation_ratio": TRAILING_ACTIVATE_RATIO,
            "drawdown_ratio": TRAILING_DRAWDOWN_RATIO,
        }}
    if as_of.time() >= MAX_HOLD_START and session_age >= 2:
        return {"reason": "持有到期", "threshold": {
            "kind": "time", "operator": ">=", "time": MAX_HOLD_START.isoformat(),
            "minimum_session_age": 2,
        }}
    if as_of.time() >= UNPROMOTED_START and mark < current_limit:
        return {"reason": "未晋级到时退出", "threshold": {
            "kind": "price_and_time", "operator": "<", "price": current_limit,
            "time": UNPROMOTED_START.isoformat(),
        }}
    return None


def exit_reason(*, as_of: datetime, first_sell_day: date, sellable_qty: int, forced_exit_pending: bool,
                mark: float, entry_price: float, peak_since_sellable: float, prior_close: float | None,
                entry_day_sealed: bool | None, session_age: int, current_limit: float) -> str | None:
    """Decision only. An executable quote and broker acknowledgement are separate."""
    decision = exit_decision(
        as_of=as_of, first_sell_day=first_sell_day, sellable_qty=sellable_qty,
        forced_exit_pending=forced_exit_pending, mark=mark, entry_price=entry_price,
        peak_since_sellable=peak_since_sellable, prior_close=prior_close,
        entry_day_sealed=entry_day_sealed, session_age=session_age, current_limit=current_limit,
    )
    return decision["reason"] if decision else None
