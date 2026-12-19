"""策略决策编排。仅写扩展绑定/检查点，通过 paper 公开函数创建普通订单。"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import threading
import time as clock
from contextlib import suppress
from datetime import date, datetime, time
from pathlib import Path

import polars as pl

from app.enriched_generation import EnrichedGenerationUnavailableError
from app.market_time import CN_TZ, cn_now, in_continuous_session
from app.services.daily_health import DailyIntegrityError, DailyRepairPendingError
from app.services.fs_utils import atomic_write_text
from app.services.shared_work import WorkBusyError
from app.strategy import paper, paper_auto
from app.strategy.paper import STRATEGY_EXECUTION_SOURCE_PREFIX
from app.strategy.paper_exit_detail import exit_detail, price_text

from .sizing import allocation_plan, market_multiplier, normalize_sizing, score_value
from .snapshot import check_revision, digest, execution_differences, make_snapshot

logger = logging.getLogger(__name__)
PREFIX = STRATEGY_EXECUTION_SOURCE_PREFIX


class ExecutionService:
    def __init__(self, data_dir: Path, engine, screener, quotes=None, capabilities=None, *, depth=None):
        self.data_dir = Path(data_dir)
        self.root = self.data_dir / "user_data" / "extensions" / "paper_execution"
        self.engine = engine
        self.screener = screener
        self.quotes = quotes
        self.capabilities = capabilities
        self.depth = depth
        self._minute_pool_cache: dict[tuple, tuple[float, pl.DataFrame, str | None]] = {}
        # 与 worker/API 串行；重计算不持 PAPER_LOCK，只有检查与下单持核心锁。
        self.lock = threading.RLock()
        # State reads need only share the file lock with atomic replacements (also on Windows).
        self._state_lock = threading.Lock()
        self.stopping = threading.Event()

    def _path(self, account: str) -> Path:
        return self.root / f"{paper.validate_account_id(account)}.json"

    def _load(self, account: str) -> dict | None:
        path = self._path(account)
        with self._state_lock:
            try:
                payload = path.read_text(encoding="utf-8")
            except FileNotFoundError:
                return None
        state = json.loads(payload)
        if (
            not isinstance(state, dict)
            or state.get("version") != 1
            or state.get("account") != account
            or not isinstance(state.get("snapshot"), dict)
        ):
            raise ValueError("跟单状态版本或内容不可用，已停止执行；请检查扩展数据")
        if digest(state["snapshot"]) != state.get("revision"):
            raise ValueError("跟单参数快照校验失败，已停止执行")
        # 缺失的可选运行字段不重建旧信号；控制字段缺失默认暂停。
        state.setdefault("enabled", False)
        state.setdefault("status", "paused")
        state.setdefault("message", "请核对参数后恢复跟单")
        for key, default in (("events", []), ("risk", {}), ("exits", {}), ("last_bar", None)):
            state.setdefault(key, default)
        if not isinstance(state["enabled"], bool):
            raise ValueError("跟单启用状态不可用，已停止执行")
        return state

    def _save(self, state: dict) -> None:
        payload = json.dumps(state, ensure_ascii=False, allow_nan=False, indent=2)
        with self._state_lock:
            self.root.mkdir(parents=True, exist_ok=True)
            atomic_write_text(self._path(state["account"]), payload)

    def get(self, account: str) -> dict | None:
        state = self._load(account)
        return {**state, "differences": execution_differences(state["snapshot"])} if state else None

    def list_bindings(self) -> list[dict]:
        result = []
        for path in sorted(self.root.glob("*.json")):
            try:
                state = self._load(path.stem)
                if state is None:
                    continue
                result.append(
                    {
                        "account": state["account"],
                        "name": state["snapshot"]["name"],
                        "enabled": state["enabled"],
                        "status": state["status"],
                        "message": state["message"],
                    }
                )
            except (ValueError, OSError, KeyError, TypeError):
                result.append(
                    {
                        "account": path.stem,
                        "name": "策略快照不可读",
                        "enabled": False,
                        "status": "blocked",
                        "message": "请检查扩展数据后重新绑定",
                    }
                )
        return result

    def preview(self, source: dict, account: str = "default") -> dict:
        with self.lock:
            if source.get("candidate_id"):
                from app.backtest.candidates import CandidateStore

                candidate = next(
                    (
                        c
                        for c in CandidateStore(self.data_dir).list()
                        if c["id"] == source["candidate_id"]
                    ),
                    None,
                )
                if not candidate or candidate["kind"] != "strategy":
                    raise ValueError("策略回测候选不存在")
                source = {**source, "config": candidate["config"], "label": candidate["name"]}
            return make_snapshot(
                self.data_dir, self.engine, source, paper.get_account(self.data_dir, account)
            )

    def _group_snapshot(self) -> dict:
        """Read the authoritative strategy library without consulting global settings."""
        from app.services.strategy_pool import validate_snapshot

        path = self.data_dir / "user_data" / "strategy_pool.json"
        if not path.is_file():
            raise ValueError("策略库分组不存在")
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            return validate_snapshot(raw)
        except (OSError, json.JSONDecodeError, TypeError) as exc:
            raise ValueError("策略库分组数据无法读取") from exc

    @staticmethod
    def _group_account_id(group_id: str, strategy_id: str, name_prefix: str) -> str:
        identity = f"{group_id}\0{strategy_id}\0{name_prefix}".encode()
        return "grp_" + hashlib.sha256(identity).hexdigest()[:24]

    def _group_plan(self, options: dict) -> tuple[dict, list[dict]]:
        """Build the public preview and the account plans eligible for confirmation."""
        library = self._group_snapshot()
        group_id = options["group_id"]
        group = next((item for item in library["groups"] if item["id"] == group_id), None)
        if group is None:
            raise ValueError("策略分组不存在")
        members = [
            (strategy_id, meta)
            for strategy_id, meta in library["meta"].items()
            if meta.get("group") == group_id
        ]
        # Account names are readable; account IDs include the prefix in a bounded hash.
        name_prefix = (options.get("name_prefix") or group["name"]).strip()
        if not name_prefix:
            raise ValueError("账户名前缀不能为空")
        if len(name_prefix) > 48:
            raise ValueError("账户名前缀过长")
        pseudo_account = {
            "initial_cash": options["initial_cash"],
            "commission_pct": options.get("commission_pct", paper.DEFAULT_COMMISSION_PCT),
            "stamp_tax_pct": options.get("stamp_tax_pct", paper.DEFAULT_STAMP_TAX_PCT),
            "slippage_bps": options.get("slippage_bps", paper.DEFAULT_SLIPPAGE_BPS),
        }
        source_defaults = {
            "execution_mode": options.get("execution_mode", "close"),
        }
        for key in ("sizing_mode", "sizing_config"):
            if key in options:
                source_defaults[key] = options[key]
        if options.get("max_positions") is not None:
            source_defaults["max_positions"] = options["max_positions"]
        if source_defaults["execution_mode"] == "intraday":
            source_defaults.update(
                max_positions=options.get("max_positions", 5),
                entry_pct_equity=options.get("entry_pct_equity", 50),
                cooldown_days=options.get("cooldown_days", 5),
            )
        rows: list[dict] = []
        plans: list[dict] = []
        revision_rows: list[dict] = []
        for strategy_id, meta in sorted(members):
            account_id = self._group_account_id(group_id, strategy_id, name_prefix)
            strategy_name = strategy_id
            minute_strategy = False
            with suppress(ValueError):
                strategy = self.engine.get(strategy_id)
                strategy_name = str(strategy.meta.get("name") or strategy_id)
                minute_strategy = strategy.execution_backend == "minute_filter"
            account_name = f"{name_prefix} - {strategy_name}"
            row = {
                "strategy_id": strategy_id,
                "name": strategy_name,
                "account_name": account_name,
            }
            snapshot_result = None
            failure = None
            if meta.get("archived"):
                failure = "策略已归档，不能批量创建账户"
            else:
                source = {"strategy_id": strategy_id, **source_defaults}
                if minute_strategy and options.get("symbols") is not None:
                    source["symbols"] = options["symbols"]
                try:
                    snapshot_result = make_snapshot(
                        self.data_dir, self.engine, source, pseudo_account
                    )
                except ValueError as exc:
                    failure = str(exc) or "策略暂不支持快照跟单"
                except (OSError, TypeError, KeyError):
                    failure = "策略或依赖数据不可用，暂不能创建跟单账户"
            if failure is not None:
                row.update(status="unsupported", reason=failure)
                revision_rows.append(
                    {"strategy_id": strategy_id, "status": "unsupported", "reason": failure}
                )
            else:
                account_dir = paper.accounts_base(self.data_dir) / account_id
                binding_file = self._path(account_id)
                if (
                    account_dir.exists()
                    or account_dir.is_symlink()
                    or binding_file.exists()
                    or binding_file.is_symlink()
                ):
                    row.update(
                        status="existing", reason="目标账户或跟单记录已存在，为避免占用而跳过"
                    )
                    revision_rows.append(
                        {"strategy_id": strategy_id, "status": "existing", "account_id": account_id}
                    )
                else:
                    row["status"] = "ready"
                    plan = {
                        "strategy_id": strategy_id,
                        "strategy_name": strategy_name,
                        "account": account_id,
                        "account_name": account_name,
                        "source": source,
                        "revision": snapshot_result["revision"],
                        "fees": pseudo_account,
                    }
                    plans.append(plan)
                    revision_rows.append(
                        {
                            "strategy_id": strategy_id,
                            "status": "ready",
                            "account_id": account_id,
                            "snapshot_revision": snapshot_result["revision"],
                        }
                    )
            rows.append(row)
        revision = digest(
            {
                "group_id": group_id,
                "group_name": group["name"],
                "options": {
                    **options,
                    "name_prefix": name_prefix,
                    "commission_pct": pseudo_account["commission_pct"],
                    "stamp_tax_pct": pseudo_account["stamp_tax_pct"],
                    "slippage_bps": pseudo_account["slippage_bps"],
                },
                "rows": revision_rows,
            }
        )
        return {
            "group_id": group_id,
            "group_name": group["name"],
            "revision": revision,
            "rows": rows,
        }, plans

    def preview_group(self, options: dict) -> dict:
        with self.lock:
            preview, _plans = self._group_plan(options)
            return preview

    def create_group(self, options: dict, revision: str) -> dict:
        with self.lock, paper.PAPER_LOCK:
            preview, plans = self._group_plan(options)
            if revision != preview["revision"]:
                raise ValueError("策略分组、策略参数或账户状态已变化，请重新预览")
            created: list[dict] = []
            try:
                for plan in plans:
                    # Never adopt an account that appeared after preview, even if the
                    # deterministic ID happens to match this batch's target.
                    account_dir = paper.accounts_base(self.data_dir) / plan["account"]
                    binding_file = self._path(plan["account"])
                    if (
                        account_dir.exists()
                        or account_dir.is_symlink()
                        or binding_file.exists()
                        or binding_file.is_symlink()
                    ):
                        raise ValueError("目标账户已存在，请重新预览并核对账户列表")
                    # Track the path before writing: create_account can fail after mkdir.
                    created.append(plan)
                    fee = plan["fees"]
                    account = paper.create_account(
                        self.data_dir,
                        fee["initial_cash"],
                        account_id=plan["account"],
                        name=plan["account_name"],
                        commission_pct=fee["commission_pct"],
                        stamp_tax_pct=fee["stamp_tax_pct"],
                        slippage_bps=fee["slippage_bps"],
                    )
                    if account.get("id") != plan["account"]:
                        raise ValueError("目标账户已被其他操作占用，请重新预览")
                    bound = self.bind(plan["account"], plan["source"], plan["revision"])
                    if (
                        not bound
                        or bound.get("snapshot", {}).get("strategy_id") != plan["strategy_id"]
                    ):
                        raise ValueError("策略账户绑定未完成")
            except Exception:
                self._rollback_group_accounts(created)
                raise
            return {
                "created": [
                    {
                        "account": plan["account"],
                        "name": plan["account_name"],
                        "strategy_id": plan["strategy_id"],
                    }
                    for plan in created
                ]
            }

    def _rollback_group_accounts(self, created: list[dict]) -> None:
        base = paper.accounts_base(self.data_dir).resolve()
        for plan in reversed(created):
            account = paper.validate_account_id(plan["account"])
            account_dir = base / account
            if account_dir.is_symlink():
                logger.error("refusing to roll back symlinked batch account %s", account)
                continue
            resolved = account_dir.resolve()
            if not resolved.is_relative_to(base) or resolved != account_dir:
                logger.error("refusing to roll back account outside paper account root")
                continue
            try:
                binding_file = self._path(account)
                with self._state_lock:
                    binding_file.unlink(missing_ok=True)
                    binding_file.with_suffix(".json.tmp").unlink(missing_ok=True)
                account_file = resolved / "account.json"
                if account_file.is_symlink():
                    logger.error("refusing to roll back symlinked account data for %s", account)
                elif account_file.is_file():
                    _result, error = paper.delete_account(self.data_dir, account)
                    if error:
                        logger.error(
                            "new batch account %s could not be rolled back: %s", account, error
                        )
                elif resolved.exists():
                    # create_account may fail after mkdir but before writing account.json.
                    account_file.with_suffix(".json.tmp").unlink(missing_ok=True)
                    for name in ("orders", "nav", "auto_rules"):
                        empty_dir = resolved / name
                        if empty_dir.is_dir() and not empty_dir.is_symlink():
                            empty_dir.rmdir()
                    resolved.rmdir()
            except OSError:
                logger.exception("failed to roll back new batch account %s", account)

    def bind(
        self, account: str, source: dict, revision: str, *, disable_legacy=False, now=None
    ) -> dict:
        with self.lock:
            preview = self.preview(source, account)
            if revision != preview["revision"]:
                raise ValueError("策略或依赖在预览后发生变化，请重新预览")
            now = (now or cn_now()).astimezone(CN_TZ)
            with paper.PAPER_LOCK:
                old = self._load(account)
                acc = paper.get_account(self.data_dir, account)
                if not acc or acc.get("status") != "active":
                    raise ValueError("请先创建或解冻模拟账户")
                positions = paper.load_positions(self.data_dir, account)
                orders = paper.load_orders(self.data_dir, account)
                if any(p["qty"] > 0 for p in positions.values()) or any(
                    o["status"] == "pending" for o in orders
                ):
                    raise ValueError("为避免混用策略，请使用没有持仓和待成交委托的独立账户")
                if any(not str(o.get("source", "")).startswith(PREFIX) for o in orders):
                    raise ValueError("账户存在其他来源的历史委托，请新建独立账户绑定")
                legacy = paper_auto.load_auto_rules(self.data_dir, account, enabled_only=True)
                if legacy and not disable_legacy:
                    raise ValueError("存在启用的旧跟单规则，请确认停用后再绑定")
                snapshot = preview["snapshot"]
                # 已有账务不修改；仅允许首次空账户同步成本参数。
                if orders and any(acc[k] != v for k, v in snapshot["fees"].items()):
                    raise ValueError("账户已有成交记录且费用与新快照不同，请新建账户")
                if not math.isclose(acc["initial_cash"], snapshot["initial_capital"], abs_tol=0.01):
                    raise ValueError(
                        f"账户初始资金与回测配置不一致（需 {snapshot['initial_capital']:g}），请使用同本金账户"
                    )
                state = {
                    "version": 1,
                    "account": account,
                    "snapshot": snapshot,
                    "revision": preview["revision"],
                    "enabled": True,
                    "status": "waiting",
                    "message": "等待当日收盘数据确认",
                    "bound_at": now.isoformat(),
                    "last_bar": old.get("last_bar") if old else None,
                    "events": old.get("events", []) if old else [],
                    "risk": {},
                    "exits": {},
                }
                disabled = []
                try:
                    for rule in legacy:
                        paper_auto.set_enabled(self.data_dir, rule["id"], False, account)
                        disabled.append(rule)
                    if not orders:
                        paper.update_settings(self.data_dir, account, **snapshot["fees"])
                    self._save(state)
                except Exception:
                    for rule in disabled:
                        paper_auto.set_enabled(self.data_dir, rule["id"], True, account)
                    if not orders:
                        paper.update_settings(
                            self.data_dir, account, **{k: acc[k] for k in snapshot["fees"]}
                        )
                    raise
                return self.get(account)

    def set_enabled(self, account: str, enabled: bool) -> dict:
        with self.lock:
            state = self._load(account)
            if not state:
                raise ValueError("账户尚未绑定策略快照")
            if enabled:
                check_revision(self.data_dir, self.engine, state["snapshot"])
                self._check_account(state)
            elif state["snapshot"].get("paper_wj_strategy"):
                for order in paper.load_orders(self.data_dir, account):
                    if order["status"] == "pending" and order.get("source", "").startswith(PREFIX):
                        paper.cancel_order(self.data_dir, order["id"], account_id=account)
            elif state["snapshot"].get("paper_leader_board"):
                for order in paper.load_orders(self.data_dir, account):
                    if order["status"] == "pending" and order["order_type"] == "leader_limit":
                        paper.expire_leader_limit(self.data_dir, order["id"], "打板模拟已暂停", account_id=account)
            state.update(
                enabled=enabled,
                status="waiting" if enabled else "paused",
                message="等待下一次评估" if enabled else (
                    "乌江望月跟单已暂停；已撤销尚未成交的策略委托"
                    if state["snapshot"].get("paper_wj_strategy")
                    else "跟单已暂停；已有委托仍由模拟仓处理"
                ),
            )
            self._save(state)
            return self.get(account)

    def set_sizing(self, account: str, revision: str, mode: str, config: dict | None) -> dict:
        """Change future entry sizing without replacing strategy/exit state or orders."""
        config = normalize_sizing(mode, config)
        with self.lock:
            state = self._load(account)
            if state is None or state["revision"] != revision:
                raise ValueError("账户参数已变化，请刷新后再配置仓位")
            snapshot = state["snapshot"]
            if snapshot.get("sizing_mode") == mode and snapshot.get("sizing_config") == config:
                return self.get(account)
            # Keep order IDs stable across sizing-only edits, including crash recovery.
            state.setdefault("order_revision", state["revision"])
            snapshot.update(sizing_mode=mode, sizing_config=config)
            state["revision"] = digest(snapshot)
            self._save(state)
            return self.get(account)

    def _check_account(self, state: dict) -> tuple[dict, dict, list]:
        account = state["account"]
        acc = paper.get_account(self.data_dir, account)
        if not acc or acc.get("status") != "active":
            raise ValueError("模拟账户不存在或已冻结")
        if paper_auto.load_auto_rules(self.data_dir, account, enabled_only=True):
            raise ValueError("检测到启用的旧跟单规则，请停用后恢复快照跟单")
        if any(acc[k] != v for k, v in state["snapshot"]["fees"].items()):
            raise ValueError("模拟账户费用已改变，请恢复为快照费率后重新启用")
        orders = paper.load_orders(self.data_dir, account)
        if any(not str(o.get("source", "")).startswith(PREFIX) for o in orders):
            raise ValueError("检测到其他来源委托，已暂停；请使用独立策略账户")
        return acc, paper.load_positions(self.data_dir, account), orders

    def tick(self, now: datetime | None = None) -> None:
        fixed_now = now.astimezone(CN_TZ) if now is not None else None
        if self.stopping.is_set():
            return
        # Reuse matching results within this batch, but let status reads and user changes
        # enter between accounts instead of blocking behind the full batch.
        results: dict = {}
        paths = sorted(self.root.glob("*.json"))
        wall_time = (fixed_now or cn_now()).time()
        if time(9, 25) <= wall_time < time(10, 32) or time(14, 55) <= wall_time < time(15):
            from app.strategy.wj_ids import WJ05

            def urgent(path: Path) -> int:
                try:
                    state = self._load(path.stem)
                except (OSError, ValueError, TypeError):
                    return 1
                if not state or not state["enabled"]:
                    return 1
                strategy = state["snapshot"].get("paper_wj_strategy")
                if time(9, 25) <= wall_time < time(9, 30) or time(14, 55) <= wall_time < time(15):
                    return 0 if strategy and strategy != WJ05 else 1
                return 0 if strategy == WJ05 else 1

            paths.sort(key=urgent)
        for path in paths:
            with self.lock:
                if self.stopping.is_set():
                    break
                try:
                    state = self._load(path.stem)
                    if state and state["enabled"]:
                        self._tick_account(state, fixed_now, results)
                except Exception:
                    logger.exception("paper execution failed for account %s", path.stem)

    def _tick_account(self, state: dict, fixed_now: datetime | None, results: dict) -> None:
        now = fixed_now or cn_now()
        snapshot = state["snapshot"]
        intraday = snapshot.get("execution_mode") == "intraday"
        leader_board = snapshot.get("paper_leader_board")
        if intraday and not in_continuous_session(now):
            waiting = "等待下一个连续竞价时段"
            if state.get("status") != "waiting" or state.get("message") != waiting:
                state.update(status="waiting", message=waiting, checked_at=now.isoformat())
                self._save(state)
            return
        try:
            check_revision(self.data_dir, self.engine, state["snapshot"])
            with paper.PAPER_LOCK:
                self._check_account(state)
            if snapshot.get("paper_wj_strategy"):
                from app.strategy.wj_ids import WJ05

                if snapshot["paper_wj_strategy"] == WJ05:
                    from .wj_minute_execution import evaluate
                else:
                    from .wj_daily_execution import evaluate
                evaluate(self, state, fixed_now, results)
                state["checked_at"] = (fixed_now or cn_now()).isoformat()
                self._save(state)
                return
            if not intraday and now.weekday() < 5 and now.time() < time(9, 25) and state["exits"]:
                with paper.PAPER_LOCK:
                    _, positions, orders = self._check_account(state)
                    self._sell_intents(
                        state,
                        positions,
                        orders,
                        {s: i.get("price") for s, i in state["exits"].items()},
                        attempt_day=now.date().isoformat(),
                    )
            if leader_board:
                from .leader_execution import evaluate

                evaluate(self, state, fixed_now, results)
                state["checked_at"] = (fixed_now or cn_now()).isoformat()
                self._save(state)
                return
            self._risk_tick(state, fixed_now)
            if intraday:
                self._intraday_orders(state, fixed_now, results)
                state["checked_at"] = (fixed_now or cn_now()).isoformat()
                self._save(state)
                return
            now = fixed_now or cn_now()
            day = now.date()
            if now.time() < time(15, 5) or now.weekday() >= 5:
                state.update(status="waiting", message="等待交易日收盘确认；盘中仅检查保护性风控")
            elif state.get("last_bar") == day.isoformat():
                state.update(status="running", message="当日信号已处理，等待下一交易日")
            elif self.screener.latest_date() != day:
                state.update(status="waiting", message="日线数据未更新到当日，不回放历史信号")
            elif (
                not self.quotes
                or not self.quotes.status().get("final_sync_done")
                or self.quotes.status().get("final_sync_failed")
            ):
                state.update(status="waiting", message="收盘快照尚未确认，请检查行情源与数据同步")
            else:
                key = (state["revision"], day)
                if key not in results:
                    snapshot = state["snapshot"]
                    context = self.screener.build_strategy_context(
                        self.engine,
                        day,
                        [snapshot["strategy_id"]],
                        timeframe="1d",
                        params_map={snapshot["strategy_id"]: snapshot["params"]},
                        overrides_map={snapshot["strategy_id"]: snapshot["overrides"]},
                    )
                    if context.current is None or context.current.is_empty():
                        raise ValueError("当日日线数据为空")
                    if "raw_close" not in context.current.columns:
                        raise ValueError("缺少不复权价格，不能下单")
                    if context.current["date"].min() != day or context.current["date"].max() != day:
                        raise ValueError("策略输入日期不一致，已停止下单")
                    if snapshot.get("paper_close_confirmed_only") and (
                        "blc_inputs_ready" not in context.current.columns
                        or context.current["blc_inputs_ready"].dtype != pl.Boolean
                        or not all(value is True for value in context.current["blc_inputs_ready"].to_list())
                    ):
                        try:
                            exit_result = self.engine.run(
                                snapshot["strategy_id"],
                                context,
                                pool=snapshot["symbols"],
                                params=snapshot["params"],
                                overrides=snapshot["overrides"],
                            )
                            check_revision(self.data_dir, self.engine, snapshot)
                            self._daily_orders(
                                state, exit_result, context.current, day.isoformat(),
                                allow_entries=False,
                            )
                        except Exception as exit_exc:  # noqa: BLE001 — entry gating must not block safe local exits
                            logger.debug(
                                "paper close-confirmed exit-only evaluation unavailable for %s: %s",
                                state["account"], type(exit_exc).__name__,
                            )
                        state.update(
                            status="waiting",
                            message="收盘确认所需的市场/题材输入尚未就绪，等待同步后重试",
                        )
                        state["checked_at"] = (fixed_now or cn_now()).isoformat()
                        self._save(state)
                        return
                    if (
                        self.engine.get(snapshot["strategy_id"]).execution_backend
                        != "matrix_native"
                    ):
                        required = (
                            snapshot["overrides"]["entry_signals"]
                            + snapshot["overrides"]["exit_signals"]
                        )
                        missing = [
                            s
                            for s in required
                            if (s if s.startswith(("signal_", "csg_")) else f"signal_{s}")
                            not in context.current.columns
                        ]
                        if missing:
                            raise ValueError("买卖信号依赖尚不可用: " + ", ".join(missing))
                    result = self.engine.run(
                        snapshot["strategy_id"],
                        context,
                        pool=snapshot["symbols"],
                        params=snapshot["params"],
                        overrides=snapshot["overrides"],
                    )
                    results[key] = (result, context.current)
                result, frame = results[key]
                check_revision(self.data_dir, self.engine, state["snapshot"])
                self._daily_orders(state, result, frame, day.isoformat())
                state.update(
                    last_bar=day.isoformat(), status="running", message="当日逐股信号已处理"
                )
        except DailyRepairPendingError as exc:
            # Re-evaluate once the data gate clears, without discarding the user's enabled setting.
            state.update(status="waiting", message=str(exc))
        except Exception as exc:  # noqa: BLE001 — 金融计算无法确定时停用该绑定
            retryable = (
                isinstance(exc, (EnrichedGenerationUnavailableError, WorkBusyError))
                and not isinstance(exc, DailyIntegrityError)
            )
            if retryable:
                # The next tick rebuilds the input from current data and repeats execution checks.
                logger.debug("paper execution waiting for fresh data for %s: %s", state["account"], exc)
                state.update(status="waiting", message="行情指标正在更新或暂不可读，等待下一轮重新评估")
            else:
                logger.warning(
                    "paper execution paused for %s: %s", state["account"], type(exc).__name__, exc_info=True
                )
                state.update(
                    enabled=False,
                    status="blocked",
                    message=str(exc)
                    if isinstance(exc, (ValueError, DailyIntegrityError))
                    else "策略跟单计算或存储失败，请检查数据与后端日志后恢复",
                )
        state["checked_at"] = (fixed_now or cn_now()).isoformat()
        self._save(state)

    def _event(
        self, state: dict, symbol: str, side: str, reason: str, message: str, order=None
    ) -> None:
        state["events"] = [
            {
                "at": cn_now().isoformat(),
                "symbol": symbol,
                "side": side,
                "reason": reason,
                "message": message,
                "order_id": order["id"] if order else None,
            },
            *state.get("events", []),
        ][:100]

    def _submit(
        self,
        state: dict,
        orders: list,
        symbol: str,
        side: str,
        reason: str,
        bar: str,
        price: float,
        *,
        qty: int,
        order_type="next_open",
        signals: list[str] | None = None,
        execution_constraints: dict | None = None,
        trade_label: str | None = None,
        trade_detail: str | None = None,
    ) -> dict | None:
        token = hashlib.sha256(
            f"{state.get('order_revision', state['revision'])}|{bar}|{symbol}|{side}|{reason}".encode()
        ).hexdigest()[:24]
        source = f"{PREFIX}{token}:{reason}"
        if any(o.get("source") == source for o in orders):
            return None
        if any(
            o["symbol"] == symbol and o["status"] == "pending" and o["side"] == side for o in orders
        ):
            return None
        if self.stopping.is_set():
            return None
        strategy_name = str(state["snapshot"].get("name") or state["snapshot"]["strategy_id"])
        reason_code = "strategy_signal" if reason == "signal" else reason
        reason_label = (
            ("策略买入信号" if side == "buy" else "策略卖出信号")
            if reason == "signal"
            else paper._STRATEGY_REASON_LABELS.get(reason, "策略执行")
        )
        overrides = state["snapshot"]["overrides"]
        detail = None
        if reason == "stop_loss" and overrides.get("stop_loss") is not None:
            detail = f"固定止损阈值 {abs(float(overrides['stop_loss'])) * 100:g}%"
        elif reason == "take_profit" and overrides.get("take_profit") is not None:
            detail = f"固定止盈阈值 {abs(float(overrides['take_profit'])) * 100:g}%"
        elif reason == "trailing_stop" and overrides.get("trailing_stop") is not None:
            detail = f"移动止损回撤阈值 {abs(float(overrides['trailing_stop'])) * 100:g}%"
        elif reason == "trailing_take_profit":
            activate = overrides.get("trailing_take_profit_activate")
            drawdown = overrides.get("trailing_take_profit_drawdown")
            if activate is not None and drawdown is not None:
                detail = (
                    f"启动涨幅 {float(activate) * 100:g}%，"
                    f"从峰值回撤 {float(drawdown) * 100:g}%"
                )
        elif reason == "max_hold" and overrides.get("max_hold_days") is not None:
            detail = f"最长持有 {int(overrides['max_hold_days'])} 个交易日"
        trade_reason = {
            "code": reason_code,
            "label": trade_label or reason_label,
            "detail": trade_detail or detail,
            "strategy_id": state["snapshot"]["strategy_id"],
            "strategy_name": strategy_name,
        }
        if signals:
            trade_reason["signals"] = list(signals)
            from app.strategy.custom_signals import signal_names
            from app.strategy.monitor import _signal_cn_name

            custom_names = signal_names(self.data_dir)
            trade_reason["signal_labels"] = [
                custom_names.get(signal) or _signal_cn_name(signal)
                for signal in signals
            ]
        gap_bounds = state["snapshot"].get("paper_open_gap_bounds")
        if gap_bounds and side == "buy" and reason == "signal":
            signal_date = datetime.fromisoformat(bar).date()
            next_open = paper.next_trading_session(signal_date)
            execution_constraints = {
                "paper_open_gap_bounds": list(gap_bounds),
                "paper_signal_close": float(price),
                "paper_signal_date": bar,
                "paper_next_open_date": next_open.isoformat() if next_open else None,
            }
        order, error = paper.create_order(
            self.data_dir,
            symbol,
            side,
            account_id=state["account"],
            qty=qty,
            ref_price=price,
            asset_type="stock",
            order_type=order_type,
            source=source,
            trade_reason=trade_reason,
            execution_constraints=execution_constraints,
        )
        self._event(state, symbol, side, reason, error or "已提交委托", order)
        if order:
            orders.append(order)
        return order

    def _daily_orders(self, state: dict, result, frame, day: str, *, allow_entries: bool = True) -> None:
        snapshot = state["snapshot"]
        mode = snapshot.get("sizing_mode")
        sizing_scores = getattr(result, "sizing_scores", None)
        if sizing_scores is None:
            sizing_scores = result.scores
        market = market_multiplier(frame, day, self.quotes.status() if self.quotes else {}, intraday=False) if mode == "risk_adjusted" else None
        prices = {
            r["symbol"]: r["raw_close"] for r in frame.select("symbol", "raw_close").to_dicts()
        }
        if result.as_of.isoformat() != day:
            raise ValueError("策略结果日期不一致")
        entries = {r["symbol"] for r in result.entry_signal_hits} if allow_entries else set()
        exits = {r["symbol"] for r in result.exit_signal_hits}
        entry_signals = {
            str(row["symbol"]): list(row.get("signals") or [])
            for row in result.entry_signal_hits
        }
        exit_signals = {
            str(row["symbol"]): list(row.get("signals") or [])
            for row in result.exit_signal_hits
        }
        # 不使用池进出事件；无显式买点的策略由引擎给出候选入场命中。
        with paper.PAPER_LOCK:
            positions_before = paper.load_positions(self.data_dir, state["account"])
        hold_days = (
            self._holding_days(positions_before, day)
            if snapshot["overrides"]["max_hold_days"]
            else {}
        )
        with paper.PAPER_LOCK:
            acc, positions, orders = self._check_account(state)
            for symbol, pos in positions.items():
                if pos["qty"] <= 0:
                    continue
                if symbol in exits:
                    state["exits"].setdefault(
                        symbol, {
                            "reason": "signal", "bar": day, "price": prices.get(symbol),
                            "signals": exit_signals.get(symbol, []),
                            "detail": exit_detail(day, prices.get(symbol), pos, basis="信号日收盘价"),
                        }
                    )
                elif (
                    snapshot["overrides"]["max_hold_days"]
                    and hold_days.get(symbol, 0) >= snapshot["overrides"]["max_hold_days"]
                ):
                    state["exits"].setdefault(
                        symbol, {
                            "reason": "max_hold", "bar": day, "price": prices.get(symbol),
                            "detail": exit_detail(
                                day, prices.get(symbol), pos, basis="信号日收盘价",
                                rule=_holding_limit_detail(hold_days[symbol], snapshot["overrides"]["max_hold_days"]),
                            ),
                        }
                    )
            self._save(state)
            self._sell_intents(state, positions, orders, prices, attempt_day=day)
            held = {s for s, p in positions.items() if p["qty"] > 0}
            pending = {
                o["symbol"] for o in orders if o["side"] == "buy" and o["status"] == "pending"
            }
            blocked = (
                held
                | pending
                | exits
                | {
                    o["symbol"]
                    for o in orders
                    if o["side"] == "sell" and str(o.get("created_at", "")).startswith(day)
                }
            )
            selected = []
            for row in result.rows:
                symbol = row["symbol"]
                if symbol not in entries or symbol in blocked or symbol in selected:
                    continue
                score = result.scores.get(symbol)
                if mode and mode != "fixed" and snapshot["sizing_config"]["missing_score"] == "skip" and score_value(sizing_scores.get(symbol)) is None:
                    self._event(state, symbol, "buy", "signal", "缺少有效策略评分，当前仓位模式跳过买入")
                    continue
                if any(snapshot["overrides"][k] is not None for k in ("score_min", "score_max")):
                    if score is None or not math.isfinite(score):
                        continue
                    if (
                        snapshot["overrides"]["score_min"] is not None
                        and score < snapshot["overrides"]["score_min"]
                    ):
                        continue
                    if (
                        snapshot["overrides"]["score_max"] is not None
                        and score > snapshot["overrides"]["score_max"]
                    ):
                        continue
                if _price(prices.get(symbol)) is None:
                    raise ValueError("入场标的缺少有效不复权价格")
                selected.append(symbol)
            # 核心回测以分数降序分配席位；无评分时稳定沿用引擎顺序。
            if not mode and any(not math.isfinite(result.scores.get(s, 0.0)) for s in selected):
                raise ValueError("入场评分无效，不能确定买入顺序")
            if mode and mode != "fixed":
                selected.sort(key=lambda s: sizing_scores.get(s, -1.0), reverse=True)
            else:
                selected.sort(key=lambda s: result.scores.get(s, 0.0), reverse=True)
            slots = snapshot["max_positions"] - len(held | pending)
            selected = selected[: max(0, slots)]
            if not selected:
                return
            if any(_price(prices.get(s)) is None for s in held):
                raise ValueError("持仓缺少当日价格，不能可靠计算敞口")
            mv = sum(positions[s]["qty"] * prices[s] for s in held)
            equity = acc["cash"] + mv
            reserved = sum(
                self._reserved(o, acc)
                for o in orders
                if o["status"] == "pending" and o["side"] == "buy"
            )
            available = max(0.0, acc["cash"] - reserved)
            capacity = max(0.0, equity * snapshot["max_exposure_pct"] - mv - reserved)
            base_pct = snapshot["max_exposure_pct"] / snapshot["max_positions"]
            target = equity * base_pct
            if snapshot.get("paper_max_position_pct") is not None:
                target = min(target, equity * snapshot["paper_max_position_pct"])
            budget = min(available, capacity, target * len(selected))
            plans = None
            if mode:
                stop = snapshot["overrides"].get("stop_loss") or snapshot["overrides"].get("trailing_stop")
                plans = allocation_plan(snapshot, [(s, sizing_scores.get(s)) for s in selected], equity=equity,
                                        available=available, capacity=capacity, base_pct=base_pct,
                                        stop_distances={s: abs(stop) for s in selected} if stop else None, market_multiplier=market)
            weights = (
                [max(0.0, result.scores.get(s, 0.0)) for s in selected]
                if not mode and snapshot["position_sizing"] == "score_weight"
                else [1.0] * len(selected)
            )
            if not all(math.isfinite(w) for w in weights):
                raise ValueError("买入评分无法计算")
            if not sum(weights):
                weights = [1.0] * len(selected)
            total_weight = sum(weights)
            for symbol, weight in zip(selected, weights, strict=True):
                plan = plans[symbol] if plans is not None else None
                allocation = min(plan["budget"], available, capacity) if plan is not None else min(budget * weight / total_weight, target, available, capacity)
                price = prices[symbol]
                budget_price = price
                if snapshot.get("paper_open_gap_bounds"):
                    budget_price *= 1 + snapshot["paper_open_gap_bounds"][1]
                # 留出真实佣金和滑点，避免满额委托被资金预检整体拒绝。
                qty = paper.qty_from_amount(
                    max(0.0, allocation - paper.MIN_COMMISSION)
                    / (1 + acc["commission_pct"] + acc["slippage_bps"] / 10000),
                    budget_price,
                )
                if qty <= 0:
                    self._event(state, symbol, "buy", "signal", (plan["detail"] + " · " if plan else "") + "预算不足一手，未下单")
                    continue
                order = self._submit(
                    state, orders, symbol, "buy", "signal", day, price, qty=qty,
                    signals=entry_signals.get(symbol),
                    trade_detail=(plan["detail"] + f" · 计划买入 {qty} 股，参考市值 {qty * price / equity:.2%}") if plan and equity > 0 else None,
                )
                if order:
                    cost = self._reserved(order, acc)
                    available -= cost
                    capacity -= cost

    def _minute_wait_message(self, reason: str, *, selected_pool: bool) -> str:
        if selected_pool:
            return f"{reason}；检查所选股票代码和普通分钟数据源配置"
        minute_refresh = getattr(getattr(self.quotes, "_app_state", None), "minute_refresh", None)
        source_status = {}
        with suppress(Exception):
            source_status = minute_refresh.status() if minute_refresh is not None else {}
        provider = source_status.get("provider_effective") or source_status.get("provider")
        delay = source_status.get("source_delay_minutes") or 0
        if delay:
            return (
                f"{reason}；全量分钟源 {provider or '当前配置'} 标记延迟约 {delay:g} 分钟。"
                "可重新绑定并填写最多 20 个 A 股代码，改用普通分钟源的实时股票池。"
            )
        return (
            f"{reason}；全量分钟刷新尚未提供新鲜数据。可重新绑定并填写最多 20 个 A 股代码，"
            "改用普通分钟源的实时股票池。"
        )

    def _minute_pool_bars(self, symbols: list[str], now: datetime, *, raw=False) -> tuple[pl.DataFrame, str | None]:
        from app.data_providers.base import ProviderRequestError
        from app.services.kline_sync import (
            fetch_intraday_monitor_batch,
            intraday_monitor_support,
            minute_source_stamp,
            sync_minute_batch,
        )
        from app.services.shared_work import WorkBusyError

        support = intraday_monitor_support(self.capabilities)
        if not support["available"]:
            return pl.DataFrame(), str(support.get("reason") or "普通分钟数据源不可用")
        source = str(support.get("source") or "configured_minute")
        max_symbols = int(support.get("max_symbols") or 0)
        if not max_symbols or len(symbols) > max_symbols:
            return pl.DataFrame(), f"当前普通分钟数据源单轮最多支持 {max_symbols} 个代码"
        fetched_at = clock.monotonic()
        try:
            source_stamp = minute_source_stamp()
        except Exception:  # noqa: BLE001 — a changed or unreadable source must wait
            return pl.DataFrame(), "无法确认当前普通分钟数据源，请核对数据源设置"
        key = (now.date(), source, source_stamp, tuple(symbols), raw)
        cached = self._minute_pool_cache.get(key)
        if cached and fetched_at - cached[0] <= 55:
            return cached[1], cached[2]

        error = None
        try:
            if raw:
                frame = sync_minute_batch(
                    symbols, start_time=now.replace(hour=9, minute=30, second=0, microsecond=0),
                    end_time=now, raw_basis=True,
                )
            else:
                frame = fetch_intraday_monitor_batch(symbols, self.capabilities, now=now)
            if minute_source_stamp() != source_stamp:
                return pl.DataFrame(), "分钟数据源在取数期间发生变化，请重新预览后重试"
        except WorkBusyError:
            frame, error = pl.DataFrame(), "普通分钟请求繁忙，本轮暂不评估"
        except ProviderRequestError as exc:
            frame, error = pl.DataFrame(), f"普通分钟数据源请求失败: {exc}"
        except Exception as exc:  # noqa: BLE001 — keep provider failures local to this binding
            frame, error = pl.DataFrame(), f"普通分钟数据源请求失败: {type(exc).__name__}"
        if frame is None or frame.is_empty():
            frame = pl.DataFrame()
            error = error or "普通分钟数据源暂未返回当日分钟K"
        self._minute_pool_cache[key] = (fetched_at, frame, error)
        for old_key, (stamp, _frame, _error) in list(self._minute_pool_cache.items()):
            if fetched_at - stamp > 60 or len(self._minute_pool_cache) > 8:
                self._minute_pool_cache.pop(old_key, None)
        return frame, error

    def _minute_hold_exits(self, state: dict, now: datetime, prices: dict[str, float]) -> None:
        max_hold_days = state["snapshot"]["overrides"].get("max_hold_days")
        if not max_hold_days and not state.get("exits"):
            return
        today_text = now.date().isoformat()
        with paper.PAPER_LOCK:
            _, initial_positions, _ = self._check_account(state)
        hold_days = (
            self._holding_days(initial_positions, today_text, observed_today=True)
            if max_hold_days else {}
        )
        with paper.PAPER_LOCK:
            _, positions, orders = self._check_account(state)
            held = {symbol for symbol, pos in positions.items() if pos["qty"] > 0}
            for symbol in held:
                if max_hold_days and hold_days.get(symbol, 0) >= max_hold_days:
                    state["exits"].setdefault(
                        symbol,
                        {
                            "reason": "max_hold", "bar": today_text, "price": prices.get(symbol),
                            "detail": exit_detail(
                                now.isoformat(), prices.get(symbol), positions[symbol],
                                rule=_holding_limit_detail(hold_days[symbol], max_hold_days),
                            ),
                        },
                    )
            if state.get("exits"):
                self._save(state)
                self._sell_intents(
                    state, positions, orders, prices,
                    attempt_day=today_text, market=True,
                )
        paper.evaluate_intraday(
            self.data_dir, prices, account_id=state["account"],
            fresh_strategy_snapshot=prices,
        )

    def _intraday_orders(self, state: dict, fixed_now: datetime | None, results: dict) -> None:
        """Evaluate frozen strategies on fresh intraday quotes and, for minute rules, bars."""
        if not self.quotes or not in_continuous_session(fixed_now or cn_now()):
            state.update(status="waiting", message="盘中模式仅在连续竞价时段评估")
            return
        status = self.quotes.status()
        age = status.get("quote_age_ms")
        if age is None or not 0 <= age <= 90_000:
            state.update(status="waiting", message="实时快照过期，等待新鲜行情")
            return
        snapshot = state["snapshot"]
        strategy = self.engine.get(snapshot["strategy_id"])
        minute_strategy = strategy.execution_backend == "minute_filter"
        frame, frame_date = self.quotes.get_enriched_today()
        # Quotes may advance during the batch or while the repository returns the frame.
        now = fixed_now or cn_now()
        if not in_continuous_session(now):
            state.update(status="waiting", message="等待下一个连续竞价时段")
            return
        if frame_date != now.date() or frame.is_empty():
            state.update(status="waiting", message="当日实时行情尚未就绪")
            return
        if not {"symbol", "raw_close", "quote_ts"}.issubset(frame.columns):
            state.update(status="waiting", message="实时行情缺少原始价格或报价时间戳")
            return
        if minute_strategy and snapshot.get("symbols"):
            frame = frame.filter(pl.col("symbol").is_in(snapshot["symbols"]))
            if frame.is_empty():
                state.update(status="waiting", message="所选股票池没有当前行情快照")
                return
        now_ms = now.timestamp() * 1000
        today_text = now.date().isoformat()
        fresh = frame.filter(
            pl.col("raw_close").is_finite()
            & (pl.col("raw_close") > 0)
            & pl.col("quote_ts").is_between(now_ms - 90_000, now_ms)
        )
        if fresh.is_empty():
            state.update(status="waiting", message="没有满足新鲜度要求的当日行情")
            return
        prices = dict(fresh.select("symbol", "raw_close").iter_rows())
        quote_stamp = int(fresh["quote_ts"].max())
        quote_revision = digest(
            fresh.select("symbol", "raw_close", "quote_ts").sort("symbol").to_dicts()
        )
        if minute_strategy:
            self._minute_hold_exits(state, now, prices)
        key = (
            state["revision"], now.date(), "minute" if minute_strategy else "intraday", quote_revision
        )
        if key not in results:
            if minute_strategy:
                if snapshot.get("timeframe") != "1m":
                    raise ValueError("分钟策略绑定快照周期无效，请重新预览并绑定")
                minute_frame = None
                selected_pool = bool(snapshot.get("symbols"))
                if selected_pool:
                    minute_frame, minute_error = self._minute_pool_bars(snapshot["symbols"], now)
                    if minute_error:
                        state.update(
                            status="waiting",
                            message=self._minute_wait_message(minute_error, selected_pool=True),
                        )
                        return
                try:
                    context = self.screener.build_strategy_context(
                        self.engine,
                        now.date(),
                        [snapshot["strategy_id"]],
                        timeframe="1m",
                        params_map={snapshot["strategy_id"]: snapshot["params"]},
                        overrides_map={snapshot["strategy_id"]: snapshot["overrides"]},
                        current=fresh,
                        minute_history=minute_frame,
                        cache_key=f"paper-execution-minute:{snapshot['strategy_id']}:{quote_stamp}",
                    )
                except ValueError as exc:
                    if "无分钟K数据" in str(exc):
                        state.update(
                            status="waiting",
                            message=self._minute_wait_message(
                                "当日分钟K数据尚未就绪，不使用历史分钟数据替代",
                                selected_pool=selected_pool,
                            ),
                        )
                        return
                    raise
                bars = context.history
                if bars is None or bars.is_empty():
                    state.update(
                        status="waiting",
                        message=self._minute_wait_message(
                            "当日分钟K数据尚未就绪，不使用历史分钟数据替代",
                            selected_pool=bool(snapshot.get("symbols")),
                        ),
                    )
                    return
                if "datetime" not in bars.columns:
                    raise ValueError("分钟策略输入缺少分钟时间戳，已停止执行")
                try:
                    if bars.filter(pl.col("datetime").dt.date() != now.date()).height:
                        state.update(
                            status="waiting",
                            message=self._minute_wait_message(
                                "分钟K不是当日数据，已拒绝历史回放",
                                selected_pool=bool(snapshot.get("symbols")),
                            ),
                        )
                        return
                    minute_cutoff = now.replace(tzinfo=None)
                    bars = bars.filter(pl.col("datetime") <= minute_cutoff)
                except (TypeError, pl.exceptions.PolarsError) as exc:
                    raise ValueError("分钟K时间戳格式不可用，已停止执行") from exc
                if bars.is_empty():
                    state.update(
                        status="waiting",
                        message=self._minute_wait_message(
                            "当日尚无已形成的分钟K，等待新数据",
                            selected_pool=bool(snapshot.get("symbols")),
                        ),
                    )
                    return
                last_minute = bars["datetime"].max()
                if not isinstance(last_minute, datetime):
                    raise ValueError("分钟K时间戳格式不可用，已停止执行")
                if last_minute.tzinfo is not None:
                    last_minute = last_minute.astimezone(CN_TZ).replace(tzinfo=None)
                minute_age_ms = (minute_cutoff - last_minute).total_seconds() * 1000
                if not 0 <= minute_age_ms <= 90_000:
                    state.update(
                        status="waiting",
                        message=self._minute_wait_message(
                            "最新分钟K已过期，等待当日新鲜分钟行情",
                            selected_pool=bool(snapshot.get("symbols")),
                        ),
                    )
                    return
                fresh_minute_symbols = set()
                minute_latest = bars.group_by("symbol").agg(
                    pl.col("datetime").max().alias("last_datetime")
                )
                for row in minute_latest.iter_rows(named=True):
                    stamp = row["last_datetime"]
                    if stamp.tzinfo is not None:
                        stamp = stamp.astimezone(CN_TZ).replace(tzinfo=None)
                    age_ms = (minute_cutoff - stamp).total_seconds() * 1000
                    if 0 <= age_ms <= 90_000:
                        fresh_minute_symbols.add(str(row["symbol"]))
                context.history = bars
                context.current = fresh
                result = self.engine.run(
                    snapshot["strategy_id"], context, pool=snapshot["symbols"],
                    params=snapshot["params"], overrides=snapshot["overrides"],
                )
                results[key] = (result, context.current, last_minute, fresh_minute_symbols)
            else:
                context = self.screener.build_strategy_context(
                    self.engine,
                    now.date(),
                    [snapshot["strategy_id"]],
                    timeframe="1d",
                    params_map={snapshot["strategy_id"]: snapshot["params"]},
                    overrides_map={snapshot["strategy_id"]: snapshot["overrides"]},
                    current=fresh,
                    cache_key=f"paper-execution-intraday:{snapshot['strategy_id']}:{quote_stamp}",
                )
                history = context.history
                if history is not None and not history.is_empty():
                    if "date" not in history.columns:
                        raise ValueError("策略历史缺少交易日期")
                    history = pl.concat(
                        [history.filter(pl.col("date") < now.date()), fresh],
                        how="diagonal_relaxed",
                    )
                else:
                    history = fresh
                context = type(context)(
                    asset_type=context.asset_type,
                    timeframe=context.timeframe,
                    as_of=now.date(),
                    current=fresh,
                    history=history,
                    daily_history=context.daily_history,
                    market=context.market,
                    cache_key=context.cache_key,
                    data_generation=context.data_generation,
                )
                result = self.engine.run(
                    snapshot["strategy_id"], context, pool=snapshot["symbols"],
                    params=snapshot["params"], overrides=snapshot["overrides"],
                )
                results[key] = (result, context.current, None, None)
        result, current, last_minute, fresh_minute_symbols = results[key]
        if not result or current is None or current.is_empty():
            state.update(status="waiting", message="当前快照未产生可评估结果")
            return
        if "quote_ts" not in current.columns or "raw_close" not in current.columns:
            raise ValueError("策略结果缺少新鲜报价时间或不复权价格")
        fresh_minute_bar_symbols = fresh_minute_symbols or set()
        fresh_minute_result_symbols: set[str] | None = None
        max_hold_days = snapshot["overrides"].get("max_hold_days")
        with paper.PAPER_LOCK:
            _, initial_positions, _ = self._check_account(state)
        hold_days = self._holding_days(initial_positions, today_text, observed_today=True) if max_hold_days else {}
        with paper.PAPER_LOCK:
            acc, positions, orders = self._check_account(state)
            decision_time = fixed_now or cn_now()
            if decision_time.date() != now.date() or not in_continuous_session(decision_time):
                state.update(status="waiting", message="等待下一个连续竞价时段")
                return
            decision_ms = decision_time.timestamp() * 1000
            prices = dict(
                fresh.filter(pl.col("quote_ts").is_between(decision_ms - 90_000, decision_ms))
                .select("symbol", "raw_close").iter_rows()
            )
            if not prices:
                state.update(status="waiting", message="本轮评估期间报价已过期，等待新鲜行情")
                return
            if last_minute is not None and not 0 <= (
                decision_time.replace(tzinfo=None) - last_minute
            ).total_seconds() <= 90:
                state.update(status="waiting", message="本轮评估期间分钟K已过期，等待新鲜行情")
                return
            held = {symbol for symbol, pos in positions.items() if pos["qty"] > 0}
            pending_buys = {
                order["symbol"] for order in orders
                if order["status"] == "pending" and order["side"] == "buy"
            }
            pending_sells = {
                order["symbol"] for order in orders
                if order["status"] == "pending" and order["side"] == "sell"
            }
            minute_row_by_symbol = {
                str(row.get("symbol")): row for row in result.rows
                if row.get("symbol") is not None
            }
            if minute_strategy:
                fresh_minute_result_symbols = set()
                for symbol, row in minute_row_by_symbol.items():
                    stamp = row.get("last_datetime")
                    if not isinstance(stamp, datetime):
                        raise ValueError("分钟策略结果缺少 last_datetime，已停止执行")
                    if stamp.tzinfo is not None:
                        stamp = stamp.astimezone(CN_TZ).replace(tzinfo=None)
                    age_ms = (decision_time.replace(tzinfo=None) - stamp).total_seconds() * 1000
                    if 0 <= age_ms <= 90_000 and symbol in fresh_minute_bar_symbols:
                        fresh_minute_result_symbols.add(symbol)
            exit_hits = {row["symbol"] for row in result.exit_signal_hits}
            if minute_strategy:
                exit_hits &= fresh_minute_bar_symbols
            exit_signals = {
                str(row["symbol"]): list(row.get("signals") or [])
                for row in result.exit_signal_hits
            }
            for symbol in held & prices.keys():
                reason = "signal" if symbol in exit_hits else None
                if reason is None and max_hold_days and hold_days.get(symbol, 0) >= max_hold_days:
                    reason = "max_hold"
                if reason is not None:
                    state["exits"].setdefault(
                        symbol, {
                            "reason": reason, "bar": str(quote_stamp), "price": prices[symbol],
                            "signals": exit_signals.get(symbol, []),
                            "detail": exit_detail(
                                decision_time.isoformat(), prices[symbol], positions[symbol],
                                rule=_holding_limit_detail(hold_days[symbol], max_hold_days)
                                if reason == "max_hold" else None,
                            ),
                        }
                    )
            exits = exit_hits | set(state["exits"])
            if state["exits"]:
                self._save(state)
            self._sell_intents(
                state, positions, orders, prices,
                attempt_day=now.date().isoformat(), market=True,
            )
            if held - prices.keys():
                paper.evaluate_intraday(
                    self.data_dir, prices, account_id=state["account"],
                    fresh_strategy_snapshot=prices,
                )
                state.update(status="waiting", message="部分持仓行情过期，暂缓开新仓")
                return
            blocked = held | pending_buys | pending_sells | exits | {
                order["symbol"] for order in orders
                if order["side"] == "sell" and str(order.get("created_at", "")).startswith(today_text)
            }
            candidates = []
            row_symbols = fresh_minute_result_symbols if minute_strategy else {
                row["symbol"] for row in result.rows
            }
            for row in result.entry_signal_hits:
                symbol = row["symbol"]
                if symbol not in row_symbols or symbol in blocked or symbol not in prices:
                    continue
                score = result.scores.get(symbol)
                if snapshot["overrides"].get("score_min") is not None or snapshot["overrides"].get("score_max") is not None:
                    if score is None or not math.isfinite(score):
                        continue
                    if snapshot["overrides"].get("score_min") is not None and score < snapshot["overrides"]["score_min"]:
                        continue
                    if snapshot["overrides"].get("score_max") is not None and score > snapshot["overrides"]["score_max"]:
                        continue
                candidates.append(symbol)
            scores = result.scores
            sizing_scores = getattr(result, "sizing_scores", None)
            if sizing_scores is None:
                sizing_scores = scores
            mode = snapshot.get("sizing_mode")
            skipped_scores = 0
            if mode and mode != "fixed":
                candidates.sort(key=lambda s: sizing_scores.get(s, -1.0), reverse=True)
                if snapshot["sizing_config"]["missing_score"] == "skip":
                    skipped_scores = sum(score_value(sizing_scores.get(s)) is None for s in candidates)
                    candidates = [s for s in candidates if score_value(sizing_scores.get(s)) is not None]
            else:
                candidates.sort(key=lambda symbol: scores.get(symbol, 0.0), reverse=True)
            if snapshot["cooldown_days"] > 0:
                cooldown_orders = [
                    order for order in orders
                    if order["side"] == "buy" and str(order.get("source", "")).startswith(PREFIX)
                ]
                candidates = [symbol for symbol in candidates if not any(
                    order["symbol"] == symbol
                    and self._cooldown_active(order.get("created_at"), now.date(), snapshot["cooldown_days"])
                    for order in cooldown_orders
                )]
            candidate_count = len(candidates)
            slots = max(0, int(snapshot["max_positions"]) - len(held | pending_buys))
            candidates = candidates[:slots]
            market_value = sum(positions[s]["qty"] * prices[s] for s in held if s in prices)
            equity = float(acc["cash"]) + market_value
            reserved = sum(self._reserved(order, acc) for order in orders if order["status"] == "pending" and order["side"] == "buy")
            available = max(0.0, float(acc["cash"]) - reserved)
            capacity = max(0.0, equity * snapshot["max_exposure_pct"] - market_value - reserved)
            target = equity * snapshot["entry_pct_equity"] / 100.0
            plans = None
            if mode:
                stop = snapshot["overrides"].get("stop_loss") or snapshot["overrides"].get("trailing_stop")
                market = market_multiplier(current, now.date(), self.quotes.status(), intraday=True) if mode == "risk_adjusted" else None
                plans = allocation_plan(snapshot, [(s, sizing_scores.get(s)) for s in candidates], equity=equity,
                                        available=available, capacity=capacity, base_pct=snapshot["entry_pct_equity"] / 100,
                                        stop_distances={s: abs(stop) for s in candidates} if stop else None, market_multiplier=market)
            entry_signals = {
                str(row["symbol"]): list(row.get("signals") or [])
                for row in result.entry_signal_hits
            }
            skipped_budget = 0
            for symbol in candidates:
                plan = plans[symbol] if plans is not None else None
                budget = min(plan["budget"] if plan is not None else target, available, capacity)
                price = prices[symbol]
                qty = paper.qty_from_amount(
                    max(0.0, budget - paper.MIN_COMMISSION)
                    / (1 + acc["commission_pct"] + acc["slippage_bps"] / 10000), price,
                )
                if qty <= 0:
                    skipped_budget += 1
                    continue
                order = self._submit(
                    state, orders, symbol, "buy", "signal", quote_stamp, price,
                    qty=qty, order_type="market", signals=entry_signals.get(symbol),
                    trade_detail=(plan["detail"] + f" · 计划买入 {qty} 股，参考市值 {qty * price / equity:.2%}") if plan and equity > 0 else None,
                )
                if order:
                    cost = self._reserved(order, acc)
                    available -= cost
                    capacity -= cost
            paper.evaluate_intraday(
                self.data_dir,
                prices,
                account_id=state["account"],
                fresh_strategy_snapshot=prices,
            )
            message = f"已按新鲜行情评估，{candidate_count} 只候选符合入场条件"
            if skipped_scores:
                message += f"；{skipped_scores} 只缺少有效评分"
            if skipped_budget and mode:
                message += f"；{skipped_budget} 只仓位预算不足或保护位缺失"
            state.update(status="running", message=message)

    @staticmethod
    def _cooldown_active(created_at: str | None, today: date, cooldown_days: int) -> bool:
        if not created_at:
            return False
        try:
            created = date.fromisoformat(str(created_at)[:10])
        except ValueError:
            return False
        age_days = (today - created).days
        return 0 <= age_days < cooldown_days

    @staticmethod
    def _reserved(order: dict, acc: dict) -> float:
        price = _price(order.get("ref_price"))
        if price is None:
            raise ValueError("待成交买单缺少参考价，不能可靠计算资金占用")
        return order["qty"] * price * (1 + acc["slippage_bps"] / 10000) + paper.buy_fee(
            order["qty"], price, acc["commission_pct"]
        )

    def _holding_days(self, positions: dict, day: str, *, observed_today: bool = False) -> dict[str, int]:
        # 批量读取，不持账务锁；按每只股票实际交易日计数，周末不以自然日代替。
        starts = {
            s: min(lot["date"] for lot in p["lots"] if lot["qty"] > 0)
            for s, p in positions.items()
            if p["qty"] > 0
        }
        starts = {symbol: start for symbol, start in starts.items() if start < day}
        if not starts:
            return {}
        frame = self.screener.repo.get_daily_batch(
            list(starts),
            datetime.fromisoformat(min(starts.values())).date(),
            datetime.fromisoformat(day).date(),
            columns=["date", "symbol"],
        )
        if frame.is_empty():
            raise ValueError("缺少持仓交易日数据，无法检查最大持有天数")
        result = {}
        for symbol, start in starts.items():
            days = frame.filter(frame["symbol"] == symbol)["date"].unique().to_list()
            if not days:
                raise ValueError("缺少持仓交易日数据，无法检查最大持有天数")
            dates = {d.isoformat() for d in days}
            if observed_today:
                dates.add(day)
            result[symbol] = sum(start < d <= day for d in dates)
        return result

    def _sell_intents(
        self,
        state: dict,
        positions: dict,
        orders: list,
        prices: dict,
        *,
        attempt_day: str,
        market=False,
    ) -> None:
        for symbol, intent in list(state["exits"].items()):
            if positions.get(symbol, {}).get("qty", 0) <= 0:
                del state["exits"][symbol]
                continue
            price = _price(prices.get(symbol))
            if price is None:
                continue
            capacity = paper.sell_capacity(self.data_dir, symbol, state["account"])
            qty = (
                int(max(0, capacity[0] - capacity[1]) // paper.LOT_SIZE) * paper.LOT_SIZE
                if capacity
                else 0
            )
            if qty:
                bar = str(intent.get("bar") or "")
                trigger_at = paper._iso_beijing(int(bar)) if bar.isdigit() else bar
                self._submit(
                    state,
                    orders,
                    symbol,
                    "sell",
                    intent["reason"],
                    attempt_day,
                    price,
                    qty=qty,
                    order_type="market" if market else "next_open",
                    signals=intent.get("signals"),
                    trade_detail=intent.get("detail") or exit_detail(trigger_at, intent.get("price")),
                )

    def _risk_tick(self, state: dict, fixed_now: datetime | None) -> None:
        if not self.quotes or not in_continuous_session(fixed_now or cn_now()):
            return
        risk = state["snapshot"]["overrides"]
        if not state["exits"] and not any(
            risk.get(k) is not None
            for k in ("stop_loss", "take_profit", "trailing_stop", "trailing_take_profit_activate")
        ):
            return
        status = self.quotes.status()
        age = status.get("quote_age_ms")
        if age is None or not 0 <= age <= 90_000:
            state["risk_message"] = "实时快照过期，保护性风控等待新鲜行情"
            return
        frame, day = self.quotes.get_enriched_today()
        now = fixed_now or cn_now()
        if not in_continuous_session(now):
            return
        if day != now.date() or frame.is_empty() or "raw_close" not in frame.columns:
            return
        if "quote_ts" not in frame.columns:
            state["risk_message"] = "实时快照缺少时间戳，保护性风控等待可确认行情"
            return
        stamp = now.timestamp() * 1000
        prices = {
            r["symbol"]: r["raw_close"]
            for r in frame.select("symbol", "raw_close", "quote_ts").to_dicts()
            if isinstance(r["quote_ts"], (int, float)) and 0 <= stamp - r["quote_ts"] <= 90_000
        }
        with paper.PAPER_LOCK:
            _, positions, orders = self._check_account(state)
            state["risk_message"] = (
                "实时风控运行中"
                if all(s in prices for s, p in positions.items() if p["qty"] > 0)
                else "部分持仓行情过期，等待新鲜快照"
            )
            fills = paper.load_fills(self.data_dir, state["account"])
            for symbol, pos in positions.items():
                if pos["qty"] <= 0:
                    state["risk"].pop(symbol, None)
                    continue
                price = _price(prices.get(symbol))
                if price is None:
                    continue
                buys = [
                    (i, f)
                    for i, f in enumerate(fills)
                    if f.get("symbol") == symbol
                    and f.get("side") == "buy"
                    and f.get("kind", "fill") == "fill"
                ]
                if not buys:
                    raise ValueError("持仓缺少入场成交，无法计算风控基准")
                buy_index, buy = buys[-1]
                entry = float(buy["price"])
                factor = math.prod(
                    float(f["factor"])
                    for f in fills[buy_index + 1 :]
                    if f.get("symbol") == symbol and f.get("kind") == "corp_action"
                )
                entry /= factor
                previous = state["risk"].get(symbol, {})
                same = previous.get("entry_order") == buy["order_id"]
                peak = (
                    previous.get("peak", entry) * previous.get("factor", factor) / factor
                    if same
                    else entry
                )
                peak = max(peak, price)
                state["risk"][symbol] = {
                    "entry_order": buy["order_id"],
                    "peak": peak,
                    "factor": factor,
                }
                # T+1 与回测一样：入场日不触发保护性卖出，但记录后续观测峰值。
                if buy["date"] >= day.isoformat():
                    continue
                trigger = _risk_trigger(risk, entry, peak, price)
                if trigger:
                    reason, threshold = trigger
                    operator = "≥" if reason == "take_profit" else "≤"
                    rule = f"触发价 {operator} 风控线 {price_text(threshold)} 元，风控基准 {price_text(entry)} 元"
                    if reason != "trailing_take_profit":
                        rule += f"，设定阈值 {abs(risk[reason]):.2%}"
                    else:
                        rule += (
                            f"，启动涨幅 {risk['trailing_take_profit_activate']:.2%}"
                            f"，设定回撤 {risk['trailing_take_profit_drawdown']:.2%}"
                        )
                    if reason in ("trailing_stop", "trailing_take_profit"):
                        rule += f"，观测峰值 {price_text(peak)} 元，较峰值回撤 {max(0.0, 1 - price / peak):.2%}"
                    else:
                        rule += f"，较风控基准 {price / entry - 1:+.2%}"
                    state["exits"].setdefault(
                        symbol, {
                            "reason": reason, "bar": day.isoformat(), "price": price,
                            "detail": exit_detail(now.isoformat(), price, pos, rule=rule),
                        }
                    )
            self._save(state)
            self._sell_intents(
                state, positions, orders, prices, attempt_day=day.isoformat(), market=True
            )


def _price(value) -> float | None:
    if isinstance(value, (int, float)) and math.isfinite(value) and value > 0:
        return float(value)
    return None


def risk_reason(risk: dict, entry: float, peak: float, price: float) -> str | None:
    trigger = _risk_trigger(risk, entry, peak, price)
    return trigger[0] if trigger else None


def _holding_limit_detail(held_days: int, available_days: int) -> str:
    return f"已持有 {held_days} 个交易日，达到 {available_days} 个交易日上限"


def _risk_trigger(risk: dict, entry: float, peak: float, price: float) -> tuple[str, float] | None:
    """实时观测点的风控阈值；不假定已知两次快照之间的高低点顺序。"""
    lines = []
    if risk.get("stop_loss") is not None:
        lines.append((entry * (1 - abs(risk["stop_loss"])), "stop_loss"))
    if risk.get("trailing_stop") is not None:
        lines.append((peak * (1 - abs(risk["trailing_stop"])), "trailing_stop"))
    activate = risk.get("trailing_take_profit_activate")
    drawdown = risk.get("trailing_take_profit_drawdown")
    if activate is not None and drawdown is not None and peak / entry - 1 >= activate:
        lines.append((peak * (1 - drawdown), "trailing_take_profit"))
    if lines:
        threshold, reason = max(lines, key=lambda v: v[0])
        if price <= threshold:
            return reason, threshold
    if risk.get("take_profit") is not None:
        threshold = entry * (1 + abs(risk["take_profit"]))
        if price >= threshold:
            return "take_profit", threshold
    return None
