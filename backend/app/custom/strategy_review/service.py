"""Collect confirmed strategy picks and settle their subsequent daily observations."""

from __future__ import annotations

import logging
import math
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from functools import lru_cache
from pathlib import Path
from threading import Event

import polars as pl
from tivelo_contracts.errors import TiveloError
from tivelo_market_cn.calendar import CNCalendar
from tivelo_market_cn.presets import compile_calendar, installed_calendar_presets

from app.custom.paper_execution.snapshot import RISK_FIELDS, WJ_STRATEGY_LIMITS, definition_revision
from app.market_time import CN_TZ
from app.services import preferences, screener_work, strategy_run_queue
from app.services.daily_health import DailyIntegrityError
from app.services.minute_adjust import compute_ratio_pairs
from app.services.pipeline_jobs import job_store
from app.services.screener import ScreenerService, enriched_history_days
from app.strategy import config as strategy_config
from app.strategy import leader_board

from .lifecycle import advance
from .store import ReviewStore

logger = logging.getLogger(__name__)
_LIMIT_COLUMNS = ("limit_up_price", "limit_down_price")
_PRICE_COLUMNS = ("open", "high", "low", "close")
_FIRST_CLOSE = time(15, 40)
# Same full-market coverage floor as the existing daily limit-up review.
_COVERAGE_FLOOR = 0.85


class AwaitingDailyDataError(ValueError):
    """The expected market session is not ready for review."""


@lru_cache(maxsize=4)
def _calendar(year: int) -> CNCalendar | None:
    for preset in installed_calendar_presets():
        if not any(row.year == year and row.venue_id == "XSHG" for row in preset.contents.years):
            continue
        return CNCalendar(
            compile_calendar(
                preset, venue_id="XSHG", start=date(year, 1, 1), end=date(year, 12, 31)
            )
        )
    return None


def _timeframe(meta: dict) -> str | None:
    if "stock" not in meta.get("asset_types", ["stock"]):
        return None
    timeframes = meta.get("timeframes", ["1d"])
    if meta.get("execution_backend") == "minute_filter":
        return "1m" if "1m" in timeframes else None
    return "1d" if "1d" in timeframes else None


def _review_mode(meta: dict) -> str:
    return "observation" if meta.get("screener_only") or meta.get("paper_close_confirmed_only") else "trade"


def _rules(strategy, overrides: dict) -> dict:
    values = {key: overrides.get(key, getattr(strategy, key, None)) for key in RISK_FIELDS}
    values["exit_signals"] = [
        str(name)
        for name in (
            overrides["exit_signals"]
            if isinstance(overrides.get("exit_signals"), list)
            else strategy.exit_signals
        )
        if name
    ]
    values["native_exit"] = strategy.execution_backend == "matrix_native"
    for key in RISK_FIELDS:
        value = values[key]
        if value is None:
            continue
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
        ):
            raise ValueError(f"策略风控参数无效（{key}）")
        if key == "max_hold_days":
            if value < 1 or int(value) != value:
                raise ValueError("最长持有天数必须为正整数")
            values[key] = int(value)
        elif key == "stop_loss":
            if not 0 < abs(value) <= 1:
                raise ValueError("止损比例须大于零且不超过 100%")
            values[key] = abs(value)
        else:
            ratio = abs(value)
            if ratio <= 0 or (
                key in {"trailing_stop", "trailing_take_profit_drawdown"} and ratio >= 1
            ):
                raise ValueError(f"策略风控比例无效（{key}）")
            values[key] = ratio
    activate = values["trailing_take_profit_activate"]
    drawdown = values["trailing_take_profit_drawdown"]
    if (activate is None) != (drawdown is None) or (activate is not None and drawdown > activate):
        raise ValueError("移动止盈需要有效的启动涨幅和回撤比例")
    return values


def _signal_column(signal: str) -> str:
    return signal if signal.startswith(("signal_", "csg_")) else f"signal_{signal}"


