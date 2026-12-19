"""Run the installed board rules through the dedicated paper ledger."""

import json
from datetime import datetime, timedelta
from types import SimpleNamespace

import polars as pl
import pytest

from app.custom.paper_execution import leader_execution
from app.custom.paper_execution.service import ExecutionService
from app.market_time import CN_TZ
from app.strategy import leader_board, paper
from app.strategy.engine import StrategyDataContext, StrategyEngine
from app.strategy.leader_board_install import strategy_group

SYMBOL = "600000.SH"
ENTRY = datetime(2026, 12, 11, 9, 36, 10, tzinfo=CN_TZ)
SELL = datetime(2026, 12, 14, 9, 31, 10, tzinfo=CN_TZ)


def _bars(lag=0):
    rows = []
    opening = 10.4
    for index, close in enumerate((10.45, 10.52, 10.63, 10.72, 10.83, 11.0)):
        stamp = ENTRY.replace(minute=31, second=0, tzinfo=None) + timedelta(minutes=index - lag)
        rows.append({
            "symbol": SYMBOL, "datetime": stamp, "open": opening, "close": close,
            "high": close, "low": opening, "volume": 1800.0,
            "amount": (opening + close) * 90000,
            "auction_price": 10.4, "auction_at": ENTRY.replace(minute=26, second=0, tzinfo=None),
            "entry_limit_price": 11.0, "auction_gap_pct": 4.0, "auction_amount_ratio_pct": 4.0,
            "prior_amount": 200_000_000.0, "rank": 1, "limit_up_count": 3, "member": "题材",
            "prior_boards": 1, "historical_cum_lots": (index + 1) * 800.0,
        })
        opening = close
    return pl.DataFrame(rows)


@pytest.fixture
def env(tmp_path, monkeypatch):
    directory = tmp_path / "strategies" / "custom"
    directory.mkdir(parents=True)
    for path, data in strategy_group().files.items():
        (directory / path).write_text(data, encoding="utf-8")
    engine = StrategyEngine([directory])
    progress = SimpleNamespace(now=ENTRY, bars=_bars(), mark=11.0, ask=None, bid=None, book_lag=0)
    monkeypatch.setattr(paper, "cn_today", lambda: progress.now.date())
    monkeypatch.setattr(paper, "cn_now", lambda: progress.now)
    monkeypatch.setattr(paper, "next_trading_session", lambda day: (
        SELL.date() if day == ENTRY.date() else day + timedelta(days=1)
    ))
    monkeypatch.setattr(paper, "read_daily_bar", lambda *_: {"close": 11.0})
    paper.create_account(tmp_path, 1_000_000)

    def quotes():
        up, down = (11.0, 9.0) if progress.now.date() == ENTRY.date() else (12.10, 9.90)
        return pl.DataFrame({
            "symbol": [SYMBOL], "raw_close": [progress.mark],
            "limit_up_price": [up - 0.005], "limit_down_price": [down + 0.005],
            "quote_ts": [int(progress.now.timestamp() * 1000)], "date": [progress.now.date()],
        }), progress.now.date()

    def book(symbols):
        return {symbol: {
            "ask_prices": [progress.ask or 0], "ask_volumes": [999],
            "bid_prices": [progress.bid or 0], "bid_volumes": [999],
            "timestamp": int((progress.now.timestamp() - progress.book_lag) * 1000),
        } for symbol in symbols}

    def context(_engine, day, ids, **kwargs):
        return StrategyDataContext(
            "stock", "1m", day, current=kwargs["current"], history=pl.DataFrame(),
            strategy_minute_history={sid: progress.bars for sid in ids},
        )

    service = ExecutionService(
        tmp_path, engine, SimpleNamespace(build_strategy_context=context),
        SimpleNamespace(get_enriched_today=quotes), depth=SimpleNamespace(get_execution_depth=book),
    )
    return progress, service


def _bind(service, sid):
    source = {"strategy_id": sid, "execution_mode": "intraday", "max_positions": 5,
              "entry_pct_equity": 50, "cooldown_days": 0}
    revision = service.preview(source)["revision"]
    return service.bind("default", source, revision, now=ENTRY)


def _fill_entry(data, service):
    _bind(service, "leader_board_1_to_2")
    service.tick(data.now)
    data.now += timedelta(seconds=8)
    data.ask = 11.0
    data.book_lag = 10
    service.tick(data.now)
    data.now += timedelta(seconds=8)
    data.book_lag = 0
    service.tick(data.now)
    service.tick(data.now)
    assert paper.load_fills(service.data_dir)[0]["side"] == "buy"


