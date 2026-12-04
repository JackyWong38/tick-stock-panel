"""分钟策略回测回放器 — 逐交易日回放 filter_minute_history 产生入场信号。

与实盘策略 (ScreenerService 1m context) 走同一条 StrategyEngine.run 执行路径,
消除回测/实盘偏差。语义铁律:

- 分钟侧: 传入当日全量分钟分区, 策略函数自身因果 (第 m 根只用 <=m 的K线);
- 日线侧: T 日的日线条件窗口只含 T-1 及更早的完成态日K。允许显式传入
  T 日开盘已知的原始涨跌停判定价，不传入当日的成交或价格走势;
- 按交易日精确对日: 缺分钟分区的日子显式跳过, 不做"回退最近分区" (那是实盘语义)。
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from datetime import time as wall_time

import polars as pl
from tivelo_backtest.research.matrix import LEGACY_PRICE_SCALE

from app.backtest.price_basis import BacktestPriceBasis
from app.price_limits import is_risk_warning_name, price_limit_pct
from app.services.minute_adjust import ADJUSTED_COLS
from app.strategy.engine import StrategyDataContext, StrategyDef, StrategyEngine

# 日线面板列: 基础行情 + 涨停/炸板信号 (策略日线窗口契约) + 基础过滤/展示列。
# raw_close 用于涨停价计算 (分钟价是未复权真实价, 涨停规则定义在原始价上)。
MINUTE_DAILY_PANEL_COLUMNS = frozenset({
    "open", "high", "low", "close", "volume", "amount",
    "raw_close", "raw_high", "raw_low",
    "turnover_rate",
    "signal_limit_up", "signal_limit_down", "signal_broken_limit_up",
})
MINUTE_INSTRUMENT_COLUMNS = frozenset({"name", "total_shares", "float_shares"})
SESSION_THRESHOLD_COLUMNS = frozenset({"limit_up_price", "limit_down_price"})


def minute_replay_feature_plan(daily_bars: int, *, exact_session: bool = False):
    """分钟回测的日线面板加载计划。

    execution_backend 用 polars_expr 走"按需计算信号"路径: enriched 分区只落
    基础列, 涨停/炸板信号由 load_panel_for_backtest 的 compute_limit_signals
    按 signal_columns 需求现算 (matrix_native 路径会跳过通用信号计算)。
    """
    # 函数级导入规避与 strategy.py 的循环依赖 (strategy 顶层导入本模块)。
    from app.backtest.strategy import ResolvedFeaturePlan

    signals = {"signal_limit_up", "signal_limit_down", "signal_broken_limit_up"}
    return ResolvedFeaturePlan(
        base_columns=MINUTE_DAILY_PANEL_COLUMNS,
        intermediate_columns=frozenset(),
        indicator_columns=frozenset({"ma20", "ma60"}) if exact_session else frozenset(),
        signal_columns=frozenset(signals | SESSION_THRESHOLD_COLUMNS) if exact_session else frozenset(signals),
        matrix_columns=frozenset(),
        instrument_columns=MINUTE_INSTRUMENT_COLUMNS,
        warmup_bars=max(daily_bars, 1),
        full_feature_fallback=False,
        execution_backend="polars_expr",
    )


def minute_panel_start(start: date, daily_bars: int) -> date:
    """日线面板加载起点: 覆盖首个回测日的 daily_bars 交易日窗口。

    N 个交易日约需 N*2 自然日 (周末/节假日), 再留 warmup 余量。
    """
    calendar_days = max(daily_bars, 1) * 2 + 30
    return start - timedelta(days=calendar_days)


def _trigger_hhmm(value) -> str:
    """从 last_datetime 提取北京时间 "HH:MM" 触发分钟。

    按 CONTRIBUTING §3.3 契约, 分钟分区 datetime 为北京墙钟 naive (09:15–15:05);
    tz-aware 按北京时区折算; 若遇到旧版 naive-UTC (00:00–07:59, A 股北京交易时段
    不可能出现的窗口) 则兼容折算 +8h, 避免把正常北京墙钟误加 8 小时。
    """
    from app.market_time import CN_TZ

    if hasattr(value, "astimezone"):
        if value.tzinfo is not None:
            return value.astimezone(CN_TZ).strftime("%H:%M")
        if 0 <= value.hour <= 7:
            from datetime import UTC

            return value.replace(tzinfo=UTC).astimezone(CN_TZ).strftime("%H:%M")
        return value.strftime("%H:%M")
    text = str(value or "")
    if len(text) >= 16 and text[13] == ":":
        return text[11:16]
    return text[-5:] if text else ""


def _next_trading_minute(value) -> datetime | None:
    """Return the immediate next A-share minute timestamp on the same day."""
    if isinstance(value, datetime):
        trigger = value
    elif isinstance(value, str):
        try:
            trigger = datetime.fromisoformat(value)
        except ValueError:
            return None
    else:
        return None

    if trigger.tzinfo is not None:
        from app.market_time import CN_TZ

        trigger = trigger.astimezone(CN_TZ).replace(tzinfo=None)
    if trigger.second or trigger.microsecond:
        return None

    current = trigger.time()
    if current == wall_time(11, 30):
        return trigger.replace(hour=13, minute=1)
    if wall_time(9, 30) <= current < wall_time(11, 30):
        return trigger + timedelta(minutes=1)
    if wall_time(13, 0) <= current < wall_time(15, 0):
        return trigger + timedelta(minutes=1)
    return None


def _next_open_prices(history: pl.DataFrame, rows: list[dict]) -> dict[tuple[str, datetime], float]:
    """Resolve opt-in fills with one candidate-symbol minute projection/join.

    An exact next-bar timestamp is required. Missing bars, duplicate bars, and
    invalid opens fail closed; later bars are never searched as a substitute.
    """
    if history.is_empty() or not {"symbol", "datetime", "open"}.issubset(history.columns):
        return {}

    requested = list(
        dict.fromkeys(
            (str(row["symbol"]), fill_time)
            for row in rows
            if row.get("symbol")
            and (fill_time := _next_trading_minute(row.get("last_datetime"))) is not None
        )
    )
    if not requested:
        return {}

    expected = pl.DataFrame(
        {
            "symbol": [item[0] for item in requested],
            "_fill_datetime": [item[1] for item in requested],
        },
        schema={"symbol": pl.Utf8, "_fill_datetime": pl.Datetime("us")},
    )
    symbols = expected.get_column("symbol").unique().to_list()
    try:
        candidate_bars = history.select(
            pl.col("symbol").cast(pl.Utf8),
            pl.col("datetime").cast(pl.Datetime("us")),
            "open",
        ).filter(pl.col("symbol").is_in(symbols)).with_columns(
            pl.lit(1).alias("_bar_present")
        )
        joined = expected.join(
            candidate_bars,
            left_on=["symbol", "_fill_datetime"],
            right_on=["symbol", "datetime"],
            how="left",
        )
        matched = joined.group_by(
            ["symbol", "_fill_datetime"], maintain_order=True
        ).agg(
            pl.col("_bar_present").sum().alias("_bar_count"),
            pl.col("open").first().alias("_open"),
        )
    except pl.exceptions.PolarsError:
        return {}
    result: dict[tuple[str, datetime], float] = {}
    for symbol, fill_datetime, bar_count, open_price in matched.iter_rows():
        if bar_count != 1 or open_price is None:
            continue
        price = float(open_price)
        if math.isfinite(price) and price > 0:
            result[(str(symbol), fill_datetime)] = price
    return result


def _scalar_limit_up_price(prev_close: float, limit_pct: float) -> float:
    """与 polars_limit_price 同口径的标量涨停价 (整数分半进位)。"""
    cents = int(prev_close * 100 + 0.5)
    numerator = round((1 + limit_pct) * 100)
    return ((cents * numerator + 50) // 100) / 100


@dataclass
class MinuteReplayHit:
    """一个盘中入场信号及回放成交价。"""

    trade_date: date
    symbol: str
    # 前复权口径入场价 — 分钟K读取路径已返回复权价系, 与日线出场价同尺度。
    entry_price: float
    trigger_time: str  # "HH:MM" — 成交时刻; 普通策略与信号同分钟
    score: float = 0.0


@dataclass
class MinuteReplayResult:
    hits: list[MinuteReplayHit] = field(default_factory=list)
    skipped_days: list[date] = field(default_factory=list)
    replayed_days: int = 0
    strategy_matches: int = 0
    buy_limit_up: int = 0
    elapsed_ms: float = 0.0


class MinuteSignalReplayer:
    """逐交易日回放分钟策略, 产出与实盘策略同源的入场命中。"""

    def __init__(self, engine, strategy_engine: StrategyEngine) -> None:
        # engine: BacktestEngine — 只用其 repo (分钟分区读取)。
        self.engine = engine
        self.strategy_engine = strategy_engine

    def replay(
        self,
        strategy: StrategyDef,
        *,
        panel: pl.DataFrame,
        start: date,
        end: date,
        params: dict,
        overrides: dict,
        pool: list[str] | None = None,
        symbols: list[str] | None = None,
        progress_cb: Callable[[dict], None] | None = None,
        cancel_event=None,
        evidence=None,
        price_basis: BacktestPriceBasis = "qfq",
    ) -> MinuteReplayResult:
        t0 = time.perf_counter()
        result = MinuteReplayResult()
        repo = self.engine.repo
        if panel.is_empty():
            return result

        universe = symbols if symbols else panel.get_column("symbol").unique().to_list()
        daily_bars = int(strategy.minute_daily_bars or 0)

        # 面板交易日序列 (升序) — 日线窗口切片与缺分区日判定的基准。
        panel_dates = panel.get_column("date").unique().sort().to_list()
        date_to_window: dict[date, tuple[date, date]] = {}
        for i, day in enumerate(panel_dates):
            window_start = panel_dates[max(0, i - daily_bars)] if daily_bars > 0 else day
            date_to_window[day] = (window_start, day)

        # 逐分区日回放: 只回放 [start, end] 内有分钟分区的交易日。
        minute_days = repo.list_minute_dates(start, end, "stock")
        minute_day_set = set(minute_days)
        replay_days = [day for day in panel_dates if start <= day <= end]
        result.skipped_days = [day for day in replay_days if day not in minute_day_set]
        total = len(minute_days)
        audit_days = evidence.minute_sample_days(minute_days) if evidence is not None else set()

        # 逐标的的 T-1 原始收盘/复权收盘查表 (涨停价与复权折算用)。
        prev_raw_close: dict[str, float] = {}
        prev_name: dict[str, str] = {}
        prev_adj_factor: dict[str, float] = {}

        reader = repo.get_minute_for_backtest if price_basis == "hfq" else repo.get_minute_by_dates
        for i, day in enumerate(minute_days):
            if cancel_event is not None and cancel_event.is_set():
                break
            if progress_cb is not None:
                progress_cb({
                    "day": i + 1,
                    "total": max(total, 1),
                    "date": str(day),
                })

            history = reader(universe, [day], "stock")
            if history.is_empty():
                result.skipped_days.append(day)
                continue
            day_rows = panel.filter(pl.col("date") == day)
            if price_basis == "hfq" and LEGACY_PRICE_SCALE in day_rows.columns:
                history = (
                    history.join(
                        day_rows.select("symbol", LEGACY_PRICE_SCALE),
                        on="symbol", how="left", maintain_order="left",
                    )
                    .with_columns(
                        (pl.col(column) * pl.col(LEGACY_PRICE_SCALE).fill_null(1.0)).alias(column)
                        for column in ADJUSTED_COLS if column in history.columns
                    )
                    .drop(LEGACY_PRICE_SCALE)
                )
            if evidence is not None:
                evidence.record_frame(f"minute_replay/{day}", history)

            # 日线窗口: 截至 T-1 的完成态日K (index of last panel date < day)。
            prior = [d for d in panel_dates if d < day]
            if not prior:
                # 面板起点之前的分区日 (窗口数据不足), 策略按数据不足自然不命中。
                daily_history = pl.DataFrame()
                current = pl.DataFrame()
            else:
                last_prior = prior[-1]
                window_start, _ = date_to_window[last_prior]
                daily_history = panel.filter(
                    (pl.col("date") >= window_start) & (pl.col("date") <= last_prior)
                ) if daily_bars > 0 else pl.DataFrame()
                current = panel.filter(pl.col("date") == last_prior)

                # T-1 收盘/名称 + T 日复权因子查表。
                _refresh_day_lookups(prev_raw_close, prev_name, prev_adj_factor, current, prior)
            adj_factor = _adj_factors(day_rows)
            if strategy.meta.get("exact_minute_date") and not daily_history.is_empty():
                # Limit thresholds are derived from reference prices; projecting
                # only these fields keeps the T-day OHLCV out of the signal input.
                columns = [name for name in sorted(SESSION_THRESHOLD_COLUMNS) if name in day_rows.columns]
                if columns:
                    daily_history = pl.concat(
                        [daily_history, day_rows.select("symbol", "date", *columns)],
                        how="diagonal_relaxed",
                    )

            context = StrategyDataContext(
                asset_type="stock",
                timeframe="1m",
                as_of=day,
                current=current if not current.is_empty() else None,
                history=history,
                daily_history=daily_history if not daily_history.is_empty() else None,
            )
            try:
                run_result = self.strategy_engine.run(
                    strategy.meta.get("id", ""),
                    context,
                    pool,
                    params,
                    overrides,
                )
            except ValueError:
                # 单日执行失败 (如窗口缺列) 记为跳过, 不中断整个回放。
                result.skipped_days.append(day)
                continue

            if evidence is not None and day in audit_days:
                evidence.check_minute(
                    history, run_result,
                    lambda variant, context=context: self.strategy_engine.run(
                        strategy.meta.get("id", ""), replace(context, history=variant),
                        pool, params, overrides,
                    ),
                )

            result.replayed_days += 1
            result.strategy_matches += len(run_result.rows)
            use_next_open = strategy.meta.get("minute_entry_fill") == "next_open"
            next_open_prices = (
                _next_open_prices(history, run_result.rows) if use_next_open else {}
            )
            for row in run_result.rows:
                symbol = row.get("symbol")
                close = row.get("close")
                trigger = row.get("last_datetime")
                if not symbol:
                    continue
                symbol = str(symbol)
                entry_time = trigger
                if use_next_open:
                    next_minute = _next_trading_minute(trigger)
                    minute_entry = next_open_prices.get((symbol, next_minute))
                    if minute_entry is None:
                        continue
                    entry_time = next_minute
                else:
                    if close is None or float(close) <= 0:
                        continue
                    minute_entry = float(close)
                name = prev_name.get(str(symbol), "")
                prev = prev_raw_close.get(str(symbol))
                # 涨停拒买按真实候选成交价判断; 分钟价格先按当天复权比例换回原始尺度。
                adj = adj_factor.get(str(symbol), 1.0)
                minute_raw = minute_entry / adj if adj and adj > 0 else minute_entry
                if prev is not None and prev > 0:
                    # 除权日涨停参考价 = raw_prev × f_prev / f_today = raw_prev / ex_factor
                    # (与 matrix/pipeline 的除权参考价同口径); 直接用 raw_prev 会把
                    # 涨停价算高, 除权日封板拒买漏检。
                    prev_adj = prev_adj_factor.get(str(symbol), 0.0)
                    reference = (
                        prev * prev_adj / adj
                        if prev_adj > 0 and adj > 0 and abs(adj - prev_adj) > 1e-9
                        else prev
                    )
                    limit_up = _scalar_limit_up_price(
                        reference, price_limit_pct(str(symbol), day, is_risk_warning=is_risk_warning_name(name)),
                    )
                    if minute_raw >= limit_up - 1e-9:
                        result.buy_limit_up += 1
                        continue
                trigger_time = _trigger_hhmm(entry_time)
                result.hits.append(MinuteReplayHit(
                    trade_date=day,
                    symbol=symbol,
                    # 成交价按所选分钟价格口径返回, 与日线持仓/出场价格同尺度。
                    entry_price=minute_entry,
                    trigger_time=trigger_time,
                    score=float(run_result.scores.get(str(symbol), 0.0) or 0.0),
                ))

        result.elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
        return result


def _refresh_day_lookups(
    prev_raw_close: dict[str, float],
    prev_name: dict[str, str],
    prev_adj_factor: dict[str, float],
    prior_snapshot: pl.DataFrame,
    prior: list[date],
) -> None:
    """从 T-1 快照刷新逐标的原始收盘、名称与复权比例查表 (涨停价/ST 判定用)。

    复权比例 = T-1 的 close/raw_close, 供 T 日涨停参考价在除权日折算用。"""
    if prior_snapshot.is_empty():
        return
    frame = prior_snapshot
    if "raw_close" not in frame.columns:
        frame = frame.with_columns(pl.col("close").alias("raw_close"))
    if "name" not in frame.columns:
        frame = frame.with_columns(pl.lit("").alias("name"))
    prev_raw_close.clear()
    prev_name.clear()
    prev_adj_factor.clear()
    has_close = "close" in frame.columns
    cols = ["symbol", "raw_close", "name"] + (["close"] if has_close else [])
    for row in frame.select(cols).iter_rows(named=True):
        symbol = str(row["symbol"])
        raw_close = row["raw_close"]
        prev_raw_close[symbol] = float(raw_close) if raw_close is not None else 0.0
        prev_name[symbol] = str(row["name"] or "")
        adj = 0.0
        if has_close:
            close, raw = row["close"], raw_close
            if close and raw and float(raw) > 0:
                adj = float(close) / float(raw)
        prev_adj_factor[symbol] = adj


def _adj_factors(day_rows: pl.DataFrame) -> dict[str, float]:
    """T 日 复权close/原始close 比例: 把复权分钟价还原到原始价系 (涨停比对用)。"""
    if LEGACY_PRICE_SCALE in day_rows.columns:
        return dict(day_rows.select("symbol", LEGACY_PRICE_SCALE).iter_rows())
    factors: dict[str, float] = {}
    if day_rows.is_empty() or "raw_close" not in day_rows.columns:
        return factors
    for symbol, close, raw_close in day_rows.select("symbol", "close", "raw_close").iter_rows():
        if close and raw_close and float(raw_close) > 0:
            factors[str(symbol)] = float(close) / float(raw_close)
    return factors
