"""Read-only exchange adapters for the long market recap funding section."""
from __future__ import annotations

import logging
import math
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx

logger = logging.getLogger(__name__)

_SSE_MARGIN_URL = "https://query.sse.com.cn/marketdata/tradedata/queryMargin.do"
_SZSE_REPORT_URL = "https://www.szse.cn/api/report/ShowReport/data"
_SSE_ETF_URL = "https://query.sse.com.cn/commonQuery.do"
_ALLOWED_HOSTS = {"query.sse.com.cn", "www.szse.cn"}
_TIMEOUT = httpx.Timeout(connect=3.0, read=8.0, write=3.0, pool=3.0)
_BEIJING = ZoneInfo("Asia/Shanghai")
_MAX_LOOKBACK_DAYS = 30
_MAX_MARGIN_DAYS = 5
_MAX_SHARE_DATES = 6
_SSE_ETFS = {
    "510300": "沪深300ETF",
    "510500": "中证500ETF",
    "512100": "中证1000ETF",
    "588000": "科创50ETF",
}
_SZSE_ETFS = {"159915": "创业板ETF"}


def _now_bj() -> datetime:
    return datetime.now(_BEIJING)


def _get_json(url: str, params: dict[str, Any], referer: str) -> Any:
    """GET only fixed exchange hosts, with bounded response time and no retries."""
    from urllib.parse import urlparse

    if urlparse(url).hostname not in _ALLOWED_HOSTS:
        raise ValueError("public market source host is not allow-listed")
    response = httpx.get(
        url,
        params=params,
        headers={"Referer": referer, "User-Agent": "Mozilla/5.0", "Accept": "application/json"},
        timeout=_TIMEOUT,
        follow_redirects=False,
    )
    response.raise_for_status()
    return response.json()


def _date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if value is None:
        return None
    text = str(value).strip()
    for fmt in ("%Y%m%d", "%Y-%m-%d"):
        try:
            return datetime.strptime(text[:10], fmt).date()
        except ValueError:
            pass
    return None


def _number(value: Any) -> float | None:
    if value is None:
        return None
    try:
        result = float(str(value).replace(",", "").strip())
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _yi(value: Any) -> str:
    number = _number(value)
    return "—" if number is None else f"{number / 100_000_000:.2f}"


def _rows(table: Any) -> list[dict[str, Any]]:
    if hasattr(table, "iter_rows"):
        return list(table.iter_rows(named=True))
    if isinstance(table, dict):
        return [table]
    if isinstance(table, (list, tuple)):
        return [item for item in table if isinstance(item, dict)]
    return []


def _sse_margin_history(start_date: date, end_date: date) -> list[dict[str, Any]]:
    """SSE official aggregate; API exposes buy, repayment and balance in yuan."""
    payload = _get_json(
        _SSE_MARGIN_URL,
        {
            "isPagination": "true",
            "beginDate": start_date.strftime("%Y%m%d"),
            "endDate": end_date.strftime("%Y%m%d"),
            "tabType": "",
            "stockCode": "",
            "pageHelp.pageSize": "5000",
            "pageHelp.pageNo": "1",
            "pageHelp.beginPage": "1",
            "pageHelp.cacheSize": "1",
            "pageHelp.endPage": "5",
        },
        "https://www.sse.com.cn/market/othersdata/margin/sum/",
    )
    page = payload.get("pageHelp") if isinstance(payload, dict) else None
    data = (page or {}).get("data") or (payload.get("result") if isinstance(payload, dict) else None)
    if not isinstance(data, list):
        raise ValueError("SSE margin response is missing pageHelp.data")
    total = _number((page or {}).get("total"))
    if total is not None and total > len(data):
        raise ValueError("SSE margin response is incomplete")

    result = []
    for item in data:
        if not isinstance(item, dict):
            continue
        day = _date(item.get("opDate"))
        balance = _number(item.get("rzye"))
        financing_buy = _number(item.get("rzmre"))
        financing_repay = _number(item.get("rzche"))
        if day is None or not start_date <= day <= end_date:
            continue
        result.append({
            "date": day,
            "balance": balance,
            "financing_buy": financing_buy,
            "net_buy": financing_buy - financing_repay
            if financing_buy is not None and financing_repay is not None else None,
            "status": "源端返回；发布日期未披露",
        })
    return result