def _pipeline_confirmed(day: date) -> bool:
    # The quote finalization flag is memory-only and can disappear on a restart.
    for job in job_store.recent_snapshot(30)["jobs"]:
        result = job.get("result") or {}
        if (
            job.get("status") != "succeeded"
            or not result.get("enriched_total_days")
            or result.get("integrity_issues") != 0
            or not job.get("finished_at")
        ):
            continue
        finished = datetime.fromisoformat(job["finished_at"]).astimezone(CN_TZ)
        if finished.date() == day and finished.time() >= time(15, 30):
            return True
    return False


class ReviewService:
    def __init__(self, repo, engine, store: ReviewStore, stopping: Event):
        self.repo = repo
        self.engine = engine
        self.store = store
        self.stopping = stopping
        self.data_dir = Path(repo.store.data_dir)
        self.screener = ScreenerService(repo)
        self.message: str | None = None
        self.target_date: date | None = None
        self.collecting = False

    def summaries(self) -> dict:
        saved = {item["strategy_id"]: item for item in self.store.summaries()}
        active = []
        for meta in self.engine.list_strategies():
            sid = meta["id"]
            item = saved.pop(sid, None) or dict.fromkeys(
                (
                    "total",
                    "pending",
                    "observing",
                    "closed",
                    "unfilled",
                    "incomplete",
                    "wins",
                    "losses",
                    "flat",
                ),
                0,
            ) | dict.fromkeys(
                ("last_run_date", "last_run_status", "last_error", "win_rate", "avg_return")
            )
            timeframe = _timeframe(meta)
            mode = _review_mode(meta)
            message = item.get("last_error")
            if timeframe is None:
                message = "该策略的资产类型或周期暂不支持复盘"
            elif mode == "observation" and not message:
                message = "专属执行或观察策略，记录候选及参考收益"
            active.append(
                item
                | {
                    "strategy_id": sid,
                    "name": meta.get("name") or sid,
                    "availability": "ready" if timeframe else "unsupported",
                    "timeframe": timeframe,
                    "review_mode": mode,
                    "message": message,
                }
            )
        active.extend(
            item | {"availability": "archived", "message": "策略已移出当前策略库"}
            for item in saved.values()
        )
        seen = self.store.observed_through()
        tracked = {item["strategy_id"] for item in active if item["availability"] == "ready"}
        statuses = self.store.run_status(self.target_date) if self.target_date else {}
        counts = self.store.run_pick_counts(self.target_date) if self.target_date else {}
        completed = sum(statuses.get(sid) == "ok" for sid in tracked)
        failed = sum(statuses.get(sid) == "error" for sid in tracked)
        for item in active:
            sid = item["strategy_id"]
            if self.target_date and sid in tracked:
                item["target_run_status"] = statuses.get(sid)
                item["target_pick_count"] = counts.get(sid, 0) if statuses.get(sid) == "ok" else None
        return {
            "as_of": seen.isoformat() if seen else None,
            "target_date": self.target_date.isoformat() if self.target_date else None,
            "collecting": self.collecting,
            "coverage": {"total": len(tracked), "completed": completed, "failed": failed,
                         "waiting": len(tracked) - completed - failed,
                         "with_picks": sum(counts.get(sid, 0) > 0 for sid in tracked)},
            "message": self.message,
            "strategies": active,
        }

    def _session(self, day: date, now: datetime) -> bool:
        calendar = _calendar(day.year)
        if calendar is not None:
            try:
                return calendar.is_open(day, as_of=now)
            except TiveloError:
                pass
        # Beyond verified calendar coverage, only an actual market partition may establish a session.
        if day.weekday() >= 5:
            return False
        return bool(
            self.repo.execute_one("SELECT 1 FROM kline_daily WHERE date = ? LIMIT 1", [day])
        )

    def tick(self, now: datetime, quote_status: dict) -> None:
        today = now.date()
        cursor = self.store.observed_through()
        start = (cursor + timedelta(days=1)) if cursor else self.store.activated_on
        schedule = preferences.get_pipeline_schedule()
        close = max(_FIRST_CLOSE, time(schedule["hour"], schedule["minute"]))
        cutoff = today if now.time() >= close else today - timedelta(days=1)
        latest = self.repo.latest_enriched_date()
        target = latest if latest and latest <= cutoff else None
        if latest and latest > cutoff and hasattr(self.repo, "execute_one"):
            row = self.repo.execute_one("SELECT max(date) FROM kline_daily WHERE date <= ?", [cutoff])
            target = row[0] if row and isinstance(row[0], date) else None
        self.target_date = target if target and target >= self.store.activated_on else None
        if quote_status.get("paused"):
            self.message = "等待盘后行情同步完成"
            return

        steps = 0
        day = start
        while day <= cutoff and steps < 5 and not self.stopping.is_set():
            if self._session(day, now):
                if not self._process(day, today, cursor, quote_status, advance_cursor=True):
                    return
                cursor = day
                steps += 1
                if day == today:
                    return
            day += timedelta(days=1)

        # Revisit the latest confirmed session, including weekends/restarts. Only
        # absent or failed runs are collected; successful runs remain immutable.
        if self.target_date and cursor == self.target_date and not self.stopping.is_set():
            self._process(self.target_date, today, cursor, quote_status, advance_cursor=False)

    def _process(self, day, today, cursor, quote_status, *, advance_cursor: bool) -> bool:
        status = self.store.run_status(day)
        capture = {
            meta["id"]: meta
            for meta in self.engine.list_strategies()
            if _timeframe(meta) and status.get(meta["id"]) != "ok"
        }
        active = self.store.active_before(day) if advance_cursor else []
        if not capture and not active:
            if advance_cursor:
                return self.store.save_day(day, [], expected_previous=cursor)
            return True
        if (
            day == today
            and quote_status.get("running")
            and quote_status.get("realtime_allowed")
            and (not quote_status.get("final_sync_done") or quote_status.get("final_sync_failed"))
            and not _pipeline_confirmed(day)
        ):
            self.message = "等待当日全市场收盘行情确认"
            return False

        self.collecting = True
        try:
            with strategy_run_queue.MANAGER.execution():
                self._collect(day, capture, active, cursor, advance_cursor=advance_cursor, reconstructed=day < today)
        except AwaitingDailyDataError as exc:
            self.message = f"{day.isoformat()} {exc}"
            return False
        except DailyIntegrityError as exc:
            self.message = str(exc)
            return False
        except screener_work.WorkBusyError as exc:
            self.message = str(exc)
            return False
        finally:
            self.collecting = False
        self.message = None
        return True

    def _collect(self, day, capture, active, cursor, *, advance_cursor: bool, reconstructed: bool = False) -> None:
        if self.stopping.is_set():
            return
        identity = screener_work.hard_identity(self.repo, self.engine, "stock")
        source = screener_work.source_version(self.repo, "stock", "1d", day)
        current, bars = self._market(day, active)
        evaluations = {}
        failures = {}
        required = set(capture) | {
            p["strategy_id"] for p in active if p["rules"].get("native_exit")
        }
        available_history = enriched_history_days(self.data_dir, as_of=day)
        for sid in sorted(required):
            if self.stopping.is_set():
                return
            if not self.engine.has(sid):
                continue
            try:
                timeframe = _timeframe(capture[sid]) if sid in capture else _timeframe(self.engine.get(sid).meta) or "1d"
                evaluations[sid] = self._evaluate(sid, day, current, available_history, timeframe)
            except (ValueError, pl.exceptions.PolarsError) as exc:
                failures[sid] = str(exc)[:500]
                logger.warning("strategy review could not evaluate %s on %s: %s", sid, day, exc)
            except Exception:
                # Custom strategy exceptions must not suppress the remaining strategies.
                failures[sid] = "策略执行失败，请检查策略定义及后端日志"
                logger.exception("strategy review could not evaluate %s on %s", sid, day)

        signal_columns = {
            column
            for pick in active
            for signal in pick["rules"]["exit_signals"]
            if (column := _signal_column(signal)) in current.columns
        }
        symbols = {pick["symbol"] for pick in active}
        rows = (
            {
                row["symbol"]: row
                for row in current.filter(pl.col("symbol").is_in(symbols))
                .select("symbol", *sorted(signal_columns))
                .iter_rows(named=True)
            }
            if active
            else {}
        )
        revisions = {
            signals: self._revision({"exit_signals": list(signals)})
            for signals in {
                tuple(pick["rules"]["exit_signals"])
                for pick in active
                if not pick["rules"].get("native_exit")
            }
            if signals
        }
        updates = []
        for pick in active:
            review = evaluations.get(pick["strategy_id"])
            signal = self._exit_signal(pick, rows.get(pick["symbol"]), review, revisions)
            updates.append(
                advance(
                    pick,
                    day.isoformat(),
                    bars.get((pick["symbol"], pick.get("entry_date"))),
                    signal,
                )
            )

        screener_work.assert_current(self.repo, self.engine, "stock", identity)
        if screener_work.source_version(self.repo, "stock", "1d", day) != source:
            raise AwaitingDailyDataError("行情刚刚更新，等待重算")
        if self.stopping.is_set():
            return
        signal_prices = dict(current.select("symbol", "raw_close").iter_rows())
        for sid, meta in capture.items():
            if self.stopping.is_set():
                return
            name = meta.get("name") or sid
            evaluated = evaluations.get(sid)
            if evaluated is None:
                self.store.save_run(day, sid, name, "", [], error=failures.get(sid, "策略不可用"))
                continue
            revision, rules, result = evaluated
            rules = dict(rules, reconstructed=reconstructed)
            observation_only = _review_mode(meta) == "observation"
            if observation_only:
                horizon = rules.get("max_hold_days") or WJ_STRATEGY_LIMITS.get(sid, {}).get("max_hold_days") or 5
                rules.update(observation_only=True, observation_days=horizon, native_exit=False, exit_signals=[])
            picks = {
                symbol: {
                    "symbol": symbol,
                    "name": str(row.get("name") or symbol),
                    "rules": rules,
                    "hold_days": 0,
                }
                for row in result.rows
                if (symbol := row.get("symbol"))
            }
            if observation_only:
                for symbol, pick in picks.items():
                    price = signal_prices.get(symbol)
                    if price is None or not math.isfinite(price) or price <= 0:
                        pick.update(status="unfilled", issue="信号日参考价格缺失", exit_reason="observation_unavailable")
                    else:
                        pick.update(status="observing", entry_date=day.isoformat(), entry_price=price,
                                    last_date=day.isoformat(), last_price=price, entry_scale=1.0,
                                    peak_price=price, return_pct=0.0)
            self.store.save_run(day, sid, name, revision, list(picks.values()))
        if advance_cursor:
            self.store.save_day(day, updates, expected_previous=cursor)

    def _market(self, day: date, active: list[dict]) -> tuple[pl.DataFrame, dict]:
        if (self.repo.latest_enriched_date() or date.min) < day:
            raise AwaitingDailyDataError("等待全市场日线及指标同步")
        current = self.screener.build_strategy_context(self.engine, day, []).current
        required = {"symbol", "date", "raw_close", *_LIMIT_COLUMNS}
        if (
            current is None
            or current.is_empty()
            or not required <= set(current.columns)
            or current["date"].min() != day
            or current["date"].max() != day
        ):
            raise AwaitingDailyDataError("当日指标或价格字段未准备好")
        try:
            raw = self.repo.get_backtest_raw_daily(None, day, day)
        except ValueError as exc:
            raise AwaitingDailyDataError("等待原始日线行情同步") from exc
        aligned = current.select("symbol", "raw_close", *_LIMIT_COLUMNS).join(
            raw.select(
                "symbol",
                pl.col("raw_close").alias("_raw_close"),
                *(pl.col(f"raw_{column}").alias(column) for column in _PRICE_COLUMNS),
            ),
            on="symbol",
            how="inner",
            validate="1:1",
        )
        universe = self.repo.get_instruments().height
        if (
            aligned.height != current.height
            or (universe and aligned.height < universe * _COVERAGE_FLOOR)
            or aligned.filter((pl.col("raw_close") - pl.col("_raw_close")).abs() > 0.005).height
        ):
            raise AwaitingDailyDataError("原始日线与指标行情尚未对齐或全市场覆盖不足")

        bars = {}
        if active:
            symbols = {p["symbol"] for p in active}
            raw_bars = {
                row["symbol"]: row
                for row in aligned.filter(pl.col("symbol").is_in(symbols))
                .select("symbol", *_PRICE_COLUMNS, *_LIMIT_COLUMNS)
                .iter_rows(named=True)
            }
            missing = symbols - raw_bars.keys()
            suspended = (
                self.repo.daily_repair_nontrading_symbols("stock", day, list(missing))
                if missing
                else set()
            )
            pairs = {
                (p["symbol"], date.fromisoformat(p["entry_date"]))
                for p in active
                if p.get("entry_date")
            }
            pairs.update((symbol, day) for symbol in raw_bars)
            ratios = {}
            if pairs:
                prices = pl.DataFrame(
                    {
                        "symbol": [p[0] for p in pairs],
                        "datetime": [datetime.combine(p[1], time.min) for p in pairs],
                    }
                )
                ratios = {
                    (symbol, when): ratio
                    for symbol, when, ratio in compute_ratio_pairs(
                        prices, self.data_dir
                    ).iter_rows()
                }
            for pick in active:
                symbol, entry_date = pick["symbol"], pick.get("entry_date")
                if symbol in suspended:
                    bars[symbol, entry_date] = {"suspended": True}
                elif symbol in raw_bars:
                    base = (
                        ratios.get((symbol, date.fromisoformat(entry_date))) if entry_date else None
                    )
                    today_ratio = ratios[symbol, day]
                    if entry_date and (not base or not math.isfinite(base) or base <= 0):
                        continue
                    bars[symbol, entry_date] = raw_bars[symbol] | {
                        "price_scale": today_ratio / base if base is not None else 1.0,
                    }
        return current, bars

    def _evaluate(self, sid, day, current, available_history, timeframe):
        strategy = self.engine.get(sid)
        overrides = strategy_config.load_override(self.data_dir, sid)
        rules = _rules(strategy, overrides)
        params = self.engine.resolve_params(strategy, overrides=overrides)
        revision = self._revision(rules, strategy, params)
        params_map, overrides_map = {sid: params}, {sid: overrides}
        requested_bars = (
            self.engine.minute_daily_history_bars([sid])
            if timeframe == "1m"
            else self.engine.required_history_bars(
                [sid], params_map=params_map, overrides_map=overrides_map
            )
        )
        if available_history < requested_bars:
            raise ValueError("策略所需的日线历史尚未同步完整")
        minute_version = (
            screener_work.source_version(self.repo, "stock", "1m", day)
            if timeframe == "1m"
            else None
        )
        leader_review = timeframe == "1m" and sid in leader_board.STRATEGY_IDS
        if minute_version == () and not leader_review:
            raise ValueError("等待当日全市场分钟K同步")
        context = self.screener.build_strategy_context(
            self.engine,
            day,
            [sid],
            timeframe=timeframe,
            params_map=params_map,
            overrides_map=overrides_map,
            current=current,
        )
        if leader_review:
            # The board strategies use an auction-qualified candidate frame, not
            # the generic full-market context.history or its afternoon coverage.
            history = context.strategy_minute_history.get(sid)
            notes = context.input_warnings.get(sid, [])
            if history is None or history.is_empty():
                if "前收连板、换手、主线或市场宽度条件未满足" not in notes:
                    raise ValueError("；".join(notes) or "等待打板策略专属竞价及分钟K输入")
                # The verified prior-session filter had no eligible candidates.
                return revision, rules, self.engine.run(sid, context, params=params, overrides=overrides)
            if minute_version == () or not {"symbol", "datetime"} <= set(history.columns):
                raise ValueError("缺少目标交易日原价分钟K")
            history = history.filter(pl.col("datetime").dt.date() == day)
            start = datetime.combine(day, leader_board.FIRST_BAR)
            end = datetime.combine(day, leader_board.LAST_ENTRY)
            expected = int((end - start).total_seconds() / 60) + 1
            counts = history.filter(pl.col("datetime").is_between(start, end)).group_by("symbol").agg(
                pl.col("datetime").n_unique().alias("count")
            )
            if history.is_empty() or counts.height != history["symbol"].n_unique() or counts.filter(pl.col("count") < expected).height:
                raise ValueError("打板候选的有效入场时段分钟K覆盖不足")
            if sid in leader_board.FLOW_STRATEGIES:
                if "historical_cum_lots" not in history.columns or not history["historical_cum_lots"].is_not_null().any():
                    raise ValueError("；".join(notes) or "缺少打板量能基准")
                if params.get("require_orderflow") and ("active_delta_pct" not in history.columns or not history["active_delta_pct"].is_not_null().any()):
                    raise ValueError("；".join(notes) or "缺少可核验的逐笔主动买卖方向")
            context = replace(context, strategy_minute_history={**context.strategy_minute_history, sid: history})
        elif timeframe == "1m":
            history = context.history
            if history is None or history.is_empty() or "datetime" not in history.columns:
                raise ValueError("等待当日全市场分钟K同步")
            # The live screener can fall back to the latest partition. A review may only use the signal day.
            history = history.filter(pl.col("datetime").dt.date() == day)
            if (
                history.is_empty()
                or history.filter(pl.col("datetime").dt.time() >= time(14, 55))["symbol"].n_unique()
                < current.height * _COVERAGE_FLOOR
            ):
                raise ValueError("当日收盘分钟K覆盖不足，等待全市场分钟K同步")
            context = replace(context, history=history)
        result = self.engine.run(sid, context, params=params, overrides=overrides)
        if result.as_of != day:
            raise ValueError("策略结果与复盘交易日不一致")
        from app.strategy.lengong_inputs import LENGONG_UNAVAILABLE_PREFIX, STRATEGY_ID as LENGONG_ID

        if sid == LENGONG_ID:
            missing = next((note for note in result.warnings if note.startswith(LENGONG_UNAVAILABLE_PREFIX)), None)
            if missing:
                raise ValueError(missing)
        if (
            timeframe == "1m"
            and screener_work.source_version(self.repo, "stock", "1m", day) != minute_version
        ):
            raise ValueError("分钟K刚刚更新，等待重算")
        return revision, rules, result

    def _revision(self, rules, strategy=None, params=None) -> str:
        columns = sorted(_signal_column(name) for name in rules["exit_signals"])
        definition_files = []
        if rules.get("native_exit") or any(name.startswith("csg_") for name in columns):
            # This identity is content-based so a backup or a process restart can preserve it.
            for folder in ("custom_signals", "custom_factors"):
                directory = self.data_dir / "user_data" / folder
                definition_files.extend(
                    (folder, file.name, file.read_bytes().hex())
                    for file in sorted(directory.glob("*.json"))
                )
        if rules.get("native_exit"):
            path = strategy.file_path
            native = (
                definition_revision(strategy),
                params,
                path.read_bytes().hex() if path else None,
            )
        else:
            native = None
        return screener_work.digest((columns, native, definition_files))

    def _exit_signal(self, pick, row, evaluated, revisions) -> bool | None:
        rules = pick["rules"]
        if rules.get("native_exit"):
            if evaluated is None or evaluated[0] != pick["revision"] or row is None:
                return None
            return any(hit["symbol"] == pick["symbol"] for hit in evaluated[2].exit_signal_hits)
        if not rules["exit_signals"]:
            return False
        columns = [_signal_column(name) for name in rules["exit_signals"]]
        if (
            row is None
            or pick["revision"] != revisions.get(tuple(rules["exit_signals"]))
            or any(col not in row for col in columns)
        ):
            return None
        if any(row[col] for col in columns):
            return True
        return None if any(row[col] is None for col in columns) else False
