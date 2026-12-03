"""Sina public one-minute K-lines via its CN market data service."""

from __future__ import annotations

import json
import re
from datetime import datetime

from app.plugins.public_minute import MinuteRow, PublicMinuteProvider, finite_number

_QUOTE_PATH = "/cn/api/jsonp_v2.php/=/CN_MarketDataService.getKLineData"
_QUOTE_URL = "https://quotes.sina.cn" + _QUOTE_PATH
_RETRY_URL = "https://quotes.sina.com.cn" + _QUOTE_PATH
_JSONP = re.compile(r"=\(\s*(.*)\s*\);\s*$", re.DOTALL)


class SinaPublicProvider(PublicMinuteProvider):
    name = "sina_public"
    display_name = "新浪财经"
    minute_history_days = 4

    def _minute_rows(self, code: str) -> list[MinuteRow]:
        response = self._get(
            _QUOTE_URL,
            params={"symbol": code, "scale": 1, "ma": "no", "datalen": 1023},
            referer="https://finance.sina.com.cn/",
            retry_url=_RETRY_URL,
        )
        match = _JSONP.search(response.text)
        if not match:
            raise ValueError("缺少新浪分钟行情 JSONP 正文")
        payload = json.loads(match[1])
        if payload is None:
            return []
        if not isinstance(payload, list):
            raise ValueError("新浪分钟行情正文不是列表")
        rows = []
        for item in payload:
            stamp = datetime.strptime(item["day"], "%Y-%m-%d %H:%M:%S")
            open_, high, low, close, volume = (
                finite_number(item[field]) for field in ("open", "high", "low", "close", "volume")
            )
            amount = item.get("amount")
            rows.append((stamp, open_, high, low, close, volume / 100,
                         finite_number(amount) if amount not in (None, "") else None))
        return rows
