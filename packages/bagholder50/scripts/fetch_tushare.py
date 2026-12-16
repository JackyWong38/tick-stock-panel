"""Fetch the Bagholder 50 data contract from Tushare using a local env token only.

The script is intentionally conservative: it writes one empty or non-empty
Parquet file for every requested trading-date partition, so an empty
Dragon-Tiger list day is distinguishable from a missing download. It never
prints or persists ``TUSHARE_TOKEN``.
"""

from __future__ import annotations

import argparse
import json
import os
import tempfile
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

import pandas as pd

REQUIRED_TABLES = {
    "daily": ("daily", ("ts_code", "trade_date", "open", "high", "close", "pre_close", "pct_chg", "amount")),
    "adj_factor": ("adj_factor", ("ts_code", "trade_date", "adj_factor")),
    "daily_basic": ("daily_basic", ("ts_code", "trade_date", "turnover_rate")),
    "stk_limit": ("stk_limit", ("ts_code", "trade_date", "up_limit")),
    "moneyflow": (
        "moneyflow",
        (
            "ts_code",
            "trade_date",
            "buy_sm_amount",
            "sell_sm_amount",
            "buy_md_amount",
            "sell_md_amount",
            "buy_lg_amount",
            "sell_lg_amount",
            "buy_elg_amount",
            "sell_elg_amount",
        ),
    ),
    "top_list": ("top_list", ("ts_code", "trade_date")),
}
STATIC_TABLES = {
    "stock_basic": ("stock_basic", ("ts_code", "name", "list_date", "delist_date", "list_status", "market")),
    "namechange": ("namechange", ("ts_code", "name", "start_date", "end_date")),
}
TUSHARE_API_URL = "https://api.tushare.pro"
MAX_RESPONSE_BYTES = 32 * 1024 * 1024


class TushareApiError(RuntimeError):
    """An error response from the fixed HTTPS Tushare Pro endpoint."""


class _NoRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise TushareApiError("Tushare redirected away from its documented HTTPS endpoint")


class TushareRestClient:
    """Small standard-library adapter for Tushare's documented HTTP JSON API."""

    def __init__(self, token: str):
        self._token = token
        self._opener = build_opener(_NoRedirectHandler)

    def query(self, api_name: str, *, fields: str, **params) -> pd.DataFrame:
        body = json.dumps(
            {"api_name": api_name, "token": self._token, "params": params, "fields": fields},
            ensure_ascii=False,
        ).encode("utf-8")
        request = Request(
            TUSHARE_API_URL,
            data=body,
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            method="POST",
        )
        try:
            with self._opener.open(request, timeout=30) as response:
                payload_bytes = response.read(MAX_RESPONSE_BYTES + 1)
        except TushareApiError:
            raise
        except HTTPError as exc:
            raise TushareApiError(f"Tushare {api_name} returned HTTP {exc.code}") from None
        except URLError:
            raise TushareApiError(f"Tushare {api_name} network request failed") from None

        if len(payload_bytes) > MAX_RESPONSE_BYTES:
            raise TushareApiError(f"Tushare {api_name} response exceeded the 32 MiB safety limit")
        try:
            payload = json.loads(payload_bytes)
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise TushareApiError(f"Tushare {api_name} returned invalid JSON") from None
        if not isinstance(payload, dict):
            raise TushareApiError(f"Tushare {api_name} returned an invalid response")
        code = payload.get("code")
        if type(code) is not int:
            raise TushareApiError(f"Tushare {api_name} returned an invalid status code")
        if code != 0:
            raise TushareApiError(f"Tushare {api_name} API error code {code}")
        data = payload.get("data")
        if data is None:
            return pd.DataFrame(columns=fields.split(","))
        if not isinstance(data, dict):
            raise TushareApiError(f"Tushare {api_name} returned malformed data")
        response_fields = data.get("fields")
        rows = data.get("items")
        if not isinstance(response_fields, list) or not all(isinstance(item, str) for item in response_fields):
            raise TushareApiError(f"Tushare {api_name} omitted response fields")
        if not isinstance(rows, list):
            raise TushareApiError(f"Tushare {api_name} omitted response rows")
        return pd.DataFrame(rows, columns=response_fields)


def _token() -> str:
    token = os.environ.get("TUSHARE_TOKEN", "").strip()
    if not token:
        raise SystemExit("TUSHARE_TOKEN is not set; the token is read only from the environment")
    return token


def _call(pro, method: str, *, fields: str, **kwargs) -> pd.DataFrame:
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            result = pro.query(method, fields=fields, **kwargs)
            return result if isinstance(result, pd.DataFrame) else pd.DataFrame(result)
        except Exception as exc:  # noqa: BLE001 - provider errors share no stable base class
            last_error = exc
            time.sleep(2.0 * (attempt + 1))
    reason = str(last_error) if isinstance(last_error, TushareApiError) else type(last_error).__name__
    raise RuntimeError(f"Tushare {method} failed after three attempts: {reason}") from None


def _atomic_write(path: Path, write) -> None:
    """Replace a file only after its new contents have been fully written."""
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    os.close(descriptor)
    temporary_path = Path(temporary_name)
    try:
        write(temporary_path)
        os.replace(temporary_path, path)
    finally:
        temporary_path.unlink(missing_ok=True)


def _require_columns(frame: pd.DataFrame, columns: tuple[str, ...], context: str) -> None:
    missing = [column for column in columns if column not in frame.columns]
    if missing:
        raise RuntimeError(f"{context} response is missing required fields: {missing}")


def _write_static(
    output: Path,
    table: str,
    frame: pd.DataFrame,
    columns: tuple[str, ...],
) -> None:
    _require_columns(frame, columns, table)
    target = output / f"{table}.parquet"
    _atomic_write(target, lambda temporary: frame.loc[:, list(columns)].to_parquet(temporary, index=False))


