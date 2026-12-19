from datetime import date, datetime, time
from types import SimpleNamespace

import polars as pl
import pytest

from app.custom.paper_execution import wj_daily_execution as daily
from app.custom.paper_execution.service import ExecutionService
from app.market_time import CN_TZ
from app.strategy import paper, wj_ids

SYMBOL = "600519.SH"


@pytest.mark.parametrize("sizing_mode", [None, "score_tier", "risk_adjusted"])
def test_wj01_freezes_confirmed_candidates_and_exits_on_first_sellable_close(tmp_path, monkeypatch, sizing_mode):
    signal = date(2026, 12, 16)
    buy_day = date(2026, 12, 17)
    sell_day = date(2026, 12, 18)
    now = datetime.combine(signal, time(15, 10), CN_TZ)
    monkeypatch.setattr(paper, "cn_now", lambda: now)
    monkeypatch.setattr(paper, "cn_today", lambda: now.date())
    monkeypatch.setattr(paper, "next_trading_session", lambda day: {signal: buy_day, buy_day: sell_day}.get(day))
    monkeypatch.setattr(paper, "_prev_close", lambda *_args: 10.0)
    monkeypatch.setattr(paper, "read_daily_bar", lambda *_args: {"open": 10.2, "close": 10.5})
    paper.create_account(tmp_path, 100_000, slippage_bps=0)
    row = {"symbol": SYMBOL, "name": "样本", "score": 80.0, "raw_close": 10.0,
           "raw_low": 9.8, "amount": 2e9, "wj_env_coef": 1.0, "wj_theme_name": "测试"}
    result = SimpleNamespace(rows=[row], as_of=signal)
    data = pl.DataFrame({"symbol": [SYMBOL], "raw_close": [10.0], "date": [signal]})

    def quotes():
        return pl.DataFrame({
            "symbol": [SYMBOL], "raw_close": [10.5], "quote_ts": [now.timestamp() * 1000],
            "limit_up_price": [11.0], "limit_down_price": [9.0], "raw_high": [10.8], "raw_low": [10.0],
        }), now.date()

    service = ExecutionService(
        tmp_path, SimpleNamespace(run=lambda *_args, **_kwargs: result),
        SimpleNamespace(
            latest_date=lambda: signal, build_strategy_context=lambda *_args, **_kwargs: SimpleNamespace(current=data),
        ),
        quotes=SimpleNamespace(status=lambda: {"final_sync_done": True}, get_enriched_today=quotes),
    )
    monkeypatch.setattr(service, "_holding_days", lambda *_args, **_kwargs: {SYMBOL: 1})
    state = {
        "account": "default", "revision": "wj-test", "snapshot": {
            "strategy_id": wj_ids.WJ01, "name": "WJ01", "params": {}, "overrides": {},
            "paper_max_position_pct": 0.2, "max_positions": 2, "max_exposure_pct": 0.4,
            "fees": {key: paper.get_account(tmp_path)[key]
                     for key in ("commission_pct", "stamp_tax_pct", "slippage_bps")},
        },
    }
    if sizing_mode:
        state["snapshot"]["sizing_mode"] = sizing_mode
    daily.evaluate(service, state, now, {})
    plan = state["wj_execution"]["plans"][signal.isoformat()]
    assert plan["status"] == "awaiting_auction" and not paper.load_orders(tmp_path)

    now = datetime.combine(buy_day, time(9, 26), CN_TZ)
    monkeypatch.setattr(daily, "load_auction_snapshot", lambda *_args, **_kwargs: {
        "trade_date": buy_day.isoformat(), "items": [
            {"received_at": now.isoformat(), "auction_phase": "closed", "data_status": "final",
             "item": {"thscode": SYMBOL, "auction_price": 10.2, "auction_amount": 1e8}},
        ],
    })
    daily.evaluate(service, state, now, {})
    assert len(paper.load_orders(tmp_path)) == 1
    if sizing_mode:
        buy = paper.load_orders(tmp_path)[0]
        assert buy["qty"] * buy["ref_price"] <= 16_000
        assert "评分 80.00" in buy["trade_reason"]["detail"]
    daily.evaluate(service, state, now, {})
    assert len(paper.load_orders(tmp_path)) == 1
    now = datetime.combine(buy_day, time(15, 10), CN_TZ)
    assert paper.settle_day(tmp_path, buy_day.isoformat())["filled"] == 1

    now = datetime.combine(sell_day, time(14, 56), CN_TZ)
    daily.evaluate(service, state, now, {})
    orders = paper.load_orders(tmp_path)
    assert len(orders) == 2
    assert any(order["side"] == "sell" and order["order_type"] == "close" for order in orders)
    now = datetime.combine(sell_day, time(15, 10), CN_TZ)
    assert paper.settle_day(tmp_path, sell_day.isoformat())["filled"] == 1
    assert len(paper.load_fills(tmp_path)) == 2


def test_auction_received_after_open_is_not_a_valid_confirmation(tmp_path, monkeypatch):
    day = date(2026, 12, 18)
    now = datetime.combine(day, time(9, 27), CN_TZ)
    monkeypatch.setattr(daily, "load_auction_snapshot", lambda *_args, **_kwargs: {
        "trade_date": day.isoformat(), "items": [
            {"received_at": now.replace(hour=10).isoformat(), "auction_phase": "closed", "data_status": "final",
             "item": {"thscode": SYMBOL, "auction_price": 10.2, "auction_amount": 1e8}},
        ],
    })
    assert daily._auction_items(SimpleNamespace(data_dir=tmp_path), [SYMBOL], day, now, {}) == {}
