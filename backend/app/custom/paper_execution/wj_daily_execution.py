"""Exact-date WJ01–WJ04 paper execution."""
from __future__ import annotations

import math
from datetime import datetime, time

import polars as pl

from app.market_time import CN_TZ, cn_now
from app.price_limits import price_limit_pct
from app.strategy import paper, wj_ids
from app.strategy.book_groups.sentiment_context import load_auction_snapshot
from app.strategy.paper_exit_detail import exit_detail

from .sizing import allocation_plan
from .wj_risk import entry_pause_reason
from .wj_rules import auction_rule, close_exit_decision, entry_eligibility, strategy_position_cap

FREEZE_AFTER = time(15, 5)
AUCTION_START = time(9, 25)
OPENING_TIME = time(9, 30)
EXIT_START = time(14, 56)
EXIT_END = time(14, 57)


def _finite(value):
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _stamp(value):
    try:
        result = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    return result.replace(tzinfo=CN_TZ) if result.tzinfo is None else result.astimezone(CN_TZ)


def _runtime(state):
    runtime = state.setdefault("wj_execution", {"version": 1, "plans": {}, "exits": {}})
    if runtime.get("version") != 1 or not isinstance(runtime.get("plans"), dict) or not isinstance(runtime.get("exits"), dict):
        raise ValueError("WJ 执行状态版本不可用")
    return runtime


def _fresh_quotes(service, now):
    if not service.quotes:
        return {}
    frame, day = service.quotes.get_enriched_today()
    fields = {"symbol", "raw_close", "quote_ts", "limit_up_price", "limit_down_price", "raw_high", "raw_low"}
    if day != now.date() or frame.is_empty() or not fields <= set(frame.columns):
        return {}
    now_ms = now.timestamp() * 1000
    valid = frame.filter(
        pl.col("quote_ts").is_between(now_ms - 10_000, now_ms)
        & pl.col("raw_close").is_finite() & (pl.col("raw_close") > 0)
    )
    return {row["symbol"]: row for row in valid.select(sorted(fields)).iter_rows(named=True)}


def _ranked_candidates(result, snapshot):
    output, seen = [], set()
    for row in result.rows:
        symbol, score = str(row.get("symbol") or ""), _finite(row.get("score"))
        if not symbol or symbol in seen or score is None:
            continue
        rating = "S" if score >= 75 else "A" if score >= 65 else "B" if score >= 55 else None
        if rating is None:
            continue
        floor, ceiling = snapshot["overrides"].get("score_min"), snapshot["overrides"].get("score_max")
        if (floor is not None and score < floor) or (ceiling is not None and score > ceiling):
            continue
        if not _finite(row.get("raw_close")) or not _finite(row.get("amount")):
            continue
        seen.add(symbol)
        output.append({
            "symbol": symbol, "name": str(row.get("name") or ""), "score": score, "rating": rating,
            "theme": str(row.get("wj_theme_name") or row.get("wj03_theme_name") or ""),
            "signal_close": _finite(row.get("raw_close")), "signal_amount": _finite(row.get("amount")),
            "signal_low": _finite(row.get("raw_low")),
            "environment_coef": _finite(row.get("wj_env_coef")),
        })
    return sorted(output, key=lambda row: (-row["score"], row["symbol"]))