def _partition_target(output: Path, table: str, date: str) -> Path:
    return output / "tables" / table / f"trade_date={date}" / "data.parquet"


def _write_partition(
    output: Path,
    table: str,
    date: str,
    frame: pd.DataFrame,
    columns: tuple[str, ...],
) -> None:
    target = _partition_target(output, table, date)
    keep = [column for column in columns if column != "trade_date"]
    data = frame.copy()
    if data.empty:
        if table != "top_list":
            raise RuntimeError(f"Tushare {table} returned no rows for {date}")
        data = pd.DataFrame({"ts_code": pd.Series(dtype="string")})
    else:
        _require_columns(data, columns, f"{table} {date}")
        observed = data["trade_date"].astype(str).str.replace("-", "", regex=False)
        if not observed.eq(date).all():
            raise RuntimeError(f"Tushare {table} returned inconsistent trading dates for {date}")
    types = {column: "string" if column == "ts_code" else "float64" for column in keep}
    data = data[keep].astype(types)
    _atomic_write(target, lambda temporary: data.to_parquet(temporary, index=False))


def _trade_dates(pro, start: str, end: str) -> list[str]:
    cal = _call(
        pro,
        "trade_cal",
        fields="exchange,cal_date,is_open,pretrade_date",
        exchange="SSE",
        start_date=start,
        end_date=end,
    )
    if cal.empty:
        raise RuntimeError(f"Tushare returned no trade calendar rows for {start}-{end}")
    cal["cal_date"] = cal["cal_date"].astype(str)
    open_days = cal[cal["is_open"].astype(str).isin({"1", "1.0"})]
    return sorted(open_days["cal_date"].tolist())


def fetch(
    start: str,
    end: str,
    output_dir: str | Path,
    tables: set[str],
    sleep_seconds: float,
    force: bool,
    *,
    token: str | None = None,
) -> None:
    start = pd.Timestamp(start).strftime("%Y%m%d")
    end = pd.Timestamp(end).strftime("%Y%m%d")
    if start > end:
        raise ValueError("start must not be later than end")
    if sleep_seconds < 0:
        raise ValueError("sleep_seconds must be non-negative")
    output = Path(output_dir).expanduser().resolve()
    resolved_token = token.strip() if token else _token()
    if not resolved_token:
        raise SystemExit("TUSHARE_TOKEN is not set")
    pro = TushareRestClient(resolved_token)
    dates = _trade_dates(pro, start, end)

    if "stock_basic" in tables:
        frames = []
        fields = ",".join(STATIC_TABLES["stock_basic"][1])
        for status in ("L", "D", "P"):
            frames.append(_call(pro, "stock_basic", fields=fields, exchange="", list_status=status))
        stock_basic = pd.concat(frames, ignore_index=True).drop_duplicates("ts_code", keep="last")
        if stock_basic.empty:
            raise RuntimeError("Tushare returned no stock_basic rows")
        _write_static(output, "stock_basic", stock_basic, STATIC_TABLES["stock_basic"][1])
    if "namechange" in tables:
        fields = ",".join(STATIC_TABLES["namechange"][1])
        _write_static(
            output,
            "namechange",
            _call(pro, "namechange", fields=fields),
            STATIC_TABLES["namechange"][1],
        )
    if "trade_cal" in tables:
        cal = _call(
            pro,
            "trade_cal",
            fields="exchange,cal_date,is_open,pretrade_date",
            exchange="SSE",
            start_date=start,
            end_date=end,
        )
        _write_static(
            output,
            "trade_cal",
            cal,
            ("exchange", "cal_date", "is_open", "pretrade_date"),
        )

    for table in sorted(tables & set(REQUIRED_TABLES)):
        endpoint, columns = REQUIRED_TABLES[table]
        fields = ",".join(columns)
        for index, date in enumerate(dates, start=1):
            target = _partition_target(output, table, date)
            if force or not target.is_file() or target.stat().st_size == 0:
                frame = _call(pro, endpoint, fields=fields, trade_date=date)
                _write_partition(output, table, date, frame, columns)
                if sleep_seconds > 0:
                    time.sleep(sleep_seconds)
            if index % 100 == 0 or index == len(dates):
                print(f"{table}: {index}/{len(dates)} dates", flush=True)

    manifest = {
        "provider": "Tushare Pro",
        "start_date": start,
        "end_date": end,
        "trade_date_count": len(dates),
        "tables": sorted(tables),
        "token_in_output": False,
    }
    manifest_path = output / "fetch_manifest.json"
    serialized = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")
    _atomic_write(manifest_path, lambda temporary: temporary.write_bytes(serialized))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", required=True, help="YYYYMMDD")
    parser.add_argument("--end", required=True, help="YYYYMMDD")
    parser.add_argument("--output-dir", default="data/raw")
    parser.add_argument(
        "--tables",
        default=",".join([*REQUIRED_TABLES, *STATIC_TABLES, "trade_cal"]),
        help="comma-separated table names; default is the complete data contract",
    )
    parser.add_argument("--sleep", type=float, default=0.2, help="seconds between date calls")
    parser.add_argument("--force", action="store_true", help="refetch existing partitions")
    args = parser.parse_args()
    known = set(REQUIRED_TABLES) | set(STATIC_TABLES) | {"trade_cal"}
    tables = {item.strip() for item in args.tables.split(",") if item.strip()}
    unknown = sorted(tables - known)
    if unknown:
        raise SystemExit(f"unknown tables: {unknown}; choose from {sorted(known)}")
    fetch(args.start, args.end, args.output_dir, tables, args.sleep, args.force)


if __name__ == "__main__":
    main()
