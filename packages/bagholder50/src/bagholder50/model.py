"""Frozen four-factor Bagholder 50 signal and theoretical index calculation."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

import numpy as np
import pandas as pd

from .data import DataContractError, DataStore, wide_matrix

BASE_DATE = pd.Timestamp("2016-01-04")
BASE_POINT = 1000.0
TOP_N = 50
MIN_COMPONENTS = 4
MIN_LIST_DAYS = 120
MIN_AMOUNT_20 = 30_000.0  # Tushare daily.amount is thousand RMB.
COMPONENTS = ("price_chase_20", "turn_spike", "toplist_cnt_20", "elg_net_20")
RAW_COMPONENTS = ("rev_20", "limit_touch_20", "turn_spike", "toplist_cnt_20", "elg_net_20")
MONEYFLOW_FIELDS = (
    "buy_sm_amount",
    "sell_sm_amount",
    "buy_md_amount",
    "sell_md_amount",
    "buy_lg_amount",
    "sell_lg_amount",
    "buy_elg_amount",
    "sell_elg_amount",
)
EPS = 1e-6
RISK_NAME_PATTERN = re.compile(r"ST|退", flags=re.IGNORECASE)


@dataclass
class PreparedInputs:
    dates: pd.Index
    codes: pd.Index
    open_adj: pd.DataFrame
    close_adj: pd.DataFrame
    close: pd.DataFrame
    high: pd.DataFrame
    amount: pd.DataFrame
    turnover_rate: pd.DataFrame
    up_limit: pd.DataFrame
    toplist_flag: pd.DataFrame
    mf_elg_net: pd.DataFrame
    mf_total: pd.DataFrame
    universe: pd.DataFrame
    names: dict[str, str]


def _warmup_start(start: str) -> str:
    return (pd.Timestamp(start) - pd.Timedelta(days=220)).strftime("%Y%m%d")


def _load_wide(
    store: DataStore,
    table: str,
    fields: tuple[str, ...],
    start: str,
    end: str,
    dates: pd.Index,
    codes: pd.Index,
) -> dict[str, pd.DataFrame]:
    frame = store.read_table(table, ["ts_code", "trade_date", *fields], start_date=start, end_date=end)
    return {field: wide_matrix(frame, field, dates, codes) for field in fields}


def _st_flag(dates: pd.Index, codes: pd.Index, namechange: pd.DataFrame) -> pd.DataFrame:
    out = np.zeros((len(dates), len(codes)), dtype=bool)
    positions = {str(code): i for i, code in enumerate(codes)}
    date_values = dates.astype(str)
    for row in namechange.itertuples(index=False):
        code = str(row.ts_code)
        name = "" if pd.isna(row.name) else str(row.name).strip()
        if code not in positions or not RISK_NAME_PATTERN.search(name):
            continue
        start = "" if pd.isna(row.start_date) else _normalise_date(row.start_date)
        end = "" if pd.isna(row.end_date) else _normalise_date(row.end_date)
        end = end or "99999999"
        if not start:
            continue
        active = (date_values >= start) & (date_values < end)
        out[active, positions[code]] = True
    return pd.DataFrame(out, index=dates, columns=codes)


def _universe_mask(
    close: pd.DataFrame,
    amount: pd.DataFrame,
    stock_basic: pd.DataFrame,
    namechange: pd.DataFrame,
) -> pd.DataFrame:
    dates, codes = close.index, close.columns
    meta = stock_basic.drop_duplicates("ts_code").set_index("ts_code").reindex(codes)
    list_date = pd.to_datetime(meta["list_date"], format="%Y%m%d", errors="coerce")
    current_dates = pd.to_datetime(pd.Series(dates.astype(str), index=dates), format="%Y%m%d")
    age_ok = pd.DataFrame(
        (current_dates.to_numpy()[:, None] - list_date.to_numpy()[None, :]) >= np.timedelta64(MIN_LIST_DAYS, "D"),
        index=dates,
        columns=codes,
    )
    board_ok = ~pd.Series(codes.astype(str), index=codes).str.endswith(".BJ")
    board_ok = pd.DataFrame(np.broadcast_to(board_ok.to_numpy(), close.shape), index=dates, columns=codes)
    amount_20 = amount.rolling(20, min_periods=15).mean()
    st = _st_flag(dates, codes, namechange)
    return close.notna() & age_ok & board_ok & (amount_20 >= MIN_AMOUNT_20) & (~st)


def prepare_inputs(store: DataStore, start: str, end: str) -> PreparedInputs:
    """Load the point-in-time inputs and construct the shared wide matrices."""

    warmup = _warmup_start(start)
    daily_fields = ("open", "high", "close", "pre_close", "pct_chg", "amount")
    daily = store.read_table("daily", ["ts_code", "trade_date", *daily_fields], start_date=warmup, end_date=end)
    if daily.empty:
        raise DataContractError(f"daily is empty for {warmup}-{end}")
    daily["ts_code"] = daily["ts_code"].astype(str)
    daily["trade_date"] = daily["trade_date"].map(str)
    dates = pd.Index(sorted(daily["trade_date"].unique()), name="trade_date")
    codes = pd.Index(sorted(daily["ts_code"].unique()), name="ts_code")

    wide = {field: wide_matrix(daily, field, dates, codes) for field in daily_fields}
    adj = _load_wide(store, "adj_factor", ("adj_factor",), warmup, end, dates, codes)["adj_factor"].ffill()
    wide["close_adj"] = (wide["close"] * adj).astype("float32")
    wide["open_adj"] = (wide["open"] * adj).astype("float32")
    wide["adj_factor"] = adj
    wide["turnover_rate"] = _load_wide(store, "daily_basic", ("turnover_rate",), warmup, end, dates, codes)[
        "turnover_rate"
    ]
    wide["up_limit"] = _load_wide(store, "stk_limit", ("up_limit",), warmup, end, dates, codes)["up_limit"]

    top_list = store.read_table("top_list", ["ts_code", "trade_date"], start_date=warmup, end_date=end)
    if top_list.empty:
        raise DataContractError("top_list is empty; use a complete Tushare top_list export")
    top_list = top_list.drop_duplicates(["trade_date", "ts_code"]).copy()
    top_list["flag"] = 1.0
    wide["toplist_flag"] = wide_matrix(top_list, "flag", dates, codes, fill_value=0.0)

    moneyflow = store.read_table(
        "moneyflow",
        ["ts_code", "trade_date", *MONEYFLOW_FIELDS],
        start_date=warmup,
        end_date=end,
    )
    if moneyflow.empty:
        raise DataContractError("moneyflow is empty")
    mf_wide = {field: wide_matrix(moneyflow, field, dates, codes) for field in MONEYFLOW_FIELDS}
    total = mf_wide[MONEYFLOW_FIELDS[0]].copy()
    for field in MONEYFLOW_FIELDS[1:]:
        total += mf_wide[field]
    wide["mf_elg_net"] = (mf_wide["buy_elg_amount"] - mf_wide["sell_elg_amount"]).astype("float32")
    wide["mf_total"] = total.astype("float32")

    stock_basic = store.read_table(
        "stock_basic",
        ["ts_code", "name", "list_date", "delist_date", "list_status", "market"],
    )
    namechange = store.read_table("namechange", ["ts_code", "name", "start_date", "end_date"])
    universe = _universe_mask(wide["close"], wide["amount"], stock_basic, namechange)
    names = {
        str(row.ts_code): str(row.name)
        for row in stock_basic.itertuples(index=False)
        if pd.notna(row.name) and str(row.name).strip()
    }
    return PreparedInputs(
        dates=dates,
        codes=codes,
        open_adj=wide["open_adj"],
        close_adj=wide["close_adj"],
        close=wide["close"],
        high=wide["high"],
        amount=wide["amount"],
        turnover_rate=wide["turnover_rate"],
        up_limit=wide["up_limit"],
        toplist_flag=wide["toplist_flag"],
        mf_elg_net=wide["mf_elg_net"],
        mf_total=wide["mf_total"],
        universe=universe,
        names=names,
    )


def _cross_sectional_rank(signal: pd.DataFrame, universe: pd.DataFrame) -> pd.DataFrame:
    return signal.where(universe).rank(axis=1, pct=True).astype("float32")


def compute_components(inputs: PreparedInputs) -> dict[str, pd.DataFrame]:
    """Compute the five raw components and the frozen four public components."""

    rev_20 = inputs.close_adj / inputs.close_adj.shift(20) - 1.0
    limit_touch = ((inputs.high >= inputs.up_limit - EPS) & inputs.close.notna() & inputs.up_limit.notna()).astype(
        "float32"
    )
    limit_touch_20 = limit_touch.rolling(20, min_periods=15).sum()
    t20 = inputs.turnover_rate.rolling(20, min_periods=10).mean()
    t120 = inputs.turnover_rate.rolling(120, min_periods=60).mean()
    turn_spike = t20 / t120.where(t120 > 0)
    toplist_cnt_20 = inputs.toplist_flag.rolling(20, min_periods=15).sum()
    mf_total_20 = inputs.mf_total.rolling(20, min_periods=15).sum()
    elg_net_20 = inputs.mf_elg_net.rolling(20, min_periods=15).sum() / mf_total_20.where(mf_total_20 > 0)
    raw = {
        "rev_20": rev_20,
        "limit_touch_20": limit_touch_20,
        "turn_spike": turn_spike,
        "toplist_cnt_20": toplist_cnt_20,
        "elg_net_20": elg_net_20,
    }
    ranked = {name: _cross_sectional_rank(frame, inputs.universe) for name, frame in raw.items()}
    return {
        "price_chase_20": (ranked["rev_20"] + ranked["limit_touch_20"]) / 2.0,
        "turn_spike": ranked["turn_spike"],
        "toplist_cnt_20": ranked["toplist_cnt_20"],
        "elg_net_20": ranked["elg_net_20"],
    }


def build_scores(
    inputs: PreparedInputs,
    start: str,
    end: str,
    top_n: int = TOP_N,
    *,
    ranked_components: dict[str, pd.DataFrame] | None = None,
    research_rows: list[dict[str, object]] | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Return daily scores and the point-in-time Top-N selection table."""

    ranked = ranked_components if ranked_components is not None else compute_components(inputs)
    missing_components = [name for name in COMPONENTS if name not in ranked]
    if missing_components:
        raise DataContractError(f"missing ranked components: {missing_components}")
    dates = [str(date) for date in inputs.dates if _normalise_date(start) <= str(date) <= _normalise_date(end)]
    if not dates:
        raise DataContractError(f"no trading dates in requested range {start}-{end}")
    parts: list[pd.Series] = []
    selections: list[dict[str, object]] = []
    for date in dates:
        matrix = pd.concat([ranked[name].loc[date] for name in COMPONENTS], axis=1)
        matrix.columns = list(COMPONENTS)
        valid_count = matrix.notna().sum(axis=1)
        score = matrix.mean(axis=1, skipna=True).where(valid_count >= MIN_COMPONENTS)
        score = score.where(inputs.universe.loc[date])
        selected = score.dropna().nlargest(top_n, keep="first")
        if len(selected) < top_n:
            raise DataContractError(
                f"strict Top{top_n} selection unavailable on {date}: only {len(selected)} valid names"
            )
        parts.append(score.rename(date))
        for rank, (code, value) in enumerate(selected.items(), start=1):
            selections.append({"signal_date": date, "rank": rank, "ts_code": str(code), "score": float(value)})
            if research_rows is not None:
                row: dict[str, object] = {
                    "signal_date": date,
                    "rank": rank,
                    "ts_code": str(code),
                    "name": inputs.names.get(str(code), ""),
                    "score": float(value),
                }
                row.update({name: float(ranked[name].at[date, code]) for name in COMPONENTS})
                research_rows.append(row)
    return pd.DataFrame(parts), pd.DataFrame(selections, columns=["signal_date", "rank", "ts_code", "score"])


