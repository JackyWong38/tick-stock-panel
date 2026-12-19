"""扩展的信号/参数/订单契约，使用真实策略引擎与模拟仓账务。"""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import polars as pl
import pytest

from app.custom.paper_execution import service as execution_module
from app.custom.paper_execution.service import ExecutionService
from app.data_providers.base import ProviderRequestError
from app.enriched_generation import EnrichedGenerationUnavailableError
from app.market_time import CN_TZ
from app.services import daily_health, kline_sync
from app.services.daily_health import DailyIntegrityError
from app.services.data_integrity import IntegrityIssue
from app.services.shared_work import WorkBusyError
from app.strategy import config, paper, paper_auto
from app.strategy.engine import StrategyDataContext, StrategyEngine

DAY = date(2026, 10, 26)
NOW = datetime(2026, 10, 26, 16, tzinfo=CN_TZ)


@pytest.fixture
def env(tmp_path, monkeypatch):
    directory = tmp_path / "strategies" / "custom"
    directory.mkdir(parents=True)
    path = directory / "demo.py"
    path.write_text("""import polars as pl
META = {"id": "demo", "name": "示例", "params": [{"id": "threshold", "type": "float", "default": 8., "min": 0., "max": 20.}], "scoring": {}, "limit": 1}
BASIC_FILTER = {"enabled": False}
ENTRY_SIGNALS = ["entry"]
EXIT_SIGNALS = ["exit"]
def filter(df, params):
    return pl.col("close") > params["threshold"]
""", encoding="utf-8")
    engine = StrategyEngine([directory])
    frame = pl.DataFrame(
        {
            "symbol": [f"{i:06d}.SZ" for i in range(6)],
            "date": [DAY] * 6,
            "close": [10.0] * 6,
            "raw_close": [10.0] * 6,
            "signal_entry": [True] * 6,
            "signal_exit": [False] * 6,
        }
    )

    class Screener:
        minute_history = pl.DataFrame()
        daily_history = None

        def latest_date(self):
            return DAY

        def build_strategy_context(self, _engine, as_of, *_args, **kwargs):
            timeframe = kwargs.get("timeframe", "1d")
            if timeframe == "1m":
                return StrategyDataContext(
                    "stock", "1m", as_of,
                    current=kwargs.get("current", self.frame),
                    history=self.minute_history if kwargs.get("minute_history") is None else kwargs["minute_history"],
                    daily_history=self.daily_history,
                )
            return StrategyDataContext("stock", "1d", as_of, current=kwargs.get("current", self.frame))

    screener = Screener()
    screener.frame = frame
    quotes = SimpleNamespace(status=lambda: {"final_sync_done": True, "final_sync_failed": None})
    monkeypatch.setattr(paper, "cn_today", lambda: DAY)
    monkeypatch.setattr(paper, "cn_now", lambda: NOW)
    paper.create_account(tmp_path, 100_000)
    service = ExecutionService(tmp_path, engine, screener, quotes)
    return SimpleNamespace(
        root=tmp_path, engine=engine, service=service, screener=screener, path=path
    )


def bind(env, **config_values):
    source = {
        "config": {
            "strategy_id": "demo",
            "initial_capital": 100_000,
            "max_positions": 10,
            **config_values,
        }
    }
    preview = env.service.preview(source)
    return env.service.bind("default", source, preview["revision"], now=NOW)


def bind_intraday(env, *, max_positions=2, entry_pct_equity=10, cooldown_days=0):
    source = {
        "strategy_id": "demo",
        "execution_mode": "intraday",
        "max_positions": max_positions,
        "entry_pct_equity": entry_pct_equity,
        "cooldown_days": cooldown_days,
    }
    preview = env.service.preview(source)
    return env.service.bind("default", source, preview["revision"], now=NOW)


def set_intraday_quotes(env, now, *, entry=True, exit=False, timestamps=None):
    rows = env.screener.frame.with_columns(
        pl.lit(now.date()).alias("date"),
        pl.lit(10.0).alias("raw_close"),
        pl.lit(entry).alias("signal_entry"),
        pl.lit(exit).alias("signal_exit"),
    )
    if timestamps is None:
        timestamps = [int(now.timestamp() * 1000)] * rows.height
    rows = rows.with_columns(pl.Series("quote_ts", timestamps))
    env.screener.frame = rows
    env.service.quotes.status = lambda: {"quote_age_ms": 0}
    env.service.quotes.get_enriched_today = lambda: (rows, now.date())
    env.service.screener = env.screener


def add_minute_strategy(env, strategy_id="minute_demo"):
    path = env.path.parent / f"{strategy_id}.py"
    path.write_text("""import polars as pl
META = {"id": "minute_demo", "name": "分钟示例", "asset_types": ["stock"], "timeframes": ["1m"], "exact_minute_date": True, "limit": 20}
EXECUTION_BACKEND = "minute_filter"
BASIC_FILTER = {"enabled": False}
ENTRY_SIGNALS = []
EXIT_SIGNALS = ["exit"]
def filter_minute_history(df, params):
    return (df.group_by("symbol").agg(
        pl.col("close").last(), pl.col("datetime").max().alias("last_datetime")
    ).filter(pl.col("close") > 10.0))
""", encoding="utf-8")
    env.engine.reload()
    return path


def set_minute_bars(env, now, *, last_close=10.5, timestamp=None):
    symbols = env.screener.frame["symbol"].to_list()
    latest = timestamp or now.replace(tzinfo=None)
    earlier = latest - timedelta(minutes=1)
    env.screener.minute_history = pl.DataFrame({
        "symbol": [symbol for symbol in symbols for _ in range(2)],
        "datetime": [earlier, latest] * len(symbols),
        "open": [10.0] * (len(symbols) * 2),
        "high": [last_close] * (len(symbols) * 2),
        "low": [9.9] * (len(symbols) * 2),
        "close": [10.2, last_close] * len(symbols),
        "volume": [1000.0] * (len(symbols) * 2),
        "amount": [10000.0] * (len(symbols) * 2),
    })