def _freeze_plan(service, state, day, shared):
    sid = state["snapshot"]["strategy_id"]
    next_day = paper.next_trading_session(day)
    plan = {
        "version": 1, "strategy_id": sid, "signal_date": day.isoformat(),
        "target_date": next_day.isoformat() if next_day else None,
        "status": "failed", "message": "", "candidates": [], "selected": [], "rejected": [],
    }
    if next_day is None:
        plan["message"] = "本地交易日历没有下一交易日"
        return plan
    if service.screener.latest_date() != day:
        plan["message"] = "目标日行情未更新，不回放旧信号"
        return plan
    if not service.quotes or not service.quotes.status().get("final_sync_done") or service.quotes.status().get("final_sync_failed"):
        plan["message"] = "收盘数据尚未最终同步"
        return plan
    key = (state["revision"], sid, day, "wj-daily-execution")
    if key not in shared:
        snapshot = state["snapshot"]
        context = service.screener.build_strategy_context(
            service.engine, day, [sid], timeframe="1d",
            params_map={sid: snapshot["params"]}, overrides_map={sid: snapshot["overrides"]},
        )
        if (
            context.current is None or context.current.is_empty() or "raw_close" not in context.current.columns
            or context.current["date"].min() != day or context.current["date"].max() != day
        ):
            plan["message"] = "WJ 收盘输入缺失或日期不匹配"
            return plan
        result = service.engine.run(
            sid, context, pool=snapshot.get("symbols"),
            params=snapshot["params"], overrides=snapshot["overrides"],
        )
        if result.as_of != day:
            plan["message"] = "WJ 收盘选股结果日期不匹配"
            return plan
        candidates = _ranked_candidates(result, snapshot)
        if sid == wj_ids.WJ03 and candidates:
            from app.services.rps_rotation import _load_concept_map_df

            mapping, _ = _load_concept_map_df(service.screener.repo, "industry")
            if not mapping.is_empty() and {"_sym_up", "industry"} <= set(mapping.columns):
                grouped = mapping.group_by("_sym_up").agg(pl.col("industry").drop_nulls().unique().alias("industries"))
                themes = {row["_sym_up"]: row["industries"][0] for row in grouped.iter_rows(named=True)
                          if len(row["industries"]) == 1}
                for candidate in candidates:
                    candidate["theme"] = themes.get(candidate["symbol"], "")
        shared[key] = candidates
    plan["candidates"] = shared[key]
    plan["status"] = "awaiting_auction" if plan["candidates"] else "no_candidates"
    plan["message"] = "" if plan["candidates"] else "收盘没有达到策略评分门槛的候选"
    return plan


def _auction_items(service, symbols, day, now, shared):
    records = {}
    symbols = sorted(set(symbols))
    for start in range(0, len(symbols), 100):
        batch = symbols[start:start + 100]
        key = ("wj-auction", day, tuple(batch))
        if key not in shared:
            shared[key] = load_auction_snapshot(
                service.data_dir, target_trade_date=day, candidate_symbols=batch,
            )
        payload = shared[key]
        if payload.get("trade_date") != day.isoformat():
            continue
        for wrapper in payload.get("items", []):
            received = _stamp(wrapper.get("received_at"))
            if (received is None or received.date() != day or not AUCTION_START <= received.time() < OPENING_TIME
                    or wrapper.get("auction_phase") != "closed" or wrapper.get("data_status") != "final"):
                continue
            published = _finite(wrapper.get("timestamp"))
            if published is not None:
                try:
                    published_at = datetime.fromtimestamp(
                        published / 1000 if published > 10_000_000_000 else published, CN_TZ,
                    )
                except (ValueError, OSError, OverflowError):
                    continue
                if published_at.date() != day or published_at > received:
                    continue
            item = wrapper.get("item") or {}
            symbol = str(item.get("thscode") or "").upper()
            price, amount = _finite(item.get("auction_price")), _finite(item.get("auction_amount"))
            if symbol in batch and price is not None and price > 0 and amount is not None and amount > 0:
                records[symbol] = (price, amount, received)
    return records


