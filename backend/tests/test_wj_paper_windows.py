from datetime import date, datetime, time, timedelta
from types import SimpleNamespace

import polars as pl

from app.custom.paper_execution.service import ExecutionService
from app.custom.paper_execution.wj_minute_execution import entry_window, evaluate
from app.custom.paper_execution.wj_risk import entry_pause_reason
from app.market_time import CN_TZ
from app.strategy import paper

SYMBOL = "600519.SH"


def test_wj05_next_minute_window_rejects_historical_or_stale_signal():
    signal = datetime(2026, 12, 18, 9, 46, tzinfo=CN_TZ)
    bound = signal - timedelta(minutes=10)
    quote = signal + timedelta(minutes=1, seconds=1)
    stamp = quote.timestamp() * 1000
    assert entry_window(signal, stamp, quote + timedelta(seconds=1), bound)
    assert not entry_window(signal, stamp, signal + timedelta(minutes=2), bound)
    assert not entry_window(signal, stamp, quote + timedelta(seconds=11), bound)
    assert not entry_window(signal, stamp, quote, signal + timedelta(seconds=1))
    assert not entry_window(signal, signal.timestamp() * 1000, quote, bound)


def test_wj_daily_buy_cannot_carry_to_a_later_open(tmp_path, monkeypatch):
    signal = date(2026, 12, 17)
    target = date(2026, 12, 18)
    now = datetime.combine(target, time(9, 26), CN_TZ)
    monkeypatch.setattr(paper, "cn_now", lambda: now)
    monkeypatch.setattr(paper, "cn_today", lambda: now.date())
    monkeypatch.setattr(paper, "next_trading_session", lambda value: target if value == signal else None)
    paper.create_account(tmp_path, 100_000)
    args = {
        "qty": 100, "ref_price": 10.0, "order_type": "next_open",
        "source": paper.STRATEGY_EXECUTION_SOURCE_PREFIX + "wj:test",
        "execution_constraints": {"wj_next_open_date": target.isoformat(), "wj_signal_date": signal.isoformat()},
    }
    order, error = paper.create_order(tmp_path, SYMBOL, "buy", **args)
    assert error is None and order["status"] == "pending"
    result = paper.settle_day(tmp_path, "2026-12-21")
    assert result["filled"] == 0 and result["expired"] == 1

    now = now.replace(hour=9, minute=31)
    order, error = paper.create_order(tmp_path, SYMBOL, "buy", **args)
    assert order is None and error


def test_auction_confirmed_buy_fills_only_the_authorized_open(tmp_path, monkeypatch):
    signal = date(2026, 12, 17)
    target = date(2026, 12, 18)
    now = datetime.combine(target, time(9, 26), CN_TZ)
    monkeypatch.setattr(paper, "cn_now", lambda: now)
    monkeypatch.setattr(paper, "cn_today", lambda: now.date())
    monkeypatch.setattr(paper, "next_trading_session", lambda _value: target)
    monkeypatch.setattr(paper, "read_daily_bar", lambda *_args: {"open": 10.2, "high": 10.9, "low": 10.1, "close": 10.7})
    monkeypatch.setattr(paper, "_prev_close", lambda *_args: 10.0)
    paper.create_account(tmp_path, 100_000, slippage_bps=0)
    order, error = paper.create_order(
        tmp_path, SYMBOL, "buy", qty=100, ref_price=10.1, order_type="next_open",
        source=paper.STRATEGY_EXECUTION_SOURCE_PREFIX + "wj:confirmed",
        execution_constraints={"wj_next_open_date": target.isoformat(), "wj_signal_date": signal.isoformat()},
    )
    assert error is None and order
    now = now.replace(hour=15, minute=10)
    assert paper.settle_day(tmp_path, target.isoformat())["filled"] == 1
    assert paper.settle_day(tmp_path, target.isoformat())["filled"] == 0
    fill, = paper.load_fills(tmp_path)
    assert fill["price"] == 10.2
    assert fill["execution_date"] == target.isoformat()
    assert fill["execution_time_kind"] == "open"