def bind_minute_intraday(env, *, max_positions=2, symbols=None):
    source = {
        "strategy_id": "minute_demo",
        "execution_mode": "intraday",
        "max_positions": max_positions,
        "entry_pct_equity": 10,
        "cooldown_days": 0,
    }
    if symbols is not None:
        source["symbols"] = symbols
    preview = env.service.preview(source)
    assert preview["snapshot"]["timeframe"] == "1m"
    return env.service.bind("default", source, preview["revision"], now=NOW)


def test_six_signals_are_not_truncated_or_merged_and_restart_does_not_duplicate(env):
    bind(env)
    env.service.tick(NOW)
    orders = paper.load_orders(env.root)
    assert len(orders) == 6
    assert all(o["side"] == "buy" and o["order_type"] == "next_open" for o in orders)
    assert all(o["trade_reason"]["code"] == "strategy_signal" for o in orders)
    assert all(o["trade_reason"]["strategy_id"] == "demo" for o in orders)
    assert all(o["trade_reason"]["strategy_name"] == "示例" for o in orders)
    assert all(o["trade_reason"]["signals"] == ["entry"] for o in orders)
    assert all(o["trade_reason"]["signal_labels"] == ["entry"] for o in orders)
    restarted = ExecutionService(env.root, env.engine, env.screener, env.service.quotes)
    restarted.tick(NOW)
    assert len(paper.load_orders(env.root)) == 6


def test_intraday_uses_fresh_quotes_caps_positions_and_fills_market_orders(env):
    now = NOW.replace(hour=10, minute=15)
    set_intraday_quotes(env, now)
    bind_intraday(env, max_positions=2, entry_pct_equity=10)

    env.service.tick(now)
    orders = paper.load_orders(env.root)
    assert len(orders) == 2
    assert all(order["side"] == "buy" and order["order_type"] == "market" for order in orders)
    assert all(order["status"] == "filled" for order in orders)
    assert all(order["qty"] == 900 for order in orders)
    assert all(order["execution_at"] == order["filled_at"] for order in orders)
    assert all(order["execution_at"] >= order["created_at"] for order in orders)
    assert all(order["execution_time_kind"] == "intraday" for order in orders)

    env.service.tick(now.replace(second=15))
    assert len(paper.load_orders(env.root)) == 2


@pytest.mark.parametrize("offset_seconds", [-120, 1])
def test_intraday_waits_for_stale_or_future_symbol_quotes(env, offset_seconds):
    now = NOW.replace(hour=10, minute=15)
    invalid = int((now.timestamp() + offset_seconds) * 1000)
    set_intraday_quotes(env, now, timestamps=[invalid] * env.screener.frame.height)
    bind_intraday(env)

    env.service.tick(now)

    assert paper.load_orders(env.root) == []
    assert env.service.get("default")["status"] == "waiting"


def test_live_tick_uses_the_clock_after_each_account_reads_quotes(env, monkeypatch):
    clock = [NOW.replace(hour=13, minute=10)]
    monkeypatch.setattr(execution_module, "cn_now", lambda: clock[0])
    paper.create_account(env.root, 100_000, account_id="later")
    source = {
        "strategy_id": "demo", "execution_mode": "intraday", "max_positions": 1,
        "entry_pct_equity": 10, "cooldown_days": 0,
    }
    for account in ("default", "later"):
        preview = env.service.preview(source, account)
        env.service.bind(account, source, preview["revision"], now=NOW)

    # Simulate a status request as soon as the worker releases its first lock.
    original_lock = env.service.lock
    visible_states = []

    class ObservedLock:
        def __enter__(self):
            original_lock.acquire()

        def __exit__(self, *_args):
            original_lock.release()
            if not visible_states:
                visible_states.append({})
                visible_states[0].update({
                    row["account"]: row["status"] for row in env.service.list_bindings()
                })

    monkeypatch.setattr(env.service, "lock", ObservedLock())

    def next_snapshot():
        clock[0] += timedelta(seconds=8)
        frame = env.screener.frame.with_columns(pl.lit(int(clock[0].timestamp() * 1000)).alias("quote_ts"))
        return frame, DAY

    env.service.quotes.status = lambda: {"quote_age_ms": 0}
    env.service.quotes.get_enriched_today = next_snapshot
    env.service.tick()

    assert visible_states == [{"default": "running", "later": "waiting"}]
    for account in ("default", "later"):
        assert env.service.get(account)["status"] == "running"
        assert len(paper.load_orders(env.root, account)) == 1


def test_status_reads_do_not_wait_for_strategy_calculation_lock(env):
    bind_intraday(env)

    with ThreadPoolExecutor(max_workers=1) as executor, env.service.lock:
        listed = executor.submit(env.service.list_bindings)
        detail = executor.submit(env.service.get, "default")
        assert listed.result(timeout=3)[0]["enabled"] is True
        assert detail.result(timeout=3)["status"] == "waiting"


@pytest.mark.parametrize(("minute", "seconds"), [(58, 91), (59, 61)])
def test_live_tick_rechecks_quote_age_and_trading_session_before_orders(env, monkeypatch, minute, seconds):
    clock = [NOW.replace(hour=14, minute=minute)]
    set_intraday_quotes(env, clock[0])
    bind_intraday(env)
    monkeypatch.setattr(execution_module, "cn_now", lambda: clock[0])
    run = env.engine.run

    def slow_run(*args, **kwargs):
        result = run(*args, **kwargs)
        clock[0] += timedelta(seconds=seconds)
        return result

    monkeypatch.setattr(env.engine, "run", slow_run)
    env.service.tick()

    assert paper.load_orders(env.root) == []
    assert env.service.get("default")["status"] == "waiting"


