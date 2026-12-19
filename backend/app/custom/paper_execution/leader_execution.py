"""Execute the board-promotion observations in dedicated simulator accounts."""

from __future__ import annotations

import math
from datetime import date, datetime, time, timedelta

import polars as pl

from app.market_time import CN_TZ, cn_now, in_continuous_session
from app.strategy import leader_board, paper
from app.strategy.leader_board_rules import FIRST_BAR, LAST_ENTRY

from .sizing import allocation_plan, market_multiplier
from .snapshot import check_revision, digest

_ORDER = "leader_limit"
_QUOTE_MS = 2_000
_LIMIT_SECONDS = 30
_ENTRY_MAX_AGE_SECONDS = 90
_EXIT_CODES = {
    "保护止损": "stop_loss",
    "买入日炸板或次日转弱": "leader_weak_exit",
    "盈利回撤": "trailing_take_profit",
    "持有到期": "max_hold",
    "未晋级到时退出": "leader_no_promotion",
}


def _price(value) -> float | None:
    return float(value) if isinstance(value, (int, float)) and math.isfinite(value) and value > 0 else None


def _stamp(value) -> datetime | None:
    if not isinstance(value, (str, datetime)):
        return None
    try:
        parsed = value if isinstance(value, datetime) else datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed.replace(tzinfo=CN_TZ) if parsed.tzinfo is None else parsed.astimezone(CN_TZ)


def _fresh(value, now: datetime, max_age_ms: int = _QUOTE_MS) -> bool:
    return isinstance(value, (int, float)) and 0 <= now.timestamp() * 1000 - value <= max_age_ms


def _quotes(service, now: datetime) -> tuple[pl.DataFrame, dict]:
    if not service.quotes:
        return pl.DataFrame(), {}
    frame, day = service.quotes.get_enriched_today()
    fields = ("symbol", "raw_close", "quote_ts", "limit_up_price", "limit_down_price")
    if day != now.date() or not set(fields) <= set(frame.columns):
        return pl.DataFrame(), {}
    quotes = frame.filter(
        pl.col("quote_ts").is_between(now.timestamp() * 1000 - 90_000, now.timestamp() * 1000)
        & (pl.col("raw_close") > 0) & pl.col("raw_close").is_finite()
    )
    records = {}
    for row in quotes.select(*fields).iter_rows(named=True):
        up, down = _price(row["limit_up_price"]), _price(row["limit_down_price"])
        if up is None or down is None:
            continue
        limits = round(up + 0.005, 2), round(down - 0.005, 2)
        if 0 < limits[1] <= row["raw_close"] <= limits[0]:
            records[row["symbol"]] = (row["raw_close"], row["quote_ts"], *limits)
    return quotes, records


def _pending(orders: list[dict]) -> list[dict]:
    return [o for o in orders if o["order_type"] == _ORDER and o["status"] == "pending"]


def _expiry(now: datetime, side: str) -> datetime:
    cutoff = LAST_ENTRY if side == "buy" else time(11, 30) if now.hour < 12 else time(14, 57)
    return min(now + timedelta(seconds=_LIMIT_SECONDS), datetime.combine(now.date(), cutoff, CN_TZ))


def _place(service, state, orders, symbol, side, now, quote, qty, code, label, detail, *, theme=None):
    _, _, up, down = quote
    expiry = _expiry(now, side)
    if qty <= 0 or expiry <= now:
        return None
    constraints = {
        "leader_created_at": now.isoformat(),
        "leader_expires_at": expiry.isoformat(),
        "leader_limit_up": up,
        "leader_limit_down": down,
    }
    if theme:
        constraints["leader_theme"] = theme
    return service._submit(
        state, orders, symbol, side, code, now.isoformat(),
        up if side == "buy" else down,
        qty=qty, order_type=_ORDER, execution_constraints=constraints,
        trade_label=label, trade_detail=detail,
    )


def _best(book: dict, side: str) -> tuple[float, int] | None:
    prices, lots = book.get(f"{side}_prices"), book.get(f"{side}_volumes")
    if not isinstance(prices, (list, tuple)) or not isinstance(lots, (list, tuple)):
        return None
    if not prices or not lots:
        return None
    price, size = _price(prices[0]), _price(lots[0])
    return (price, int(size * paper.LOT_SIZE)) if price is not None and size is not None else None