def _evaluate_auction(service, state, plan, fixed_now, shared):
    now = fixed_now or cn_now()
    day = now.date()
    snapshot = state["snapshot"]
    sid = snapshot["strategy_id"]
    if plan["status"] != "awaiting_auction":
        return
    if any(intent.get("manual_review") for intent in _runtime(state)["exits"].values()):
        plan.update(status="risk_paused", message="有顺延退出持仓需人工复核，暂停开新仓")
        return
    # A partial crash or a slow response never replays an auction after its opening.
    plan["status"] = "checking_auction"
    service._save(state)
    with paper.PAPER_LOCK:
        _, positions, _ = service._check_account(state)
        held = {symbol for symbol, pos in positions.items() if pos["qty"] > 0}
    records = _auction_items(service, [row["symbol"] for row in plan["candidates"]] + list(held), day, now, shared)
    now = fixed_now or cn_now()
    if now.date() != day or not AUCTION_START <= now.time() < OPENING_TIME:
        plan.update(status="missed", message="未能在开盘前完成竞价确认")
        return
    with paper.PAPER_LOCK:
        acc, positions, orders = service._check_account(state)
        held = {symbol for symbol, pos in positions.items() if pos["qty"] > 0}
        marks = {symbol: item[0] for symbol, item in records.items()}
        pause = entry_pause_reason(service, state, day, acc, positions, marks)
        if pause:
            plan.update(status="risk_paused", message=pause)
            return
        live_buys = [o for o in orders if o["side"] == "buy" and o["status"] == "pending"]
        reserved = sum(service._reserved(o, acc) for o in live_buys)
        mv = sum(positions[symbol]["qty"] * marks[symbol] for symbol in held)
        equity = float(acc["cash"]) + mv
        available = max(0.0, float(acc["cash"]) - reserved)
        exposure = max(0.0, equity * snapshot["max_exposure_pct"] - mv - reserved)
        occupied = held | {o["symbol"] for o in live_buys}
        entered = [o for o in orders if o["side"] == "buy"
                   and (o.get("execution_constraints") or {}).get("wj_next_open_date") == day.isoformat()]
        themes = {
            str((o.get("execution_constraints") or {}).get("wj_theme") or "")
            for o in orders if o["side"] == "buy" and o["symbol"] in occupied
        }
        if snapshot.get("sizing_mode", "fixed") == "fixed":
            # Preserve the legacy per-candidate rating cap and exact execution order.
            for candidate in plan["candidates"]:
                current_now = fixed_now or cn_now()
                if current_now.date() != day or current_now.time() >= OPENING_TIME or not available or not exposure:
                    break
                symbol = candidate["symbol"]
                if len(occupied) >= snapshot["max_positions"] or len(entered) >= auction_rule(sid)["max_new_per_day"]:
                    break
                if symbol in occupied or symbol not in records:
                    continue
                theme = candidate["theme"] or "未分类"
                if sid == wj_ids.WJ01 and not candidate["theme"]:
                    continue
                price, amount, received = records[symbol]
                if received > current_now:
                    continue
                close, prior_amount = candidate["signal_close"], candidate["signal_amount"]
                if close is None or close <= 0 or prior_amount is None or prior_amount <= 0:
                    continue
                limit_pct = price_limit_pct(symbol, day)
                up = round(close * (1 + limit_pct) + 1e-9, 2)
                down = round(close * (1 - limit_pct) + 1e-9, 2)
                gap, ratio = price / close - 1, amount / prior_amount
                coef = candidate["environment_coef"]
                if sid == wj_ids.WJ01 and (coef is None or coef <= 0):
                    continue
                decision = entry_eligibility(
                    sid, rating=candidate["rating"], env_coef=coef, gap=gap, amount_ratio=ratio,
                    auction_closed=True, auction_final=True, one_word=price >= up - 0.005 or price <= down + 0.005,
                    daily_entries=len(entered), same_theme_entries=int(theme in themes),
                )
                if not decision["allowed"]:
                    plan["rejected"].append({"symbol": symbol, "reason": decision["reason"]})
                    continue
                cap = min(strategy_position_cap(sid, candidate["rating"], env_coef=coef if coef is not None else 1.0),
                          snapshot["paper_max_position_pct"])
                budget = min(equity * cap, available, exposure)
                qty = paper.qty_from_amount(
                    max(0.0, budget - paper.MIN_COMMISSION) / (1 + acc["commission_pct"] + acc["slippage_bps"] / 10000), up,
                )
                if qty <= 0:
                    continue
                order = service._submit(
                    state, orders, symbol, "buy", "wj_auction_entry", plan["signal_date"], up,
                    qty=qty, order_type="next_open",
                    execution_constraints={
                        "wj_next_open_date": plan["target_date"], "wj_signal_date": plan["signal_date"],
                        "wj_theme": theme, "wj_signal_low": candidate["signal_low"], "wj_auction_price": price,
                        "wj_auction_gap": gap, "wj_auction_ratio": ratio, "wj_auction_received_at": received.isoformat(),
                    },
                    trade_label="WJ 竞价确认入场",
                    trade_detail=f"收盘评分 {candidate['score']:.2f} ({candidate['rating']})，竞价价 {price:.3f}，高开 {gap:.2%}，竞价额占昨额 {ratio:.2%}，仓位上限 {cap:.1%}。固定仓位预算 {budget:,.2f} 元",
                )
                if order:
                    entered.append(order)
                    plan["selected"].append({"symbol": symbol, "order_id": order["id"]})
                    occupied.add(symbol)
                    themes.add(theme)
                    cost = service._reserved(order, acc)
                    available -= cost
                    exposure -= cost
                    service._save(state)
            plan.update(status="submitted", message=f"竞价审核完成，已提交 {len(plan['selected'])} 笔开盘买单")
            return

        prepared = []
        for candidate in plan["candidates"]:
            current_now = fixed_now or cn_now()
            if current_now.date() != day or current_now.time() >= OPENING_TIME or not available or not exposure:
                break
            symbol = candidate["symbol"]
            if symbol in occupied or symbol not in records:
                continue
            theme = candidate["theme"] or "未分类"
            if sid == wj_ids.WJ01 and not candidate["theme"]:
                continue
            price, amount, received = records[symbol]
            if received > current_now:
                continue
            close, prior_amount = candidate["signal_close"], candidate["signal_amount"]
            if close is None or close <= 0 or prior_amount is None or prior_amount <= 0:
                continue
            limit_pct = price_limit_pct(symbol, day)
            up, down = round(close * (1 + limit_pct) + 1e-9, 2), round(close * (1 - limit_pct) + 1e-9, 2)
            gap, ratio = price / close - 1, amount / prior_amount
            coef = candidate["environment_coef"]
            if sid == wj_ids.WJ01 and (coef is None or coef <= 0):
                continue
            decision = entry_eligibility(
                sid, rating=candidate["rating"], env_coef=coef, gap=gap, amount_ratio=ratio,
                auction_closed=True, auction_final=True, one_word=price >= up - 0.005 or price <= down + 0.005,
                daily_entries=0, same_theme_entries=0,
            )
            if not decision["allowed"]:
                plan["rejected"].append({"symbol": symbol, "reason": decision["reason"]})
                continue
            cap = min(strategy_position_cap(sid, candidate["rating"], env_coef=coef if coef is not None else 1.0),
                      snapshot["paper_max_position_pct"])
            prepared.append((candidate, theme, price, gap, ratio, received, up, cap))

        attempted = set()
        stop_distance = {wj_ids.WJ01: 0.05, wj_ids.WJ02: 0.07,
                         wj_ids.WJ03: 0.07, wj_ids.WJ04: 0.07}[sid]
        while available > 0 and exposure > 0 and plan["candidates"]:
            current_now = fixed_now or cn_now()
            if current_now.date() != day or current_now.time() >= OPENING_TIME:
                break
            daily_slots = min(snapshot["max_positions"] - len(occupied),
                              auction_rule(sid)["max_new_per_day"] - len(entered))
            if daily_slots <= 0:
                break
            batch, batch_themes = [], set(themes)
            for item in prepared:
                candidate, theme, *_ = item
                if candidate["symbol"] in attempted or theme in batch_themes:
                    continue
                batch.append(item)
                batch_themes.add(theme)
                if len(batch) >= daily_slots:
                    break
            if not batch:
                break
            sizing = allocation_plan(
                snapshot,
                [(item[0]["symbol"], item[0]["score"]) for item in batch],
                equity=equity,
                available=available,
                capacity=exposure,
                base_pct=snapshot["paper_max_position_pct"],
                hard_caps={item[0]["symbol"]: item[7] for item in batch},
                stop_distances={item[0]["symbol"]: stop_distance for item in batch},
            )
            for item in batch:
                current_now = fixed_now or cn_now()
                if current_now.date() != day or current_now.time() >= OPENING_TIME:
                    break
                candidate, theme, price, gap, ratio, received, up, cap = item
                symbol = candidate["symbol"]
                decision = entry_eligibility(
                    sid, rating=candidate["rating"], env_coef=candidate["environment_coef"], gap=gap,
                    amount_ratio=ratio, auction_closed=True, auction_final=True,
                    one_word=False, daily_entries=len(entered), same_theme_entries=int(theme in themes),
                )
                attempted.add(symbol)
                if not decision["allowed"]:
                    plan["rejected"].append({"symbol": symbol, "reason": decision["reason"]})
                    continue
                size = sizing[symbol]
                budget = min(size["budget"], available, exposure)
                # Size against the exchange ceiling and fee/slippage envelope, not a cheaper auction indicative quote.
                qty = paper.qty_from_amount(
                    max(0.0, budget - paper.MIN_COMMISSION) / (1 + acc["commission_pct"] + acc["slippage_bps"] / 10000), up,
                )
                if qty <= 0:
                    continue
                order = service._submit(
                    state, orders, symbol, "buy", "wj_auction_entry", plan["signal_date"], up,
                    qty=qty, order_type="next_open",
                    execution_constraints={
                        "wj_next_open_date": plan["target_date"], "wj_signal_date": plan["signal_date"],
                        "wj_theme": theme, "wj_signal_low": candidate["signal_low"], "wj_auction_price": price,
                        "wj_auction_gap": gap, "wj_auction_ratio": ratio, "wj_auction_received_at": received.isoformat(),
                    },
                    trade_label="WJ 竞价确认入场",
                    trade_detail=f"收盘评分 {candidate['score']:.2f} ({candidate['rating']})，竞价价 {price:.3f}，高开 {gap:.2%}，竞价额占昨额 {ratio:.2%}，仓位上限 {cap:.1%}。{size.get('detail', '')}",
                )
                if order:
                    entered.append(order)
                    plan["selected"].append({"symbol": symbol, "order_id": order["id"]})
                    occupied.add(symbol)
                    themes.add(theme)
                    cost = service._reserved(order, acc)
                    available -= cost
                    exposure -= cost
                    service._save(state)
    plan.update(status="submitted", message=f"竞价审核完成，已提交 {len(plan['selected'])} 笔开盘买单")


