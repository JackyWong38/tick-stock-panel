"""Unauthenticated public search adapters used by the TSP/DSA integration."""

from __future__ import annotations

import json
import re
import unicodedata
from datetime import date, datetime, timedelta
from html.parser import HTMLParser
from urllib.parse import urlencode, urlparse
from zoneinfo import ZoneInfo

EASTMONEY_SEARCH_URL = "https://search-api-web.eastmoney.com/search/jsonp"
CNINFO_SEARCH_URL = "https://www.cninfo.com.cn/new/hisAnnouncement/query"
_CN_TZ = ZoneInfo("Asia/Shanghai")
_TIMEOUT_SECONDS = 6
_USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0 Safari/537.36"
_INTENT_WORDS = re.compile(
    r"请帮我|请问|请帮|帮我|请|搜索一下|查一下|查下|搜一下|搜索|查找|查询|检索|找一下|看看|"
    r"最新(?:消息|新闻|资讯|公告)?|最近(?:消息|新闻|资讯|公告)?|相关(?:消息|新闻|资讯|公告)?|"
    r"公司动态|公告信息|业绩(?:情况|表现|公告|预告)?|公司公告|公告|预告|新闻资讯|新闻|消息|资讯|"
    r"股份有限公司|有限责任公司|有限公司|股票|个股|公司|有无|有没有|是否有|一下",
    re.IGNORECASE,
)
_CNINFO_PDF_PATH = re.compile(r"finalpage/[0-9-]+/[0-9]+\.pdf", re.IGNORECASE)


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._ignored = 0

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag.lower() in {"script", "style"}:
            self._ignored += 1

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in {"script", "style"} and self._ignored:
            self._ignored -= 1

    def handle_data(self, data: str) -> None:
        if not self._ignored:
            self.parts.append(data)


def _plain_text(value: object, *, max_length: int = 600) -> str:
    text = str(value or "")
    parser = _TextExtractor()
    parser.feed(text)
    parser.close()
    text = " ".join(parser.parts)
    text = " ".join(text.split())
    return text[:max_length]


def _http_url(value: object) -> str:
    candidate = str(value or "").strip()
    parsed = urlparse(candidate)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        return ""
    return candidate


def _search_keyword(query: str) -> str:
    """Remove DSA request boilerplate while retaining stock names and themes."""
    normalized = unicodedata.normalize("NFKC", str(query or "")).strip()
    normalized = _INTENT_WORDS.sub(" ", normalized)
    normalized = re.sub(r"[^\w\u3400-\u9fff]+", " ", normalized, flags=re.UNICODE)
    return " ".join(normalized.split()).strip()


