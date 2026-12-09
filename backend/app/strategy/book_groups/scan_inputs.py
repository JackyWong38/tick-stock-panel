"""Date-pinned auxiliary data for the three book groups' on-demand scanner."""
from __future__ import annotations

import json
import logging
import math
from datetime import date, datetime, time
from pathlib import Path

import polars as pl

from app.market_time import cn_now

logger = logging.getLogger(__name__)
PRICE_HOURLY = "book_price_action_s11_multitimeframe"
SENTIMENT_MINUTE = "book_sentiment_e10"
# W27/W28 retain their independent daily support/exit checks.
ORDER_FLOW_IDS = frozenset(f"book_wyckoff_w{i:02d}" for i in (*range(17, 27), 29))
TRADE_COLUMNS = ("symbol", "timestamp", "price", "volume", "aggressor_side")
MAX_SCAN_TRADES = 2_000_000


def scan_cutoff(day: date) -> datetime:
    now = cn_now()
    close = datetime.combine(day, time(15))
    return min(now.replace(tzinfo=None), close) if day == now.date() else close


def join_dated(frame: pl.DataFrame | None, features: pl.DataFrame) -> pl.DataFrame | None:
    if frame is None or frame.is_empty() or features.is_empty() or not {"symbol", "date"} <= set(frame.columns):
        return frame
    features = features.with_columns(pl.col("date").cast(frame.schema["date"]))
    replaced = set(frame.columns) & set(features.columns) - {"symbol", "date"}
    return frame.drop(*replaced).join(features, on=["symbol", "date"], how="left")


def hourly_features(repo, current: pl.DataFrame, day: date) -> pl.DataFrame:
    from .price_action_intraday import latest_complete_60m_ext

    symbols = current["symbol"].unique().to_list()
    return latest_complete_60m_ext(repo.get_minute_by_dates(symbols, [day]), scan_cutoff(day))


def sentiment_metrics(history: pl.DataFrame, day: date) -> dict:
    from app.price_limits import polars_is_risk_warning_name, polars_price_limit_pct

    needed = {"date", "symbol", "amount", "change_pct", "consecutive_limit_ups", "signal_limit_up"}
    if history.is_empty() or not needed <= set(history.columns):
        return {}
    days = history.filter(pl.col("date") <= day)
    today = days.filter(pl.col("date") == day)
    prior_day = days.filter(pl.col("date") < day)["date"].max()
    if today.is_empty() or prior_day is None:
        return {}
    prior_winners = days.filter((pl.col("date") == prior_day) & pl.col("signal_limit_up").fill_null(False))
    winner_returns = today.filter(pl.col("symbol").is_in(prior_winners["symbol"].implode()))["change_pct"]
    premium = (winner_returns.drop_nans().mean() or 0.0) * 100 if winner_returns.is_finite().any() else None
    st = polars_is_risk_warning_name(pl.col("name")) if "name" in today.columns else pl.lit(False)
    pct = pl.col("price_limit_pct") if "price_limit_pct" in today.columns else polars_price_limit_pct(
        pl.col("symbol"), pl.col("date"), st,
    )
    highest = today.select((pl.col("consecutive_limit_ups") * pct.log1p() / math.log1p(0.1)).max()).item()
    amounts = days.group_by("date").agg(
        pl.col("amount").filter(pl.col("amount").is_finite()).sum().alias("amount"),
    ).sort("date").tail(21)
    baseline = amounts["amount"].head(20)
    volume_ratio = amounts["amount"][-1] / baseline.mean() if (
        amounts.height == 21 and baseline.min() > 0 and amounts["amount"][-1] > 0
    ) else None
    return {
        "yesterday_limit_up_premium_pct": premium,
        "highest_board_equiv": highest,
        "turnover_vs_20d": volume_ratio,
    }


def daily_sentiment_features(repo, current: pl.DataFrame, history: pl.DataFrame, day: date) -> tuple[pl.DataFrame, bool]:
    from .sentiment_context import prepare_sentiment_context
    from .sentiment_rules import INDEX_STATE_FIELD, SENTIMENT_FIELD, YESTERDAY_PREMIUM_FIELD

    metrics = sentiment_metrics(history, day)
    prepared = prepare_sentiment_context(
        repo, current, target_trade_date=day, market_as_of=day, market_metrics=metrics,
        # This branch only computes daily market/sector state.
        auction_benchmark={}, fetch_auction=False,
    )
    market = prepared["market"]
    feature = prepared["daily_features"]
    feature = join_dated(current.select("symbol", "date"), feature)
    return feature.with_columns(
        pl.lit(market["score"]).alias(SENTIMENT_FIELD),
        pl.lit(market["index_state"]).alias(INDEX_STATE_FIELD),
        pl.lit(metrics.get("yesterday_limit_up_premium_pct")).alias(YESTERDAY_PREMIUM_FIELD),
    ), bool(prepared["daily_feature_rows"])


def attach_auction(repo, minutes: pl.DataFrame, daily: pl.DataFrame | None, day: date) -> tuple[pl.DataFrame, bool]:
    from .sentiment_context import attach_e10_minute_features, prepare_sentiment_context
    from .sentiment_rules import filter_e10_observation

    if daily is None or daily.is_empty() or minutes.is_empty():
        return minutes, False
    market_day = daily.filter(pl.col("date") < day)["date"].max()
    if market_day is None:
        return minutes, False
    exact = minutes.filter((pl.col("datetime").dt.date() == day) & (pl.col("datetime") <= scan_cutoff(day)))
    ranked = filter_e10_observation(exact, {})
    candidates = ranked.sort("score", descending=True).head(100)["symbol"].to_list() if not ranked.is_empty() else []
    prepared = prepare_sentiment_context(
        repo, daily.filter(pl.col("date") == market_day), target_trade_date=day, market_as_of=market_day,
        market_metrics=sentiment_metrics(daily, market_day),
        candidate_symbols=candidates,
    )
    return attach_e10_minute_features(minutes, prepared), bool(prepared["auction_snapshot"].get("items"))


