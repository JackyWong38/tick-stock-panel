"""Full-market minute collection through the public pytdxdata client."""

from __future__ import annotations

import asyncio
import math
import threading
from datetime import date
from types import SimpleNamespace

import polars as pl
from app.data_providers.base import ProviderRequestError
from app.data_providers.minute_normalizer import CANONICAL_MINUTE_COLS
from app.market_time import cn_today
from app.plugins.public_minute import quote_code
from pytdxdata import TdxData
from pytdxdata.models import Adjust, KlinePeriod

_SCHEMA = {"symbol": pl.String, "datetime": pl.Datetime("us")}
_SCHEMA.update(dict.fromkeys(CANONICAL_MINUTE_COLS[2:], pl.Float64))
_REPAIR_CHUNK_SIZE = 400
_INCREMENT_BARS = 5


class TdxPublicMinuteProvider:
    name = "tdx_public_minute"
    builtin = True
    full_minute_delay_minutes = 15
    full_minute_min_interval = 120
    full_minute_uses_local_universe = True
    full_minute_requires_raw_basis = True

    def __init__(self):
        self.config = SimpleNamespace(datasets={"full_minute": None})
        self._request_lock = threading.Lock()

    def close(self) -> None:
        # Network resources are scoped to each collection round.
        pass

    async def _fetch(self, symbols: list[str], count: int, trading_date: date | None) -> pl.DataFrame:
        by_code = {quote_code(symbol): symbol for symbol in symbols}
        codes = list(by_code)
        # Keep a repair round's Python bar objects bounded. Incremental data fit in
        # one call, which lets the client's connection pool pipeline the entire list.
        chunk_size = _REPAIR_CHUNK_SIZE if count > _INCREMENT_BARS else len(codes)
        parts: list[pl.DataFrame] = []
        async with TdxData(timeout=4, pool_min=1, pool_max=8, mac_pool_cap=4, std_pool_cap=1) as client:
            for offset in range(0, len(codes), chunk_size):
                chunk = codes[offset:offset + chunk_size]
                bars = await client.get_bars(
                    chunk, KlinePeriod.MIN_1, count=count, adjust=Adjust.NONE, concurrency=6,
                )
                records = []
                for bar in bars:
                    symbol = by_code.get(bar.symbol)
                    stamp = bar.datetime
                    if symbol is None or (trading_date is not None and stamp.date() != trading_date):
                        continue
                    prices = (bar.open, bar.high, bar.low, bar.close)
                    if not all(map(math.isfinite, (*prices, bar.vol, bar.amount))):
                        continue
                    if min(prices) <= 0 or bar.vol < 0 or bar.amount < 0:
                        continue
                    records.append((symbol, stamp, *prices, bar.vol / 100, bar.amount))
                if records:
                    parts.append(pl.DataFrame(records, schema=_SCHEMA, orient="row"))
        return pl.concat(parts, rechunk=False) if parts else pl.DataFrame(schema=_SCHEMA)

    def _read(self, symbols: list[str], count: int, trading_date: date | None) -> pl.DataFrame:
        if not symbols:
            return pl.DataFrame(schema=_SCHEMA)
        with self._request_lock:
            try:
                return asyncio.run(self._fetch(symbols, count, trading_date))
            except (OSError, RuntimeError, ValueError) as exc:
                raise ProviderRequestError(f"通达信公开分钟行情请求失败：{exc}") from exc

    def get_intraday_batch(
        self, symbols: list[str], count: int = 300, asset_type: str = "stock",
    ) -> pl.DataFrame:
        if asset_type != "stock":
            return pl.DataFrame(schema=_SCHEMA)
        return self._read(symbols, count, cn_today())

    def get_intraday_latest(self, symbols: list[str] | None = None, count: int = 3) -> pl.DataFrame:
        return self._read(symbols or [], max(count, _INCREMENT_BARS), cn_today())

    def test_dataset(self, dataset: str, symbols: list[str] | None = None) -> dict:
        result = {"provider": self.name, "dataset": dataset, "rows": 0}
        if dataset != "full_minute":
            return {**result, "error": "该数据源仅提供全量分钟能力"}
        try:
            frame = self._read((symbols or ["600519.SH", "000001.SZ", "920000.BJ"])[:5], 5, None)
        except ProviderRequestError as exc:
            return {**result, "error": str(exc)}
        preview = frame.tail(5).with_columns(pl.col("datetime").dt.to_string("%Y-%m-%dT%H:%M:%S"))
        return {
            **result, "rows": frame.height, "columns": frame.columns, "preview": preview.to_dicts(),
        }
