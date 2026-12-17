"""Close-time data for WJ02 and WJ04 research screens."""
from __future__ import annotations

from collections import defaultdict
from datetime import date

import polars as pl

from app.price_limits import (
    is_risk_warning_name,
    polars_is_risk_warning_name,
    polars_limit_price,
    polars_price_limit_pct,
)
from app.strategy.wj01_context import _finite, _local_lhb, _symbol, _valid_stock_symbol


def attach_wj02_04_features(repo, current, history, as_of: date, strategy_ids: set[str]):
    """Attach date-matched WJ02/WJ04 hook columns to current and matrix history."""
    need_02 = "book_sentiment_wj02_panic_reversal" in strategy_ids
    need_04 = "book_sentiment_wj04_fold_reversal" in strategy_ids
    if not (need_02 or need_04):
        return current, history, []
    cols = {"symbol", "date", "close", "low", "raw_close", "raw_high", "raw_low", "amount", "turnover_rate"}
    if (current is None or history is None or current.is_empty() or history.is_empty()
            or not cols <= set(current.columns) or not (cols | {"consecutive_limit_ups"}) <= set(history.columns)):
        return current, history, ["WJ02/WJ04 当前或历史行情不完整，候选按数据未就绪处理"]
    day = current.filter(pl.col("date") == as_of).unique(subset=["symbol"], keep="last")
    hist = history.filter(pl.col("date") <= as_of).sort(["symbol", "date"])
    dates = hist["date"].unique().sort().to_list()
    if not dates or dates[-1] != as_of or day.is_empty():
        return current, history, [f"WJ02/WJ04 缺少目标日 {as_of.isoformat()} 行情"]
    instruments = repo.get_instruments()
    if instruments is None or instruments.is_empty() or not {"symbol", "name"} <= set(instruments.columns):
        return current, history, ["WJ02/WJ04 名称维表缺失，ST / 涨跌停无法校验"]
    names = {_symbol(row["symbol"]): str(row["name"] or "") for row in instruments.select("symbol", "name").iter_rows(named=True)}
    day = day.with_columns(pl.col("symbol").replace_strict(names, default=None).alias("name"))
    previous_dates = [value for value in dates if value < as_of]
    if not previous_dates:
        return current, history, ["WJ02/WJ04 缺少 T-1 行情，涨跌停判定不可用"]
    prev = hist.filter(pl.col("date") == previous_dates[-1]).select(
        "symbol", pl.col("close").alias("_prev_close_qfq"),
    ).unique(subset=["symbol"], keep="last")
    instruments_cols = set(instruments.columns)
    float_shares = {}
    if "float_shares" in instruments_cols:
        float_shares = {
            _symbol(row["symbol"]): _finite(row.get("float_shares"))
            for row in instruments.select("symbol", "float_shares").unique(subset=["symbol"], keep="last").to_dicts()
        }
    limits = day.select("symbol", "name", "raw_close", "close").unique(subset=["symbol"], keep="last").join(prev, on="symbol", how="left").with_columns(
        polars_price_limit_pct(pl.col("symbol"), pl.lit(as_of), polars_is_risk_warning_name(pl.col("name"))).alias("_pct")
    ).with_columns(
        (pl.col("_prev_close_qfq") * pl.col("raw_close") / pl.col("close")).alias("_reference_raw"),
    ).with_columns(
        polars_limit_price(pl.col("_reference_raw"), pl.col("_pct"), up=True).alias("_up"),
        polars_limit_price(pl.col("_reference_raw"), pl.col("_pct"), up=False).alias("_down"),
    ).select("symbol", "_up", "_down")
    day = day.join(limits, on="symbol", how="left")
    symbols = {_symbol(value) for value in day["symbol"].to_list() if _valid_stock_symbol(_symbol(value))}
    bars = defaultdict(list)
    bars_frame = hist.filter(pl.col("date").is_in(dates[-62:])).select(
        "symbol", "date", "close", "consecutive_limit_ups",
    )
    for row in bars_frame.iter_rows(named=True):
        symbol = _symbol(row["symbol"])
        if symbol in symbols:
            bars[symbol].append(row)
    for values in bars.values():
        values.sort(key=lambda row: row["date"])
    current_rows = {_symbol(row["symbol"]): row for row in day.to_dicts()}
    top10 = defaultdict(int)
    dates_rows = defaultdict(list)
    for row in hist.filter(pl.col("date").is_in(dates[-20:])).select("date", "symbol", "amount").to_dicts():
        rank_symbol = _symbol(row["symbol"])
        rank_name = names.get(rank_symbol, "")
        if not _valid_stock_symbol(rank_symbol) or not rank_name or is_risk_warning_name(rank_name):
            continue
        if (amount := _finite(row.get("amount"))) is not None:
            dates_rows[row["date"]].append((rank_symbol, amount))
    for values in dates_rows.values():
        for symbol, _ in sorted(values, key=lambda value: (-value[1], value[0]))[:10]:
            top10[symbol] += 1
    leaders = set()
    mainline_ready = False
    if need_02:
        from app.services.market_mainline import load_mainline_history
        for kind in ("concept", "industry"):
            mainline = load_mainline_history(repo.store.data_dir, kind)
            if not mainline.is_empty() and {"date", "leader_symbol"} <= set(mainline.columns):
                mainline_ready = True
                leaders.update(
                    _symbol(symbol) for symbol in mainline.filter(
                        pl.col("date").is_in(dates[-20:])
                    )["leader_symbol"].drop_nulls().to_list()
                )
    amounts = {_symbol(row["symbol"]): _finite(row.get("amount")) for row in day.to_dicts()}
    lhb = _local_lhb(repo.store.data_dir, as_of, amounts)
    output = []
    for symbol, row in current_rows.items():
        values = bars.get(symbol, [])
        name = names.get(symbol, "")
        listing_days = len({item["date"] for item in values})
        board_values = [board for item in values[-60:] if (board := _finite(item.get("consecutive_limit_ups"))) is not None]
        max_board = max(board_values) if board_values else None
        amount, turnover = _finite(row.get("amount")), _finite(row.get("turnover_rate"))
        raw_close, raw_high, raw_low = (_finite(row.get(key)) for key in ("raw_close", "raw_high", "raw_low"))
        float_cap = raw_close * float_shares.get(symbol) if raw_close is not None and float_shares.get(symbol) is not None else None
        up, down = _finite(row.get("_up")), _finite(row.get("_down"))
        change = _finite(row.get("change_pct"))
        if change is None and len(values) >= 2:
            prev_close, last_close = _finite(values[-2].get("close")), _finite(values[-1].get("close"))
            change = last_close / prev_close - 1 if last_close and prev_close and prev_close > 0 else None
        ready = bool(name and not is_risk_warning_name(name) and _valid_stock_symbol(symbol) and listing_days >= 60
                     and max_board is not None and amount is not None and turnover is not None and change is not None
                     and raw_close is not None and raw_high is not None and raw_low is not None and up is not None and down is not None
                     and float_cap is not None and float_cap >= 2e9)
        touch_down = float(raw_low is not None and down is not None and raw_low <= down + 0.005)
        close_down = float(raw_close is not None and down is not None and raw_close <= down + 0.005)
        touch_up = float(raw_high is not None and up is not None and raw_high >= up - 0.005)
        panic_limit = -0.12 if symbol.startswith(("300", "301", "302", "688", "689")) else -0.07
        item = {"symbol": symbol, "date": as_of,
                "wj24_listed_days": float(listing_days) if listing_days >= 60 else float("nan"),
                "wj24_max_board_60d": float(max_board) if max_board is not None else float("nan"),
                "wj24_float_cap": float(float_cap) if float_cap is not None else float("nan"),
                "wj24_hot_rank": float("nan"), "wj24_lhb_light": float(lhb.get(symbol, 50.0)),
                "wj24_lhb_available": float(symbol in lhb)}
        if need_02:
            item.update({"wj02_data_ready": float(ready and mainline_ready), "wj02_limit_touch": touch_down,
                         "wj02_close_at_limit_down": close_down,
                         "wj02_panic_event": float(touch_down > 0.5 or (change is not None and change <= panic_limit)),
                         "wj02_was_theme_leader_20d": float(symbol in leaders),
                         "wj02_amount_top10_days_20d": float(top10.get(symbol, 0)),
                         "wj02_panic_low": float(_finite(row.get("low")) or float("nan"))})
        if need_04:
            reversal_count = 0
            for index in range(max(2, len(values) - 60), len(values)):
                prior_day = values[index - 1]
                down_return = _finite(prior_day.get("change_pct"))
                if down_return is None:
                    close, before = _finite(prior_day.get("close")), _finite(values[index - 2].get("close"))
                    down_return = close / before - 1 if close and before and before > 0 else None
                up_board = (_finite(values[index].get("consecutive_limit_ups")) or 0.0) >= 1
                if down_return is not None and down_return < 0 and up_board:
                    reversal_count += 1
            item.update({"wj04_data_ready": float(ready and len(values) >= 2),
                         "wj04_touched_limit_up": touch_up,
                         "wj04_reverse_count_60d": float(reversal_count) if len(values) >= 2 else float("nan"),
                         "wj04_fold_low": float(_finite(row.get("low")) or float("nan"))})
        output.append(item)
    features = pl.DataFrame(output, strict=False)
    numeric = ["wj24_listed_days", "wj24_max_board_60d", "wj24_float_cap", "wj24_hot_rank", "wj24_lhb_light", "wj24_lhb_available"]
    numeric.extend(["wj02_data_ready", "wj02_limit_touch", "wj02_close_at_limit_down", "wj02_panic_event",
                   "wj02_was_theme_leader_20d", "wj02_amount_top10_days_20d", "wj02_panic_low"] if need_02 else [])
    numeric.extend(["wj04_data_ready", "wj04_touched_limit_up", "wj04_reverse_count_60d", "wj04_fold_low"] if need_04 else [])
    features = features.with_columns(pl.col("date").cast(current.schema["date"]),
                                     *(pl.col(name).cast(pl.Float32, strict=False) for name in numeric))
    from app.strategy.book_groups.scan_inputs import join_dated
    notes = ["热榜缺失时用成交额百分位，龙虎榜只使用目标日本地记录。"]
    if need_02 and not mainline_ready:
        notes.append("WJ02 缺少主线历史，候选按数据未就绪处理。")
    return (
        join_dated(current, features),
        join_dated(history, features),
        notes,
    )