def _read_ticks(data_dir: Path, dates: list[date], cutoff: datetime) -> pl.DataFrame:
    root = data_dir / "l2_trades"
    scans = []
    for day in dates:
        path = root / f"date={day.isoformat()}" / "part.parquet"
        if not path.is_file():
            continue
        scan = pl.scan_parquet(path)
        schema = scan.collect_schema()
        stamp = schema.get("timestamp")
        if not set(TRADE_COLUMNS) <= set(schema.names()) or not isinstance(stamp, pl.Datetime) or stamp.time_zone is not None:
            raise ValueError(f"{day} 逐笔分区格式或北京时间字段不符合约定")
        columns = [*TRADE_COLUMNS]
        complete = pl.col("session_complete") if schema.get("session_complete") == pl.Boolean else pl.lit(False)
        scans.append(scan.filter(
            (pl.col("timestamp").dt.date() == day)
            & (pl.col("timestamp") <= cutoff)
            & (pl.col("timestamp").dt.time().is_between(time(9, 30), time(11, 30))
               | pl.col("timestamp").dt.time().is_between(time(13), time(14, 57), closed="left"))
        ).select(*columns, complete.alias("session_complete")))
    if not scans:
        return pl.DataFrame()
    tape = pl.concat(scans, how="vertical_relaxed").head(MAX_SCAN_TRADES + 1).collect()
    if tape.height > MAX_SCAN_TRADES:
        raise ValueError("逐笔数据超过本次面板扫描容量，请按观察标的整理分区后重试")
    return tape


def order_flow_observations(
    repo, day: date, current: pl.DataFrame, history: pl.DataFrame | None, strategy_ids: set[str],
) -> tuple[dict[str, list[dict]], dict[str, list[str]]]:
    from .wyckoff_order_flow import TradeDataError, evaluate_order_flow

    observations: dict[str, list[dict]] = {sid: [] for sid in strategy_ids}
    if history is not None and "date" in history.columns:
        previous = sorted(set(history["date"].drop_nulls().to_list()) - {day})[-4:]
    else:
        previous = []
    cutoff = scan_cutoff(day)
    source_dir = Path(repo.store.data_dir)
    try:
        tape = _read_ticks(source_dir, [*previous, day], cutoff)
    except (OSError, pl.exceptions.PolarsError, ValueError) as exc:
        logger.warning("book order-flow input unavailable: %s", exc)
        return observations, {sid: ["逐笔分区无法读取或超过扫描容量"] for sid in strategy_ids}
    if tape.is_empty():
        return observations, {sid: ["目标日缺少真实逐笔成交分区，等待 Level-2 原始成交数据"] for sid in strategy_ids}

    active = set(tape.filter(pl.col("timestamp").dt.date() == day)["symbol"].to_list())
    if not active:
        return observations, {sid: ["已有历史逐笔，目标日连续竞价逐笔尚未到齐"] for sid in strategy_ids}
    context_path = source_dir / "l2_trades" / f"date={day.isoformat()}" / "context.json"
    try:
        context = json.loads(context_path.read_text(encoding="utf-8"))
        if not isinstance(context, dict):
            context = {}
    except FileNotFoundError:
        context = {}
    except (OSError, ValueError):
        logger.warning("book order-flow structure context unreadable for %s", day)
        context = {}
    today_rows = {row["symbol"]: row for row in current.filter(pl.col("symbol").is_in(active)).iter_rows(named=True)}
    previous_rows = {}
    if previous and history is not None:
        previous_rows = {row["symbol"]: row for row in history.filter(
            (pl.col("date") == previous[-1]) & pl.col("symbol").is_in(active)
        ).iter_rows(named=True)}
    missing: dict[str, int] = dict.fromkeys(strategy_ids, 0)
    for values in tape.filter(pl.col("symbol").is_in(active)).partition_by("symbol"):
        symbol = values["symbol"][0]
        session_complete = cutoff.time() == time(15) and values.filter(
            pl.col("timestamp").dt.date() == day
        )["session_complete"].fill_null(False).all()
        symbol_context = context.get(symbol)
        if not isinstance(symbol_context, dict):
            symbol_context = {}
        dates = set(values["timestamp"].dt.date().unique().to_list())
        symbol_context = {
            **symbol_context,
            "history_complete": bool(previous) and set(previous) <= dates
            and session_complete and values["session_complete"].fill_null(False).all(),
        }
        try:
            rows = evaluate_order_flow(
                values.iter_rows(named=True), requested_date=day, symbol=symbol, tick_size="0.01",
                daily_row=today_rows.get(symbol), previous_daily_row=previous_rows.get(symbol),
                session_complete=session_complete, context=symbol_context,
            )
        except TradeDataError:
            for sid in missing:
                missing[sid] += 1
            continue
        for row in rows:
            sid = row["strategy_id"]
            if sid not in strategy_ids:
                continue
            if row["observation_status"] == "missing":
                missing[sid] += 1
            else:
                observations[sid].append(row)
    notes = {}
    for sid in strategy_ids:
        notes[sid] = [f"真实逐笔覆盖 {len(active)} 只，规则所需条件或字段缺失 {missing[sid]} 只"]
    return observations, notes