@pytest.mark.parametrize("error", [EnrichedGenerationUnavailableError, WorkBusyError])
def test_transient_history_conflict_waits_then_retries_on_next_quote(env, monkeypatch, error):
    now = NOW.replace(hour=10, minute=15)
    set_intraday_quotes(env, now)
    bind_intraday(env)
    load_context = env.screener.build_strategy_context

    def during_publication(*_args, **_kwargs):
        raise error("test history update in progress")

    monkeypatch.setattr(env.screener, "build_strategy_context", during_publication)
    env.service.tick(now)
    binding = env.service.get("default")
    assert binding["enabled"] is True
    assert binding["status"] == "waiting"
    assert binding["last_bar"] is None
    assert paper.load_orders(env.root) == []

    monkeypatch.setattr(env.screener, "build_strategy_context", load_context)
    next_tick = now + timedelta(seconds=15)
    set_intraday_quotes(env, next_tick)
    env.service.tick(next_tick)
    assert env.service.get("default")["status"] == "running"
    assert len(paper.load_orders(env.root)) == 2


def test_pending_index_repair_waits_without_orders_and_retries_after_repair(env, monkeypatch):
    now = NOW.replace(hour=10, minute=15)
    set_intraday_quotes(env, now)
    bind_intraday(env)
    previous = now.date() - timedelta(days=1)
    daily_health.record_issues(env.root, [
        IntegrityIssue(previous, "kline_index_daily", "snapshot", reason="盘后指数快照待重算"),
    ])
    real_context = env.screener.build_strategy_context

    def guarded_context(engine, as_of, *args, **kwargs):
        daily_health.assert_usable(env.root, "stock", end=as_of)
        return real_context(engine, as_of, *args, **kwargs)

    monkeypatch.setattr(env.screener, "build_strategy_context", guarded_context)
    env.service.tick(now)
    binding = env.service.get("default")
    assert binding["enabled"] is True
    assert binding["status"] == "waiting"
    assert "指数日K" in binding["message"]
    assert binding["last_bar"] is None
    assert paper.load_orders(env.root) == []

    daily_health.mark_enriched_ready(env.root, "index", start=previous, symbols=None)
    env.service.tick(now + timedelta(seconds=10))
    assert env.service.get("default")["status"] == "waiting"
    assert paper.load_orders(env.root) == []

    daily_health.complete(env.root, "index", start=previous, symbols=None)
    next_tick = now + timedelta(seconds=15)
    set_intraday_quotes(env, next_tick)
    env.service.tick(next_tick)
    assert env.service.get("default")["status"] == "running"
    assert len(paper.load_orders(env.root)) == 2


def test_unknown_daily_integrity_error_still_blocks_execution(env, monkeypatch):
    now = NOW.replace(hour=10, minute=15)
    set_intraday_quotes(env, now)
    bind_intraday(env)

    def corrupted_history(*_args, **_kwargs):
        raise DailyIntegrityError("日K缺少需要修复的分区")

    monkeypatch.setattr(env.screener, "build_strategy_context", corrupted_history)
    env.service.tick(now)
    binding = env.service.get("default")
    assert binding["enabled"] is False
    assert binding["status"] == "blocked"
    assert "需要修复" in binding["message"]
    assert paper.load_orders(env.root) == []


def test_minute_filter_can_only_be_previewed_for_intraday_execution(env):
    add_minute_strategy(env)
    with pytest.raises(ValueError, match="分钟策略仅支持盘中"):
        env.service.preview({"strategy_id": "minute_demo"})

    preview = env.service.preview({
        "strategy_id": "minute_demo", "execution_mode": "intraday",
        "max_positions": 2, "entry_pct_equity": 10, "cooldown_days": 0,
    })
    assert preview["snapshot"]["timeframe"] == "1m"
    assert preview["snapshot"]["entry_fill"] == "market"
    assert "当日且新鲜的一分钟K" in preview["differences"][0]


def test_minute_filter_uses_current_minute_evaluator_and_is_idempotent(env):
    add_minute_strategy(env)
    now = NOW.replace(hour=10, minute=15)
    set_intraday_quotes(env, now)
    set_minute_bars(env, now)
    bind_minute_intraday(env, max_positions=2)

    env.service.tick(now)
    orders = paper.load_orders(env.root)
    assert len(orders) == 2
    assert all(order["side"] == "buy" and order["order_type"] == "market" for order in orders)
    assert all(order["status"] == "filled" for order in orders)
    assert all(order["execution_time_kind"] == "intraday" for order in orders)

    env.service.tick(now.replace(second=15))
    assert len(paper.load_orders(env.root)) == 2


def test_minute_filter_waits_for_stale_or_previous_day_bars(env):
    add_minute_strategy(env)
    now = NOW.replace(hour=10, minute=15)
    set_intraday_quotes(env, now)
    bind_minute_intraday(env)
    set_minute_bars(env, now, timestamp=now.replace(tzinfo=None) - timedelta(seconds=120))
    env.service.tick(now)
    assert paper.load_orders(env.root) == []
    assert env.service.get("default")["status"] == "waiting"
    assert "分钟K已过期" in env.service.get("default")["message"]

    set_minute_bars(env, now, timestamp=now.replace(tzinfo=None) - timedelta(days=1))
    env.service.tick(now.replace(second=15))
    assert paper.load_orders(env.root) == []
    assert env.service.get("default")["status"] == "waiting"
    assert "拒绝历史回放" in env.service.get("default")["message"]


def test_minute_pool_uses_selected_feed_and_invalidates_cache_on_source_change(env, monkeypatch):
    add_minute_strategy(env)
    now = NOW.replace(hour=10, minute=15)
    set_intraday_quotes(env, now)
    set_minute_bars(env, now)
    symbol = "000001.SZ"
    bars = env.screener.minute_history.filter(pl.col("symbol") == symbol)
    env.screener.minute_history = pl.DataFrame()
    bind_minute_intraday(env, symbols=[symbol])

    source = ["first"]
    monkeypatch.setattr(kline_sync, "minute_source_stamp", lambda: source[0])
    monkeypatch.setattr(kline_sync, "intraday_monitor_support", lambda _: {
        "available": True, "source": "custom_minute", "max_symbols": 20,
    })
    fetch = Mock(return_value=bars)
    monkeypatch.setattr(kline_sync, "fetch_intraday_monitor_batch", fetch)
    env.service.tick(now)
    fetch.assert_called_once_with([symbol], None, now=now)
    assert [order["symbol"] for order in paper.load_orders(env.root)] == [symbol]

    env.service.tick(now.replace(second=15))
    assert fetch.call_count == 1
    source[0] = "switched"
    fetch.side_effect = ProviderRequestError("上游断开连接")
    env.service.tick(now.replace(second=30))
    env.service.tick(now.replace(second=45))
    assert fetch.call_count == 2
    binding = env.service.get("default")
    assert binding["status"] == "waiting" and "上游断开连接" in binding["message"]
    assert len(paper.load_orders(env.root)) == 1


