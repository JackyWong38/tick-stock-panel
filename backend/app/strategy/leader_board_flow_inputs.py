"""Prepare same-clock volume and verified aggressor data for the enhanced screener."""

from datetime import date, datetime, timedelta
from pathlib import Path

import polars as pl

from app.market_time import cn_now
from app.strategy.leader_board_flow_rules import FIRST_BAR, LAST_BAR

MIN_HISTORY_SESSIONS = 3
MAX_TAPE_ROWS = 500_000
_MINUTE_KEYS = ["symbol", "datetime"]


def historical_volume(frame: pl.DataFrame, days: list[date]) -> pl.DataFrame:
    schema = {"symbol": pl.String, "clock": pl.Time, "historical_cum_lots": pl.Float64, "history_sessions": pl.UInt32}
    if not {"symbol", "datetime", "volume"} <= set(frame.columns):
        return pl.DataFrame(schema=schema)
    session = ["symbol", "session"]
    morning = frame.with_columns(
        pl.col("datetime").dt.date().alias("session"), pl.col("datetime").dt.time().alias("clock"),
    ).filter(
        pl.col("session").is_in(days), pl.col("clock").is_between(FIRST_BAR, LAST_BAR),
    ).sort(*session, "datetime").with_columns(
        pl.col("datetime").cum_count().over(session).alias("sequence"),
        pl.col("volume").cum_sum().over(session).cast(pl.Float64).alias("cum_lots"),
    )
    minute_ns = 60 * 10**9
    clock_ns = pl.col("clock").cast(pl.Int64)
    minutes_from_first = clock_ns // minute_ns - (9 * 60 + 31) + 1
    intact = (
        (pl.col("sequence") == minutes_from_first) & ((clock_ns % minute_ns) == 0)
        & (pl.len().over("symbol", "datetime") == 1)
        & pl.col("volume").is_finite().fill_null(False) & (pl.col("volume") > 0).fill_null(False)
    )
    return morning.filter(intact.cast(pl.UInt8).cum_min().over(session) == 1).group_by(
        "symbol", "clock",
    ).agg(
        pl.col("cum_lots").median().alias("historical_cum_lots"), pl.len().alias("history_sessions"),
    ).filter(pl.col("history_sessions") >= MIN_HISTORY_SESSIONS)


def read_tape(data_dir: Path, symbols: list[str], day: date, cutoff: datetime) -> pl.DataFrame:
    path = data_dir / "l2_trades" / f"date={day}" / "part.parquet"
    if not path.is_file():
        return pl.DataFrame()
    required = {"symbol", "trade_id", "timestamp", "received_at", "price", "volume", "aggressor_side", "aggressor_method"}
    try:
        scan = pl.scan_parquet(path, glob=False)
        schema = scan.collect_schema()
        if not required <= set(schema.names()) or not schema["volume"].is_integer() or not schema["price"].is_numeric():
            return pl.DataFrame()
        for name in ("timestamp", "received_at"):
            if not isinstance(schema[name], pl.Datetime) or schema[name].time_zone is not None:
                return pl.DataFrame()
        frame = scan.select(*sorted(required)).filter(
            pl.col("symbol").is_in(symbols), pl.col("timestamp").dt.date() == day,
            pl.col("timestamp") >= datetime.combine(day, FIRST_BAR) - timedelta(minutes=1),
            pl.col("received_at") <= min(cutoff, datetime.combine(day, LAST_BAR)),
        ).head(MAX_TAPE_ROWS + 1).collect()
        return frame if frame.height <= MAX_TAPE_ROWS else pl.DataFrame()
    except (OSError, pl.exceptions.PolarsError):
        return pl.DataFrame()


