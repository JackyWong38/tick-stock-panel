from __future__ import annotations

from datetime import date
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.auth import require_management
from app.custom.real_holdings.routes import build_router
from app.custom.real_holdings.service import HoldingsStore, deliver_feishu_notification


def position(symbol="600000.SH", quantity=100, **extra):
    return {
        "symbol": symbol,
        "name": extra.pop("name", "浦发银行"),
        "quantity": quantity,
        "cost_price": extra.pop("cost_price", 10.0),
        "market_price": extra.pop("market_price", 11.0),
        **extra,
    }


def test_snapshots_compare_closest_earlier_date_and_mark_baseline(tmp_path: Path):
    store = HoldingsStore(tmp_path)
    first = store.confirm_snapshot(
        "main", date(2026, 1, 2), [position()], None, feishu_configured=False
    )
    assert first["comparison"] == {"is_baseline": True, "prior_date": None, "changes": []}
    assert any("首个快照" in line for line in first["review"]["weaknesses"])

    store.confirm_snapshot(
        "main", date(2026, 1, 9), [position(quantity=130), position("000001.SZ", 50)],
        None, feishu_configured=False,
    )
    store.confirm_snapshot(
        "main", date(2026, 1, 5), [position(quantity=110)], None, feishu_configured=False
    )

    latest = store.get_snapshot("main", date(2026, 1, 9))
    assert latest is not None
    assert latest["comparison"]["prior_date"] == "2026-01-05"
    assert latest["comparison"]["is_baseline"] is False
    assert latest["comparison"]["changes"] == [
        {
            "symbol": "000001.SZ",
            "name": "浦发银行",
            "prior_quantity": 0,
            "current_quantity": 50,
            "quantity_delta": 50,
            "change": "增加",
        },
        {
            "symbol": "600000.SH",
            "name": "浦发银行",
            "prior_quantity": 110,
            "current_quantity": 130,
            "quantity_delta": 20,
            "change": "增加",
        },
    ]
    assert any("2026-01-05 至 2026-01-09（4 个自然日）" in line for line in latest["review"]["notes"])
    assert any("不能据此推断成交" in line for line in latest["review"]["notes"])


def test_notification_is_at_most_once_per_account_date_and_correction_is_explicit(tmp_path: Path):
    store = HoldingsStore(tmp_path)
    store.confirm_snapshot(
        "main", date(2026, 2, 1), [position(quantity=100)], None, feishu_configured=False
    )
    first = store.confirm_snapshot(
        "main", date(2026, 2, 2), [position(quantity=125)], None, feishu_configured=True
    )
    assert first["notification"]["status"] == "queued"
    payload = store.claim_notification("main", date(2026, 2, 2))
    assert payload and "持仓日期：2026-02-02" in payload["body"]
    assert "比较区间：2026-02-01 至 2026-02-02" in payload["body"]
    assert "600000.SH +25股" in payload["body"]
    assert "不代表成交、成交价或发生时间" in payload["body"]
    store.set_notification_state("main", date(2026, 2, 2), "sent")

    retry = store.confirm_snapshot(
        "main", date(2026, 2, 2), [position(quantity=125)], None, feishu_configured=True
    )
    assert retry["idempotent"] is True
    assert retry["corrected"] is False
    assert retry["should_dispatch"] is False
    assert retry["notification"]["status"] == "sent"
    assert store.claim_notification("main", date(2026, 2, 2)) is None

    correction = store.confirm_snapshot(
        "main", date(2026, 2, 2), [position(quantity=200)], "已核对", feishu_configured=True
    )
    assert correction["corrected"] is True
    assert correction["snapshot"]["positions"][0]["quantity"] == 200
    assert correction["notification"]["status"] == "suppressed_replacement"
    assert correction["should_dispatch"] is False
    assert store.claim_notification("main", date(2026, 2, 2)) is None