def test_minute_strategy_exit_still_obeys_t_plus_one(env, monkeypatch):
    add_minute_strategy(env)
    now = NOW.replace(hour=10, minute=15)
    set_intraday_quotes(env, now)
    set_minute_bars(env, now)
    bind_minute_intraday(env, max_positions=1)
    env.service.tick(now)
    assert len(paper.load_orders(env.root)) == 1

    same_day = now.replace(minute=16)
    set_intraday_quotes(env, same_day, entry=False, exit=True)
    set_minute_bars(env, same_day)
    env.service.tick(same_day)
    assert len([o for o in paper.load_orders(env.root) if o["side"] == "sell"]) == 0
    assert env.service.get("default")["exits"]

    next_day = now.replace(day=27, second=15)
    monkeypatch.setattr(paper, "cn_today", lambda: next_day.date())
    monkeypatch.setattr(paper, "cn_now", lambda: next_day)
    set_intraday_quotes(env, next_day, entry=False, exit=False)
    set_minute_bars(env, next_day, last_close=9.0)
    env.service.tick(next_day)
    sells = [o for o in paper.load_orders(env.root) if o["side"] == "sell"]
    assert len(sells) == 1
    assert sells[0]["status"] == "filled"
    assert sells[0]["order_type"] == "market"


def test_intraday_signal_exit_queues_market_order_without_bypassing_t_plus_one(env, monkeypatch):
    now = NOW.replace(hour=10, minute=15)
    set_intraday_quotes(env, now)
    bind_intraday(env, max_positions=1, entry_pct_equity=20)
    env.service.tick(now)
    first = paper.load_orders(env.root)
    assert len(first) == 1 and first[0]["status"] == "filled"

    same_day = now.replace(minute=16)
    set_intraday_quotes(env, same_day, entry=False, exit=True)
    env.service.tick(same_day)
    assert len(paper.load_orders(env.root)) == 1
    assert env.service.get("default")["exits"]

    next_day = now.replace(day=27, second=15)
    set_intraday_quotes(env, next_day, entry=False, exit=False)
    monkeypatch.setattr(paper, "cn_now", lambda: next_day)
    monkeypatch.setattr(paper, "cn_today", lambda: next_day.date())
    env.service.tick(next_day)
    assert env.service.get("default")["enabled"] is True, env.service.get("default")
    orders = paper.load_orders(env.root)
    sell = next(order for order in orders if order["side"] == "sell")
    assert sell["order_type"] == "market"
    assert sell["status"] == "filled"
    assert all(position["qty"] == 0 for position in paper.load_positions(env.root).values())


def test_candidate_without_entry_signal_does_not_buy(env):
    env.screener.frame = env.screener.frame.with_columns(pl.lit(False).alias("signal_entry"))
    bind(env)
    env.service.tick(NOW)
    assert paper.load_orders(env.root) == []


def test_snapshot_freezes_saved_params_and_backtest_explicit_params_win(env):
    config.save_override(env.root, "demo", {"params": {"threshold": 19.0}, "entry_signals": []})
    bind(env, params={"threshold": 9.0})
    config.save_override(env.root, "demo", {"params": {"threshold": 20.0}})
    env.service.tick(NOW)
    assert len(paper.load_orders(env.root)) == 6
    snapshot = env.service.get("default")["snapshot"]
    assert snapshot["params"]["threshold"] == 9.0
    assert snapshot["overrides"]["entry_signals"] == ["entry"]


def test_wait_for_confirmed_current_bar_and_do_not_replay_past_signal(env):
    bind(env)
    env.service.tick(NOW.replace(hour=14))
    assert paper.load_orders(env.root) == []
    env.service.quotes.status = lambda: {
        "final_sync_done": True,
        "final_sync_failed": "unconfirmed_snapshot",
    }
    env.service.tick(NOW)
    assert paper.load_orders(env.root) == []
    env.service.quotes.status = lambda: {"final_sync_done": True, "final_sync_failed": None}
    env.service.tick(NOW.replace(day=27))
    assert paper.load_orders(env.root) == []


def test_changed_strategy_pauses_instead_of_using_new_code(env):
    bind(env)
    env.path.write_text(env.path.read_text() + "\n# changed\n")
    env.service.tick(NOW)
    assert paper.load_orders(env.root) == []
    assert env.service.get("default")["status"] == "blocked"


@pytest.mark.parametrize(
    "extra",
    [
        {"entry_fill": "close_t"},
        {"minute_fill": True},
        {"position_sizing": "policy"},
        {"asset_type": "etf"},
        {"params": {"threshold": 99}},
        {"max_positions": 0},
    ],
)
def test_unsupported_or_silently_normalized_parameters_are_rejected(env, extra):
    with pytest.raises(ValueError):
        bind(env, **extra)


def test_existing_rules_require_explicit_takeover_and_new_conflict_blocks(env):
    paper_auto.create_auto_rule(
        env.root,
        {
            "name": "旧规则",
            "match_kind": "strategy",
            "match_id": "demo",
            "side": "auto",
            "size_mode": "fixed_amount",
            "size_value": 1000,
        },
    )
    with pytest.raises(ValueError, match="旧跟单"):
        bind(env)
    source = {"strategy_id": "demo"}
    preview = env.service.preview(source)
    env.service.bind("default", source, preview["revision"], disable_legacy=True, now=NOW)
    assert not paper_auto.load_auto_rules(env.root, enabled_only=True)
    rule = paper_auto.load_auto_rules(env.root)[0]
    paper_auto.set_enabled(env.root, rule["id"], True)
    env.service.tick(NOW)
    assert env.service.get("default")["status"] == "blocked"
    assert paper.load_orders(env.root) == []


