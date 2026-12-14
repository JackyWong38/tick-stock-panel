from __future__ import annotations

from datetime import date
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

_MODULE_PATH = Path(__file__).parents[1] / "dsa_rss_search.py"
_SPEC = spec_from_file_location("tsp_dsa_rss_search", _MODULE_PATH)
assert _SPEC and _SPEC.loader
rss_search = module_from_spec(_SPEC)
_SPEC.loader.exec_module(rss_search)


class _Response:
    def __init__(self, body: bytes) -> None:
        self.content = body
        self.headers = {"Content-Length": str(len(body))}

    def raise_for_status(self) -> None:
        return None


class _Session:
    def __init__(self, body: bytes) -> None:
        self.response = _Response(body)
        self.calls: list[dict] = []

    def get(self, url: str, **kwargs):
        self.calls.append({"url": url, **kwargs})
        return self.response


def test_google_news_uses_locale_proxy_source_and_published_date(monkeypatch) -> None:
    today = date(2026, 12, 14)
    monkeypatch.setattr(rss_search, "_date_window", lambda _days: (today, today))
    session = _Session(
        b'''<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0"><channel><item>
          <title>AI headline</title>
          <link>https://news.google.com/rss/articles/abc</link>
          <description>&lt;p&gt;Short &amp;amp; clear&lt;/p&gt;</description>
          <pubDate>Mon, 14 Dec 2026 02:00:00 GMT</pubDate>
          <source url="https://publisher.example">Publisher</source>
        </item></channel></rss>'''
    )

    rows = rss_search.search_google_news(session, "人工智能", 3, 5)

    assert rows == [
        {
            "title": "AI headline",
            "snippet": "Short & clear",
            "url": "https://news.google.com/rss/articles/abc",
            "source": "Publisher",
            "published_date": "2026-12-14T10:00:00+08:00",
        }
    ]
    call = session.calls[0]
    assert call["timeout"] == 6
    assert call["proxies"] == {
        "http": "http://127.0.0.1:10808",
        "https": "http://127.0.0.1:10808",
    }
    assert call["params"]["hl"] == "zh-CN"
    assert call["params"]["ceid"] == "CN:zh-Hans"
    assert call["params"]["q"] == "人工智能 when:3d"


def test_google_news_filters_invalid_rows(monkeypatch) -> None:
    today = date(2026, 12, 14)
    monkeypatch.setattr(rss_search, "_date_window", lambda _days: (today, today))
    session = _Session(
        b'''<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0" >
          <channel><item>
            <title>Valid headline</title>
            <link>https://publisher.example/story</link>
            <description>&lt;p&gt;Brief summary&lt;/p&gt;</description>
            <pubDate>Mon, 14 Dec 2026 02:00:00 GMT</pubDate>
            <source>Publisher</source>
          </item><item>
            <title>Unsafe link</title><link>javascript:alert(1)</link>
            <pubDate>Mon, 14 Dec 2026 02:00:00 GMT</pubDate>
          </item></channel>
        </rss>'''
    )

    rows = rss_search.search_google_news(session, "earnings", 1, 5)
    assert len(rows) == 1
    assert rows[0]["url"] == "https://publisher.example/story"
    assert session.calls[0]["params"]["ceid"] == "US:en"


def test_empty_input_skips_network_and_dtd_is_rejected() -> None:
    session = _Session(b"")
    assert rss_search.search_google_news(session, "  ", 7, 5) == []
    assert not session.calls

    malicious = _Session(
        b'<!DOCTYPE rss [<!ENTITY x "expanded">]><rss><channel/></rss>'
    )
    try:
        rss_search._feed_items(malicious.response)
    except ValueError as exc:
        assert "DTD and entity" in str(exc)
    else:
        raise AssertionError("DTD/entity declarations should be rejected")