def test_confirmation_note_edits_update_metadata_without_resetting_confirmed_at(tmp_path: Path):
    store = HoldingsStore(tmp_path)
    first = store.confirm_snapshot(
        "main", date(2026, 5, 2), [position()], "初次核对", feishu_configured=False
    )
    edited = store.confirm_snapshot(
        "main", date(2026, 5, 2), [position()], "已复核", feishu_configured=False
    )
    assert edited["corrected"] is True
    assert edited["idempotent"] is False
    assert edited["snapshot"]["confirmation_note"] == "已复核"
    assert edited["snapshot"]["confirmed_at"] == first["snapshot"]["confirmed_at"]
    retry_without_note = store.confirm_snapshot(
        "main", date(2026, 5, 2), [position()], None, feishu_configured=False
    )
    assert retry_without_note["idempotent"] is True
    assert retry_without_note["snapshot"]["confirmation_note"] == "已复核"


def test_pending_date_correction_updates_the_single_queued_message(tmp_path: Path):
    store = HoldingsStore(tmp_path)
    store.confirm_snapshot(
        "main", date(2026, 3, 2), [position()], None, feishu_configured=True
    )
    corrected = store.confirm_snapshot(
        "main", date(2026, 3, 2), [position(quantity=250)], None, feishu_configured=True
    )
    assert corrected["notification"]["status"] == "queued"
    assert corrected["should_dispatch"] is True
    payload = store.claim_notification("main", date(2026, 3, 2))
    assert payload and "确认标的：1 只" in payload["body"]
    assert store.claim_notification("main", date(2026, 3, 2)) is None


def test_feishu_delivery_uses_mock_and_claims_before_sending(tmp_path: Path, monkeypatch):
    from app.services import preferences, webhook_adapter

    store = HoldingsStore(tmp_path)
    store.confirm_snapshot(
        "main", date(2026, 3, 5), [position()], "仅保存在本地", feishu_configured=True
    )
    sent = []
    monkeypatch.setattr(preferences, "load", lambda: {
        "feishu_webhook_url": "https://open.feishu.cn/open-apis/bot/v2/hook/test-only",
        "feishu_webhook_secret": "test-secret",
    })

    def mock_send(url, title, body, secret):
        sent.append((url, title, body, secret))
        return True

    monkeypatch.setattr(webhook_adapter, "send_feishu", mock_send)
    deliver_feishu_notification(tmp_path, "main", date(2026, 3, 5))
    deliver_feishu_notification(tmp_path, "main", date(2026, 3, 5))

    assert len(sent) == 1
    assert "仅保存在本地" not in sent[0][2]
    assert store.notification_state("main", date(2026, 3, 5)) == "sent"


def test_validation_rejects_ambiguous_symbols_duplicate_rows_and_bad_prices(tmp_path: Path):
    store = HoldingsStore(tmp_path)
    for rows, message in [
        ([position("600000")], "市场后缀"),
        ([position(), position()], "重复"),
        ([position(market_price=float("inf"))], "有限"),
        ([position(market_price=0)], "正数"),
    ]:
        try:
            store.confirm_snapshot(
                "main", date(2026, 1, 1), rows, None, feishu_configured=False
            )
        except ValueError as exc:
            assert message in str(exc)
        else:
            raise AssertionError("invalid holdings snapshot was accepted")

    signed_cost = store.confirm_snapshot(
        "main", date(2026, 1, 1), [position(cost_price=-1.25)], None, feishu_configured=False
    )
    assert signed_cost["snapshot"]["positions"][0]["cost_price"] == -1.25

    from app.market_time import cn_today

    try:
        store.confirm_snapshot(
            "main", cn_today().fromordinal(cn_today().toordinal() + 1), [], None,
            feishu_configured=False,
        )
    except ValueError as exc:
        assert "不能晚于今天" in str(exc)
    else:
        raise AssertionError("future holdings date was accepted")