def test_score_weight_keeps_theme_limits_and_uses_same_theme_fallback(env):
    data, service = env
    _bind(service, "leader_board_1_to_2")
    state = service._load("default")
    state["snapshot"]["sizing_mode"] = "score_weight"
    now = data.now
    symbols = ("600001.SH", "600002.SH", "600003.SH")
    rows = [
        {"symbol": symbols[0], "member": "题材甲", "score": 90.0, "last_datetime": now,
         "entry_limit_price": 1000.0, "entry_path": "首封"},
        {"symbol": symbols[1], "member": "题材甲", "score": 80.0, "last_datetime": now,
         "entry_limit_price": 10.0, "entry_path": "回封"},
        {"symbol": symbols[2], "member": "题材乙", "score": 70.0, "last_datetime": now,
         "entry_limit_price": 20.0, "entry_path": "首封"},
    ]
    result = SimpleNamespace(rows=rows, scores={row["symbol"]: row["score"] for row in rows})
    quotes = {
        symbols[0]: (1000.0, int(now.timestamp() * 1000), 1000.0, 900.0),
        symbols[1]: (10.0, int(now.timestamp() * 1000), 10.0, 9.0),
        symbols[2]: (20.0, int(now.timestamp() * 1000), 20.0, 18.0),
    }
    account = paper.get_account(service.data_dir, "default")
    positions = paper.load_positions(service.data_dir, "default")
    orders = paper.load_orders(service.data_dir, "default")

    leader_execution._submit_entries(service, state, result, now, quotes, account, positions, orders)

    submitted = [order for order in orders if order["side"] == "buy"]
    assert [order["symbol"] for order in submitted] == [symbols[2], symbols[1]]
    assert [order["execution_constraints"]["leader_limit_up"] for order in submitted] == [20.0, 10.0]
    assert "评分加权" in submitted[0]["trade_reason"]["detail"]
    assert "80.00" in submitted[1]["trade_reason"]["detail"]


def test_batch_creation_binds_all_four_cards_to_independent_accounts(env):
    _data, service = env
    metadata = service.data_dir / "user_data" / "strategy_pool.json"
    metadata.parent.mkdir(parents=True, exist_ok=True)
    metadata.write_text(json.dumps({
        "version": 2, "revision": 1, "groups": [{"name": "打板策略", "id": "leaders"}],
        "pool": list(leader_board.STRATEGY_IDS),
        "meta": {sid: {"group": "leaders"} for sid in leader_board.STRATEGY_IDS},
    }, ensure_ascii=False), encoding="utf-8")
    options = {"group_id": "leaders", "initial_cash": 1_000_000, "execution_mode": "intraday"}
    preview = service.preview_group(options)
    assert len(preview["rows"]) == 4
    assert {row["status"] for row in preview["rows"]} == {"ready"}
    created = service.create_group(options, preview["revision"])["created"]
    assert {row["strategy_id"] for row in created} == set(leader_board.STRATEGY_IDS)
    assert len({row["account"] for row in created}) == 4
    assert all(service.get(row["account"])["snapshot"]["entry_fill"] == "leader_limit" for row in created)
    assert {row["status"] for row in service.preview_group(options)["rows"]} == {"existing"}


@pytest.mark.parametrize("sid", [*leader_board.STRATEGIES, *leader_board.FLOW_STRATEGIES])
def test_same_stock_rules_feed_a_dedicated_limit_order(env, sid):
    data, service = env
    if "2_to_3" in sid:
        data.bars = data.bars.with_columns(pl.lit(2).alias("prior_boards"))
    binding = _bind(service, sid)
    assert binding["snapshot"]["paper_leader_board"] in (1, 2)
    service.tick(data.now)
    assert len(orders := paper.load_orders(service.data_dir)) == 1
    assert orders[0]["status"] == "pending"
    assert orders[0]["order_type"] == "leader_limit"
    assert orders[0]["ref_price"] == 11
    equity_cap = 10_000 if "2_to_3" in sid else 20_000
    assert 0 < orders[0]["qty"] * 11 <= equity_cap
    assert paper.load_fills(service.data_dir) == []


def test_fill_requires_fresh_depth_after_submission_and_sell_respects_t1(env):
    data, service = env
    _bind(service, "leader_board_1_to_2")
    service.tick(data.now)
    data.now += timedelta(seconds=8)
    data.ask = 11.0
    data.book_lag = 10
    service.tick(data.now)
    assert paper.load_fills(service.data_dir) == []

    data.now += timedelta(seconds=8)
    data.book_lag = 0
    service.tick(data.now)
    service.tick(data.now)
    buy, = paper.load_fills(service.data_dir)
    assert buy["price"] == 11 and buy["side"] == "buy"
    assert buy["execution_date"] == ENTRY.date().isoformat()

    data.mark = 10.4
    data.now += timedelta(seconds=45)
    service.tick(data.now)
    assert len(paper.load_orders(service.data_dir)) == 1

    data.now, data.ask = SELL, None
    data.bars = pl.DataFrame()  # Don’t need a new candidate to evaluate a holding.
    service.tick(data.now)
    sell_order, = [o for o in paper.load_orders(service.data_dir) if o["side"] == "sell"]
    assert sell_order["trade_reason"]["label"] == "保护止损"
    assert sell_order["status"] == "pending"

    data.now += timedelta(seconds=10)
    data.bid = 10.39
    service.tick(data.now)
    buy, sell = paper.load_fills(service.data_dir)
    assert sell["price"] == 10.39 and sell["qty"] == buy["qty"]
    assert sell["execution_date"] == SELL.date().isoformat()