def _find_szse_tab(payload: Any, tab_key: str) -> dict[str, Any] | None:
    if not isinstance(payload, list):
        return None
    for table in payload:
        metadata = table.get("metadata") if isinstance(table, dict) else None
        if isinstance(metadata, dict) and metadata.get("tabkey") == tab_key:
            return table
    return None


def _szse_margin_day(day: date) -> dict[str, Any] | None:
    payload = _get_json(
        _SZSE_REPORT_URL,
        {
            "SHOWTYPE": "JSON",
            "CATALOGID": "1837_xxpl",
            "txtDate": day.isoformat(),
            "tab1PAGENO": "1",
            "random": "0.1",
        },
        "https://www.szse.cn/disclosure/margin/margin/index.html",
    )
    table = _find_szse_tab(payload, "tab1")
    if not table:
        return None
    metadata = table.get("metadata") or {}
    if _date(metadata.get("subname")) != day:
        return None
    data = table.get("data") or []
    if not data or not isinstance(data[0], dict):
        return None
    record = data[0]
    # SZSE publishes these summary fields in 亿元; the summary has no repayment field.
    balance_yi = _number(record.get("jrrzye"))
    buy_yi = _number(record.get("jrrzmr"))
    return {
        "date": day,
        "balance": balance_yi * 100_000_000 if balance_yi is not None else None,
        "financing_buy": buy_yi * 100_000_000 if buy_yi is not None else None,
        "net_buy": None,
        "status": "源端返回；净买入缺偿还额；发布日期未披露",
    }


def _sse_etf_day(day: date) -> list[dict[str, Any]]:
    payload = _get_json(
        _SSE_ETF_URL,
        {
            "sqlId": "COMMON_SSE_ZQPZ_ETFZL_XXPL_ETFGM_SEARCH_L",
            "STAT_DATE": day.isoformat(),
            "isPagination": "true",
            "pageHelp.pageSize": "10000",
            "pageHelp.pageNo": "1",
            "pageHelp.beginPage": "1",
            "pageHelp.cacheSize": "1",
            "pageHelp.endPage": "1",
        },
        "https://www.sse.com.cn/assortment/fund/etf/list/scale/",
    )
    if not isinstance(payload, dict):
        raise ValueError("SSE ETF share response is not an object")
    data = payload.get("result") or (payload.get("pageHelp") or {}).get("data")
    if not isinstance(data, list):
        raise ValueError("SSE ETF share response is missing rows")
    total = _number((payload.get("pageHelp") or {}).get("total"))
    if total is not None and total > len(data):
        raise ValueError("SSE ETF share response is incomplete")
    result = []
    for item in data:
        if not isinstance(item, dict) or _date(item.get("STAT_DATE")) != day:
            continue
        code = str(item.get("SEC_CODE") or "").strip()
        if code not in _SSE_ETFS:
            continue
        shares_10k = _number(item.get("TOT_VOL"))
        if shares_10k is not None:
            result.append({
                "code": code,
                "name": str(item.get("SEC_NAME") or _SSE_ETFS[code]),
                "date": day,
                "shares": shares_10k * 10_000,
                "status": "源端返回；发布日期未披露",
            })
    return result


def _szse_etf_history(start_date: date, end_date: date) -> list[dict[str, Any]]:
    result = []
    for code, default_name in _SZSE_ETFS.items():
        payload = _get_json(
            _SZSE_REPORT_URL,
            {
                "SHOWTYPE": "JSON",
                "CATALOGID": "scsj_fund_jjgm",
                "TABKEY": "tab1",
                "jjlb": "ETF",
                "txtDm": code,
                "txtStart": start_date.isoformat(),
                "txtEnd": end_date.isoformat(),
                "PAGENO": "1",
            },
            "https://www.szse.cn/market/fund/volume/etf/index.html",
        )
        table = _find_szse_tab(payload, "tab1")
        if not table:
            continue
        metadata = table.get("metadata") or {}
        count = _number(metadata.get("recordcount"))
        data = table.get("data") or []
        if count is not None and count > len(data):
            raise ValueError("SZSE ETF share response is incomplete")
        for item in data:
            if not isinstance(item, dict):
                continue
            day = _date(item.get("size_date"))
            share_10k = _number(item.get("current_size"))
            if day is None or not start_date <= day <= end_date or share_10k is None:
                continue
            if str(item.get("fund_code") or "").strip() != code:
                continue
            result.append({
                "code": code,
                "name": str(item.get("security_short_name") or default_name),
                "date": day,
                "shares": share_10k * 10_000,
                "status": "源端返回；深交所说明 T 日晚值为参考、T+1 早间为准",
            })
    return result


