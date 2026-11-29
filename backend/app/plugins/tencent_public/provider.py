"""Tencent public minute bars and five-level quotes, based on a-stock-data §1.1–1.2."""

from __future__ import annotations

import logging
import re
from datetime import datetime

from app.data_providers.base import ProviderRequestError
from app.market_time import CN_TZ
from app.plugins.public_minute import MinuteRow, PublicMinuteProvider, finite_number, quote_code

logger = logging.getLogger(__name__)

_MINUTE_URL = "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/kline/mkline"
_QUOTE_URL = "https://qt.gtimg.cn/q="
_REFERER = "https://gu.qq.com/"
_QUOTE_ROW = re.compile(r'\bv_((?:sh|sz|bj)[0-9]{6})\s*=\s*"([^"\r\n]*)"\s*;')
_DEPTH_COLUMNS = ["symbol", "bid_prices", "bid_volumes", "ask_prices", "ask_volumes", "timestamp"]
_DEPTH_BATCH = 100


def _depth_row(fields: list[str]) -> dict | None:
    stamp = datetime.strptime(fields[30], "%Y%m%d%H%M%S").replace(tzinfo=CN_TZ)
    levels = [finite_number(field) for field in fields[9:29]]
    if any(level < 0 for level in levels):
        raise ValueError("盘口价格或数量为负数")
    bid_prices = levels[0:10:2]
    ask_prices = levels[10:20:2]
    if not any(bid_prices + ask_prices):
        return None
    # 和新浪同标的快照交叉核对，腾讯盘口数量已为手，科创板亦然。
    return {
        "bid_prices": bid_prices,
        "bid_volumes": levels[1:10:2],
        "ask_prices": ask_prices,
        "ask_volumes": levels[11:20:2],
        "timestamp": int(stamp.timestamp() * 1000),
    }


class TencentPublicProvider(PublicMinuteProvider):
    name = "tencent_public"
    display_name = "腾讯财经"
    datasets = ("minute", "depth5")
    minute_history_days = 1

    def _minute_rows(self, code: str) -> list[MinuteRow]:
        if code.startswith("bj"):
            return []
        payload = self._get(
            _MINUTE_URL, params={"param": f"{code},m1,,320"}, referer=_REFERER,
        ).json()
        if not isinstance(payload, dict) or payload.get("code") != 0:
            raise ValueError("腾讯分钟接口未返回成功状态")
        items = payload["data"][code]["m1"]
        if not isinstance(items, list):
            raise ValueError("缺少 m1 列表")
        # Tencent K-line volume is in shares for STAR Market stocks; other codes use lots.
        volume_divisor = 100 if code.startswith(("sh688", "sh689")) else 1
        rows = []
        for item in items:
            stamp = datetime.strptime(item[0], "%Y%m%d%H%M")
            open_, close, high, low, volume = map(finite_number, item[1:6])
            rows.append((stamp, open_, high, low, close, volume / volume_divisor, None))
        return rows

    def get_depth_batch(self, symbols: list[str]) -> dict[str, dict]:
        mapping = {quote_code(symbol): symbol for symbol in symbols}
        keys = list(mapping)
        result = {}
        for offset in range(0, len(keys), _DEPTH_BATCH):
            batch = keys[offset:offset + _DEPTH_BATCH]
            response = self._get(_QUOTE_URL + ",".join(batch), referer=_REFERER)
            try:
                rows = _QUOTE_ROW.findall(response.content.decode("gb18030"))
            except UnicodeDecodeError as exc:
                raise ProviderRequestError("腾讯五档响应编码无效") from exc
            if not rows:
                raise ProviderRequestError("腾讯五档响应未包含行情记录")
            for code, raw in rows:
                if code not in batch or not raw:
                    continue
                fields = raw.split("~")
                try:
                    if fields[2] != code[2:]:
                        raise ValueError("返回证券代码与请求不符")
                    depth = _depth_row(fields)
                except (ValueError, IndexError) as exc:
                    logger.warning("腾讯五档 %s 响应无效：%s", code, exc)
                    continue
                if depth is not None:
                    result[mapping[code]] = depth
        return result

    def test_dataset(self, dataset: str, symbols: list[str] | None = None) -> dict:
        if dataset != "depth5":
            return super().test_dataset(dataset, symbols)
        result = {"provider": self.name, "dataset": dataset, "rows": 0}
        try:
            depth = self.get_depth_batch((symbols or ["600519.SH", "000001.SZ"])[:5])
        except (ProviderRequestError, ValueError) as exc:
            return {**result, "error": str(exc)}
        preview = [{"symbol": symbol, **row} for symbol, row in depth.items()]
        return {**result, "rows": len(depth), "columns": _DEPTH_COLUMNS, "preview": preview}
