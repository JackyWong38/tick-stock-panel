"""Unauthenticated RSS search adapters for the DSA integration."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from urllib.parse import urlparse
from zoneinfo import ZoneInfo


GOOGLE_NEWS_SEARCH_URL = "https://news.google.com/rss/search"
_CN_TZ = ZoneInfo("Asia/Shanghai")
_TIMEOUT_SECONDS = 6
_MAX_FEED_BYTES = 2 * 1024 * 1024
_MAX_RESULTS = 100
_PROXIES = {"http": "http://127.0.0.1:10808", "https": "http://127.0.0.1:10808"}
_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "Chrome/131.0 Safari/537.36"
)
_CJK_RE = re.compile(r"[\u3400-\u9fff]")
_FORBIDDEN_XML_DECLARATION = re.compile(r"<!\s*(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)


class _HTMLText(HTMLParser):
    """Extract only the short description included in the RSS item."""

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


def _plain_text(value: object, max_length: int = 600) -> str:
    parser = _HTMLText()
    try:
        parser.feed(str(value or ""))
        parser.close()
        text = " ".join(parser.parts)
    except Exception:
        text = str(value or "")
    return " ".join(text.split())[:max_length]


def _http_url(value: object) -> str:
    candidate = str(value or "").strip()
    if not candidate or any(ord(char) < 0x20 or char.isspace() for char in candidate):
        return ""
    try:
        parsed = urlparse(candidate)
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
            return ""
        if parsed.username is not None or parsed.password is not None:
            return ""
        # Accessing port also validates malformed bracket/port syntax.
        _ = parsed.port
    except ValueError:
        return ""
    return candidate


def _locale(query: str) -> tuple[str, str, str]:
    if _CJK_RE.search(query):
        return "zh-CN", "CN", "CN:zh-Hans"
    return "en-US", "US", "US:en"


def _clean_inputs(days: int, limit: int) -> tuple[int, int]:
    days = int(days)
    limit = int(limit)
    if days < 1 or limit < 1:
        return 0, 0
    return min(days, 3650), min(limit, _MAX_RESULTS)


def _date_window(days: int) -> tuple[date, date]:
    today = datetime.now(_CN_TZ).date()
    return today - timedelta(days=days - 1), today


def _published(value: str) -> tuple[date, str] | None:
    text = value.strip()
    if not text:
        return None
    try:
        parsed = parsedate_to_datetime(text)
    except (TypeError, ValueError, OverflowError):
        parsed = None
    if parsed is None:
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            parsed = None
    if parsed is None:
        try:
            day = date.fromisoformat(text[:10].replace("/", "-"))
        except ValueError:
            return None
        return day, day.isoformat()
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=_CN_TZ)
    parsed = parsed.astimezone(_CN_TZ)
    return parsed.date(), parsed.isoformat(timespec="seconds")


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].rsplit(":", 1)[-1].lower()


def _child_text(element: ET.Element, name: str) -> str:
    target = name.lower()
    for child in element:
        if _local_name(child.tag) == target:
            return "".join(child.itertext()).strip()
    return ""


def _child(element: ET.Element, name: str) -> ET.Element | None:
    target = name.lower()
    return next((child for child in element if _local_name(child.tag) == target), None)


def _checked_xml(response) -> bytes:
    response.raise_for_status()
    declared_size = response.headers.get("Content-Length")
    if declared_size and declared_size.isdigit() and int(declared_size) > _MAX_FEED_BYTES:
        raise ValueError("news RSS feed is too large")
    body = response.content
    if not isinstance(body, bytes):
        body = str(body).encode("utf-8")
    if not body or len(body) > _MAX_FEED_BYTES:
        raise ValueError("news RSS feed is empty or too large")

    # RSS providers return UTF-8; also inspect UTF-16 BOM feeds before handing
    # them to ElementTree, which otherwise accepts internal entity declarations.
    try:
        if body.startswith((b"\xff\xfe", b"\xfe\xff")):
            xml_text = body.decode("utf-16")
        else:
            xml_text = body.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError("news RSS feed is not valid UTF-8 XML") from exc
    if _FORBIDDEN_XML_DECLARATION.search(xml_text):
        raise ValueError("DTD and entity declarations are not allowed in news RSS")
    return body


def _feed_items(response) -> list[ET.Element]:
    body = _checked_xml(response)
    try:
        root = ET.fromstring(body)
    except ET.ParseError as exc:
        raise ValueError("unexpected news RSS XML") from exc
    if _local_name(root.tag) != "rss":
        raise ValueError("news response is not an RSS feed")
    channel = _child(root, "channel")
    if channel is None:
        raise ValueError("news RSS feed has no channel")
    return [child for child in channel if _local_name(child.tag) == "item"]


def _rows(items: list[ET.Element], provider: str, start: date, end: date, limit: int) -> list[dict]:
    rows: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for item in items:
        title = _plain_text(_child_text(item, "title"), 400)
        link = _http_url(_child_text(item, "link"))
        published = _published(_child_text(item, "pubDate"))
        if not title or not link or published is None:
            continue
        published_day, published_iso = published
        if not start <= published_day <= end:
            continue
        key = (link, title)
        if key in seen:
            continue
        seen.add(key)

        source_element = _child(item, "source")
        source = _plain_text("".join(source_element.itertext()), 120) if source_element is not None else ""
        if not source:
            source = _child_text(item, "source")
        snippet = _plain_text(_child_text(item, "description"))
        rows.append({
            "title": title,
            "snippet": snippet,
            "url": link,
            "source": source or provider,
            "published_date": published_iso,
        })
        if len(rows) >= limit:
            break
    return rows


def _request_feed(session, url: str, params: dict[str, str]):
    return session.get(
        url,
        params=params,
        headers={"User-Agent": _USER_AGENT, "Accept": "application/rss+xml, application/xml;q=0.9, */*;q=0.8"},
        timeout=_TIMEOUT_SECONDS,
        proxies=_PROXIES,
    )


def search_google_news(session, query: str, days: int, limit: int) -> list[dict]:
    """Search the public Google News RSS feed without an API key."""
    days, limit = _clean_inputs(days, limit)
    query = str(query or "").strip()[:500]
    if not days or not limit or not query:
        return []
    hl, gl, ceid = _locale(query)
    start, end = _date_window(days)
    response = _request_feed(
        session,
        GOOGLE_NEWS_SEARCH_URL,
        {"q": f"{query} when:{days}d", "hl": hl, "gl": gl, "ceid": ceid},
    )
    return _rows(_feed_items(response), "Google News", start, end, limit)