def _parse_published(value: object) -> tuple[date, str] | None:
    """Return Beijing calendar date and an ISO value without inventing a time."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)) or (
        isinstance(value, str) and value.strip().isdigit()
    ):
        try:
            stamp = float(value)
            if stamp > 10_000_000_000:
                stamp /= 1000
            parsed = datetime.fromtimestamp(stamp, _CN_TZ)
            return parsed.date(), parsed.isoformat(timespec="seconds")
        except (OverflowError, OSError, ValueError):
            return None

    text = str(value).strip()
    if not text:
        return None
    if len(text) <= 10:
        try:
            parsed_date = date.fromisoformat(text.replace("/", "-"))
        except ValueError:
            parsed_date = None
        if parsed_date is not None:
            return parsed_date, parsed_date.isoformat()
    try:
        parsed_dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        parsed_dt = None
    if parsed_dt is not None:
        if parsed_dt.tzinfo is None:
            parsed_dt = parsed_dt.replace(tzinfo=_CN_TZ)
        parsed_dt = parsed_dt.astimezone(_CN_TZ)
        return parsed_dt.date(), parsed_dt.isoformat(timespec="seconds")
    try:
        parsed_date = date.fromisoformat(text[:10].replace("/", "-"))
    except ValueError:
        return None
    return parsed_date, parsed_date.isoformat()


def _date_window(days: int) -> tuple[date, date]:
    today = datetime.now(_CN_TZ).date()
    return today - timedelta(days=days - 1), today


def _within_window(published: date, start: date, end: date) -> bool:
    return start <= published <= end


def _clean_limit(days: int, limit: int) -> tuple[int, int]:
    days = int(days)
    limit = int(limit)
    if days < 1 or limit < 1:
        return 0, 0
    return min(days, 3650), min(limit, 300)


def _eastmoney_payload(response) -> dict:
    response.raise_for_status()
    body = response.text.strip()
    if body.startswith("{"):
        payload = json.loads(body)
    else:
        match = re.fullmatch(r"[\w$.]+\s*\((.*)\)\s*;?", body, flags=re.DOTALL)
        if not match:
            raise ValueError("unexpected Eastmoney JSONP response")
        payload = json.loads(match.group(1))
    if not isinstance(payload, dict):
        raise ValueError("unexpected Eastmoney search response")
    return payload


def _eastmoney_rows(payload: dict, start: date, end: date, limit: int) -> list[dict]:
    result = payload.get("result") or {}
    if not isinstance(result, dict):
        return []
    items = result.get("cmsArticleWebOld") or result.get("cmsArticle") or []
    rows: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        title = _plain_text(item.get("title"))
        link = _http_url(item.get("url") or item.get("articleUrl"))
        published = _parse_published(item.get("date") or item.get("showTime"))
        if not title or not link or published is None:
            continue
        published_day, published_iso = published
        if not _within_window(published_day, start, end):
            continue
        key = (link, title)
        if key in seen:
            continue
        seen.add(key)
        rows.append(
            {
                "title": title,
                "snippet": _plain_text(item.get("content") or item.get("digest")),
                "url": link,
                "source": "东方财富",
                "published_date": published_iso,
            }
        )
        if len(rows) >= limit:
            break
    return rows


def search_eastmoney(session, query: str, days: int, limit: int) -> list[dict]:
    """Search Eastmoney public CMS news without an API key."""
    days, limit = _clean_limit(days, limit)
    keyword = _search_keyword(query)
    if not days or not limit or not keyword:
        return []
    start, end = _date_window(days)
    params = {
        "uid": "",
        "keyword": keyword,
        "type": ["cmsArticleWebOld"],
        "client": "web",
        "clientType": "web",
        "clientVersion": "curr",
        "params": {
            "cmsArticleWebOld": {
                "searchScope": "default",
                "sort": "default",
                "pageIndex": 1,
                "pageSize": min(limit, 100),
                "preTag": "<em>",
                "postTag": "</em>",
            }
        },
    }
    response = session.get(
        EASTMONEY_SEARCH_URL,
        params={
            "cb": "jQuery_dsa_finance_1",
            "param": json.dumps(params, ensure_ascii=False),
        },
        headers={"User-Agent": _USER_AGENT, "Referer": "https://so.eastmoney.com/"},
        timeout=_TIMEOUT_SECONDS,
    )
    return _eastmoney_rows(_eastmoney_payload(response), start, end, limit)


def _cninfo_item_url(item: dict) -> str:
    path = str(item.get("adjunctUrl") or "").strip().lstrip("/")
    if _CNINFO_PDF_PATH.fullmatch(path):
        return f"https://static.cninfo.com.cn/{path}"
    announcement_id = str(item.get("announcementId") or "")
    stock_code = str(item.get("secCode") or "")
    if announcement_id.isdigit() and re.fullmatch(r"\d{6}", stock_code):
        return "https://www.cninfo.com.cn/new/disclosure/detail?" + urlencode(
            {
                "stockCode": stock_code,
                "announcementId": announcement_id,
            }
        )
    return _http_url(item.get("url"))


def _cninfo_rows(items, start: date, end: date, limit: int) -> list[dict]:
    rows: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for item in items or []:
        if not isinstance(item, dict):
            continue
        title = _plain_text(item.get("announcementTitle") or item.get("title"))
        link = _cninfo_item_url(item)
        published = _parse_published(
            item.get("announcementTime") or item.get("announcementDate")
        )
        if not title or not link or published is None:
            continue
        published_day, published_iso = published
        if not _within_window(published_day, start, end):
            continue
        key = (link, title)
        if key in seen:
            continue
        seen.add(key)
        rows.append(
            {
                "title": title,
                "snippet": _plain_text(
                    item.get("announcementContent") or item.get("content")
                ),
                "url": link,
                "source": "巨潮资讯",
                "published_date": published_iso,
            }
        )
        if len(rows) >= limit:
            break
    return rows


def search_cninfo(session, query: str, days: int, limit: int) -> list[dict]:
    """Search CNINFO public announcements by one cleaned keyword."""
    days, limit = _clean_limit(days, limit)
    keyword = _search_keyword(query)
    if not days or not limit or not keyword:
        return []
    start, end = _date_window(days)
    page_size = min(limit, 30)
    page_limit = max(1, (limit + page_size - 1) // page_size)
    rows: list[dict] = []
    headers = {
        "User-Agent": _USER_AGENT,
        "Referer": "https://www.cninfo.com.cn/new/disclosure",
        "Origin": "https://www.cninfo.com.cn",
    }
    for page in range(1, page_limit + 1):
        response = session.post(
            CNINFO_SEARCH_URL,
            data={
                "pageNum": page,
                "pageSize": page_size,
                "column": "szse",
                "tabName": "fulltext",
                "plate": "",
                "stock": "",
                "searchkey": keyword,
                "secid": "",
                "category": "",
                "trade": "",
                "seDate": f"{start.isoformat()}~{end.isoformat()}",
                "sortName": "time",
                "sortType": "desc",
                "isHLtitle": "true",
            },
            headers=headers,
            timeout=_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict):
            raise ValueError("unexpected CNINFO search response")
        announcements = payload.get("announcements") or []
        rows.extend(_cninfo_rows(announcements, start, end, limit - len(rows)))
        if len(rows) >= limit or not payload.get("hasMore"):
            break
    return rows[:limit]