def test_preview_revision_prevents_stale_binding(env):
    source = {"strategy_id": "demo"}
    preview = env.service.preview(source)
    env.path.write_text(env.path.read_text() + "\n# edit\n")
    with pytest.raises(ValueError, match="预览"):
        env.service.bind("default", source, preview["revision"], now=NOW)


def test_close_confirmed_waits_for_ready_inputs_then_caps_budget_at_max_open_gap(env):
    env.path.write_text('''import polars as pl
META = {"id": "demo", "name": "收盘确认", "params": [{"id": "threshold", "type": "float", "default": 8., "min": 0., "max": 20.}], "scoring": {}, "limit": 1,
        "paper_close_confirmed_only": True, "paper_open_gap_bounds": [0.02, 0.05], "paper_max_position_pct": 0.2}
BASIC_FILTER = {"enabled": False}
ENTRY_SIGNALS = ["entry"]
EXIT_SIGNALS = ["exit"]
def filter(df, params):
    return pl.col("close") > params["threshold"]
''', encoding="utf-8")
    env.engine.reload()
    env.screener.frame = env.screener.frame.with_columns(pl.lit(False).alias("blc_inputs_ready"))
    risk_tick = Mock()
    env.service._risk_tick = risk_tick
    source = {"config": {"strategy_id": "demo", "initial_capital": 100_000, "max_positions": 1}}
    preview = env.service.preview(source)
    assert preview["snapshot"]["paper_close_confirmed_only"] is True
    assert preview["snapshot"]["paper_open_gap_bounds"] == [0.02, 0.05]
    assert any("含端点" in item and "raw_open" in item for item in preview["differences"])
    env.service.bind("default", source, preview["revision"], now=NOW)

    env.service.tick(NOW)
    waiting = env.service.get("default")
    assert waiting["status"] == "waiting"
    assert waiting["last_bar"] is None
    assert paper.load_orders(env.root) == []
    risk_tick.assert_called_once()

    env.screener.frame = env.screener.frame.with_columns(pl.lit(True).alias("blc_inputs_ready"))
    env.service.tick(NOW)
    orders = paper.load_orders(env.root)
    assert len(orders) == 1
    constraints = orders[0]["execution_constraints"]
    assert constraints["paper_signal_close"] == pytest.approx(10.0)
    assert constraints["paper_signal_date"] == DAY.isoformat()
    assert constraints["paper_open_gap_bounds"] == [0.02, 0.05]
    worst_open_cost = orders[0]["qty"] * 10.5 * (1 + 5 / 10000) + paper.buy_fee(
        orders[0]["qty"], 10.5 * (1 + 5 / 10000), paper.DEFAULT_COMMISSION_PCT
    )
    assert worst_open_cost <= 20_000


def fill_buys(env, monkeypatch, day=27):
    from app.tickflow.repository import DataStore, KlineRepository

    repo = KlineRepository(DataStore(env.root))
    symbols = env.screener.frame["symbol"].to_list()
    for d in (26, 27, 28):
        repo.append_daily(
            pl.DataFrame(
                {
                    "symbol": symbols,
                    "date": [DAY.replace(day=d)] * len(symbols),
                    "open": [10.0] * len(symbols),
                    "high": [10.0] * len(symbols),
                    "low": [10.0] * len(symbols),
                    "close": [10.0] * len(symbols),
                    "volume": [10000.0] * len(symbols),
                    "amount": [100000.0] * len(symbols),
                }
            )
        )
    monkeypatch.setattr(paper, "cn_today", lambda: DAY.replace(day=day))
    monkeypatch.setattr(paper, "cn_now", lambda: NOW.replace(day=day))
    summary = paper.settle_day(env.root, DAY.replace(day=27).isoformat())
    assert summary["filled"] == 6
    return repo


def set_bar(env, day, *, entry=False, exit=True):
    env.screener.frame = env.screener.frame.with_columns(
        pl.lit(DAY.replace(day=day)).alias("date"),
        pl.lit(entry).alias("signal_entry"),
        pl.lit(exit).alias("signal_exit"),
    )
    env.screener.latest_date = lambda: DAY.replace(day=day)
    env.screener.build_strategy_context = lambda *_a, **_kw: StrategyDataContext(
        "stock", "1d", DAY.replace(day=day), current=env.screener.frame
    )


def test_sell_signals_do_not_wait_for_buy_cooldown_and_no_repeated_orders(env, monkeypatch):
    bind(env)
    env.service.tick(NOW)
    fill_buys(env, monkeypatch, day=28)
    set_bar(env, 28)
    env.service.tick(NOW.replace(day=28))
    orders = paper.load_orders(env.root)
    assert len([o for o in orders if o["side"] == "sell"]) == 6
    assert all(o["qty"] > 0 for o in orders)
    env.service.tick(NOW.replace(day=28))
    assert len(paper.load_orders(env.root)) == 12


def test_entry_day_sell_intent_survives_restart_and_queues_before_next_open(env, monkeypatch):
    bind(env)
    env.service.tick(NOW)
    fill_buys(env, monkeypatch)
    set_bar(env, 27)
    env.service.tick(NOW.replace(day=27))
    assert not [o for o in paper.load_orders(env.root) if o["side"] == "sell"]
    monkeypatch.setattr(paper, "cn_today", lambda: DAY.replace(day=28))
    morning = NOW.replace(day=28, hour=9, minute=10)
    monkeypatch.setattr(paper, "cn_now", lambda: morning)
    restarted = ExecutionService(env.root, env.engine, env.screener, env.service.quotes)
    restarted.tick(morning)
    sells = [o for o in paper.load_orders(env.root) if o["side"] == "sell"]
    assert len(sells) == 6
    assert all(o["order_type"] == "next_open" for o in sells)
    assert all("触发于 2026-10-27" in o["trade_reason"]["detail"] for o in sells)
    assert all("信号日收盘价 10 元" in o["trade_reason"]["detail"] for o in sells)
    assert paper.settle_day(env.root, "2026-10-28")["filled"] == 6


