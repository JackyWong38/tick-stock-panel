import importlib
import os
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


@pytest.fixture
def gateway(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[1]))
    return importlib.import_module("dsa_free_search")


def test_setup_keeps_manual_searxng_and_adds_local_default(monkeypatch, gateway):
    monkeypatch.setenv("SEARXNG_BASE_URLS", "https://searx.example")
    monkeypatch.setenv("SEARXNG_PUBLIC_INSTANCES_ENABLED", "false")
    gateway.configure_search_environment(3020)
    assert os.environ["SEARXNG_BASE_URLS"] == "https://searx.example"
    monkeypatch.delenv("SEARXNG_BASE_URLS")
    monkeypatch.setenv("SEARXNG_PUBLIC_INSTANCES_ENABLED", "true")
    gateway.configure_search_environment(3020)
    assert "SEARXNG_BASE_URLS" not in os.environ
    monkeypatch.setenv("SEARXNG_PUBLIC_INSTANCES_ENABLED", "false")
    monkeypatch.setenv("NO_PROXY", "already.example")
    monkeypatch.setenv("no_proxy", "already.example")
    gateway.configure_search_environment(3020)
    assert os.environ["SEARXNG_BASE_URLS"] == "http://127.0.0.1:3020/api/tsp-free-search"
    assert os.environ["NO_PROXY"] == "already.example,127.0.0.1,localhost"


def test_news_api_preserves_results_when_one_source_fails(monkeypatch, gateway):
    def lookup(fn, query, days):
        assert query == "贵州茅台"
        assert days == 7
        if fn is gateway.search_cninfo:
            raise OSError("upstream unavailable")
        direct = fn is gateway.search_eastmoney
        return [{
            "title": "贵州茅台公告" if direct else "贵州茅台公告 - 东方财富",
            "url": "https://finance.eastmoney.com/article" if direct else "https://news.google.com/rss/articles/copy",
            "source": "东方财富", "snippet": "", "published_date": "2026-12-14",
        }]

    monkeypatch.setattr(gateway, "_lookup", lookup)
    app = FastAPI()
    gateway.install_search_api(app)
    with TestClient(app, client=("127.0.0.1", 12345)) as client:
        response = client.get("/api/tsp-free-search/search", params={
            "q": "贵州茅台 600519 股票 最新消息", "format": "json", "time_range": "week",
        })
        assert response.status_code == 200
        assert response.json() == {
            "results": [{
                "title": "贵州茅台公告", "url": "https://finance.eastmoney.com/article",
                "content": "东方财富", "publishedDate": "2026-12-14",
            }],
            "unresponsive_engines": ["巨潮资讯"],
        }
        assert client.get("/api/tsp-free-search/search", params={"q": "   "}).status_code == 400
        assert client.get("/api/tsp-free-search/search", params={"q": "x"},
                          headers={"origin": "https://external.example"}).status_code == 403
