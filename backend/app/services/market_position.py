"""Market-wide equity exposure bands for the next trading window."""
from datetime import datetime

from app.market_time import in_continuous_session


def position_signal(overview: dict, now: datetime, *, historical: bool = False) -> dict:
    day = overview.get("as_of")
    quotes = overview.get("quote_status") or {}
    breadth = overview.get("breadth") or {}
    total = breadth.get("total", 0)
    age = quotes.get("quote_age_ms")
    live = (
        not historical and day == now.date().isoformat()
        and quotes.get("mode") == "full_market" and quotes.get("running") and not quotes.get("paused")
        and quotes.get("is_trading_hours") and age is not None and 0 <= age <= 120_000
    )
    source = "historical" if historical else "live" if live else "snapshot"
    result = {"as_of": day, "source": source, "quote_at_ms": quotes.get("last_fetch_ms") if live else None,
              "stance": None, "range": None, "factors": [], "reason": None}
    if not day or total < 1000 or (breadth.get("up", 0) + breadth.get("down", 0) < total * 0.1):
        return {**result, "reason": "全市场有效样本不足"}
    if not historical and not live and (quotes.get("is_trading_hours") or in_continuous_session(now)):
        return {**result, "reason": "正在等待新鲜的全市场行情"}

    median = breadth.get("median_pct")
    ma_share = (overview.get("trend") or {}).get("above_ma20_pct")
    if median is None or ma_share is None:
        return {**result, "reason": "尚缺市场中位涨跌幅或均线数据"}

    net = 100 * (breadth["up"] - breadth["down"]) / total
    factors = [
        ("净上涨家数占比", net, 20, -20),
        ("个股涨跌幅中位数", 100 * median, 0.3, -0.3),
        ("站上20日均线占比", ma_share, 55, 40),
    ]
    votes = [1 if value >= high else -1 if value <= low else 0 for _, value, high, low in factors]
    score = sum(votes)
    if score >= 2:
        stance, band = "attack", [55, 75]
    elif score <= -2:
        stance, band = "defense", [15, 30]
    else:
        stance, band = "neutral", [35, 55]
    return {**result, "stance": stance, "range": band, "factors": [
        {"label": label, "value": round(value, 2), "vote": vote}
        for (label, value, _, _), vote in zip(factors, votes, strict=True)
    ]}