def simulate_theoretical_returns(
    inputs: PreparedInputs,
    scores: pd.DataFrame,
    selections: pd.DataFrame,
    top_n: int = TOP_N,
) -> pd.DataFrame:
    """Apply the frozen close -> next open -> following open timing rule."""

    dates = list(scores.index.astype(str))
    selected_by_date = {
        date: group.sort_values("rank").head(top_n)["ts_code"].astype(str).tolist()
        for date, group in selections.groupby("signal_date", sort=True)
    }
    rows: list[dict[str, object]] = []
    previous_exposure: dict[str, float] | None = None
    for i in range(len(dates) - 2):
        signal_date, entry_date, exit_date = dates[i : i + 3]
        selected = selected_by_date.get(signal_date, [])
        if len(selected) != top_n:
            raise DataContractError(f"expected exactly {top_n} selected names on {signal_date}; found {len(selected)}")
        p0 = inputs.open_adj.loc[entry_date, selected].to_numpy(dtype="float64")
        p1 = inputs.open_adj.loc[exit_date, selected].to_numpy(dtype="float64")
        valid = np.isfinite(p0) & np.isfinite(p1) & (p0 > 0) & (p1 > 0)
        if not valid.all():
            invalid_codes = [
                code for code, ok in zip(selected, valid, strict=True) if not ok
            ]
            preview = ", ".join(invalid_codes[:5])
            suffix = "..." if len(invalid_codes) > 5 else ""
            raise DataContractError(
                f"invalid open-to-open prices for {len(invalid_codes)} selected names "
                f"on {signal_date}: {preview}{suffix}"
            )
        daily_return = float(np.mean(p1 / p0 - 1.0))
        exposure = {code: 1.0 / top_n for code in selected}
        turnover = np.nan
        if previous_exposure is not None:
            keys = set(previous_exposure) | set(exposure)
            turnover = float(
                0.5 * sum(abs(exposure.get(code, 0.0) - previous_exposure.get(code, 0.0)) for code in keys)
            )
        previous_exposure = exposure
        rows.append(
            {
                "model": "daily_top50_equal_weight",
                "date": exit_date,
                "signal_date": signal_date,
                "entry_date": entry_date,
                "exit_date": exit_date,
                "long_return": daily_return,
                "n_selected": len(selected),
                "n_holdings": len(selected),
                "turnover": turnover,
            }
        )
    return pd.DataFrame(rows)


