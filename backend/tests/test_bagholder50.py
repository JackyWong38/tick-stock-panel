import asyncio
import hashlib
import json
from datetime import datetime

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.custom import bagholder50 as index


def _feed_payload():
    dates = ["2026-12-15", "2026-12-16", "2026-12-17", "2026-12-18", "2026-12-21"]
    calendar = {
        "source": "tushare.trade_cal",
        "coverage_start": dates[0],
        "coverage_end": dates[-1],
        "open_dates": dates,
    }
    calendar["sha256"] = hashlib.sha256(json.dumps(calendar, separators=(",", ":")).encode()).hexdigest()

    def ready(signal, trade):
        return {
            "status": "ready",
            "signal_date": signal,
            "trade_date": trade,
            "items": [
                {"ts_code": f"{rank:06d}.SZ", "name": f"样本{rank}", "today_return": -0.025,
                 "bagholder_rank": rank, "bagholder_score": (51 - rank) / 50}
                for rank in range(1, 51)
            ],
        }

    return {
        "schema_version": 1,
        "data_product": "bagholder50_agent_feed",
        "generated_at_utc": "2026-12-16T12:00:00Z",
        "canonical_url": index.FEED_URL,
        "index": {
            "data_end_date": dates[1],
            "constituent_count": 50,
            "summary": {
                "latest_date": dates[1], "latest_point": 0.1863, "annualized_return": -0.54,
                "recent_returns": {"1d": {"return": -0.025}},
            },
        },
        "selection_policy": {
            "timezone": "UTC+08:00", "market_close": "15:00:00",
            "expected_update_time": "20:00:00", "calendar": calendar,
        },
        "views": {
            "holdings_today": ready(dates[0], dates[1]),
            "avoid_tomorrow": ready(dates[1], dates[2]),
        },
    }


@pytest.mark.parametrize(("now", "selected", "statuses"), [
    ("2026-12-16T14:59:59+08:00", "holdings_today", ("ready", "ready")),
    ("2026-12-16T07:00:00+00:00", "avoid_tomorrow", ("ready", "ready")),
    ("2026-12-17T09:30:00+08:00", "holdings_today", ("ready", "not_ready")),
    ("2026-12-17T15:00:00+08:00", "avoid_tomorrow", ("ready", "not_ready")),
    ("2026-12-20T21:00:00+08:00", "avoid_tomorrow", ("not_ready", "not_ready")),
])
def test_published_list_must_match_exact_session(now, selected, statuses):
    feed = index._Feed.model_validate(_feed_payload())
    result = index._current_snapshot(feed, datetime.fromisoformat(now))
    assert result["selected_view"] == selected
    assert result["recent_returns"] == {"1d": -0.025, "5d": None, "20d": None}
    for view, status in zip(result["views"].values(), statuses, strict=True):
        assert view.status == status
        assert len(view.items) == (50 if status == "ready" else 0)


def test_rejects_inconsistent_calendar_and_constituents():
    payload = _feed_payload()
    payload["selection_policy"]["calendar"]["open_dates"].pop()
    with pytest.raises(ValidationError, match="calendar digest mismatch"):
        index._Feed.model_validate(payload)

    payload = _feed_payload()
    rows = payload["views"]["avoid_tomorrow"]["items"]
    rows[-1]["ts_code"] = rows[0]["ts_code"]
    with pytest.raises(ValidationError, match="duplicate constituent"):
        index._Feed.model_validate(payload)


def test_history_endpoint_caches_public_curve_and_rejects_bad_refresh(monkeypatch):
    payload = {"meta": {"post_publication_start_date": "2026-07-13"},
               "ohlc": [{"time": "2026-12-16", "close": 0.1863}]}
    paths = []

    async def download(url):
        paths.append(url)
        return json.dumps(payload).encode()

    monkeypatch.setattr(index, "_download", download)
    publication = index._Publication(index.HISTORY_URL, index._History.model_validate_json)
    monkeypatch.setattr(index, "_history", publication)
    app = FastAPI()
    app.include_router(index._router)
    with TestClient(app) as client:
        response = client.get("/api/custom/bagholder50/history")
        assert response.status_code == 200
        assert response.json() == {
            "points": [{"date": "2026-12-16", "close": 0.1863}],
            "publication_start": "2026-07-13",
        }
        payload["ohlc"] = []
        assert client.get("/api/custom/bagholder50/history").status_code == 200
        assert paths == [index.HISTORY_URL]
        publication.expires_at = 0
        assert client.get("/api/custom/bagholder50/history").status_code == 502


def test_concurrent_reads_share_the_same_publication(monkeypatch):
    calls = []

    async def download(url):
        calls.append(url)
        await asyncio.sleep(0)
        return json.dumps(_feed_payload()).encode()

    async def read():
        publication = index._Publication(index.FEED_URL, index._Feed.model_validate_json)
        return await asyncio.gather(publication.get(), publication.get())

    monkeypatch.setattr(index, "_download", download)
    first, second = asyncio.run(read())
    assert first is second
    assert calls == [index.FEED_URL]


@pytest.mark.parametrize("status", [302, 200])
def test_download_rejects_redirect_and_oversized_response(monkeypatch, status):
    def upstream(request):
        assert str(request.url) == index.FEED_URL
        return httpx.Response(status, content=b"x" * (index.MAX_BYTES + 1),
                              headers={"Location": "https://example.invalid/"})

    async_client = httpx.AsyncClient
    monkeypatch.setattr(index.httpx, "AsyncClient", lambda **kwargs: async_client(
        transport=httpx.MockTransport(upstream), follow_redirects=kwargs["follow_redirects"],
    ))
    with pytest.raises(httpx.HTTPStatusError if status == 302 else ValueError):
        asyncio.run(index._download(index.FEED_URL))
