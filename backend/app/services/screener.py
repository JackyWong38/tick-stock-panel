"""Screener 服务(§6.3)。

性能优化:
  - enriched parquet 仅存 14 列基础数据, 指标和信号即时计算
  - preset 策略: 从内存缓存或即时计算获取完整指标, ~10-50ms
  - custom SQL: DuckDB (用户传 SQL WHERE 字符串), ~10-50ms
"""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

import polars as pl

from app.parquet import parquet_glob, scan_enriched_parquet
from app.services.shared_work import SharedWork, WorkBusyError
from app.tickflow.repository import KlineRepository

logger = logging.getLogger(__name__)

# 常用指标 (MA5/10/20、BOLL(20)、量比等) 的近似最小暖机窗口。
# 用于没有精确回看需求的场景 (自定义 SQL 筛选、盘后管道) 的数据充足性提示 (#303);
# 策略运行用 engine.required_history_bars 的精确值。
MIN_INDICATOR_WARMUP_DAYS = 30


def enriched_history_days(data_dir, asset_type: str = "stock", as_of: date | None = None) -> int:
    """本地 enriched 在 as_of 及之前覆盖的交易日数 (#303)。

    按 date=* 分区目录名计数 (目录列举 O(天数)), 不读 parquet 内容 —
    只做数据充足性提示, 不进入指标计算路径。
    """
    from app.tickflow.repository import enriched_dirname

    root = Path(data_dir) / enriched_dirname(asset_type)
    if not root.exists():
        return 0
    days = [d.name[5:] for d in root.glob("date=*") if d.is_dir() and len(d.name) > 5]
    if as_of is not None:
        as_of_s = as_of.isoformat()
        days = [d for d in days if d <= as_of_s]
    return len(days)


# ── 进程级历史窗口共享 (避免重复扫描 parquet + 计算指标) ──
_HISTORY_CACHE_TTL = 120.0  # 秒
_HISTORY_CACHE_MAX_ENTRIES = 10
_HISTORY_CACHE_MAX_BYTES = 256 * 1024**2
_HISTORY_CACHE_RETRIES = 3
_history_epoch_lock = threading.Lock()
_history_epochs = {asset_type: 0 for asset_type in ("stock", "etf", "index")}
_other_history_epoch = 0


def _history_frame_size(frame: pl.DataFrame) -> int:
    if frame.is_empty() or "date" not in frame.columns:
        return _HISTORY_CACHE_MAX_BYTES + 1
    try:
        return int(frame.estimated_size())
    except Exception:  # noqa: BLE001
        return _HISTORY_CACHE_MAX_BYTES + 1


def _new_history_work() -> SharedWork:
    return SharedWork(
        "screener.custom",
        max_pending=64,
        max_entries=_HISTORY_CACHE_MAX_ENTRIES,
        max_bytes=_HISTORY_CACHE_MAX_BYTES,
        size_of=_history_frame_size,
        wait_timeout_s=60,
    )


_history_work = {asset_type: _new_history_work() for asset_type in ("stock", "etf", "index")}
# Unknown asset types preserve exact-key coalescing, but never retain a result.
_other_history_work = SharedWork(
    "screener.custom", max_pending=64, max_entries=0, max_bytes=0,
    size_of=lambda _frame: 1, wait_timeout_s=60,
)


class _HistoryCacheInvalidatedError(RuntimeError):
    """The source generation or cache epoch changed while a window was loading."""


def _history_generation(repo, asset_type: str, target_date: date) -> tuple[str | None, object | None]:
    snapshot_getter = getattr(repo, "get_enriched_generation_snapshot", None)
    if callable(snapshot_getter):
        snapshot = snapshot_getter(asset_type)
        through = getattr(snapshot, "through", None)
        if callable(through):
            return through(target_date), snapshot
        generation = getattr(snapshot, "generation", None)
        return generation, snapshot
    generation_getter = getattr(repo, "get_matrix_data_generation", None)
    if callable(generation_getter):
        return generation_getter(asset_type), None
    return None, None


def _history_epoch(asset_type: str) -> int:
    with _history_epoch_lock:
        return _history_epochs.get(asset_type, _other_history_epoch)


def _history_context_is_current(
    repo, asset_type: str, target_date: date, generation: str | None, epoch: int,
) -> bool:
    if _history_epoch(asset_type) != epoch:
        return False
    current, _ = _history_generation(repo, asset_type, target_date)
    return current == generation