def _local_trade_dates(repo: Any, start_date: date, end_date: date) -> list[date]:
    query = getattr(repo, "execute_all", None)
    if not callable(query):
        return []
    try:
        rows = query(
            """
            SELECT date FROM kline_daily
            WHERE date BETWEEN ? AND ?
            GROUP BY date
            ORDER BY date DESC
            LIMIT 10
            """,
            [start_date, end_date],
        )
    except Exception:  # noqa: BLE001 - local liquidity is optional
        logger.debug("market recap stock turnover dates unavailable", exc_info=True)
        return []
    return sorted({day for row in rows or [] if row and (day := _date(row[0]))
                   and start_date <= day <= end_date}, reverse=True)


def _turnover_by_date(repo: Any, start_date: date, end_date: date) -> dict[date, float]:
    query = getattr(repo, "execute_all", None)
    if not callable(query):
        return {}
    try:
        rows = query(
            """
            SELECT date, SUM(amount) FROM kline_daily
            WHERE date BETWEEN ? AND ?
            GROUP BY date
            ORDER BY date DESC
            LIMIT 10
            """,
            [start_date, end_date],
        )
    except Exception:  # noqa: BLE001 - local liquidity is optional
        logger.debug("market recap stock turnover unavailable", exc_info=True)
        return {}
    result = {}
    for row in rows or []:
        if row and len(row) >= 2:
            day, amount = _date(row[0]), _number(row[1])
            if day is not None and start_date <= day <= end_date and amount is not None:
                result[day] = amount
    return result


def _share_change_rows(rows: list[dict[str, Any]]) -> list[list[str]]:
    by_code: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        by_code.setdefault(row["code"], []).append(row)
    output = []
    for code in (*_SSE_ETFS.keys(), *_SZSE_ETFS.keys()):
        history = sorted(by_code.get(code, []), key=lambda item: item["date"])
        if len(history) < 2:
            continue
        oldest, latest = history[0], history[-1]
        change_yi = (latest["shares"] - oldest["shares"]) / 100_000_000
        if code in _SZSE_ETFS:
            status = "ETF深市返回；T日晚为参考、T+1早间为准"
        else:
            status = "ETF沪市返回；精确发布日期未披露"
        output.append([
            code,
            latest["name"],
            f"{oldest['date'].isoformat()} 至 {latest['date'].isoformat()}",
            f"{oldest['shares'] / 100_000_000:.2f}",
            f"{latest['shares'] / 100_000_000:.2f}",
            f"{change_yi:+.2f}",
            status,
        ])
    return output