def test_exit_detail_is_frozen_across_expired_order_retry(env):
    data, service = env
    _fill_entry(data, service)
    data.now, data.mark, data.bars = SELL, 10.4, pl.DataFrame()
    service.tick(data.now)

    first, = [o for o in paper.load_orders(service.data_dir) if o["side"] == "sell"]
    detail = first["trade_reason"]["detail"]
    assert first["trade_reason"]["label"] == "保护止损"
    assert "首次触发时间 2026-12-14 09:31:10+0800" in detail
    assert "实际报价 10.4000 元" in detail
    assert "买入基准 11.0000 元" in detail
    assert "有效触发价 10.5600 元" in detail
    assert "可卖以来峰值" in detail and "触发时持仓" in detail
    assert service.get("default")["exits"][SYMBOL]["detail"] == detail

    data.now += timedelta(seconds=31)
    service.tick(data.now)
    sells = [o for o in paper.load_orders(service.data_dir) if o["side"] == "sell"]
    assert len(sells) == 2
    expired = next(o for o in sells if o["status"] == "expired")
    pending = next(o for o in sells if o["status"] == "pending")
    assert expired["trade_reason"]["detail"] == pending["trade_reason"]["detail"] == detail
    assert service.get("default")["exits"][SYMBOL]["detail"] == detail


def test_legacy_exit_intent_without_detail_remains_submittable(env):
    data, service = env
    _fill_entry(data, service)
    state = service._load("default")
    state["exits"][SYMBOL] = {
        "reason": "stop_loss", "label": "保护止损", "at": SELL.isoformat(),
    }
    service._save(state)

    data.now, data.mark, data.bars = SELL, 10.4, pl.DataFrame()
    service.tick(data.now)
    sell, = [o for o in paper.load_orders(service.data_dir) if o["side"] == "sell"]
    detail = sell["trade_reason"]["detail"]
    assert sell["trade_reason"]["label"] == "保护止损"
    assert "兼容旧版退出意图" in detail
    assert "首次报价及触发阈值未保存" in detail
    assert "首次触发时间 2026-12-14 09:31:10+0800" in detail
    assert service.get("default")["exits"][SYMBOL]["detail"] == detail


@pytest.mark.parametrize(
    ("mark", "entry_close", "evidence"),
    [
        (10.6, 11.0, "次日转弱的前收基准 11.0000 元，转弱阈值 10.6700 元"),
        (10.8, 10.9, "买入日收盘 10.9000 元，低于买入日涨停价 11.0000 元"),
    ],
)
def test_weak_exit_detail_records_the_triggering_evidence(env, monkeypatch, mark, entry_close, evidence):
    data, service = env
    _fill_entry(data, service)
    monkeypatch.setattr(paper, "read_daily_bar", lambda *_: {"close": entry_close})
    data.now, data.mark, data.bars = SELL, mark, pl.DataFrame()
    service.tick(data.now)

    sell, = [o for o in paper.load_orders(service.data_dir) if o["side"] == "sell"]
    assert sell["trade_reason"]["label"] == "买入日炸板或次日转弱"
    assert evidence in sell["trade_reason"]["detail"]


@pytest.mark.parametrize(
    ("when", "label", "threshold"),
    [
        (SELL.replace(hour=10, minute=30), "未晋级到时退出", "报价 < 涨停价 12.1000 元，并已到 10:30:00 检查时点"),
        (SELL.replace(day=15, hour=14, minute=50), "持有到期", "到期时点 >= 14:50:00"),
    ],
)
def test_time_based_exit_details_record_trading_day_and_threshold(env, when, label, threshold):
    data, service = env
    _fill_entry(data, service)
    data.now, data.mark, data.bars = when, 11.0, pl.DataFrame()
    service.tick(data.now)

    sell, = [o for o in paper.load_orders(service.data_dir) if o["side"] == "sell"]
    detail = sell["trade_reason"]["detail"]
    assert sell["trade_reason"]["label"] == label
    assert f"触发交易日 {when.date().isoformat()}" in detail
    assert f"时段 {when.strftime('%H:%M:%S')}" in detail
    assert threshold in detail


@pytest.mark.parametrize("exit_mode", ["open", "timeout"])
def test_no_synthetic_fill_at_limit_and_no_reentry(env, exit_mode):
    data, service = env
    _bind(service, "leader_board_1_to_2")
    service.tick(data.now)
    data.now += timedelta(seconds=31 if exit_mode == "timeout" else 10)
    if exit_mode == "open":
        data.mark = 10.98
    service.tick(data.now)
    assert paper.load_fills(service.data_dir) == []
    order, = paper.load_orders(service.data_dir)
    assert order["status"] == "expired"
    assert ("到期" if exit_mode == "timeout" else "开板") in order["reason"]
    data.now += timedelta(seconds=2)
    data.mark = 11.0
    service.tick(data.now)
    assert len(paper.load_orders(service.data_dir)) == 1


def test_delayed_minutes_do_not_produce_orders(env):
    data, service = env
    _bind(service, "leader_board_1_to_2")
    data.now += timedelta(minutes=15)
    service.tick(data.now)
    assert paper.load_orders(service.data_dir) == []
    assert "新鲜" in service.get("default")["message"]