def _close_exits(service, state, fixed_now):
    now = fixed_now or cn_now()
    day = now.date().isoformat()
    account = state["account"]
    sid = state["snapshot"]["strategy_id"]
    quotes = _fresh_quotes(service, now)
    with paper.PAPER_LOCK:
        _, initial_positions, _ = service._check_account(state)
    if not initial_positions:
        return
    ages = service._holding_days(initial_positions, day, observed_today=True)
    with paper.PAPER_LOCK:
        acc, positions, orders = service._check_account(state)
        entry_pause_reason(service, state, day, acc, positions, {symbol: row["raw_close"] for symbol, row in quotes.items()})
        fills = paper.load_fills(service.data_dir, account)
        by_id = {order["id"]: order for order in orders}
        intents = _runtime(state)["exits"]
        for symbol in list(intents):
            if positions.get(symbol, {}).get("qty", 0) <= 0:
                intents.pop(symbol)
        for symbol, position in positions.items():
            quote = quotes.get(symbol)
            age = ages.get(symbol, 0)
            if position["qty"] <= 0 or age < 1 or quote is None:
                continue
            mark, upper, lower, high = (
                _finite(quote.get(field)) for field in ("raw_close", "limit_up_price", "limit_down_price", "raw_high")
            )
            if any(value is None or value <= 0 for value in (mark, upper, lower, high)):
                continue
            buys = [(index, fill) for index, fill in enumerate(fills)
                    if fill.get("symbol") == symbol and fill.get("side") == "buy"]
            if not buys:
                raise ValueError("WJ 持仓缺少买入成交依据")
            index, fill = buys[-1]
            constraints = by_id.get(fill["order_id"], {}).get("execution_constraints") or {}
            factor = math.prod(float(item["factor"]) for item in fills[index + 1:]
                               if item.get("symbol") == symbol and item.get("kind") == "corp_action")
            if factor <= 0:
                raise ValueError("WJ 持仓除权因子不可用")
            entry = float(fill["price"]) / factor
            floor = _finite(constraints.get("wj_signal_low"))
            floor = floor / factor if floor is not None else None
            previous = intents.get(symbol)
            count = int((previous or {}).get("defer_days", 0))
            one_word_down = high <= lower and mark <= lower
            locked_up = mark >= upper
            if one_word_down:
                intent = intents.setdefault(symbol, {"defer_days": 0, "detail": "一字跌停，无法按收盘退出", "reason": "limit_down_defer"})
                if intent.get("last_defer") != day:
                    intent.update(defer_days=count + 1, last_defer=day)
                if intent["defer_days"] >= 5:
                    intent["manual_review"] = True
                    state.update(message=f"{symbol} 连续跌停顺延已满，需人工复核")
                service._save(state)
                continue
            if previous and previous.get("manual_review"):
                continue
            decision = close_exit_decision(
                sid, holding_days=age, entry=entry, close=mark, limit_up_locked=locked_up,
                one_word_limit_down=False, signal_low=floor, defer_days=count,
            )
            if not previous and decision["action"] != "sell_close":
                continue
            if previous is None:
                previous = {
                    "reason": decision["reason"], "label": decision["label"], "defer_days": 0,
                    "detail": exit_detail(now.isoformat(), mark, position,
                                          rule=f"{decision['label']}，持有日 {age}，阈值 {decision['threshold']}"),
                }
                intents[symbol] = previous
                service._save(state)
            capacity = paper.sell_capacity(service.data_dir, symbol, account)
            qty = (max(0, (capacity[0] - capacity[1]) if capacity else 0) // paper.LOT_SIZE) * paper.LOT_SIZE
            current = fixed_now or cn_now()
            if qty and current.date() == now.date() and EXIT_START <= current.time() < EXIT_END:
                order = service._submit(
                    state, orders, symbol, "sell", "wj_close_exit", day, mark, qty=qty,
                    order_type="close", execution_constraints={"wj_close_date": day, "wj_rule_trigger_date": day},
                    trade_label=previous.get("label", "WJ 顺延退出"), trade_detail=previous["detail"],
                )
                if order:
                    previous["last_order"] = order["id"]
                    service._save(state)


def evaluate(service, state: dict, fixed_now: datetime | None, shared: dict) -> None:
    now = fixed_now or cn_now()
    day = now.date()
    if day.weekday() >= 5:
        state.update(status="waiting", message="等待交易日")
        return
    runtime = _runtime(state)
    plans = runtime["plans"]
    for plan in plans.values():
        if (plan.get("status") in {"awaiting_auction", "checking_auction"} and plan.get("target_date")
                and plan["target_date"] <= day.isoformat()
                and (plan["target_date"] < day.isoformat() or now.time() >= OPENING_TIME)):
            plan.update(status="missed", message="错过首个交易日竞价确认窗口")
    if EXIT_START <= now.time() < EXIT_END:
        state.update(status="running", message="WJ 已检查临近收盘退出条件")
        _close_exits(service, state, fixed_now)
        return
    if AUCTION_START <= now.time() < OPENING_TIME:
        for plan in plans.values():
            if plan.get("target_date") == day.isoformat():
                _evaluate_auction(service, state, plan, fixed_now, shared)
                state.update(status="running", message=plan.get("message") or "竞价确认中")
                return
        state.update(status="waiting", message="缺少上一交易日冻结候选，等待下一次收盘")
        return
    if now.time() >= FREEZE_AFTER and (day.isoformat() not in plans or plans[day.isoformat()]["status"] == "failed"):
        plan = _freeze_plan(service, state, day, shared)
        plans[day.isoformat()] = plan
        for earlier in sorted(plans)[:-4]:
            plans.pop(earlier)
        state.update(status="waiting" if plan["status"] == "failed" else "running",
                     message=plan.get("message") or f"已冻结 {len(plan['candidates'])} 只候选，等待下一交易日竞价")
        if plan["status"] != "failed":
            state["last_bar"] = day.isoformat()
        service._save(state)
        return
    latest = plans.get(day.isoformat())
    if any(intent.get("manual_review") for intent in runtime["exits"].values()):
        state.update(status="waiting", message="有持仓已达到跌停顺延上限，需人工复核")
        return
    if latest and latest["status"] == "awaiting_auction":
        state.update(status="running", message=f"已冻结 {len(latest['candidates'])} 只候选，等待下一交易日竞价")
        return
    state.update(status="waiting", message="等待下一次竞价、临近收盘或收盘候选评估")