def test_reserved_buys_are_counted_in_cash_and_position_limit(env):
    bind(env, max_positions=2, max_exposure_pct=0.5)
    env.service.tick(NOW)
    orders = paper.load_orders(env.root)
    assert len(orders) == 2
    assert sum(o["qty"] * o["ref_price"] for o in orders) <= 50_000
    # 模拟进程在写检查点前退出；订单来源本身仍能去重。
    state = env.service._load("default")
    state["last_bar"] = None
    env.service._save(state)
    env.service.tick(NOW)
    assert len(paper.load_orders(env.root)) == 2


def test_sizing_change_preserves_pending_orders_and_checkpoint(env):
    original = bind(env, max_positions=2)
    env.service.tick(NOW)
    before = paper.load_orders(env.root)
    changed = env.service.set_sizing("default", original["revision"], "score_tier", {"missing_score": "fixed"})
    assert changed["snapshot"]["sizing_mode"] == "score_tier"
    assert changed["order_revision"] == original["revision"]
    assert changed["last_bar"] == DAY.isoformat()
    assert paper.load_orders(env.root) == before
    with pytest.raises(ValueError, match="参数已变化"):
        env.service.set_sizing("default", original["revision"], "fixed", None)
    env.service.tick(NOW)
    assert paper.load_orders(env.root) == before


def test_daily_score_tier_uses_scores_in_order_budget(env):
    env.screener.frame = env.screener.frame.with_columns(pl.Series("score", [95., 65., 55., 40., 30., 20.]))
    source = {"strategy_id": "demo", "max_positions": 2, "sizing_mode": "score_tier"}
    preview = env.service.preview(source)
    env.service.bind("default", source, preview["revision"], now=NOW)
    env.service.tick(NOW)
    orders = paper.load_orders(env.root)
    assert len(orders) == 2
    by_symbol = {o["symbol"]: o for o in orders}
    assert by_symbol["000000.SZ"]["qty"] > by_symbol["000001.SZ"]["qty"]
    assert "评分 " in by_symbol["000000.SZ"]["trade_reason"]["detail"]


def test_intraday_score_tier_respects_strategy_scores_and_fixed_fallback(env):
    now = NOW.replace(hour=10, minute=15)
    env.screener.frame = env.screener.frame.with_columns(pl.Series("score", [95., 65., None, 40., 30., 20.]))
    set_intraday_quotes(env, now)
    source = {"strategy_id": "demo", "execution_mode": "intraday", "max_positions": 2,
              "entry_pct_equity": 20, "cooldown_days": 0, "sizing_mode": "score_tier"}
    preview = env.service.preview(source)
    env.service.bind("default", source, preview["revision"], now=NOW)
    env.service.tick(now)
    orders = {o["symbol"]: o for o in paper.load_orders(env.root)}
    assert set(orders) == {"000000.SZ", "000001.SZ"}
    assert orders["000000.SZ"]["qty"] > orders["000001.SZ"]["qty"]
    assert all(o["status"] == "filled" for o in orders.values())


def test_risk_uses_raw_prices_and_fresh_per_symbol_timestamp(env, monkeypatch):
    bind(env, overrides={"stop_loss": 0.05})
    env.service.tick(NOW)
    fill_buys(env, monkeypatch, day=28)
    live_now = NOW.replace(day=28, hour=10)
    monkeypatch.setattr(paper, "cn_now", lambda: live_now)
    frame = env.screener.frame.with_columns(
        pl.lit(100.0).alias("close"),
        pl.lit(9.4).alias("raw_close"),
        pl.lit(live_now.timestamp() * 1000).alias("quote_ts"),
    )
    env.service.quotes.status = lambda: {"quote_age_ms": 1}
    env.service.quotes.get_enriched_today = lambda: (frame, live_now.date())
    env.service.tick(live_now)
    sells = [o for o in paper.load_orders(env.root) if o["side"] == "sell"]
    assert len(sells) == 6
    assert all(
        o["order_type"] == "market" and o["ref_price"] == 9.4 and o["source"].endswith(":stop_loss")
        for o in sells
    )
    assert all(o["trade_reason"]["code"] == "stop_loss" for o in sells)
    for order in sells:
        detail = order["trade_reason"]["detail"]
        assert "触发价 ≤ 风控线 9.50" in detail
        assert "设定阈值 5.00%" in detail
        assert "触发于 2026-10-28 10:00:00" in detail
        assert "触发价 9.4 元" in detail
        assert "持仓均价" in detail
    # 原账务照常撮合、记录真实费用；扩展没有创建第二份成交。
    assert len(paper.evaluate_intraday(env.root, {o["symbol"]: 9.4 for o in sells})) == 6
    assert all(p["qty"] == 0 for p in paper.load_positions(env.root).values())


def test_stale_symbol_quote_does_not_trigger_protection(env, monkeypatch):
    bind(env, overrides={"stop_loss": 0.05})
    env.service.tick(NOW)
    fill_buys(env, monkeypatch, day=28)
    live_now = NOW.replace(day=28, hour=10)
    frame = env.screener.frame.with_columns(
        pl.lit(1.0).alias("raw_close"), pl.lit(1).alias("quote_ts")
    )
    env.service.quotes.status = lambda: {"quote_age_ms": 1}
    env.service.quotes.get_enriched_today = lambda: (frame, live_now.date())
    env.service.tick(live_now)
    assert not [o for o in paper.load_orders(env.root) if o["side"] == "sell"]
    assert "过期" in env.service.get("default")["risk_message"]


