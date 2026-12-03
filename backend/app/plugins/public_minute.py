"""Shared request and minute-frame handling for public HTTP market data."""

from __future__ import annotations

import math
import re
import threading
import time
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from types import SimpleNamespace

import httpx
import polars as pl

from app.data_providers.base import ProviderRequestError
from app.data_providers.minute_normalizer import CANONICAL_MINUTE_COLS
from app.market_time import CN_TZ, cn_now

_SYMBOL = re.compile(r"([0-9]{6})\.(SH|SZ|BJ)")
_SCHEMA = {"symbol": pl.String, "datetime": pl.Datetime("us")}
_SCHEMA.update(dict.fromkeys(CANONICAL_MINUTE_COLS[2:], pl.Float64))

MinuteRow = tuple[datetime, float, float, float, float, float, float | None]


def quote_code(symbol: str) -> str:
    match = _SYMBOL.fullmatch(symbol)
    if not match:
        raise ValueError(f"无效证券代码：{symbol}")
    code, exchange = match.groups()
    return exchange.lower() + code


def finite_number(value: object) -> float:
    if not isinstance(value, (str, int, float)) or isinstance(value, bool):
        raise ValueError("行情数值格式无效")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("行情数值必须有限")
    return number


def _wall_clock(value: datetime) -> datetime:
    return value.astimezone(CN_TZ).replace(tzinfo=None) if value.tzinfo else value


class PublicMinuteProvider:
    name: str
    display_name: str
    minute_history_days: int
    datasets = ("minute",)
    builtin = True

    def __init__(self, client: httpx.Client | None = None):
        self.config = SimpleNamespace(datasets=dict.fromkeys(self.datasets))
        self._client = client if client is not None else httpx.Client(
            timeout=httpx.Timeout(8.0, connect=4.0),
            headers={"User-Agent": "Mozilla/5.0"},
        )
        self._request_lock = threading.Lock()
        self._next_request = 0.0

    def close(self) -> None:
        self._client.close()

    def _get(
        self, url: str, *, params: dict | None = None, referer: str,
        retry_url: str | None = None,
    ) -> httpx.Response:
        for attempt, target in enumerate((url, retry_url or url)):
            with self._request_lock:
                delay = self._next_request - time.monotonic()
                if delay > 0:
                    time.sleep(delay)
                self._next_request = time.monotonic() + 0.25
            try:
                response = self._client.get(target, params=params, headers={"Referer": referer})
                response.raise_for_status()
                return response
            except httpx.HTTPStatusError as exc:
                if attempt == 0 and retry_url and exc.response.status_code in (502, 503, 504):
                    continue
                raise ProviderRequestError(
                    f"{self.display_name} 请求失败（HTTP {exc.response.status_code}）"
                ) from exc
            except httpx.RequestError as exc:
                if attempt == 0 and isinstance(exc, (httpx.NetworkError, httpx.TimeoutException, httpx.RemoteProtocolError)):
                    continue
                raise ProviderRequestError(
                    f"{self.display_name} 连接失败（{type(exc).__name__}）"
                ) from exc

    def _minute_rows(self, code: str) -> list[MinuteRow]:
        raise NotImplementedError

    def iter_minute(
        self,
        symbols: list[str],
        start_time: datetime | None,
        end_time: datetime | None,
        asset_type: str = "stock",
        freq: str = "1m",
        on_chunk_done: Callable[[int, int], None] | None = None,
    ) -> Iterator[pl.DataFrame]:
        start = _wall_clock(start_time) if start_time else None
        end = _wall_clock(end_time or cn_now())
        unique = list(dict.fromkeys(symbols))
        if not unique or freq != "1m" or (start and start > end):
            if on_chunk_done:
                on_chunk_done(0, 0)
            return
        for index, symbol in enumerate(unique, 1):
            try:
                bars = self._minute_rows(quote_code(symbol))
                records = []
                seen = set()
                for bar in bars:
                    stamp, open_, high, low, close, volume, amount = bar
                    if stamp > end or (start is not None and stamp < start):
                        continue
                    if stamp in seen or min(open_, high, low, close) <= 0 or volume < 0:
                        raise ValueError("分钟 K 存在重复时间、无效价格或成交量")
                    if amount is not None and amount < 0:
                        raise ValueError("分钟 K 成交额无效")
                    seen.add(stamp)
                    records.append((symbol, *bar))
                frame = pl.DataFrame(records, schema=_SCHEMA, orient="row").sort("datetime")
            except (ValueError, TypeError, KeyError, IndexError) as exc:
                raise ProviderRequestError(
                    f"{self.display_name} {symbol} 分钟 K 响应无效：{exc}"
                ) from exc
            if on_chunk_done:
                on_chunk_done(index, len(unique))
            if not frame.is_empty():
                yield frame

    def get_minute(
        self,
        symbols: list[str],
        start_time: datetime | None,
        end_time: datetime | None,
        asset_type: str = "stock",
        on_chunk_done: Callable[[int, int], None] | None = None,
        freq: str = "1m",
    ) -> pl.DataFrame:
        frames = list(self.iter_minute(
            symbols, start_time, end_time, asset_type, freq, on_chunk_done,
        ))
        return pl.concat(frames) if frames else pl.DataFrame(schema=_SCHEMA)

    def test_dataset(self, dataset: str, symbols: list[str] | None = None) -> dict:
        result = {"provider": self.name, "dataset": dataset, "rows": 0}
        if dataset != "minute":
            return {**result, "error": "该数据源未声明此能力"}
        end = cn_now()
        try:
            frame = self.get_minute((symbols or ["600519.SH"])[:3], end - timedelta(days=10), end)
        except ProviderRequestError as exc:
            return {**result, "error": str(exc)}
        preview = frame.tail(5).with_columns(pl.col("datetime").dt.to_string("%Y-%m-%dT%H:%M:%S"))
        return {
            **result, "rows": frame.height, "columns": frame.columns, "preview": preview.to_dicts(),
        }
