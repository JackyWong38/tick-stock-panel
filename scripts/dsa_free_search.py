"""Serve public news sources to DSA through its existing SearXNG client."""

from __future__ import annotations

import logging
import os
import re
from concurrent.futures import ThreadPoolExecutor, wait
from itertools import zip_longest
from threading import BoundedSemaphore

from fastapi import Request
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse

from dsa_finance_search import search_cninfo, search_eastmoney
from dsa_rss_search import search_google_news

_BASE_PATH = "/api/tsp-free-search"
_DAYS = {"day": 1, "week": 7, "month": 30, "year": 365}
_A_SHARE_QUERY = re.compile(r"^([\u3400-\u9fff][^\s\"]{0,39})\s+\d{6}(?:\.(?:SH|SZ|BJ))?(?:\s|$)", re.I)
_TOPIC_QUERY = re.compile(r'^"([^"]+)"\s+A股\s+最新消息\s+催化$')
_DOMESTIC = re.compile(r"[\u3400-\u9fff]|\b\d{6}\b")
_PUBLIC = re.compile(r"^(?:true|1|yes|on)$", re.I)
_POOL = ThreadPoolExecutor(max_workers=9, thread_name_prefix="dsa-public-news")
_SLOTS = BoundedSemaphore(3)
logger = logging.getLogger(__name__)


def search_base(port: int) -> str:
    return f"http://127.0.0.1:{port}{_BASE_PATH}"


def configure_search_environment(port: int) -> None:
    """Fill DSA's stock/topic search slot only when no SearXNG choice exists."""
    if os.environ.get("SEARXNG_BASE_URLS", "").strip() or _PUBLIC.fullmatch(
        os.environ.get("SEARXNG_PUBLIC_INSTANCES_ENABLED", "").strip()
    ):
        return
    os.environ["SEARXNG_BASE_URLS"] = search_base(port)
    bypass = os.environ.get("no_proxy") or os.environ.get("NO_PROXY") or ""
    hosts = [part.strip() for part in bypass.split(",") if part.strip()]
    for address in ("127.0.0.1", "localhost"):
        if address not in hosts:
            hosts.append(address)
    os.environ["NO_PROXY"] = os.environ["no_proxy"] = ",".join(hosts)


def _lookup(fn, query: str, days: int) -> list[dict]:
    import requests

    with requests.Session() as session:
        session.trust_env = False
        return fn(session, query, days, 10)


def search_news(query: str, days: int) -> tuple[list[dict], list[str], int]:
    """Return ranked rows, failed channels and the number of successful requests."""
    subject = _A_SHARE_QUERY.match(query) or _TOPIC_QUERY.fullmatch(query)
    subject_query = subject.group(1) if subject else query
    channels = []
    if _DOMESTIC.search(subject_query):
        channels.extend((("东方财富", search_eastmoney), ("巨潮资讯", search_cninfo)))
    channels.append(("Google 新闻", search_google_news))
    pending = [(name, _POOL.submit(_lookup, fn, subject_query, days)) for name, fn in channels]
    done, _ = wait([future for _, future in pending], timeout=7)
    batches: list[list[dict]] = []
    unavailable: list[str] = []
    for name, future in pending:
        if future not in done:
            future.cancel()
            unavailable.append(name)
            continue
        try:
            rows = future.result()
        except (OSError, ValueError) as exc:
            logger.info("DSA public search %s unavailable (%s)", name, type(exc).__name__)
            unavailable.append(name)
        else:
            batches.append(rows)

    seen_titles: set[str] = set()
    seen_urls: set[str] = set()
    results = []
    for group in zip_longest(*batches):
        for row in group:
            if row is None:
                continue
            title, url = row["title"], row["url"]
            # Google News adds a publisher suffix, which can otherwise duplicate the original.
            identity = " ".join(title.removesuffix(f" - {row['source']}").split()).casefold()
            if identity in seen_titles or url in seen_urls:
                continue
            seen_titles.add(identity)
            seen_urls.add(url)
            results.append({
                "title": title,
                "url": url,
                "content": f"{row['source']} · {row['snippet']}" if row["snippet"] else row["source"],
                "publishedDate": row["published_date"],
            })
    return results, unavailable, len(batches)


def install_search_api(app) -> None:
    @app.middleware("http")
    async def public_news(request: Request, call_next):
        if request.url.path != f"{_BASE_PATH}/search":
            return await call_next(request)
        if (
            not request.client or request.client.host not in {"127.0.0.1", "::1"}
            or "origin" in request.headers or "sec-fetch-site" in request.headers
        ):
            return JSONResponse({"error": "仅供本机 DSA 搜索使用"}, status_code=403)
        if request.method != "GET":
            return JSONResponse({"error": "仅支持 GET"}, status_code=405)
        query = " ".join(request.query_params.get("q", "").split())
        if not query or len(query) > 500:
            return JSONResponse({"error": "搜索词须为 1–500 字符"}, status_code=400)
        if not _SLOTS.acquire(blocking=False):
            return JSONResponse({"error": "本机新闻搜索繁忙"}, status_code=503)
        try:
            days = _DAYS.get(request.query_params.get("time_range", ""), 7)
            results, failed, available = await run_in_threadpool(search_news, query, days)
            if not available:
                return JSONResponse({"error": "免费搜索渠道暂不可用", "unresponsive_engines": failed}, status_code=502)
            return JSONResponse({"results": results, "unresponsive_engines": failed})
        finally:
            _SLOTS.release()
