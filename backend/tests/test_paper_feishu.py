from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import auth, settings
from app.market_time import CN_TZ
from app.services import paper_feishu, preferences, quote_service, webhook_adapter
from app.strategy import paper

PATH = "/api/settings/preferences/paper-feishu-push"
HOOK = webhook_adapter.FEISHU_HOOK_PREFIX + "fake-test-hook"
SYMBOL = "600519.SH"


@pytest.fixture
def isolated_preferences(tmp_path, monkeypatch):
    preferences._invalidate_cache()
    monkeypatch.setattr(preferences, "_path", lambda: tmp_path / "preferences.json")
    yield
    preferences._invalidate_cache()


def test_selection_validates_atomically_and_does_not_follow_recreated_accounts(tmp_path, monkeypatch, isolated_preferences):
    monkeypatch.setattr(auth.auth, "is_configured", lambda: False)
    app = FastAPI()
    app.include_router(settings.router)
    app.state.repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    client = TestClient(app, base_url="http://localhost", client=("127.0.0.1", 5000))
    assert client.get(PATH).json() == {"account_ids": [], "webhook_configured": False}
    assert client.put(PATH, json={"account_ids": []}, headers={"Authorization": "Bearer fake"}).status_code == 403

    preferences.save({"feishu_webhook_url": HOOK, "feishu_webhook_secret": "must-not-be-returned"})
    paper.create_account(tmp_path, 100_000, account_id="alpha")
    paper.create_account(tmp_path, 100_000, account_id="beta")
    expected = {"account_ids": ["alpha"], "webhook_configured": True}
    assert client.put(PATH, json={"account_ids": ["alpha", "alpha"]}).json() == expected
    assert client.put(PATH, json={"account_ids": ["beta", "unknown"]}).status_code == 400
    assert client.put(PATH, json={"account_ids": ["../alpha"]}).status_code == 400
    assert client.get(PATH).json() == expected

    deleted, error = paper.delete_account(tmp_path, "alpha")
    assert deleted and error is None
    monkeypatch.setattr(paper, "cn_now", lambda: datetime(2026, 9, 25, tzinfo=CN_TZ))
    paper.create_account(tmp_path, 100_000, account_id="alpha")
    assert client.get(PATH).json() == {"account_ids": [], "webhook_configured": True}
    assert client.put(PATH, json={"account_ids": ["beta"]}).json()["account_ids"] == ["beta"]
    assert client.put(PATH, json={"account_ids": []}).json()["account_ids"] == []


def test_only_selected_new_intraday_and_settlement_fills_enqueue(tmp_path, monkeypatch, isolated_preferences):
    first = datetime(2026, 9, 24, 10, 5, 15, tzinfo=CN_TZ)
    next_day = date(2026, 9, 25)
    monkeypatch.setattr(paper, "cn_now", lambda: first)
    monkeypatch.setattr(paper, "cn_today", first.date)
    monkeypatch.setattr(paper, "read_daily_bar", lambda *_: {"open": 11.0, "close": 11.0})
    submit = Mock()
    monkeypatch.setattr(quote_service, "submit_webhook", submit)
    preferences.save({"feishu_webhook_url": HOOK, "feishu_webhook_secret": "fake-secret"})
    paper.create_account(tmp_path, 100_000, account_id="alpha", name="精选账户")
    paper.create_account(tmp_path, 100_000, account_id="beta")
    paper_feishu.save_selection(tmp_path, ["alpha"])

    events = []
    for account in ("beta", "alpha"):
        order, error = paper.create_order(tmp_path, SYMBOL, "buy", qty=100, ref_price=10, account_id=account)
        assert order and error is None
        assert submit.call_count == 0
        events += paper.evaluate_intraday(tmp_path, {SYMBOL: 10}, account_id=account)
    assert len(events) == 2 and submit.call_count == 1
    action, url, title, body, secret = submit.call_args.args
    assert (action, url, title, secret) == (webhook_adapter.send_feishu, HOOK, "模拟盘买入成交", "fake-secret")
    assert all(value in body for value in ("精选账户（alpha）", SYMBOL, "100 股 × 10.005", "10:05:15+08:00", "手动下单"))

    before_open = datetime(2026, 9, 25, 8, 0, tzinfo=CN_TZ)
    monkeypatch.setattr(paper, "cn_now", lambda: before_open)
    monkeypatch.setattr(paper, "cn_today", before_open.date)
    sell, error = paper.create_order(
        tmp_path, SYMBOL, "sell", qty=100, order_type="next_open", account_id="alpha",
        source="strategy-exec:token:take_profit",
        trade_reason={"code": "take_profit", "label": "止盈卖出", "strategy_name": "示例策略",
                      "detail": "触发价 10.8 元", "signal_labels": ["跌破分时均线"]},
    )
    assert sell and error is None, error
    assert paper.settle_day(tmp_path, next_day.isoformat(), "alpha")["filled"] == 1
    assert submit.call_count == 2
    _, _, title, body, _ = submit.call_args.args
    assert title == "模拟盘卖出成交"
    assert "09:30:00+08:00（开收盘撮合时刻）" in body and "示例策略 · 止盈卖出" in body
    assert "触发价 10.8 元" in body and "命中卖点 跌破分时均线" in body

    assert paper.settle_day(tmp_path, next_day.isoformat(), "alpha")["filled"] == 0
    assert len(paper.day_fill_events(tmp_path, next_day.isoformat(), "alpha")) == 1
    paper.rebuild_positions(tmp_path, "alpha")
    old_submit = Mock()
    monkeypatch.setattr(quote_service, "_WEBHOOK_EXECUTOR", old_submit)
    quote_service.QuoteService._maybe_send_paper_webhook(None, events)
    old_submit.submit.assert_not_called()
    assert submit.call_count == 2


def test_unconfigured_or_failing_delivery_preserves_fills(tmp_path, monkeypatch, isolated_preferences):
    paper.create_account(tmp_path, 100_000)
    paper_feishu.save_selection(tmp_path, [paper.DEFAULT_ACCOUNT_ID])
    submit = Mock(side_effect=RuntimeError("executor closed"))
    monkeypatch.setattr(quote_service, "submit_webhook", submit)
    for configured in (False, True):
        if configured:
            preferences.set_feishu_webhook_url(HOOK)
        order, error = paper.create_order(tmp_path, SYMBOL, "buy", qty=100, ref_price=10)
        assert order and error is None
        assert len(paper.evaluate_intraday(tmp_path, {SYMBOL: 10})) == 1
        assert submit.call_count == int(configured)
        assert paper.get_order(tmp_path, order["id"])["status"] == "filled"
    assert paper.load_positions(tmp_path)[SYMBOL]["qty"] == 200