def build_index_frame(returns: pd.DataFrame, dates: Iterable[str]) -> pd.DataFrame:
    """Compound the theoretical return vector from the fixed base point."""

    calendar = [pd.Timestamp(str(date)) for date in dates if pd.Timestamp(str(date)) >= BASE_DATE]
    if not calendar or calendar[0] != BASE_DATE:
        raise DataContractError(f"index calendar must start at {BASE_DATE.date()}")
    return_dates = returns["date"].astype(str)
    if return_dates.duplicated().any():
        raise DataContractError("return vector contains duplicate dates")
    ret_by_date = dict(
        zip(
            return_dates,
            pd.to_numeric(returns["long_return"], errors="coerce"),
            strict=True,
        )
    )
    expected_return_dates = {date.strftime("%Y%m%d") for date in calendar[2:]}
    missing_return_dates = sorted(expected_return_dates - set(ret_by_date))
    unexpected_return_dates = sorted(set(ret_by_date) - expected_return_dates)
    if missing_return_dates or unexpected_return_dates:
        raise DataContractError(
            "return vector does not match the index calendar: "
            f"missing={missing_return_dates[:5]}, unexpected={unexpected_return_dates[:5]}"
        )
    close = BASE_POINT
    rows: list[dict[str, object]] = []
    for index, date in enumerate(calendar):
        open_value = close
        daily_return = 0.0 if index < 2 else ret_by_date[date.strftime("%Y%m%d")]
        if not np.isfinite(daily_return) or daily_return <= -1.0:
            raise DataContractError(f"invalid daily return {daily_return!r} on {date.date()}")
        close *= 1.0 + float(daily_return)
        rows.append({"date": date.strftime("%Y-%m-%d"), "open": open_value, "close": close})
    return pd.DataFrame(rows)


