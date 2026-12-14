from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from zoneinfo import ZoneInfo

_MODULE_PATH = Path(__file__).parents[1] / "dsa_finance_search.py"
_SPEC = spec_from_file_location("tsp_dsa_finance_search", _MODULE_PATH)
assert _SPEC and _SPEC.loader
finance_search = module_from_spec(_SPEC)
_SPEC.loader.exec_module(finance_search)


class _Response:
    def __init__(self, *, text: str = "", data: dict | None = None) -> None:
        self.text = text
        self._data = data

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict:
        return self._data or {}


class _Session:
    def __init__(
        self,
        *,
        get_response: _Response | None = None,
        post_response: _Response | None = None,
    ) -> None:
        self.get_response = get_response
        self.post_response = post_response
        self.get_calls: list[dict] = []
        self.post_calls: list[dict] = []

    def get(self, url: str, **kwargs):
        self.get_calls.append({"url": url, **kwargs})
        return self.get_response

    def post(self, url: str, **kwargs):
        self.post_calls.append({"url": url, **kwargs})
        return self.post_response


def test_search_keyword_keeps_company_and_theme_terms() -> None:
    assert (
        finance_search._search_keyword("请帮我查询宁德时代业绩公告最新消息")
        == "宁德时代"
    )
    assert finance_search._search_keyword("人工智能最新消息") == "人工智能"


def test_search_eastmoney_parses_jsonp_and_filters_bad_or_old_rows(monkeypatch) -> None:
    today = date(2026, 12, 14)
    monkeypatch.setattr(
        finance_search, "_date_window", lambda _days: (today - timedelta(days=6), today)
    )
    payload = {
        "result": {
            "cmsArticleWebOld": [
                {
                    "title": "宁德时代 <em>公告</em>",
                    "content": "<p>营收&amp;利润</p><script>ignore()</script>",
                    "date": "2026-12-14 10:30:00",
                    "url": "https://finance.eastmoney.com/a/1.html",
                },
                {
                    "title": "旧报道",
                    "date": "2020-01-01",
                    "url": "https://finance.eastmoney.com/a/old.html",
                },
                {
                    "title": "不安全链接",
                    "date": "2026-12-14",
                    "url": "javascript:alert(1)",
                },
            ]
        }
    }
    session = _Session(
        get_response=_Response(
            text=f"callback({json.dumps(payload, ensure_ascii=False)});"
        )
    )

    rows = finance_search.search_eastmoney(
        session, "请帮我查询宁德时代业绩公告最新消息", 7, 5
    )

    assert rows == [
        {
            "title": "宁德时代 公告",
            "snippet": "营收&利润",
            "url": "https://finance.eastmoney.com/a/1.html",
            "source": "东方财富",
            "published_date": "2026-12-14T10:30:00+08:00",
        }
    ]
    call = session.get_calls[0]
    assert call["timeout"] == 6
    assert call["params"]["param"]
    assert json.loads(call["params"]["param"])["keyword"] == "宁德时代"


def test_search_cninfo_posts_one_keyword_and_preserves_announcement_time(
    monkeypatch,
) -> None:
    today = date(2026, 12, 14)
    monkeypatch.setattr(
        finance_search, "_date_window", lambda _days: (today - timedelta(days=2), today)
    )
    stamp = int(
        datetime(2026, 12, 14, 9, 5, tzinfo=ZoneInfo("Asia/Shanghai")).timestamp()
        * 1000
    )
    session = _Session(
        post_response=_Response(
            data={
                "announcements": [
                    {
                        "announcementId": "1234567890",
                        "announcementTitle": "宁德时代 <b>年度报告</b>",
                        "announcementTime": stamp,
                        "adjunctUrl": "finalpage/2026-12-14/1234567890.PDF",
                        "secCode": "300750",
                    }
                ],
                "hasMore": False,
            }
        )
    )

    rows = finance_search.search_cninfo(session, "宁德时代最新公告", 3, 10)

    assert rows == [
        {
            "title": "宁德时代 年度报告",
            "snippet": "",
            "url": "https://static.cninfo.com.cn/finalpage/2026-12-14/1234567890.PDF",
            "source": "巨潮资讯",
            "published_date": "2026-12-14T09:05:00+08:00",
        }
    ]
    call = session.post_calls[0]
    assert call["timeout"] == 6
    assert call["data"]["searchkey"] == "宁德时代"
    assert call["data"]["seDate"] == "2026-12-12~2026-12-14"


def test_empty_or_unusable_query_skips_network() -> None:
    session = _Session()
    assert finance_search.search_eastmoney(session, "公告最新消息", 7, 10) == []
    assert finance_search.search_cninfo(session, "", 7, 10) == []
    assert not session.get_calls
    assert not session.post_calls
