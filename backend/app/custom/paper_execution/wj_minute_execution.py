"""WJ05 paper execution on a fresh quote in the minute after a completed signal."""
from __future__ import annotations

import math
from datetime import datetime, time, timedelta

import polars as pl

from app.market_time import CN_TZ, cn_now, in_continuous_session
from app.strategy import paper
from app.strategy.paper_exit_detail import exit_detail
from app.strategy.wj_ids import WJ05

from .sizing import allocation_plan, market_multiplier
from .wj_risk import entry_pause_reason


def _number(value):
    return float(value) if isinstance(value, (int, float)) and math.isfinite(value) and value > 0 else None


def _time(value):
    try:
        parsed = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return parsed.replace(tzinfo=CN_TZ) if parsed.tzinfo is None else parsed.astimezone(CN_TZ)


def entry_window(trigger, quote_ts, now: datetime, bound_at) -> tuple[datetime, datetime] | None:
    """A historical hit or a quote outside its next wall-clock minute cannot authorize entry."""
    signal = _time(trigger)
    bound = _time(bound_at)
    if signal is None or bound is None or signal.date() != now.date() or not isinstance(quote_ts, (int, float)):
        return None
    start = signal.replace(second=0, microsecond=0) + timedelta(minutes=1)
    end = start + timedelta(minutes=1)
    if signal < bound or not start <= now < end or not in_continuous_session(now):
        return None
    if not start.timestamp() * 1000 <= quote_ts <= now.timestamp() * 1000:
        return None
    if now.timestamp() * 1000 - quote_ts > 10_000:
        return None
    return start, end


def _fresh_quotes(service, now: datetime) -> pl.DataFrame:
    if not service.quotes:
        return pl.DataFrame()
    frame, day = service.quotes.get_enriched_today()
    fields = {"symbol", "close", "raw_close", "quote_ts", "limit_up_price", "limit_down_price"}
    if day != now.date() or frame.is_empty() or not fields <= set(frame.columns):
        return pl.DataFrame()
    return frame.filter(
        pl.col("quote_ts").is_between(now.timestamp() * 1000 - 10_000, now.timestamp() * 1000)
        & pl.col("raw_close").is_finite() & (pl.col("raw_close") > 0)
        & pl.col("close").is_finite() & (pl.col("close") > 0)
        & pl.col("limit_up_price").is_finite() & pl.col("limit_down_price").is_finite()
        & (pl.col("limit_down_price") > 0)
        & (pl.col("limit_up_price") > pl.col("limit_down_price"))
    )


def _market_constraints(now: datetime, expires: datetime) -> dict:
    return {"wj_market_session": now.date().isoformat(), "wj_expires_at": expires.isoformat()}


def _protection_for(symbol: str, position: dict, orders: list[dict]) -> float | None:
    entries = [
        order for order in orders if order["symbol"] == symbol and order["side"] == "buy"
        and order["status"] == "filled" and (order.get("execution_constraints") or {}).get("wj05_protection_price")
    ]
    if not entries:
        return None
    order = max(entries, key=lambda item: str(item.get("filled_at") or ""))
    protection = _number(order["execution_constraints"]["wj05_protection_price"])
    original_cost = _number(order.get("fill_price"))
    current_cost = _number(position.get("avg_cost"))
    if protection is None or original_cost is None or current_cost is None:
        return None
    original_cost += float(order.get("fees") or 0) / int(order["qty"])
    return protection * current_cost / original_cost