def metrics(index_frame: pd.DataFrame) -> dict[str, float | str | None]:
    close = pd.to_numeric(index_frame["close"], errors="coerce")
    start = pd.Timestamp(index_frame.iloc[0]["date"])
    end = pd.Timestamp(index_frame.iloc[-1]["date"])
    years = max((end - start).days / 365.25, 1e-9)
    total = float(close.iloc[-1] / BASE_POINT - 1.0)
    annual = float((close.iloc[-1] / BASE_POINT) ** (1.0 / years) - 1.0)
    daily = close.pct_change().dropna()
    vol = float(daily.std(ddof=1)) if len(daily) > 1 else float("nan")
    sharpe = float(daily.mean() / vol * np.sqrt(252.0)) if np.isfinite(vol) and vol > 0 else float("nan")
    drawdown = close / close.cummax() - 1.0
    maxdd = float(drawdown.min())
    return {
        "latest_close": round(float(close.iloc[-1]), 2),
        "since_inception_return": round(total, 4),
        "annualized_return": round(annual, 4),
        "sharpe": round(sharpe, 3) if np.isfinite(sharpe) else None,
        "max_drawdown": round(maxdd, 4),
        "calmar": round(annual / abs(maxdd), 3) if maxdd < 0 else None,
        "last_updated": str(index_frame.iloc[-1]["date"]),
    }