def build_funds_sections(repo: Any, as_of: date) -> list[dict]:
    """Build the two-market margin and ETF-share evidence section.

    Network calls are read-only, restricted to fixed exchange hosts and a
    30-calendar-day lookback. ``as_of`` is applied to every trade/statistics
    date. Exchange publication timestamps are not exposed by the APIs, so the
    section reports fetch time and source-return status without inventing one.
    """
    start_date = as_of - timedelta(days=_MAX_LOOKBACK_DAYS)
    fetched_at = _now_bj().isoformat(timespec="minutes")
    try:
        sse_history = _sse_margin_history(start_date, as_of)
        sse_error = False
    except Exception:  # noqa: BLE001 - public source failures degrade explicitly
        logger.info("SSE margin source unavailable for recap date %s", as_of, exc_info=True)
        sse_history = []
        sse_error = True

    dates = sorted({item["date"] for item in sse_history}, reverse=True)
    if not dates:
        dates = _local_trade_dates(repo, start_date, as_of)
    share_dates = dates[:_MAX_SHARE_DATES]
    margin_dates = dates[:_MAX_MARGIN_DAYS]

    szse_margin: dict[date, dict[str, Any]] = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = {day: pool.submit(_szse_margin_day, day) for day in margin_dates}
        for day, future in futures.items():
            try:
                record = future.result()
            except Exception:  # noqa: BLE001 - isolate one exchange/date failure
                logger.info("SZSE margin source unavailable for %s", day, exc_info=True)
                record = None
            if record is not None:
                szse_margin[day] = record

    sse_shares: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = {day: pool.submit(_sse_etf_day, day) for day in share_dates}
        for day, future in futures.items():
            try:
                sse_shares.extend(future.result())
            except Exception:  # noqa: BLE001 - keep the margin section on partial outages
                logger.info("SSE ETF shares unavailable for %s", day, exc_info=True)

    szse_shares: list[dict[str, Any]] = []
    if share_dates:
        try:
            szse_shares = _szse_etf_history(min(share_dates), max(share_dates))
        except Exception:  # noqa: BLE001 - keep the margin section on partial outages
            logger.info("SZSE ETF share history unavailable", exc_info=True)

    local_turnover = _turnover_by_date(repo, start_date, as_of)
    sse_by_date = {item["date"]: item for item in sse_history}
    all_days = sorted(set(sse_by_date) | set(szse_margin) | set(local_turnover), reverse=True)[:_MAX_MARGIN_DAYS]

    rows = []
    for day in all_days:
        sh = sse_by_date.get(day) or {}
        sz = szse_margin.get(day) or {}
        sh_balance, sz_balance = _number(sh.get("balance")), _number(sz.get("balance"))
        state = "沪市返回" if sh else ("沪市请求失败" if sse_error else "沪市无记录")
        state += "；深市返回" if sz else "；深市无记录"
        rows.append([
            f"{day.isoformat()} · {state} · 发布时刻未披露",
            _yi(sh_balance),
            _yi(sh.get("financing_buy")),
            _yi(sh.get("net_buy")),
            _yi(sz_balance),
            _yi(sz.get("financing_buy")),
            _yi(sz.get("net_buy")),
            _yi(local_turnover.get(day)),
        ])

    etf_rows = _share_change_rows(sse_shares + szse_shares)
    margin_paragraphs = []
    if sse_history:
        margin_paragraphs.append(
            "沪市融资净买入按上交所融资买入额减融资偿还额计算。深交所汇总提供融资余额和融资买入额，"
            "不提供偿还额；深市及沪深合计融资净买入因此留空，不以余额变化代替。"
        )
    else:
        margin_paragraphs.append("上交所两融汇总暂不可用；融资余额与融资净买入缺失，不用本地成交额推断。")
    margin_paragraphs.append("股票日线成交额单独表示流动性，不等同于两融净买入或 ETF 申赎金额。")

    etf_paragraphs = []
    if etf_rows:
        etf_paragraphs.append("份额变化使用同一只 ETF 首末可核验份额相减，单位为亿份；份额变化不是申赎金额。")
    else:
        etf_paragraphs.append("指定区间内没有两次可对照的 ETF 份额记录，份额变化与申赎金额缺失。")

    source_note = (
        f"统计日期均不晚于 {as_of.isoformat()}；本次取数时间（北京时间）{fetched_at}。"
        "来源：上交所融资融券汇总 queryMargin.do、深交所融资融券汇总 1837_xxpl、"
        "上交所 ETF 规模 commonQuery.do、深交所 ETF 规模 scsj_fund_jjgm。"
        "接口未给出精确发布日期，状态仅说明本次是否返回记录；深交所 ETF 页面注明 T 日晚间规模为参考值，"
        "以 T+1 日早间更新为准。成交额来自本地股票日线，只作流动性参考。"
    )
    return [
        {
            "title": "两融与 ETF 申赎",
            "paragraphs": margin_paragraphs,
            "column_titles": [
                "交易日 / 源状态", "沪市融资余额（亿元）", "沪市融资买入额（亿元）",
                "沪市融资净买入（亿元）", "深市融资余额（亿元）", "深市融资买入额（亿元）",
                "深市融资净买入（亿元）", "股票日线成交额（亿元）",
            ],
            "rows": rows,
            "note": source_note,
        },
        {
            "title": "ETF 份额近五日变化",
            "paragraphs": etf_paragraphs,
            "column_titles": [
                "ETF 代码", "ETF 名称", "统计日期区间", "始份额（亿份）", "末份额（亿份）",
                "份额变化（亿份）", "源端发布状态",
            ],
            "rows": etf_rows,
            "note": source_note,
        },
    ]