def _manage_positions(service, state, now, quotes, acc, positions, orders):
    account = state["account"]
    intents = state.setdefault("wj05_exit_intents", {})
    warning = None
    held = {symbol for symbol, pos in positions.items() if pos["qty"] > 0}
    for symbol in list(intents):
        if symbol not in held:
            intents.pop(symbol)
    for symbol in held:
        quote = quotes.get(symbol)
        protection = _protection_for(symbol, positions[symbol], orders)
        if quote is None or protection is None:
            warning = "WJ05 部分持仓缺少新鲜行情或已记录保护位，暂停新开仓"
            continue
        mark = quote["raw_close"]
        if mark < protection:
            intents.setdefault(symbol, {
                "detail": exit_detail(now.isoformat(), mark, positions[symbol], rule=f"跌破开盘突破保护参考 {protection:.3f}"),
                "triggered": now.isoformat(),
            })
        if symbol not in intents:
            continue
        service._save(state)
        capacity = paper.sell_capacity(service.data_dir, symbol, account)
        if capacity is None:
            continue
        qty = min(positions[symbol]["qty"], max(0, capacity[0] - capacity[1])) // paper.LOT_SIZE * paper.LOT_SIZE
        if qty <= 0:
            continue
        if paper.apply_slippage(mark, "sell", acc["slippage_bps"]) <= quote["limit_down_price"]:
            continue
        service._submit(
            state, orders, symbol, "sell", "wj05_protection", str(quote["quote_ts"]), mark,
            qty=qty, order_type="market", execution_constraints=_market_constraints(
                now, now + timedelta(seconds=10),
            ),
            trade_label="WJ05 突破保护退出", trade_detail=intents[symbol]["detail"],
        )
    paper.evaluate_intraday(
        service.data_dir, {symbol: row["raw_close"] for symbol, row in quotes.items()},
        account_id=account, fresh_strategy_snapshot={symbol: row["raw_close"] for symbol, row in quotes.items()},
    )
    return warning