def metadata(index_frame: pd.DataFrame, *, end: str, data_root_is_private: bool = True) -> dict:
    return {
        "index_name_cn": "冷西西韭菜50指数",
        "index_name_en": "Bagholder 50",
        "internal_code": "bagholder50_index",
        "methodology_version": "2026-08-12",
        "underlying_model": "四因子散户反向信号 Top50",
        "base_date": BASE_DATE.strftime("%Y-%m-%d"),
        "base_point": BASE_POINT,
        "data_end_date": str(pd.Timestamp(end).date()),
        "constituent_count": TOP_N,
        "components": list(COMPONENTS),
        "minimum_valid_components": MIN_COMPONENTS,
        "signal_timing": "收盘数据齐备后生成名单；次一交易日开盘等权进入；下一交易日开盘退出",
        "return_policy": "理论毛收益等权指数；不含手续费、印花税、滑点、借券、融资、整手、涨跌停成交和现金账本",
        "universe_policy": {
            "point_in_time_st": True,
            "minimum_listing_days": MIN_LIST_DAYS,
            "minimum_average_daily_amount_thousand_rmb": MIN_AMOUNT_20,
            "excluded_suffixes": [".BJ"],
            "missing_data": "fail closed",
        },
        "factor_definitions": {
            "price_chase_20": "rev_20 与 limit_touch_20 的横截面百分位排名等权平均",
            "turn_spike": "20 日平均换手率 / 120 日平均换手率",
            "toplist_cnt_20": "近 20 日龙虎榜出现次数",
            "elg_net_20": "近 20 日特大单净额 / 分类成交额之和；按冻结研究方向，高值计为更差",
        },
        "data": {
            "provider": "Tushare Pro or a compatible normalized export",
            "raw_snapshot_in_repository": False,
            "token_in_repository": False,
            "data_root_is_private": data_root_is_private,
        },
        "metrics": metrics(index_frame),
    }


def _normalise_date(value: object) -> str:
    return str(value).replace("-", "")[:8]