def aggressor_minutes(minutes: pl.DataFrame, tape: pl.DataFrame) -> pl.DataFrame:
    schema = {"symbol": pl.String, "datetime": pl.Datetime("us"), "active_delta_pct": pl.Float64,
              "aggressor_coverage_pct": pl.Float64, "active_last_minute_delta_pct": pl.Float64}
    if tape.is_empty() or minutes.is_empty() or "volume" not in minutes.columns:
        return pl.DataFrame(schema=schema)
    rows = []
    for keys, trades in tape.partition_by("symbol", as_dict=True).items():
        symbol = keys[0]
        bars = minutes.filter(pl.col("symbol") == symbol).sort("datetime")
        for idx in range(2, bars.height):
            trailing = bars.slice(idx - 2, 3)
            stamp = trailing[-1, "datetime"]
            start = stamp - timedelta(minutes=3)
            if trailing[0, "datetime"] != start + timedelta(minutes=1) or trailing[1, "datetime"] != start + timedelta(minutes=2):
                continue
            quantities = trailing["volume"].to_list()
            if any(value is None or not 0 < value < float("inf") for value in quantities):
                continue
            window = trades.filter(
                pl.col("timestamp") >= start, pl.col("timestamp") < stamp, pl.col("received_at") <= stamp,
            )
            if (window.height < 10 or window["trade_id"].null_count() or window["trade_id"].n_unique() != window.height
                    or not window.select(
                        (pl.col("received_at") >= pl.col("timestamp"))
                        & pl.col("price").is_finite() & (pl.col("price") > 0)
                        & (pl.col("volume") > 0) & pl.col("aggressor_side").is_in(["buy", "sell", "unknown"])
                        & ((pl.col("aggressor_method") == "orderbook_replay")
                           | ((pl.col("aggressor_method") == "exchange_flag") & pl.col("symbol").str.ends_with(".SH"))),
                    ).to_series().fill_null(False).all()):
                continue
            delta, coverage = _reconciled_delta(window, sum(quantities) * 100)
            if delta is not None:
                last = window.filter(pl.col("timestamp") >= stamp - timedelta(minutes=1))
                last_delta, _ = _reconciled_delta(last, quantities[-1] * 100) if last.height >= 3 else (None, None)
                rows.append({"symbol": symbol, "datetime": stamp, "active_delta_pct": delta,
                             "aggressor_coverage_pct": coverage, "active_last_minute_delta_pct": last_delta})
    return pl.DataFrame(rows, schema=schema)


def _reconciled_delta(trades: pl.DataFrame, expected: float) -> tuple[float | None, float | None]:
    total = trades["volume"].sum()
    if not 0.95 * expected <= total <= 1.05 * expected:
        return None, None
    side = pl.col("aggressor_side")
    buy, sell = trades.select(
        pl.col("volume").filter(side == "buy").sum().alias("buy"),
        pl.col("volume").filter(side == "sell").sum().alias("sell"),
    ).row(0)
    known = buy + sell
    if known < 0.9 * total:
        return None, None
    return 100 * (buy - sell) / known, 100 * known / total


def enrich_minutes(repo, frame: pl.DataFrame, day: date) -> tuple[pl.DataFrame, str]:
    from app.services.data_integrity import _trading_calendar

    cutoff = cn_now().replace(tzinfo=None)
    if day == cutoff.date():
        frame = frame.filter(pl.col("datetime") < cutoff.replace(second=0, microsecond=0))
    if frame.is_empty():
        return frame, "等待当前分钟结束并进入下一分钟"
    symbols = frame["symbol"].unique().to_list()
    days = sorted(session for session in (_trading_calendar() or ()) if session < day)[-5:]
    history = repo.get_minute_for_backtest(symbols, days)
    reference = historical_volume(history, days)
    tape = read_tape(repo.store.data_dir, symbols, day, cutoff)
    flow = aggressor_minutes(frame, tape)
    above_auction = pl.col("close") >= pl.col("auction_price")
    # This uses only the other prequalified candidates at the same completed minute.
    peer_key = ["member", "datetime"]
    candidate = frame.with_columns(
        pl.len().over(peer_key).alias("_peer_rows"), pl.col("symbol").n_unique().over(peer_key).alias("_peer_symbols"),
        above_auction.cast(pl.Int64).sum().over(peer_key).alias("_peer_strong"),
    ).with_columns(
        pl.when((pl.col("_peer_symbols") >= 3) & (pl.col("_peer_symbols") == pl.col("_peer_rows")))
        .then(100 * (pl.col("_peer_strong") - above_auction.cast(pl.Int64)) / (pl.col("_peer_symbols") - 1))
        .alias("peer_above_auction_pct"),
    ).drop("_peer_rows", "_peer_symbols", "_peer_strong")
    result = candidate.with_columns(pl.col("datetime").dt.time().alias("clock")).join(
        reference, on=["symbol", "clock"], how="left",
    ).drop("clock").join(flow.cast({"datetime": frame.schema["datetime"]}), on=_MINUTE_KEYS, how="left")
    ready = result.filter(pl.col("historical_cum_lots").is_not_null())["symbol"].n_unique()
    tracked = flow["symbol"].n_unique()
    return result, f"同刻量基准 {ready}/{len(symbols)} 只，有可对账主动方向窗口 {tracked}/{len(symbols)} 只"