def _price_text(value) -> str:
    return f"{value:.4f}" if isinstance(value, (int, float)) and math.isfinite(value) else "未记录"


def _exit_detail(*, at, mark, entry, peak, first_sell_day, session_age, threshold,
                 position_qty, available_qty, queued_qty, order_qty) -> str:
    when = _stamp(at)
    time_text = when.strftime("%Y-%m-%d %H:%M:%S%z") if when else str(at or "未知")
    parts = [
        f"首次触发时间 {time_text}",
        f"实际报价 {_price_text(mark)} 元",
        f"买入基准 {_price_text(entry)} 元",
        f"可卖以来峰值 {_price_text(peak)} 元",
    ]
    kind = threshold.get("kind")
    if kind == "price":
        parts.append(
            f"有效触发价 {_price_text(threshold['price'])} 元"
            f"（报价 {threshold['operator']} 买入基准 {_price_text(threshold['basis_price'])}"
            f" × {threshold['ratio'] * 100:g}%）"
        )
    elif kind == "weak_exit":
        close, limit = threshold.get("entry_day_close"), threshold.get("entry_limit")
        if threshold.get("entry_day_sealed") is False:
            parts.append(
                "买入日收盘 " + _price_text(close) + " 元"
                "，低于买入日涨停价 " + _price_text(limit) + " 元"
            )
        if threshold.get("weak_open_triggered"):
            parts.append(
                "次日转弱的前收基准 " + _price_text(threshold.get("prior_close"))
                + " 元，转弱阈值 " + _price_text(threshold.get("weak_open_price"))
                + " 元（报价 <= 前收基准 × "
                + f"{threshold['weak_open_ratio'] * 100:g}%）"
            )
        if threshold.get("entry_day_sealed") is None:
            parts.append("首日封板状态未知")
    elif kind == "trailing_price":
        parts.append(
            f"有效回撤触发价 {_price_text(threshold['price'])} 元"
            f"（峰值 {_price_text(threshold['peak_price'])} 元 × "
            f"{threshold['drawdown_ratio'] * 100:g}%，激活价 "
            f"{_price_text(threshold['activation_price'])} 元）"
        )
    elif kind == "time":
        parts.append(
            f"到期时点 {threshold['operator']} {threshold['time']}，"
            f"要求持有至少 {threshold['minimum_session_age']} 个可卖交易日"
        )
    elif kind == "price_and_time":
        parts.append(
            f"未晋级时的报价 {threshold['operator']} 涨停价 {_price_text(threshold['price'])} 元，"
            f"并已到 {threshold['time']} 检查时点"
        )
    elif kind == "pending_exit":
        parts.append("已有退出意图等待完成")
    parts.extend((
        f"触发交易日 {when.date().isoformat() if when else '未知'}，"
        f"时段 {when.strftime('%H:%M:%S') if when else '未知'}，"
        f"可卖交易日序号至少 {session_age}（首个可卖日 {first_sell_day.isoformat()}）",
        f"触发时持仓 {position_qty} 股，可卖容量 {available_qty} 股，"
        f"待卖预留 {queued_qty} 股，本次委托 {order_qty} 股",
    ))
    return "。".join(parts)