def evaluate(service, state: dict, fixed_now: datetime | None, shared: dict) -> None:
    now = fixed_now or cn_now()
    account = state["account"]
    snapshot = state["snapshot"]
    if not in_continuous_session(now):
        state.update(status="waiting", message="等待连续竞价时段")
        return
    frame = _fresh_quotes(service, now)
    if frame.is_empty():
        state.update(status="waiting", message="WJ05 等待当日新鲜原始报价及涨跌停价")
        return
    quotes = {str(row["symbol"]): row for row in frame.iter_rows(named=True)}
    with paper.PAPER_LOCK:
        acc, positions, orders = service._check_account(state)
        warning = _manage_positions(service, state, now, quotes, acc, positions, orders)
        acc, positions, orders = service._check_account(state)
        if warning:
            state.update(status="waiting", message=warning)
            return
        pause = entry_pause_reason(
            service, state, now.date(), acc, positions,
            {symbol: row["raw_close"] for symbol, row in quotes.items()},
        )
        if pause:
            state.update(status="waiting", message=pause)
            return
        today = now.date().isoformat()
        occupied = {s for s, p in positions.items() if p["qty"] > 0}
        occupied.update(o["symbol"] for o in orders if o["side"] == "buy" and o["status"] == "pending")
        if len(occupied) >= snapshot["max_positions"] or any(
            o["side"] == "buy" and str(o.get("created_at", "")).startswith(today)
            for o in orders
        ):
            state.update(status="running", message="WJ05 已达到当日入场或持仓上限，继续检查保护位")
            return
    if not time(9, 30) < now.time() < time(11, 32):
        state.update(status="waiting", message="WJ05 只观察早盘突破后的下一分钟")
        return
    symbols = snapshot.get("symbols")
    key = (WJ05, state["revision"], now.date(), frame["quote_ts"].max())
    if key not in shared:
        bars = None
        if symbols:
            bars, error = service._minute_pool_bars(symbols, now)
            if error:
                state.update(status="waiting", message=error)
                return
        context = service.screener.build_strategy_context(
            service.engine, now.date(), [WJ05], timeframe="1m",
            params_map={WJ05: snapshot["params"]}, overrides_map={WJ05: snapshot["overrides"]},
            current=frame, minute_history=bars,
        )
        shared[key] = service.engine.run(
            WJ05, context, pool=symbols, params=snapshot["params"], overrides=snapshot["overrides"],
        )
    result = shared[key]
    if result.as_of != now.date():
        state.update(status="waiting", message="WJ05 未取得当日分钟候选")
        return
    with paper.PAPER_LOCK:
        acc, positions, orders = service._check_account(state)
        decision = fixed_now or cn_now()
        held = {s for s, p in positions.items() if p["qty"] > 0}
        if held - quotes.keys():
            return
        mv = sum(positions[s]["qty"] * quotes[s]["raw_close"] for s in held)
        equity = float(acc["cash"]) + mv
        reserved = sum(service._reserved(o, acc) for o in orders if o["status"] == "pending" and o["side"] == "buy")
        target = min(snapshot["entry_pct_equity"] / 100, snapshot["max_exposure_pct"])
        available = max(0.0, float(acc["cash"]) - reserved)
        capacity = max(0.0, equity * snapshot["max_exposure_pct"] - mv - reserved)
        occupied = held | {o["symbol"] for o in orders if o["side"] == "buy" and o["status"] == "pending"}
        if len(occupied) >= snapshot["max_positions"] or available <= 0 or capacity <= 0:
            return
        submitted = False
        for row in sorted(result.rows, key=lambda item: float(item.get("score") or 0), reverse=True):
            symbol = row["symbol"]
            quote = quotes.get(symbol)
            if quote is None or symbol in occupied or (symbols and symbol not in symbols):
                continue
            if any(
                order["symbol"] == symbol and order["side"] == "buy"
                and service._cooldown_active(order.get("created_at"), decision.date(), snapshot.get("cooldown_days", 0))
                for order in orders
            ):
                continue
            score = row.get("score")
            low_score = snapshot["overrides"].get("score_min")
            high_score = snapshot["overrides"].get("score_max")
            if score is None or not math.isfinite(score) or (low_score is not None and score < low_score) or (high_score is not None and score > high_score):
                continue
            window = entry_window(row.get("last_datetime"), quote["quote_ts"], decision, state["bound_at"])
            protection = _number(row.get("protection_price"))
            if window is None or protection is None:
                continue
            mark = quote["raw_close"]
            raw_protection = protection * mark / quote["close"]
            buy_price = paper.apply_slippage(mark, "buy", acc["slippage_bps"])
            if mark <= raw_protection or buy_price >= quote["limit_up_price"]:
                continue
            fixed_sizing = snapshot.get("sizing_mode", "fixed") == "fixed"
            size = None if fixed_sizing else allocation_plan(
                snapshot,
                [(symbol, float(score))],
                equity=equity,
                available=available,
                capacity=capacity,
                base_pct=target,
                hard_caps={symbol: min(snapshot.get("paper_max_position_pct") or target, target)},
                stop_distances={symbol: max(0.0, (buy_price - raw_protection) / buy_price)},
                market_multiplier=(
                    market_multiplier(
                        frame,
                        decision.date(),
                        service.quotes.status() if service.quotes and hasattr(service.quotes, "status") else {},
                        intraday=True,
                    )
                    if snapshot.get("sizing_mode") == "risk_adjusted" else None
                ),
            )[symbol]
            budget = min(equity * target, capacity, available) if fixed_sizing else size["budget"]
            qty = paper.qty_from_amount(max(0, budget - paper.MIN_COMMISSION) / (1 + acc["commission_pct"]), buy_price)
            if qty <= 0:
                continue
            constraints = {**_market_constraints(decision, min(window[1], decision + timedelta(seconds=10))),
                           "wj05_protection_price": raw_protection}
            order = service._submit(
                state, orders, symbol, "buy", "wj05_breakout", str(row["last_datetime"]), mark,
                qty=qty, order_type="market", execution_constraints=constraints,
                trade_label="WJ05 早盘半路突破",
                trade_detail=(
                    f"首次突破 {row['last_datetime']}；下一分钟新鲜报价 {mark:.3f}；原价保护参考 {raw_protection:.3f}。"
                    + (f"评分 {score:.2f} · 固定仓位预算 {budget:,.2f} 元" if fixed_sizing else size.get("detail", ""))
                ),
            )
            if order:
                paper.evaluate_intraday(service.data_dir, {symbol: mark}, account_id=account,
                                        fresh_strategy_snapshot={symbol: mark})
                submitted = True
                break
        state.update(
            status="running",
            message="WJ05 已提交下一分钟新鲜报价委托" if submitted else "WJ05 等待下一分钟的有效突破，不回放历史信号",
        )