def _history_repo_key(repo) -> str:
    data_dir = getattr(getattr(repo, "store", None), "data_dir", None)
    return str(Path(data_dir).resolve()) if data_dir is not None else f"repo:{id(repo)}"


def _repo_history_cache_matches(repo, target_date: date, generation: str | None, snapshot) -> bool:
    """Use KlineRepository's warm window only when its retained generation is current."""
    cached_frame = getattr(repo, "_enriched_history_cache", None)
    cached_snapshot = getattr(repo, "_enriched_history_snapshot", None)
    if (cached_snapshot is not None and len(cached_snapshot) == 2
            and cached_snapshot[0] is cached_frame):
        through = getattr(cached_snapshot[1], "through", None)
        if callable(through):
            return through(target_date) == generation
    cached_generation = getattr(repo, "_enriched_history_generation", None)
    if cached_generation is not None and snapshot is not None:
        # Older warm-cache snapshots have no range metadata; invalidate conservatively.
        return cached_generation == getattr(snapshot, "generation", None)
    # Lightweight repos and tests may provide an unversioned warm frame. The caller
    # still brackets the read with the current generation and cache epoch checks.
    return True

# load_prior_consecutive 最多回看多少个已存在的日分区 (缺列时继续往前找的上限)
_PRIOR_PARTITION_SCAN = 10


def _join_instruments(df: pl.DataFrame, instruments: pl.DataFrame) -> pl.DataFrame:
    if instruments.is_empty():
        return df
    if "name" not in df.columns:
        columns = [c for c in ["symbol", "name", "total_shares", "float_shares"] if c in instruments.columns]
        return df.join(instruments.select(columns), on="symbol", how="left")
    if "name" not in instruments.columns:
        return df
    missing = pl.col("name").is_null() | (pl.col("name").cast(pl.Utf8).str.strip_chars() == "")
    if not df.select(missing.any()).item():
        return df
    # 实时/历史缓存可能已有 name 列却只有部分名称，按行补齐且保持缓存本身不变。
    return (
        df.join(
            instruments.select("symbol", pl.col("name").alias("_instrument_name")),
            on="symbol", how="left", maintain_order="left",
        )
        .with_columns(
            pl.when(missing).then(
                pl.col("_instrument_name").cast(pl.Utf8).str.strip_chars().replace("", None)
            ).otherwise(pl.col("name")).alias("name")
        )
        .drop("_instrument_name")
    )


@dataclass
class ScreenerResult:
    as_of: date
    strategy: str | None
    rows: list[dict] = field(default_factory=list)
    total: int = 0
    elapsed_ms: float = 0.0