def test_max_hold_uses_trading_bars_not_calendar_days(env, monkeypatch):
    bind(env, overrides={"max_hold_days": 2})
    env.service.tick(NOW)
    repo = fill_buys(env, monkeypatch, day=28)
    env.screener.repo = repo
    set_bar(env, 28, exit=False)
    env.service.tick(NOW.replace(day=28))
    assert not [o for o in paper.load_orders(env.root) if o["side"] == "sell"]


def test_hold_limit_records_observed_days_and_configured_limit(env, monkeypatch):
    bind(env, overrides={"max_hold_days": 1})
    env.service.tick(NOW)
    fill_buys(env, monkeypatch, day=28)
    env.screener.repo = SimpleNamespace(get_daily_batch=lambda symbols, *_args, **_kwargs: pl.DataFrame({
        "symbol": symbols, "date": [DAY.replace(day=28)] * len(symbols),
    }))
    set_bar(env, 28, exit=False)
    env.service.tick(NOW.replace(day=28))
    sells = [o for o in paper.load_orders(env.root) if o["side"] == "sell"]
    assert len(sells) == 6
    assert all("已持有 1 个交易日，达到 1 个交易日上限" in o["trade_reason"]["detail"] for o in sells)


def test_fee_drift_and_manual_orders_pause_only_managed_account(env):
    bind(env)
    paper.update_settings(env.root, "default", commission_pct=0.0009)
    env.service.tick(NOW)
    assert env.service.get("default")["status"] == "blocked"
    assert paper.load_orders(env.root) == []
    paper.create_account(env.root, 100_000, account_id="manual")
    _, error = paper.create_order(
        env.root, "000001.SZ", "buy", account_id="manual", qty=100, ref_price=10.0
    )
    assert error is None


def test_newer_or_corrupt_state_is_not_executed(env):
    bind(env)
    state = env.service._load("default")
    state["version"] = 999
    env.service._save(state)
    env.service.tick(NOW)
    assert paper.load_orders(env.root) == []
    with pytest.raises(ValueError, match="版本"):
        env.service.get("default")


def test_concurrent_ticks_submit_once(env):
    from concurrent.futures import ThreadPoolExecutor

    bind(env)
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda _i: env.service.tick(NOW), range(4)))
    assert len(paper.load_orders(env.root)) == 6


def test_disabled_binding_does_not_evaluate_strategy(env, monkeypatch):
    bind(env)
    env.service.set_enabled("default", False)
    monkeypatch.setattr(
        env.engine, "run", lambda *_a, **_k: pytest.fail("disabled strategy evaluated")
    )
    env.service.tick(NOW)
    assert paper.load_orders(env.root) == []