def _manage_orders(service, state, now, fixed_now, quotes, orders, shared):
    waiting = []
    for order in _pending(orders):
        c = order.get("execution_constraints") or {}
        created = _stamp(c.get("leader_created_at"))
        deadline = _stamp(c.get("leader_expires_at"))
        quote = quotes.get(order["symbol"])
        if created is None or deadline is None or now >= deadline:
            reason = "打板限价委托到期，未取得可验证成交"
        elif (
            order["side"] == "buy" and quote
            and quote[1] >= created.timestamp() * 1000
            and quote[0] < order["ref_price"]
        ):
            reason = "观察到开板，撤销待成交打板买单"
        else:
            waiting.append(order)
            continue
        expired, _ = paper.expire_leader_limit(
            service.data_dir, order["id"], reason, account_id=state["account"],
        )
        if expired:
            service._event(state, order["symbol"], order["side"], "leader_expired", reason, expired)
    if not waiting or service.depth is None:
        return
    books = shared.setdefault(("leader_depth",), {})
    missing = sorted({o["symbol"] for o in waiting if o["symbol"] in quotes} - books.keys())
    if missing:
        batch = service.depth.get_execution_depth(missing)
        books.update({symbol: batch.get(symbol) for symbol in missing})
    decision = fixed_now or cn_now()
    for order in waiting:
        if service.stopping.is_set() or not in_continuous_session(decision):
            return
        c = order["execution_constraints"]
        created, expires = _stamp(c["leader_created_at"]), _stamp(c["leader_expires_at"])
        if created is None or expires is None or not created <= decision < expires:
            continue
        symbol, side = order["symbol"], order["side"]
        quote = quotes.get(symbol)
        if not quote or quote[2:] != (c["leader_limit_up"], c["leader_limit_down"]):
            continue
        book = books.get(symbol)
        book_stamp = book.get("timestamp") if isinstance(book, dict) else None
        if not _fresh(book_stamp, decision) or book_stamp < created.timestamp() * 1000:
            continue
        ask, bid = _best(book, "ask"), _best(book, "bid")
        if ask and bid and bid[0] >= ask[0]:
            continue
        level = ask if side == "buy" else bid
        if level is None or level[1] < order["qty"]:
            continue
        price, shares = level
        if side == "buy" and price != order["ref_price"]:
            continue
        if not c["leader_limit_down"] <= price <= c["leader_limit_up"]:
            continue
        if side == "sell" and price < order["ref_price"]:
            continue
        check_revision(service.data_dir, service.engine, state["snapshot"])
        with paper.PAPER_LOCK:
            current_order = paper.get_order(service.data_dir, order["id"], state["account"])
            match_at = fixed_now or cn_now()
            if (
                current_order is None or current_order["status"] != "pending"
                or service.stopping.is_set() or match_at >= expires
                or not in_continuous_session(match_at) or not _fresh(book_stamp, match_at)
            ):
                continue
            fill = paper.match_leader_limit(
                service.data_dir, order["id"], price, match_at, account_id=state["account"],
                evidence={"quote_ts": book_stamp, "price": price, "visible_shares": shares},
            )
        if fill is not None:
            service._event(state, symbol, side, "leader_filled", f"按可见对手盘模拟成交 @ {price:.2f}", order)