def test_wj_minute_order_expires_without_close_price_fallback(tmp_path, monkeypatch):
    target = date(2026, 12, 18)
    now = datetime.combine(target, time(9, 47), CN_TZ)
    monkeypatch.setattr(paper, "cn_now", lambda: now)
    monkeypatch.setattr(paper, "cn_today", lambda: now.date())
    paper.create_account(tmp_path, 100_000)
    order, error = paper.create_order(
        tmp_path, SYMBOL, "buy", qty=100, ref_price=10.0, order_type="market",
        source=paper.STRATEGY_EXECUTION_SOURCE_PREFIX + "wj05:test",
        execution_constraints={
            "wj_market_session": target.isoformat(), "wj_expires_at": (now + timedelta(seconds=10)).isoformat(),
        },
    )
    assert error is None
    now += timedelta(seconds=11)
    assert paper.evaluate_intraday(tmp_path, {SYMBOL: 10.0}) == []
    assert paper.get_order(tmp_path, order["id"])["status"] == "expired"
    assert not paper.load_fills(tmp_path)


def test_wj_account_drawdown_and_loss_circuit_state_persists(tmp_path, monkeypatch):
    day = date(2026, 12, 18)
    state = {"account": "test"}
    service = SimpleNamespace(data_dir=tmp_path, _save=lambda _state: None)
    account = {"initial_cash": 100_000, "cash": 89_000}
    monkeypatch.setattr(paper, "load_nav", lambda *_args: [{"date": "2026-12-17", "nav": 105_000}])
    monkeypatch.setattr(paper, "round_trips", lambda *_args: [])
    assert entry_pause_reason(service, state, day, account, {}, prices={})
    assert state["wj_account_risk"]["drawdown_paused"] is True
    account["cash"] = 100_000
    assert entry_pause_reason(service, state, day, account, {}, prices={})
    assert state["wj_account_risk"]["drawdown_paused"] is False
    account["cash"] = 105_000
    assert entry_pause_reason(service, state, day, account, {}, prices={}) is None


def test_wj01_rating_multiplier_is_applied_before_cap():
    from app.custom.paper_execution.wj_rules import strategy_position_cap
    from app.strategy.wj_ids import WJ01

    assert strategy_position_cap(WJ01, "S", env_coef=0.5) == 0.12


def test_wj05_books_fresh_next_minute_and_exits_only_when_sellable(tmp_path, monkeypatch):
    from app.strategy.wj_ids import WJ05

    session = date(2026, 12, 18)
    now = datetime.combine(session, time(9, 47, 3), CN_TZ)
    mark = 10.5
    monkeypatch.setattr(paper, "cn_now", lambda: now)
    monkeypatch.setattr(paper, "cn_today", lambda: now.date())
    monkeypatch.setattr(paper, "_prev_close", lambda *_args: 10.0)
    paper.create_account(tmp_path, 100_000, slippage_bps=0)

    def current():
        return pl.DataFrame({
            "symbol": [SYMBOL], "date": [now.date()], "close": [mark], "raw_close": [mark],
            "quote_ts": [int(now.timestamp() * 1000)], "limit_up_price": [11.0], "limit_down_price": [9.0],
        }), now.date()

    result = SimpleNamespace(as_of=session, rows=[{
        "symbol": SYMBOL, "last_datetime": now.replace(minute=46, second=0, tzinfo=None),
        "score": 6.0, "protection_price": 10.0,
    }])
    service = ExecutionService(
        tmp_path, SimpleNamespace(run=lambda *_args, **_kwargs: result),
        SimpleNamespace(build_strategy_context=lambda *_args, **_kwargs: None),
        quotes=SimpleNamespace(get_enriched_today=current),
    )
    state = {
        "account": "default", "revision": "test", "bound_at": now.replace(hour=9, minute=0).isoformat(),
        "snapshot": {
            "strategy_id": WJ05, "name": "WJ05", "paper_wj_strategy": WJ05,
            "params": {}, "overrides": {}, "symbols": None, "fees": {
                key: paper.get_account(tmp_path)[key] for key in ("commission_pct", "stamp_tax_pct", "slippage_bps")
            },
            "max_positions": 1, "max_exposure_pct": 0.2, "entry_pct_equity": 20, "cooldown_days": 2,
        },
    }
    evaluate(service, state, now, {})
    fills = paper.load_fills(tmp_path)
    assert len(fills) == 1 and fills[0]["side"] == "buy"
    assert fills[0]["price"] == 10.5
    mark = 9.9
    now += timedelta(minutes=5)
    evaluate(service, state, now, {})
    assert len(paper.load_fills(tmp_path)) == 1
    assert SYMBOL in state["wj05_exit_intents"]
    now = datetime.combine(date(2026, 12, 21), time(10), CN_TZ)
    evaluate(service, state, now, {})
    fills = paper.load_fills(tmp_path)
    assert len(fills) == 2 and fills[-1]["side"] == "sell"
    assert "保护" in fills[-1]["trade_reason"]["label"]