def test_extension_api_and_lifecycle(env, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.custom.paper_execution import routes

    monkeypatch.setattr(routes, "ScreenerService", lambda _repo: env.screener)
    app = FastAPI()
    app.state.repo = SimpleNamespace(store=SimpleNamespace(data_dir=env.root))
    app.state.strategy_engine = env.engine
    app.state.quote_service = env.service.quotes
    app.include_router(routes.build_router())
    with TestClient(app) as client:
        assert client.get("/api/custom/paper-execution/state").json() == {"binding": None}
        source = {"strategy_id": "demo"}
        preview = client.post("/api/custom/paper-execution/preview", json=source).json()
        response = client.put(
            "/api/custom/paper-execution/binding",
            json={"source": source, "revision": preview["revision"]},
        )
        assert response.status_code == 200
        assert response.json()["binding"]["snapshot"]["params"]["threshold"] == 8.0
        assert client.get("/api/custom/paper-execution/state?account=../bad").status_code == 409
        assert (
            client.post(
                "/api/custom/paper-execution/preview",
                json={"strategy_id": "demo", "candidate_id": "x"},
            ).status_code
            == 422
        )
        assert (
            client.post("/api/custom/paper-execution/enabled", json={"enabled": False}).json()[
                "binding"
            ]["enabled"]
            is False
        )
        # 第二个进程/实例拿不到执行租约时仅禁用自身。
        other = FastAPI()
        other.state.repo = app.state.repo
        other.state.strategy_engine = env.engine
        other.include_router(routes.build_router())
        with TestClient(other) as second:
            assert second.get("/api/custom/paper-execution/state").status_code == 503
    assert not any(
        t.name == "paper-execution" and t.is_alive() for t in __import__("threading").enumerate()
    )


def test_signal_mask_and_effective_params_match_backtest(env):
    from app.backtest.strategy import StrategyBacktestService

    source = {
        "config": {
            "strategy_id": "demo",
            "params": {"threshold": 9.0},
            "overrides": {"params": {"threshold": 18.0}},
            "initial_capital": 100_000,
        }
    }
    preview = env.service.preview(source)
    snapshot = preview["snapshot"]
    strategy = env.engine.get("demo")
    backtest = StrategyBacktestService.__new__(StrategyBacktestService)
    backtest_params = backtest._normalize_params(source["config"]["params"], strategy)
    assert snapshot["params"] == backtest_params
    frame = env.screener.frame.with_columns(
        pl.Series("signal_entry", [True, False, True, False, True, True]),
        pl.Series("close", [10.0, 10.0, 8.0, 8.0, 11.0, 12.0]),
    )
    expected = backtest._build_entry_mask(frame, strategy, backtest_params, ["entry"])
    result = env.engine.run(
        "demo",
        StrategyDataContext("stock", "1d", DAY, current=frame),
        params=snapshot["params"],
        overrides=snapshot["overrides"],
    )
    assert {r["symbol"] for r in result.entry_signal_hits} == set(
        frame.filter(expected)["symbol"].to_list()
    )
    assert len(result.entry_signal_hits) == 3


def test_missing_signal_blocks_account_instead_of_silently_ignoring_it(env):
    bind(env)
    env.screener.frame = env.screener.frame.drop("signal_exit")
    env.service.tick(NOW)
    assert paper.load_orders(env.root) == []
    assert "依赖尚不可用" in env.service.get("default")["message"]


@pytest.mark.parametrize(
    "risk,entry,peak,price,expected",
    [
        ({"stop_loss": 0.05}, 10, 10, 9.5, "stop_loss"),
        ({"take_profit": 0.1}, 10, 11, 11, "take_profit"),
        ({"stop_loss": 0.05, "trailing_stop": 0.05}, 10, 12, 11, "trailing_stop"),
        (
            {"trailing_take_profit_activate": 0.1, "trailing_take_profit_drawdown": 0.05},
            10,
            12,
            11,
            "trailing_take_profit",
        ),
        (
            {"trailing_take_profit_activate": 0.2, "trailing_take_profit_drawdown": 0.05},
            10,
            11,
            10,
            None,
        ),
    ],
)
def test_risk_thresholds(risk, entry, peak, price, expected):
    from app.custom.paper_execution.service import risk_reason

    assert risk_reason(risk, entry, peak, price) == expected


def test_missing_optional_runtime_fields_default_to_paused(env):
    bind(env)
    state = env.service._load("default")
    for key in ("enabled", "status", "message", "events", "risk", "exits", "last_bar"):
        state.pop(key)
    env.service._save(state)
    env.service.tick(NOW)
    assert not env.service.get("default")["enabled"]
    assert env.service.get("default")["events"] == []
    assert paper.load_orders(env.root) == []


def test_definition_change_during_evaluation_prevents_orders(env, monkeypatch):
    bind(env)
    original_run = env.engine.run

    def changed(*args, **kwargs):
        result = original_run(*args, **kwargs)
        env.path.write_text(env.path.read_text() + "\n# changed while evaluating\n")
        return result

    monkeypatch.setattr(env.engine, "run", changed)
    env.service.tick(NOW)
    assert paper.load_orders(env.root) == []
    assert env.service.get("default")["status"] == "blocked"


def test_dependency_fingerprint_uses_original_files_not_export_serialization(env):
    import json

    signal_dir = env.root / "user_data/custom_signals"
    signal_dir.mkdir(parents=True)
    definition = {
        "id": "qa_entry",
        "name": "自定义买点",
        "kind": "entry",
        "enabled": True,
        "conditions": [{"left": "close", "op": ">", "right": 0}],
    }
    path = signal_dir / "qa_entry.json"
    path.write_text(json.dumps(definition, separators=(",", ":")))
    env.path.write_text(
        env.path.read_text().replace(
            'ENTRY_SIGNALS = ["entry"]', 'ENTRY_SIGNALS = ["csg_qa_entry"]'
        )
    )
    env.engine.reload()
    env.screener.frame = env.screener.frame.with_columns(pl.lit(True).alias("csg_qa_entry"))
    bind(env)
    env.service.tick(NOW)
    assert len(paper.load_orders(env.root)) == 6
    assert env.service.get("default")["enabled"] is True
    definition["conditions"][0]["right"] = 100
    path.write_text(json.dumps(definition))
    env.service.tick(NOW)
    assert env.service.get("default")["status"] == "blocked"
    assert "依赖已变更" in env.service.get("default")["message"]


def test_definition_revision_is_stable_across_processes_and_reload(env):
    import os
    import subprocess
    import sys

    from app.custom.paper_execution.snapshot import definition_revision

    expected = definition_revision(env.engine.get("demo"))
    script = """from pathlib import Path
import sys
from app.strategy.engine import StrategyEngine
from app.custom.paper_execution.snapshot import definition_revision
print(definition_revision(StrategyEngine([Path(sys.argv[1])]).get('demo')))
"""
    for seed in ("1", "50"):
        actual = subprocess.check_output(
            [sys.executable, "-c", script, str(env.path.parent)],
            env={**os.environ, "PYTHONHASHSEED": seed},
            text=True,
        ).strip()
        assert actual == expected
    env.engine.reload()
    assert definition_revision(env.engine.get("demo")) == expected


def test_matrix_native_and_legacy_negative_stop_loss_are_supported(env):
    env.path.write_text("""import numpy as np
from app.backtest.matrix import make_signal_matrix
META = {"id": "demo", "name": "矩阵策略", "limit": 1, "params": [{"id": "threshold", "type": "float", "default": 8., "min": 0., "max": 20.}]}
EXECUTION_BACKEND = "matrix_native"
BASIC_FILTER = {"enabled": False}
STOP_LOSS = -0.06
class Native:
    def required_fields(self):
        return frozenset({"close"})
    def required_warmup_bars(self, params):
        return 1
    def compute_signals(self, market, params):
        return make_signal_matrix(market.shape, entry=(market.close > params["threshold"]).astype(np.uint8), exit=np.zeros(market.shape, dtype=np.uint8))
MATRIX_STRATEGY = Native()
""")
    env.engine.reload()
    env.screener.frame = env.screener.frame.with_columns(
        pl.lit(10.0).alias("open"),
        pl.lit(10.0).alias("high"),
        pl.lit(10.0).alias("low"),
        pl.lit(10000.0).alias("volume"),
    )
    history = pl.concat(
        [
            env.screener.frame.with_columns(pl.lit(DAY.replace(day=23)).alias("date")),
            env.screener.frame,
        ]
    )
    env.screener.build_strategy_context = lambda *_a, **_kw: StrategyDataContext(
        "stock", "1d", DAY, current=env.screener.frame, history=history
    )
    bind(env)
    env.service.tick(NOW)
    assert len(paper.load_orders(env.root)) == 6
    assert env.service.get("default")["snapshot"]["overrides"]["stop_loss"] == -0.06


def test_negative_trailing_thresholds_normalize_like_backtest(env):
    from app.backtest.strategy import StrategyBacktestService

    preview = env.service.preview(
        {"config": {"strategy_id": "demo", "overrides": {"trailing_stop": -0.05}}}
    )
    assert preview["snapshot"]["overrides"][
        "trailing_stop"
    ] == StrategyBacktestService._normalize_pct(-0.05, 0.005, 0.5)