def make_client(tmp_path: Path) -> TestClient:
    app = FastAPI()
    app.include_router(build_router())
    app.dependency_overrides[require_management] = lambda: None
    app.state.repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    return TestClient(app)


def test_management_api_round_trip_and_ocr_uses_local_data_dir(tmp_path, monkeypatch):
    from app.custom.real_holdings import routes

    monkeypatch.setattr(routes, "ocr_status", lambda: {"available": True, "provider": "test-local"})
    recognized_dirs = []

    def recognize(data, data_dir):
        recognized_dirs.append(data_dir)
        return {"text": data.decode(), "rows": [{"symbol": "600000", "quantity": 10}]}

    monkeypatch.setattr(routes, "recognize_image", recognize)
    monkeypatch.setattr(routes.preferences, "get_feishu_webhook_url", lambda: "")
    client = make_client(tmp_path)

    status = client.get("/api/custom/real-holdings/status")
    assert status.status_code == 200
    assert status.json() == {
        "ocr": {"available": True, "provider": "test-local"},
        "accounts": [],
        "feishu_configured": False,
    }
    recognized = client.post(
        "/api/custom/real-holdings/ocr", files={"file": ("holding.png", b"pixels", "image/png")}
    )
    assert recognized.status_code == 200
    assert recognized.json()["rows"][0]["symbol"] == "600000"
    assert recognized_dirs == [tmp_path]

    body = {"positions": [position()], "confirmation_note": "人工核对"}
    confirmed = client.put("/api/custom/real-holdings/snapshots/main/2026-04-01", json=body)
    assert confirmed.status_code == 200
    assert confirmed.json()["created"] is True
    assert confirmed.json()["comparison"]["is_baseline"] is True
    assert confirmed.json()["snapshot"]["confirmation_note"] == "人工核对"
    assert "人工核对" not in str(confirmed.json()["review"])
    assert "人工核对" not in HoldingsStore._notification_payload(confirmed.json())["body"]
    assert client.get("/api/custom/real-holdings/snapshots/main/2026-04-02").status_code == 404


def test_confirm_queues_feishu_after_local_save_without_sending(tmp_path, monkeypatch):
    from app.custom.real_holdings import routes
    from app.services import quote_service

    queued = []
    monkeypatch.setattr(
        routes.preferences,
        "get_feishu_webhook_url",
        lambda: "https://open.feishu.cn/open-apis/bot/v2/hook/test-only",
    )
    monkeypatch.setattr(quote_service, "submit_webhook", lambda *args: queued.append(args))
    monkeypatch.setattr(
        routes.webhook_adapter,
        "send_feishu",
        lambda *args: (_ for _ in ()).throw(AssertionError("test must not send Feishu")),
    )
    client = make_client(tmp_path)

    response = client.put(
        "/api/custom/real-holdings/snapshots/main/2026-04-01",
        json={"positions": [position()]},
    )
    assert response.status_code == 200
    assert response.json()["notification"]["status"] == "queued"
    assert len(queued) == 1
    assert queued[0][0] is deliver_feishu_notification
    assert queued[0][1:] == (tmp_path, "main", date(2026, 4, 1))
    detail = HoldingsStore(tmp_path).get_snapshot("main", date(2026, 4, 1))
    assert detail is not None  # Save completed before the delivery task was queued.


def test_management_auth_applies_to_read_and_upload(monkeypatch, tmp_path):
    from app.api import auth

    monkeypatch.setattr(auth.auth, "is_configured", lambda: True)
    monkeypatch.setattr(auth.auth, "is_valid_session", lambda token: False)
    app = FastAPI()
    app.include_router(build_router())
    app.state.repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    client = TestClient(app)
    assert client.get("/api/custom/real-holdings/status").status_code == 401
    assert client.post(
        "/api/custom/real-holdings/ocr", files={"file": ("holding.png", b"pixels", "image/png")}
    ).status_code == 401