def _submit_exits(service, state, now, quotes, positions, orders):
    # The oldest possible sellable lot is from a previous session. Buying today
    # never changes the peak used by the sellable-position trailing rule.
    fills = paper.load_fills(service.data_dir, state["account"])
    pending_sells = {o["symbol"] for o in _pending(orders) if o["side"] == "sell"}
    by_id = {o["id"]: o for o in orders}
    for symbol in state["risk"].keys() | state["exits"].keys():
        if positions.get(symbol, {}).get("qty", 0) <= 0:
            state["risk"].pop(symbol, None)
            state["exits"].pop(symbol, None)
    for symbol, position in positions.items():
        if position["qty"] <= 0:
            continue
        quote = quotes.get(symbol)
        if not quote or not _fresh(quote[1], now):
            continue
        if not (leader_board.OPEN <= now.time() < time(11, 30) or time(13) <= now.time() < time(14, 57)):
            continue
        available_qty, queued = paper.sell_capacity(service.data_dir, symbol, state["account"]) or (0, 0)
        qty = ((available_qty - queued) // paper.LOT_SIZE) * paper.LOT_SIZE
        if qty <= 0 or symbol in pending_sells:
            continue
        buys = [(i, f) for i, f in enumerate(fills) if f.get("symbol") == symbol and f.get("side") == "buy"]
        if not buys:
            raise ValueError("打板持仓缺少买入成交记录")
        index, buy = buys[-1]
        buy_day = date.fromisoformat(buy["date"])
        first_sell_day = paper.next_trading_session(buy_day)
        if first_sell_day is None or now.date() < first_sell_day:
            continue
        factor = math.prod(float(f["factor"]) for f in fills[index + 1:]
                           if f.get("symbol") == symbol and f.get("kind") == "corp_action")
        entry = buy["price"] / factor
        previous = state["risk"].get(symbol, {})
        peak = previous.get("peak", entry) * previous.get("factor", factor) / factor if (
            previous.get("entry_order") == buy["order_id"]
        ) else entry
        peak = max(peak, quote[0])
        state["risk"][symbol] = {"entry_order": buy["order_id"], "peak": peak, "factor": factor}
        second = paper.next_trading_session(first_sell_day)
        age = 1 if now.date() == first_sell_day else 2 if second and now.date() >= second else 0
        intent = state["exits"].get(symbol)
        if intent is None:
            reference = previous.get("entry_close")
            if age == 1 and reference is None:
                bar = paper.read_daily_bar(service.data_dir, symbol, "stock", buy["date"])
                reference = _price(bar["close"]) if bar else None
            state["risk"][symbol]["entry_close"] = reference
            constraints = by_id.get(buy["order_id"], {}).get("execution_constraints") or {}
            entry_limit = _price(constraints.get("leader_limit_up"))
            entry_day_close = reference / factor if reference else None
            decision = leader_board.exit_decision(
                as_of=now, first_sell_day=first_sell_day, sellable_qty=qty, forced_exit_pending=False,
                mark=quote[0], entry_price=entry, peak_since_sellable=peak,
                prior_close=entry_day_close,
                entry_day_sealed=reference >= entry_limit if reference and entry_limit else None,
                session_age=age, current_limit=quote[2],
                entry_day_close=reference, entry_limit=entry_limit,
            )
            if decision is None:
                continue
            reason = decision["reason"]
            detail = _exit_detail(
                at=now, mark=quote[0], entry=entry, peak=peak, first_sell_day=first_sell_day,
                session_age=age, threshold=decision["threshold"], position_qty=position["qty"],
                available_qty=available_qty, queued_qty=queued, order_qty=qty,
            )
            intent = {
                "reason": _EXIT_CODES[reason], "label": reason, "at": now.isoformat(),
                "detail": detail,
            }
            state["exits"][symbol] = intent
            service._save(state)
        elif not intent.get("detail"):
            # Older persisted intents only have reason/label/at. Preserve that
            # trigger timestamp and freeze a clearly marked migration detail.
            detail = _exit_detail(
                at=intent.get("at"), mark=quote[0], entry=entry, peak=peak,
                first_sell_day=first_sell_day, session_age=age,
                threshold={"kind": "pending_exit"}, position_qty=position["qty"],
                available_qty=available_qty, queued_qty=queued, order_qty=qty,
            )
            intent["detail"] = (
                f"兼容旧版退出意图（原因 {intent.get('label') or intent.get('reason') or '未知'}）。"
                "首次报价及触发阈值未保存。本次重挂快照记录如下。" + detail
            )
            state["exits"][symbol] = intent
            service._save(state)
        label = intent.get("label") or next(
            (name for name, code in _EXIT_CODES.items() if code == intent.get("reason")),
            "打板退出",
        )
        reason_code = intent.get("reason") or _EXIT_CODES.get(label, "leader_weak_exit")
        _place(service, state, orders, symbol, "sell", now, quote, qty, reason_code,
               label, intent["detail"])


def _entry_rows(service, state, frame, now, shared):
    snapshot = state["snapshot"]
    sid = snapshot["strategy_id"]
    overrides = snapshot["overrides"]
    key = ("leader_scan", sid, now.date(), digest([snapshot["params"], overrides, snapshot["symbols"]]))

    def load(symbols):
        if snapshot["symbols"]:
            symbols = sorted(set(symbols).intersection(snapshot["symbols"]))
        if not 1 <= len(symbols) <= 20:
            return pl.DataFrame()
        bars, _ = service._minute_pool_bars(symbols, now, raw=True)
        if bars.is_empty() or "datetime" not in bars.columns:
            return pl.DataFrame()
        cutoff = now.replace(tzinfo=None)
        bars = bars.filter(
            (pl.col("datetime").dt.date() == now.date()) & (pl.col("datetime") <= cutoff)
        )
        latest = _stamp(bars["datetime"].max())
        if latest is None or (now - latest).total_seconds() > _ENTRY_MAX_AGE_SECONDS:
            return pl.DataFrame()
        if sid in leader_board.FLOW_STRATEGIES and (
            "amount" not in bars.columns or not bars.select(
                (pl.col("amount").is_finite() & (pl.col("amount") > 0)).any()
            ).item()
        ):
            return pl.DataFrame()
        return bars

    if key not in shared:
        context = service.screener.build_strategy_context(
            service.engine, now.date(), [sid], timeframe="1m", current=frame,
            params_map={sid: snapshot["params"]}, overrides_map={sid: overrides},
            leader_minute_loader=load,
        )
        result = service.engine.run(
            sid, context, pool=snapshot["symbols"], params=snapshot["params"], overrides=overrides,
        )
        bars = context.strategy_minute_history.get(sid)
        latest = bars["datetime"].max() if bars is not None and not bars.is_empty() else None
        shared[key] = result, latest
    return shared[key]


def _submit_entries(service, state, result, now, quotes, acc, positions, orders, market_coef=None):
    snapshot = state["snapshot"]
    held = {symbol for symbol, pos in positions.items() if pos["qty"] > 0}
    if held - quotes.keys():
        state.update(status="waiting", message="部分持仓缺少当日报价，暂缓打板开仓")
        return
    buys = [o for o in orders if o["order_type"] == _ORDER and o["side"] == "buy"]
    pending = [o for o in buys if o["status"] == "pending"]
    day = now.date().isoformat()
    today = [o for o in buys if str((o.get("execution_constraints") or {}).get("leader_created_at", ""))[:10] == day]
    active = held | {o["symbol"] for o in pending}
    themes = {(o.get("execution_constraints") or {}).get("leader_theme") for o in buys if o["symbol"] in active}
    slots = max(0, min(snapshot["max_positions"] - len(active), 2 - len(today)))
    reserved = sum(service._reserved(o, acc) for o in pending)
    available = acc["cash"] - reserved
    marked = sum(positions[s]["qty"] * quotes[s][0] for s in held)
    equity = acc["cash"] + marked
    exposure = equity * snapshot["max_exposure_pct"] - marked - reserved
    today_symbols = {o["symbol"] for o in today}
    eligible_rows = []
    ordered_rows = sorted(result.rows, key=lambda row: (-(row.get("score") or 0), str(row.get("last_datetime")), str(row["symbol"])))
    for row in ordered_rows:
        symbol, theme = row["symbol"], row.get("member")
        stamp = _stamp(row.get("last_datetime"))
        quote = quotes.get(symbol)
        if (
            not quote or not _fresh(quote[1], now) or stamp is None or stamp.date() != now.date()
            or not FIRST_BAR <= stamp.time() <= LAST_ENTRY
            or not 0 <= (now - stamp).total_seconds() <= _ENTRY_MAX_AGE_SECONDS
            or quote[1] < stamp.timestamp() * 1000
            or quote[0] != quote[2] or _price(row.get("entry_limit_price")) != quote[2]
            or symbol in active or symbol in today_symbols or not theme or theme in themes
            or (snapshot["symbols"] and symbol not in snapshot["symbols"])
        ):
            continue
        score = result.scores.get(symbol)
        low = snapshot["overrides"].get("score_min")
        high = snapshot["overrides"].get("score_max")
        if (low is not None and (score is None or score < low)) or (
            high is not None and (score is None or score > high)
        ):
            continue
        if any(o["symbol"] == symbol and service._cooldown_active(
            o.get("created_at"), now.date(), snapshot["cooldown_days"]
        ) for o in buys):
            continue
        eligible_rows.append((row, symbol, theme, quote, score))

    base_pct = snapshot["entry_pct_equity"] / 100
    position_cap = min(base_pct, snapshot.get("paper_max_position_pct") or base_pct)
    fixed_sizing = snapshot.get("sizing_mode", "fixed") == "fixed"
    attempted = set()
    while slots > 0:
        batch, batch_themes = [], set(themes)
        for item in eligible_rows:
            _row, _symbol, theme, _quote, _score = item
            if _symbol in attempted or theme in batch_themes:
                continue
            batch.append(item)
            batch_themes.add(theme)
            if len(batch) >= slots:
                break
        if not batch:
            break
        sizing = {} if fixed_sizing else allocation_plan(
            snapshot,
            [(symbol, score) for _row, symbol, _theme, _quote, score in batch],
            equity=equity,
            available=available,
            capacity=exposure,
            base_pct=base_pct,
            hard_caps={symbol: position_cap for _row, symbol, _theme, _quote, _score in batch},
            stop_distances={
                symbol: 1 - leader_board.STOP_LOSS_RATIO
                for _row, symbol, _theme, _quote, _score in batch
            },
            market_multiplier=market_coef,
        )
        for row, symbol, theme, quote, score in batch:
            if slots <= 0:
                break
            attempted.add(symbol)
            size = sizing.get(symbol)
            budget = min(equity * base_pct, available, exposure) if fixed_sizing else min(
                size["budget"], available, exposure
            )
            if budget <= 0:
                continue
            qty = paper.qty_from_amount(
                max(0, budget - paper.MIN_COMMISSION) / (1 + acc["commission_pct"] + acc["slippage_bps"] / 10000),
                quote[2],
            )
            if qty <= 0:
                continue
            path = row.get("entry_path") or "首封"
            sizing_detail = (
                f"评分 {score if score is not None else '缺失'} · 固定仓位预算 {budget:,.2f} 元"
                if fixed_sizing else size.get("detail", "")
            )
            order = _place(service, state, orders, symbol, "buy", now, quote, qty,
                           "leader_entry", f"{path}确认",
                           f"{row.get('observation') or '已确认分钟封板'}。{sizing_detail}", theme=theme)
            if order is not None:
                cost = service._reserved(order, acc)
                available -= cost
                exposure -= cost
                slots -= 1
                themes.add(theme)
                today_symbols.add(symbol)
    state.update(status="running", message=f"打板观察命中 {len(result.rows)} 只，可发起限价尝试 {len(eligible_rows)} 只")


def evaluate(service, state: dict, fixed_now: datetime | None, shared: dict) -> None:
    now = fixed_now or cn_now()
    frame, quotes = _quotes(service, now)
    with paper.PAPER_LOCK:
        _, positions, orders = service._check_account(state)
    _manage_orders(service, state, now, fixed_now, quotes, orders, shared)
    if not quotes:
        state.update(status="waiting", message="打板模拟等待当天原始报价和有效涨跌停价")
        return
    now = fixed_now or cn_now()
    with paper.PAPER_LOCK:
        _, positions, orders = service._check_account(state)
        _submit_exits(service, state, now, quotes, positions, orders)
    if not FIRST_BAR <= now.time() < LAST_ENTRY:
        state.update(status="running", message="打板买入仅在开盘观察窗口内，持仓继续检查退出规则")
        return
    result, latest = _entry_rows(service, state, frame, now, shared)
    now = fixed_now or cn_now()
    last = _stamp(latest)
    if not FIRST_BAR <= now.time() < LAST_ENTRY or last is None or not (
        0 <= (now - last).total_seconds() <= _ENTRY_MAX_AGE_SECONDS
    ):
        reason = "打板模拟等待新鲜的当日分钟线"
        state.update(status="waiting", message=f"{reason}。{'。'.join(result.warnings)}" if result.warnings else reason)
        return
    _, quotes = _quotes(service, now)
    check_revision(service.data_dir, service.engine, state["snapshot"])
    with paper.PAPER_LOCK:
        acc, positions, orders = service._check_account(state)
        sizing_market = None
        if state["snapshot"].get("sizing_mode") == "risk_adjusted":
            status = service.quotes.status() if service.quotes and hasattr(service.quotes, "status") else {}
            sizing_market = market_multiplier(frame, now.date(), status, intraday=True)
        _submit_entries(service, state, result, now, quotes, acc, positions, orders, sizing_market)
