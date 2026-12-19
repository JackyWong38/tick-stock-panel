"""分钟数据缺口体检: 扫描本地 kline_minute 分区, 找出不完整的 (symbol, 交易日)。

背景 (2026-10 用户反馈): 自选/策略列表的分时列「今天能看、昨天不能看、前天又能看」。
根因是本地分钟分区存在残缺 (全量分钟服务中断导致某段分钟未落盘), 而
/api/kline/minute 把「不完整」等同于「无数据」直接丢弃 → 白屏。
本模块只负责**发现**缺口, 不做补齐 (补齐受上游历史窗口限制, 见 api/kline.py)。

判定口径:
- 完整交易日应为 240 根 (09:30~11:30 + 13:00~15:00, 含 09:30 与 15:00)。
- 实盘落盘常见 241 根 (含 09:30 与 15:00 两个边界) 或 238~241 浮动的少量差异,
  因此与 /api/kline/minute 的 is_complete 同口径: >= expected * 0.9 视为完整。
- 当日 (北京今天) 按已开盘分钟数折算 expected, 避免把盘中正常进度误报为缺口。
- 整日成交量/额均为零且本地日线没有成交的记录单独计数, 不把停牌残留当作缺口。
  日线缺失、读失败或成交字段未知时保留原判定, 避免掩盖真实缺失。
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date as _date
from datetime import datetime
from pathlib import Path

import polars as pl

logger = logging.getLogger(__name__)

# 完整交易日标准根数 (与 api/kline.py get_minute 的 expected 基准一致)
FULL_DAY_BARS = 240
# 单次扫描最多返回的缺口行数 (避免全市场缺口清单撑爆响应)
MAX_GAP_ROWS = 2000


@dataclass(frozen=True)
class MinuteGap:
    """一条缺口: 某 symbol 在某交易日只有 actual_bars 根 (期望 expected_bars)。"""

    symbol: str
    trade_date: str
    actual_bars: int
    expected_bars: int
    covered_bars: int
    first_time: str | None
    last_time: str | None

    @property
    def missing_bars(self) -> int:
        return max(0, self.expected_bars - self.covered_bars)

    def to_dict(self) -> dict:
        return {
            "symbol": self.symbol,
            "date": self.trade_date,
            "actual_bars": self.actual_bars,
            "expected_bars": self.expected_bars,
            "covered_bars": self.covered_bars,
            "missing_bars": self.missing_bars,
            "first_time": self.first_time,
            "last_time": self.last_time,
        }


def _expected_bars_for(trade_date: _date, today: _date, now_hm: tuple[int, int]) -> int:
    """某交易日应有的分钟根数。历史日恒为 240; 当日按已交易分钟折算。"""
    if trade_date != today:
        return FULL_DAY_BARS
    h, m = now_hm
    if h < 9 or (h == 9 and m < 30):
        return 0      # 尚未开盘: 不参与判定
    if h < 11 or (h == 11 and m <= 30):
        return (h - 9) * 60 + m - 30
    if h < 13:
        return 120    # 午休
    if h < 15:
        return 120 + (h - 13) * 60 + m
    return FULL_DAY_BARS


def _daily_active_symbols(daily_dir: Path, date_str: str) -> set[str] | None:
    """用同日股票日线核对成交; None 表示无法核对, 不能排除零成交分钟记录。"""
    part = daily_dir / f"date={date_str}" / "part.parquet"
    if not part.exists():
        return None
    try:
        if not {"symbol", "volume", "amount"}.issubset(pl.scan_parquet(part, glob=False).collect_schema()):
            return None
        daily = pl.read_parquet(part, glob=False, columns=["symbol", "volume", "amount"])
        if daily.is_empty():
            return None
        daily = daily.with_columns(pl.col(c).cast(pl.Float64, strict=False) for c in ("volume", "amount"))
        # 非零或未知字段都不能作为「无成交」依据。零成交分钟在正常交易日也会出现,
        # 因而只在标的整日零成交、且日线没有相反证据时排除该标的日。
        return set(daily.filter(
            (pl.col("volume") != 0).fill_null(True) | (pl.col("amount") != 0).fill_null(True)
        )["symbol"].to_list())
    except Exception as e:  # noqa: BLE001
        logger.warning("分钟体检日线核对失败 %s: %s", part, e)
        return None


def _read_minute_activity(part: Path, symbols: list[str] | None) -> pl.DataFrame:
    frame = pl.scan_parquet(part, glob=False, hive_partitioning=False)
    columns = frame.collect_schema().names()
    if symbols is not None:
        frame = frame.filter(pl.col("symbol").is_in(symbols))
    return frame.select("symbol", "datetime", *[c for c in ("volume", "amount") if c in columns]).collect()


def daily_dir_for(minute_dir: Path) -> Path:
    """Return the matching stock or ETF daily partition directory."""
    return minute_dir.parent / ("kline_etf_daily" if minute_dir.name == "kline_etf_minute" else "kline_daily")


def _session_coverage_expr(expected: int) -> pl.Expr:
    """Count contiguous morning and afternoon minutes independently.

    Providers may timestamp bars at either end of a minute. Accept either
    session convention while preventing a missing interval from being hidden
    by the same number of out-of-session or duplicate bars.
    """
    stamp = pl.col("datetime")
    minute = stamp.dt.hour().cast(pl.Int32) * 60 + stamp.dt.minute()

    def covered(start: int, count: int) -> pl.Expr:
        if count <= 0:
            return pl.lit(0, dtype=pl.UInt32)
        return pl.max_horizontal(
            minute.filter(minute.is_between(start + offset, start + offset + count - 1)).n_unique()
            for offset in (0, 1)
        )

    return covered(570, min(expected, 120)) + covered(780, max(0, expected - 120))


def incomplete_minute_groups(
    df: pl.DataFrame, daily_dir: Path, date_str: str, expected: int,
    *, active_symbols: set[str] | None = None,
) -> tuple[pl.DataFrame, int]:
    """用同一口径判定体检、定日修补复查与详情页中的残缺交易日。"""
    inactive_count = 0
    stamp = pl.col("datetime")
    day = _date.fromisoformat(date_str)
    frame = df.filter(
        pl.col("symbol").is_not_null()
        & stamp.is_not_null()
        & (stamp.dt.date() == day)
        & (stamp == stamp.dt.truncate("1m"))
    )
    aggregations = [
        stamp.n_unique().alias("n"),
        stamp.min().alias("first"),
        stamp.max().alias("last"),
        _session_coverage_expr(expected).alias("covered"),
    ]
    activity_columns = [column for column in ("volume", "amount") if column in frame.columns]
    if activity_columns:
        aggregations.append(
            pl.all_horizontal(
                (pl.col(column).cast(pl.Float64, strict=False) == 0).fill_null(False)
                for column in activity_columns
            ).all().alias("zero_activity")
        )
    agg = frame.group_by("symbol").agg(aggregations)
    daily_active = active_symbols
    if daily_active is None and isinstance(daily_dir, (str, Path)) and Path(daily_dir).is_dir():
        daily_active = _daily_active_symbols(daily_dir, date_str)
    if daily_active is not None:
        present = set(agg["symbol"].to_list())
        missing = sorted(daily_active - present)
        if missing:
            empty_rows = pl.DataFrame({
                "symbol": missing,
                "n": [0] * len(missing),
                "first": [None] * len(missing),
                "last": [None] * len(missing),
                "covered": [0] * len(missing),
                "zero_activity": [False] * len(missing),
            }, schema_overrides={"first": pl.Datetime("us"), "last": pl.Datetime("us")})
            agg = pl.concat([agg, empty_rows], how="diagonal_relaxed")
        inactive = (
            agg.filter(pl.col("zero_activity") & ~pl.col("symbol").is_in(list(daily_active)))["symbol"].to_list()
            if "zero_activity" in agg.columns else []
        )
        inactive_count = len(inactive)
        if inactive:
            agg = agg.filter(~pl.col("symbol").is_in(inactive))
    return agg.filter(pl.col("covered") < expected), inactive_count


def count_remaining_gaps(minute_dir: Path, trade_date: _date, symbols: list[str], now: datetime) -> int:
    """复查刚补拉的分区。源返回空或分区里缺少指定标的时仍算未补齐。"""
    part = minute_dir / f"date={trade_date}" / "part.parquet"
    if not part.exists():
        return len(symbols)
    df = _read_minute_activity(part, symbols)
    expected = _expected_bars_for(trade_date, now.date(), (now.hour, now.minute))
    daily_dir = daily_dir_for(minute_dir)
    active_symbols = _daily_active_symbols(daily_dir, trade_date.isoformat())
    if active_symbols is not None:
        active_symbols &= set(symbols)
    bad, _ = incomplete_minute_groups(
        df, daily_dir, trade_date.isoformat(), expected, active_symbols=active_symbols,
    )
    return len((set(symbols) - set(df["symbol"].unique().to_list())) | set(bad["symbol"].to_list()))


def estimate_missing_bars(frame: pl.DataFrame, trade_date: _date, symbols: list[str], now: datetime) -> int:
    """逐标的、逐交易时段估算缺根，兼容分钟源对开盘边界的不同标记。"""
    if trade_date.weekday() >= 5:
        return 0
    expected = _expected_bars_for(trade_date, now.date(), (now.hour, now.minute))
    if frame.is_empty():
        return expected * len(symbols)
    timestamp = pl.col("datetime")
    selected = frame.filter(
        pl.col("symbol").is_in(symbols) & (timestamp.dt.date() == trade_date)
        & (timestamp == timestamp.dt.truncate("1m"))
        & (timestamp <= now.replace(tzinfo=None))
    )
    counts = selected.group_by("symbol").agg(
        _session_coverage_expr(expected).alias("covered"),
    )
    covered = counts["covered"].sum()
    return expected * len(symbols) - int(covered or 0)


def scan_minute_gaps(
    minute_dir: Path,
    *,
    today: _date,
    now_hm: tuple[int, int],
    symbols: list[str] | None = None,
    dates: list[str] | None = None,
    limit: int = MAX_GAP_ROWS,
) -> dict:
    """扫描分钟分区, 返回缺口清单与按日/按股票的汇总。

    symbols / dates 为可选过滤 (前端点某只股票或某一天时收窄); 都不传 = 全量扫描。
    """
    daily_dir = daily_dir_for(minute_dir)
    if not minute_dir.exists() and not daily_dir.exists():
        return {
            "status": "ok", "scanned_dates": 0, "scanned_symbols": 0,
            "complete_dates": [], "gaps": [], "summary_by_date": [], "truncated": False,
            "inactive_symbol_days": 0, "unknown_dates": [], "coverage_status": "unknown",
        }

    date_set = set(dates) if dates else None

    gaps: list[MinuteGap] = []
    scanned_dates = 0
    scanned_symbols: set[str] = set()
    complete_dates: list[str] = []
    unknown_dates: list[str] = []
    inactive_symbol_days = 0
    truncated = False

    partition_dates = {
        part.parent.name.removeprefix("date="): part
        for part in minute_dir.glob("date=*/part.parquet")
    } if minute_dir.exists() else {}
    earliest_minute = min(partition_dates, default=None)
    if daily_dir.exists() and (date_set or earliest_minute):
        for daily in daily_dir.glob("date=*/part.parquet"):
            day = daily.parent.name.removeprefix("date=")
            if (date_set is not None and day in date_set) or (date_set is None and earliest_minute and day >= earliest_minute):
                partition_dates.setdefault(day, minute_dir / daily.parent.name / "part.parquet")
    for date_str, part in sorted(partition_dates.items()):
        if date_set and date_str not in date_set:
            continue
        try:
            trade_date = _date.fromisoformat(date_str)
        except ValueError:
            continue
        expected = _expected_bars_for(trade_date, today, now_hm)
        if expected <= 0:
            continue   # 未开盘的当日分区不判定
        try:
            df = _read_minute_activity(part, symbols or None) if part.exists() else pl.DataFrame(
                schema={"symbol": pl.String, "datetime": pl.Datetime("us"), "volume": pl.Float64, "amount": pl.Float64}
            )
        except Exception as e:  # noqa: BLE001
            logger.warning("分钟分区读取失败 %s: %s", part, e)
            unknown_dates.append(date_str)
            continue
        scanned_dates += 1
        if not df.is_empty():
            scanned_symbols.update(df["symbol"].unique().to_list())

        daily_dir = daily_dir_for(minute_dir)
        active_symbols = _daily_active_symbols(daily_dir, date_str)
        if symbols is not None and active_symbols is not None:
            active_symbols &= set(symbols)
        if active_symbols is not None:
            scanned_symbols.update(active_symbols)
        else:
            unknown_dates.append(date_str)
        bad, inactive = incomplete_minute_groups(
            df, daily_dir, date_str, expected, active_symbols=active_symbols,
        )
        inactive_symbol_days += inactive
        if bad.is_empty():
            if active_symbols is not None and (active_symbols or not inactive):
                complete_dates.append(date_str)
            continue
        for row in bad.sort("n").iter_rows(named=True):
            gaps.append(MinuteGap(
                symbol=row["symbol"],
                trade_date=date_str,
                actual_bars=int(row["n"]),
                expected_bars=expected,
                covered_bars=int(row["covered"]),
                first_time=row["first"].strftime("%H:%M") if row["first"] else None,
                last_time=row["last"].strftime("%H:%M") if row["last"] else None,
            ))
            if len(gaps) >= limit:
                truncated = True
                break
        if truncated:
            break

    # 按日期汇总: 哪天有几只股票残、合计缺多少根
    by_date: dict[str, dict] = {}
    for gap in gaps:
        cell = by_date.setdefault(gap.trade_date, {
            "date": gap.trade_date, "gap_symbols": 0, "missing_bars": 0, "expected_bars": gap.expected_bars,
        })
        cell["gap_symbols"] += 1
        cell["missing_bars"] += gap.missing_bars

    return {
        "status": "ok",
        "scanned_dates": scanned_dates,
        "scanned_symbols": len(scanned_symbols),
        "inactive_symbol_days": inactive_symbol_days,
        "complete_dates": sorted(complete_dates),
        "unknown_dates": sorted(unknown_dates),
        "coverage_status": "partial" if truncated or gaps else "unknown" if unknown_dates or not scanned_dates else "full",
        "gaps": [g.to_dict() for g in gaps],
        "summary_by_date": sorted(by_date.values(), key=lambda c: c["date"]),
        "truncated": truncated,
        "limit": limit,
    }