class ScreenerService:
    def __init__(self, repo: KlineRepository, asset_type: str = "stock") -> None:
        self.repo = repo
        self.asset_type = asset_type
        from app.tickflow.repository import enriched_dirname
        self._enriched_dirname = enriched_dirname(asset_type)

    @staticmethod
    def clear_history_cache(asset_type: str | None = None) -> None:
        """清空进程级历史窗口缓存并使对应的在途计算失效。

        清除数据后调用, 避免内存里的旧历史窗口残留导致策略/看板仍命中旧数据。
        """
        global _other_history_epoch
        if asset_type is None:
            with _history_epoch_lock:
                for key in _history_epochs:
                    _history_epochs[key] += 1
                _other_history_epoch += 1
            for work in _history_work.values():
                work.clear()
            _other_history_work.clear()
            return
        with _history_epoch_lock:
            if asset_type in _history_epochs:
                _history_epochs[asset_type] += 1
            else:
                _other_history_epoch += 1
        _history_work.get(asset_type, _other_history_work).clear()

    def _assert_integrity(self, end: date, *, enriched_only=False) -> None:
        from app.services.daily_health import assert_usable

        root = getattr(getattr(self.repo, "store", None), "data_dir", None)
        if root is not None:
            assert_usable(root, self.asset_type, end=end, enriched_only=enriched_only)

    def _load_enriched_for_date(self, target_date: date) -> pl.DataFrame:
        """从 enriched parquet 读取指定日期的基础数据并即时计算完整指标+信号。

        enriched parquet 仅存 14 列。读取后需要即时计算 ma/ema/macd/kdj/rsi/boll/momentum/signal 等列。
        对于最新日, 优先使用内存缓存 (已包含完整指标)。
        """
        self._assert_integrity(target_date, enriched_only=True)
        # 优先使用 repo 最新日缓存
        cache, cache_date = self.repo.get_enriched_latest_asset(self.asset_type)
        if cache is not None and not cache.is_empty() and cache_date == target_date:
            return _join_instruments(cache, self.repo.get_instruments_asset(self.asset_type))

        # 尝试从 repo 级预计算历史缓存中提取目标日期 (仅 stock: 该缓存为股票专用)
        if self.asset_type == "stock":
            cached_hist = self.repo.get_enriched_history(target_date, 1)
            if cached_hist is not None and not cached_hist.is_empty() and "date" in cached_hist.columns:
                df = cached_hist.filter(pl.col("date") == target_date)
                if not df.is_empty():
                    logger.debug("_load_enriched_for_date: repo history cache for %s", target_date)
                    return _join_instruments(df, self.repo.get_instruments_asset(self.asset_type))

        # 历史日期: 从 parquet 读取 14 列, 即时计算指标 (慢路径)
        enriched_dir = self.repo.store.data_dir / self._enriched_dirname
        ds = target_date.isoformat()
        target_parquet = enriched_dir / f"date={ds}" / "part.parquet"

        if not target_parquet.exists():
            return pl.DataFrame()

        try:
            df = pl.read_parquet(target_parquet, glob=False)
        except Exception as e:  # noqa: BLE001
            logger.warning("load_enriched_for_date failed: %s", e)
            return pl.DataFrame()

        if df.is_empty():
            return df

        # 即时计算指标: 需要加载历史窗口作 warmup
        df_full = self._compute_enriched_full(df, target_date)
        return df_full

    def load_prior_consecutive(self, as_of: date, consec_col: str) -> pl.DataFrame:
        """窄读: 仅取前一交易日的 [symbol, consec_col] 两列 (谓词下推到单日 parquet)。

        consecutive_limit_ups / consecutive_limit_downs 是 enriched 的存储列,
        可直接从 parquet 读取, 无需 _load_enriched_for_date 的全量指标重算
        (历史日期该慢路径最坏会触发 9 次全市场 compute_enriched_full)。

        由近到远取 as_of 之前已存在的日分区 (即前一交易日), 读取其
        symbol + consec_col。存储列的值与重算值逐位一致 (连板计数为 run-length,
        150 天 warmup 完全覆盖 A 股最长连板, 二者相等)。

        返回列: symbol, prev_consec。找不到前一交易日时返回空 DataFrame。
        """
        enriched_dir = self.repo.store.data_dir / self._enriched_dirname
        for candidate in self._prior_partition_dates(as_of, _PRIOR_PARTITION_SCAN):
            target_parquet = enriched_dir / f"date={candidate.isoformat()}" / "part.parquet"
            if not target_parquet.exists():
                continue
            try:
                lf = pl.scan_parquet(target_parquet, glob=False)
                cols = lf.collect_schema().names()
            except Exception as e:  # noqa: BLE001
                logger.warning("load_prior_consecutive scan failed for %s: %s", candidate, e)
                return pl.DataFrame()
            # 存储列理论上必含 consec_col; 若该分区缺列则继续向前找 (与旧循环一致)
            if "symbol" not in cols or consec_col not in cols:
                continue
            try:
                return lf.select(
                    "symbol",
                    pl.col(consec_col).alias("prev_consec"),
                ).collect()
            except Exception as e:  # noqa: BLE001
                logger.warning("load_prior_consecutive read failed for %s: %s", candidate, e)
                return pl.DataFrame()
        return pl.DataFrame()

    def _prior_partition_dates(self, as_of: date, limit: int) -> list[date]:
        """enriched 目录里早于 as_of 的分区日期, 由近到远最多 limit 个。

        枚举分区目录而不是按自然日回看固定天数: 春节长假连着调休周末,
        相邻两个交易日能隔 10~11 个自然日 (如 2024-02-08 → 2024-02-19),
        固定窗口会整段落空。与 auction_benchmark._prev_trading_day
        「本地日K分区日期 = 已知交易日集合」同口径。
        """
        enriched_dir = self.repo.store.data_dir / self._enriched_dirname
        days: list[date] = []
        try:
            entries = list(enriched_dir.iterdir())
        except OSError:
            return []
        for part in entries:
            if not part.name.startswith("date="):
                continue
            try:
                day = date.fromisoformat(part.name[5:])
            except ValueError:
                continue
            if day < as_of:
                days.append(day)
        days.sort(reverse=True)
        return days[:limit]

    def _compute_enriched_full(self, df_target: pl.DataFrame, target_date: date) -> pl.DataFrame:
        """从 14 列基础数据即时计算完整 enriched (含全部指标和信号)。

        读取历史数据作为指标计算的 warmup, 计算完成后只返回目标日期的行。
        """
        from app.indicators.pipeline import (
            compute_indicators,
            compute_limit_signals,
            compute_signals,
        )

        # 加载 warmup 历史 (目标日期前 ~120 天)
        enriched_dir = self.repo.store.data_dir / self._enriched_dirname
        start = target_date - timedelta(days=150)
        # turnover_rate 是 enriched 存储列, 必须随行透传: 否则即时计算后该列
        # 丢失, 自定义 SQL 用它做条件会 Binder Error 被吞成空结果 (#187)
        read_cols = ["symbol", "date", "open", "high", "low", "close", "volume",
                     "amount", "raw_close", "raw_high", "raw_low", "turnover_rate"]

        try:
            lf = (
                scan_enriched_parquet(parquet_glob(enriched_dir))
                .filter(
                    (pl.col("date") >= start)
                    & (pl.col("date") <= target_date)
                )
                .sort(["symbol", "date"])
            )
            available = [c for c in read_cols if c in lf.schema]
            df_hist = lf.select(available).collect()
        except Exception as e:  # noqa: BLE001
            logger.warning("warmup history load failed: %s", e)
            df_hist = df_target

        if df_hist.is_empty():
            df_hist = df_target

        # 计算指标
        df_full = compute_indicators(df_hist)
        df_full = compute_signals(df_full)

        # 计算涨跌停信号 (需要 instruments; 涨停为股票专有, ETF 跳过)
        instruments = self.repo.get_instruments_asset(self.asset_type)
        if self.asset_type == "stock" and instruments is not None and not instruments.is_empty():
            df_full = compute_limit_signals(
                df_full,
                instruments,
                historical_shares=self.repo.get_historical_shares(),
                keep_stored_turnover=True,
            )

        # 只保留目标日期
        df_result = df_full.filter(pl.col("date") == target_date)

        return _join_instruments(df_result, instruments)

    def _load_enriched_history(self, target_date: date, lookback_days: int) -> pl.DataFrame:
        """读取目标日期之前的基础行情数据, 供历史窗口策略使用。

        保留 repo 的预计算窗口语义; 相同冷窗口由 SharedWork 合并, 并按
        repo、市场、日期、数据世代和 lookback 独立缓存。
        """
        for _ in range(_HISTORY_CACHE_RETRIES):
            self._assert_integrity(target_date, enriched_only=True)
            generation, snapshot = _history_generation(self.repo, self.asset_type, target_date)
            epoch = _history_epoch(self.asset_type)
            cache_key = (
                _history_repo_key(self.repo), self.asset_type, target_date, generation, lookback_days,
            )

            repo_cache_started = time.perf_counter()
            cached = self._load_repo_history_cache(target_date, lookback_days, generation, snapshot)
            if cached is not None and not cached.is_empty():
                if not _history_context_is_current(
                    self.repo, self.asset_type, target_date, generation, epoch,
                ):
                    continue
                elapsed = (time.perf_counter() - repo_cache_started) * 1000
                logger.info("_load_enriched_history(%s, %d): repo cache hit, %.1fms, %d rows",
                            target_date, lookback_days, elapsed, len(cached))
                return cached

            def compute_window(
                generation=generation, epoch=epoch, target_date=target_date,
                lookback_days=lookback_days,
            ) -> pl.DataFrame:
                frame = self._compute_enriched_history(target_date, lookback_days)
                if not _history_context_is_current(
                    self.repo, self.asset_type, target_date, generation, epoch,
                ):
                    raise _HistoryCacheInvalidatedError
                return frame

            try:
                worker = _history_work.get(self.asset_type, _other_history_work)
                result = worker.run(cache_key, compute_window, ttl_s=_HISTORY_CACHE_TTL)
            except _HistoryCacheInvalidatedError:
                continue
            if _history_context_is_current(
                self.repo, self.asset_type, target_date, generation, epoch,
            ):
                return result
        raise WorkBusyError("历史行情正在更新，请稍后重试")

    def _load_repo_history_cache(
        self, target_date: date, lookback_days: int, generation: str | None, snapshot,
    ) -> pl.DataFrame | None:
        """Keep the original repo warm-cache window semantics, with a generation guard."""
        if self.asset_type != "stock":
            return None
        getter = getattr(self.repo, "get_enriched_history", None)
        if not callable(getter) or not _repo_history_cache_matches(
            self.repo, target_date, generation, snapshot,
        ):
            return None
        cached = getter(target_date, lookback_days)
        if cached is None or cached.is_empty():
            return None

        instruments = self.repo.get_instruments_asset(self.asset_type)
        if instruments is not None and not instruments.is_empty() and "name" not in cached.columns:
            inst_cols = [c for c in ["symbol", "name", "total_shares", "float_shares"]
                         if c in instruments.columns]
            cached = cached.join(instruments.select(inst_cols), on="symbol", how="left")
        return cached

    def _compute_enriched_history(self, target_date: date, lookback_days: int) -> pl.DataFrame:
        """Cold path: scan source partitions, compute indicators, and trim the window."""
        t0 = time.perf_counter()
        logger.warning("_load_enriched_history cache miss, computing indicators (%s, %d)...",
                       target_date, lookback_days)
        from app.indicators.pipeline import (
            compute_indicators,
            compute_limit_signals,
            compute_signals,
        )

        warmup = 60
        start = target_date - timedelta(days=min((lookback_days + warmup) * 2, 180))

        enriched_dir = self.repo.store.data_dir / self._enriched_dirname
        # 同 _compute_enriched_full: turnover_rate 存储列随行透传 (#187)
        read_cols = ["symbol", "date", "open", "high", "low", "close", "volume",
                     "amount", "raw_close", "raw_high", "raw_low", "turnover_rate"]

        try:
            lf = (
                scan_enriched_parquet(parquet_glob(enriched_dir))
                .filter((pl.col("date") >= start) & (pl.col("date") <= target_date))
                .sort(["symbol", "date"])
            )
            available = [c for c in read_cols if c in lf.collect_schema().names()]
            df_hist = lf.select(available).collect()
        except Exception as e:  # noqa: BLE001
            logger.warning("load_enriched_history failed: %s", e)
            return pl.DataFrame()

        if df_hist.is_empty():
            return pl.DataFrame()

        df_full = compute_indicators(df_hist)
        df_full = compute_signals(df_full)

        instruments = self.repo.get_instruments_asset(self.asset_type)
        if self.asset_type == "stock" and instruments is not None and not instruments.is_empty():
            df_full = compute_limit_signals(
                df_full,
                instruments,
                historical_shares=self.repo.get_historical_shares(),
                keep_stored_turnover=True,
            )

        if instruments is not None and not instruments.is_empty():
            inst_cols = [c for c in ["symbol", "name", "total_shares", "float_shares"] if c in instruments.columns]
            if "name" not in df_full.columns:
                df_full = df_full.join(instruments.select(inst_cols), on="symbol", how="left")

        # 按真实交易日裁剪为 lookback 窗口, 保持策略所需的 as-of 语义。
        if "date" in df_full.columns:
            trading_dates = df_full["date"].unique().sort()
            if len(trading_dates) > lookback_days:
                lookback_start = trading_dates[-(lookback_days + 1)]
            else:
                lookback_start = trading_dates[0]
            df_full = df_full.filter(pl.col("date") >= lookback_start)
        df_full = df_full.sort(["symbol", "date"])

        elapsed = (time.perf_counter() - t0) * 1000
        logger.info("_load_enriched_history(%s, %d): computed in %.1fms, %d rows",
                    target_date, lookback_days, elapsed, len(df_full))
        return df_full

    def run(
        self,
        as_of: date,
        conditions: list[str],
        order_by: str | None = None,
        limit: int = 30,
        pool: list[str] | None = None,
    ) -> ScreenerResult:
        """自定义 SQL 条件筛选。

        先通过 Polars 即时计算完整指标, 再用 DuckDB 做 SQL WHERE 过滤。
        kline_enriched DuckDB 视图只有 14 列, 不能直接用于指标过滤。
        """
        self._assert_integrity(as_of)
        t0 = time.perf_counter()

        if not conditions:
            return ScreenerResult(as_of=as_of, strategy=None)

        # 从即时计算获取完整 enriched 数据
        df = self._load_enriched_for_date(as_of)
        if df.is_empty():
            return ScreenerResult(as_of=as_of, strategy=None)

        # Pool 过滤
        if pool:
            df = df.filter(pl.col("symbol").is_in(pool))

        # 用 DuckDB 做 SQL 过滤 (注册临时视图)
        # 用独立的 :memory: 连接 (而非复用 repo 共享连接的 cursor): conditions 是用户
        # 传入的 SQL 片段, 隔离连接下注入至多能碰 read_csv/read_parquet 文件; 若复用共享
        # 连接则会把 app 已注册的真实业务表也暴露给注入, 扩大攻击面。隔离连接创建开销极低。
        # 再关闭 external_access, 让注入的文件读写函数 (read_parquet/COPY 等) 直接报错,
        # 视图数据仍通过 con.register 注入, 不受该开关影响 (#224)。
        con = None
        try:
            import duckdb
            con = duckdb.connect(
                database=":memory:", config={"enable_external_access": False}
            )
            con.register("enriched", df.to_arrow())
            where = " AND ".join(f"({c})" for c in conditions)
            sql = f"SELECT * FROM enriched WHERE {where}"
            if order_by:
                sql += f" ORDER BY {order_by}"
            if limit:
                sql += f" LIMIT {limit}"
            df_result = con.execute(sql).pl()
        except Exception as e:  # noqa: BLE001
            logger.warning("screener SQL query failed: %s", e)
            df_result = pl.DataFrame()
        finally:
            if con is not None:
                try:
                    con.close()
                except Exception:  # noqa: BLE001
                    pass

        rows = df_result.to_dicts() if not df_result.is_empty() else []
        elapsed = (time.perf_counter() - t0) * 1000

        return ScreenerResult(
            as_of=as_of,
            strategy=None,
            rows=rows,
            total=len(rows),
            elapsed_ms=elapsed,
        )

    def build_strategy_context(
        self,
        engine,
        as_of: date,
        strategy_ids: list[str],
        *,
        timeframe: str = "1d",
        params_map: dict[str, dict] | None = None,
        overrides_map: dict[str, dict] | None = None,
        current: pl.DataFrame | None = None,
        market=None,
        cache_key: str | None = None,
        minute_history: pl.DataFrame | None = None,
        leader_minute_loader=None,
    ):
        """按调用方要求装配标准策略数据上下文，不解释策略公式。"""
        from app.strategy import wj_ids
        from app.strategy.book_groups import scan_inputs
        from app.strategy.engine import StrategyDataContext

        self._assert_integrity(as_of)
        if current is None:
            current = self._load_enriched_for_date(as_of)
        if timeframe == "1m":
            from app.strategy import leader_board

            leader_ids = set(strategy_ids).intersection(leader_board.STRATEGY_IDS) if self.asset_type == "stock" else set()
            wj05_requested = self.asset_type == "stock" and wj_ids.WJ05 in strategy_ids
            # 分钟策略数据源是本地当日分钟K分区 (单分区文件直读), 与日线
            # enriched 历史窗口无关, 不走 required_history_bars 日线路径。
            history = minute_history
            if history is None:
                if leader_ids and leader_ids == set(strategy_ids):
                    history = pl.DataFrame()
                elif wj05_requested and set(strategy_ids) <= (leader_ids | {wj_ids.WJ05}):
                    history = self._load_minute_history(as_of, current, exact_date=True)
                else:
                    history = self._load_minute_history(as_of, current)
            # 策略声明 META["daily_history_bars"] 时额外装配日线 enriched 窗口,
            # 供分钟策略叠加日线维度条件 (如 N 日内涨停过)。
            daily_history = None
            notes = {}
            strategy_minute_history = {}
            if engine is not None:
                daily_bars = engine.minute_daily_history_bars(strategy_ids)
                if scan_inputs.SENTIMENT_MINUTE in strategy_ids:
                    daily_bars = max(daily_bars, 23)
                if daily_bars > 0:
                    daily_history = self._load_enriched_history(as_of, daily_bars)
                if leader_ids:
                    minute_options = {"minute_loader": leader_minute_loader} if leader_minute_loader else {}
                    prepared, note = leader_board.prepare_scan(self.repo, daily_history, as_of, **minute_options)
                    strategy_minute_history.update(dict.fromkeys(leader_ids, prepared))
                    notes.update({sid: [note] for sid in leader_ids})
                    enhanced = leader_ids & leader_board.FLOW_STRATEGIES.keys()
                    if enhanced and not prepared.is_empty():
                        from app.strategy.leader_board_flow_inputs import enrich_minutes

                        flow_minutes, flow_note = enrich_minutes(self.repo, prepared, as_of)
                        strategy_minute_history.update(dict.fromkeys(enhanced, flow_minutes))
                        notes.update({sid: [note, flow_note] for sid in enhanced})
                if scan_inputs.SENTIMENT_MINUTE in strategy_ids:
                    history, auction_ready = scan_inputs.attach_auction(self.repo, history, daily_history, as_of)
                    notes[scan_inputs.SENTIMENT_MINUTE] = [
                        "已接入当日竞价终态；竞价过程低点和开盘确认不足时，结果仍是观察候选"
                        if auction_ready else "目标日缺少竞价终态，分钟结果为观察候选"
                    ]
            if wj05_requested:
                wj_minutes = (
                    history.filter(pl.col("datetime").dt.date() == as_of)
                    if "datetime" in history.columns else pl.DataFrame()
                )
                strategy_minute_history[wj_ids.WJ05] = wj_minutes
                if wj_minutes.is_empty():
                    notes[wj_ids.WJ05] = ["WJ05 缺少目标交易日的分钟 K 线"]
            return StrategyDataContext(
                asset_type=self.asset_type,
                timeframe=timeframe,
                as_of=as_of,
                current=current,
                history=history,
                daily_history=daily_history,
                market=None,
                cache_key=cache_key,
                input_warnings=notes,
                strategy_minute_history=strategy_minute_history,
            )
        history_bars = engine.required_history_bars(
            strategy_ids,
            params_map=params_map,
            overrides_map=overrides_map,
        )
        wj_daily_ids = wj_ids.DAILY_IDS.intersection(strategy_ids)
        sentiment_ids = {sid for sid in strategy_ids if sid.startswith("book_sentiment_")} - wj_daily_ids
        if self.asset_type == "stock" and sentiment_ids:
            history_bars = max(history_bars, 22)
        history = None
        if history_bars > 1:
            history = self._load_enriched_history(as_of, history_bars)
        observations, notes = {}, {}
        has_book_matrix_features = False
        from app.strategy.lengong_inputs import STRATEGY_ID as LENGONG_ID, prepare_lengong_observations

        if self.asset_type == "stock" and LENGONG_ID in strategy_ids:
            observations[LENGONG_ID], notes[LENGONG_ID] = prepare_lengong_observations(
                self.repo.store.data_dir, current, as_of,
            )
        if self.asset_type == "stock" and current is not None and not current.is_empty():
            if scan_inputs.PRICE_HOURLY in strategy_ids:
                features = scan_inputs.hourly_features(self.repo, current, as_of)
                history = scan_inputs.join_dated(history, features)
                if features.is_empty():
                    notes[scan_inputs.PRICE_HOURLY] = ["目标日暂无完整 60 分钟 K 线，尚不能确认多周期突破"]
            flow_ids = scan_inputs.ORDER_FLOW_IDS.intersection(strategy_ids)
            if flow_ids:
                flow_observations, flow_notes = scan_inputs.order_flow_observations(
                    self.repo, as_of, current, history, flow_ids,
                )
                observations.update(flow_observations)
                notes.update(flow_notes)
            if sentiment_ids and history is not None:
                features, themes_ready = scan_inputs.daily_sentiment_features(self.repo, current, history, as_of)
                from app.strategy.book_groups.leader_inputs import STRATEGY_ID, close_confirmation_features

                matrix_features = features
                if STRATEGY_ID in sentiment_ids:
                    features, confirmation_notes = close_confirmation_features(self.repo, current, features, as_of)
                    # The matrix stores numeric factors. Keep the actual readiness flag
                    # Boolean in the current frame for the paper execution gate.
                    matrix_features = features.with_columns(
                        pl.col(name).cast(pl.Float32)
                        for name in ("blc_inputs_ready", "blc_limit_up_verified", "blc_seal_ok")
                        if name in features.columns
                    )
                    if confirmation_notes:
                        notes[STRATEGY_ID] = confirmation_notes
                history = scan_inputs.join_dated(history, matrix_features)
                current = scan_inputs.join_dated(current, features)
                has_book_matrix_features = True
                if not themes_ready:
                    for sid in sentiment_ids:
                        notes.setdefault(sid, []).append("目标日题材成分未就绪，题材确认条件保持待核验")
            if wj_daily_ids and history is not None:
                from app.strategy.wj_inputs import attach_daily_wj_features

                current, history, wj_notes = attach_daily_wj_features(self.repo, current, history, as_of, wj_daily_ids)
                notes.update(wj_notes)
                # WJ strategies also depend on separately published market snapshots.
                # A shared matrix identified only by the K-line generation can be stale.
                has_book_matrix_features = True
                market = None
        # enriched 换代号: 供 engine.build_shared_matrix 的矩阵缓存做失效指纹
        # (取不到时 None → 缓存 fail-closed 不启用)
        try:
            data_generation = self.repo.get_matrix_data_generation(self.asset_type)
        except Exception:  # noqa: BLE001
            data_generation = None
        return StrategyDataContext(
            asset_type=self.asset_type,
            timeframe=timeframe,
            as_of=as_of,
            current=current,
            history=history,
            market=market,
            cache_key=cache_key,
            data_generation=None if has_book_matrix_features else data_generation,
            prepared_observations=observations,
            input_warnings=notes,
        )

    def _load_minute_history(
        self, as_of: date, current: pl.DataFrame | None, *, exact_date: bool = False,
    ) -> pl.DataFrame:
        """分钟策略数据源: 优先 as_of 当日分钟分区, 缺失时回退全市场最近分区。

        只按日期直读单个分区文件 (get_minute_by_dates), 与全量 glob 扫描解耦,
        内存只随当日分区大小 (~67万行) 走。标的池限定为 enriched 快照 universe;
        分区与快照的日期差是允许的 (分钟分区可能比 enriched 更新, 行自带时间戳)。
        """
        if self.asset_type != "stock":
            raise ValueError("分钟策略当前仅支持 A 股")
        symbols: list[str] = []
        if current is not None and not current.is_empty():
            symbols = current["symbol"].cast(pl.Utf8).unique().to_list()
        if not symbols:
            return pl.DataFrame()
        df = self.repo.get_minute_by_dates(symbols, [as_of])
        if df.is_empty() and not exact_date:
            fallback = self.repo.latest_minute_date_global()
            if fallback is None:
                raise ValueError(
                    "无分钟K数据 — 请先在 数据→分钟K 完成同步, 或开启盘中增量刷新"
                )
            if fallback != as_of:
                df = self.repo.get_minute_by_dates(symbols, [fallback])
        return df

    def latest_date(self) -> date | None:
        if self.asset_type != "stock":
            _, d = self.repo.get_enriched_latest_asset(self.asset_type)
            return d
        d = self.repo.enriched_latest_date()
        if d:
            return d
        # 回退 DuckDB
        try:
            res = self.repo.execute_one(
                "SELECT max(date) FROM kline_enriched",
            )
            if res and res[0]:
                d = res[0]
                return d if isinstance(d, date) else date.fromisoformat(str(d))
        except Exception:  # noqa: BLE001
            return None
        return None

    def coverage_warnings(self, as_of: date, *, required_bars: int | None = None) -> list[str]:
        """数据充足性提示 (#303): enriched 覆盖不足时返回用户可读警告, 充足返回 []。

        空库首跑只拉到 1 个交易日时, 均线/动量/量比等指标暖机不足, 策略会静默
        全 0 — 这里把"数据不够"显式说出来。required_bars 缺省用通用暖机窗口
        (自定义 SQL 筛选); 策略运行传 engine.required_history_bars 的精确值。
        available 为 0 时 enriched 为空, 上层 latest_date 已 400, 不重复提示。
        """
        available = enriched_history_days(self.repo.store.data_dir, self.asset_type, as_of)
        if available == 0:
            return []
        need = required_bars if required_bars and required_bars > 0 else MIN_INDICATOR_WARMUP_DAYS
        if available >= need:
            return []
        return [
            f"本地数据仅覆盖 {available} 个交易日, 低于本次计算所需约 {need} 天暖机窗口 — "
            "指标可能失真或全部落空 (策略命中 0)。建议先全量回填日K并重算指标 "
            "(数据页「日K批量同步」, 符号需带交易所后缀)"
        ]
