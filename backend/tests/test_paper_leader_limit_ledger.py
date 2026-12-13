from __future__ import annotations

from datetime import date, datetime, time

import pytest

from app.market_time import CN_TZ
from app.strategy import paper

SYM = "600519.SH"


def _created_order(tmp_path, monkeypatch, *, side="buy", day=date(2025, 3, 3), qty=100):
    created = datetime.combine(day, time(10, 0), tzinfo=CN_TZ)
    expires = datetime.combine(day, time(15, 5), tzinfo=CN_TZ)
    up, down = 11.0, 9.0
    monkeypatch.setattr(paper, "_now_iso", lambda: created.isoformat())
    order, error = paper.create_order(
        tmp_path,
        SYM,
        side,
        qty=qty,
        order_type="leader_limit",
        ref_price=up if side == "buy" else down,
        source=f"{paper.STRATEGY_EXECUTION_SOURCE_PREFIX}leader:test",
        execution_constraints={
            "leader_created_at": created.isoformat(),
            "leader_expires_at": expires.isoformat(),
            "leader_limit_up": up,
            "leader_limit_down": down,
        },
    )
    assert error is None
    return order, created, expires, up, down


def test_leader_limit_generic_paths_never_fill_and_settlement_expires(tmp_path, monkeypatch):
    paper.create_account(tmp_path, 100_000)
    order, created, *_ = _created_order(tmp_path, monkeypatch)

    assert paper.evaluate_intraday(tmp_path, {SYM: 11.0}) == []
    assert paper.get_order(tmp_path, order["id"])["status"] == "pending"
    assert paper.load_fills(tmp_path) == []

    summary = paper.settle_day(tmp_path, created.date().isoformat())
    assert summary["filled"] == 0
    assert summary["expired"] == 1
    saved = paper.get_order(tmp_path, order["id"])
    assert saved["status"] == "expired"
    assert "打板限价" in saved["reason"]
    assert paper.load_fills(tmp_path) == []


def test_explicit_leader_limit_fill_uses_visible_price_fees_and_t_plus_one(tmp_path, monkeypatch):
    paper.create_account(tmp_path, 100_000, slippage_bps=200)
    day_one = date(2025, 3, 3)
    monkeypatch.setattr(paper, "cn_today", lambda: day_one)
    buy_order, created, *_ = _created_order(tmp_path, monkeypatch, day=day_one)
    # Ordinary paths ignore this type; only the explicit book-match call may fill it.
    assert paper.evaluate_intraday(tmp_path, {SYM: 10.99}) == []
    assert paper.load_fills(tmp_path) == []

    buy_at = created.replace(hour=10, minute=2)
    monkeypatch.setattr(paper, "_now_iso", lambda: buy_at.isoformat())
    buy_fill = paper.match_leader_limit(
        tmp_path,
        buy_order["id"],
        10.99,
        buy_at,
        evidence={"quote_at_ms": 1_741_000_000_000, "ask_price": 10.99, "ask_qty": 100},
    )
    assert buy_fill["price"] == 10.99  # no configured 200 bps slippage
    assert buy_fill["fee"] == 5.0
    assert buy_fill["execution_at"] == buy_at.isoformat()
    assert buy_fill["leader_fill_evidence"]["ask_qty"] == 100

    # Today's buy lot cannot be sold under T+1.
    _, error = paper.create_order(
        tmp_path, SYM, "sell", qty=100, order_type="leader_limit", ref_price=9.0,
        source=f"{paper.STRATEGY_EXECUTION_SOURCE_PREFIX}leader:test",
        execution_constraints={
            "leader_created_at": created.isoformat(),
            "leader_expires_at": created.replace(hour=15, minute=5).isoformat(),
            "leader_limit_up": 11.0,
            "leader_limit_down": 9.0,
        },
    )
    assert error and "T+1" in error

    # Replaying the same match repairs state without appending a duplicate.
    monkeypatch.setattr(paper, "_now_iso", lambda: buy_at.isoformat())
    assert paper.match_leader_limit(tmp_path, buy_order["id"], 10.99, buy_at) == buy_fill
    assert len(paper.load_fills(tmp_path)) == 1

    day_two = date(2025, 3, 4)
    monkeypatch.setattr(paper, "cn_today", lambda: day_two)
    sell_order, sell_created, *_ = _created_order(tmp_path, monkeypatch, side="sell", day=day_two)
    sell_at = sell_created.replace(hour=10, minute=3)
    monkeypatch.setattr(paper, "_now_iso", lambda: sell_at.isoformat())
    sell_fill = paper.match_leader_limit(tmp_path, sell_order["id"], 9.05, sell_at)
    assert sell_fill["price"] == 9.05
    assert sell_fill["fee"] == 5.91  # minimum commission + sell stamp tax
    assert paper.get_order(tmp_path, sell_order["id"])["status"] == "filled"
    assert paper.load_positions(tmp_path)[SYM]["qty"] == 0


@pytest.mark.parametrize(
    ("side", "price", "when", "message"),
    [
        ("buy", 11.01, "inside", "高于涨停限价"),
        ("buy", 8.99, "inside", "涨跌停范围"),
        ("buy", 10.0, "after_close", "连续竞价"),
        ("buy", 10.0, "next_day", "创建日"),
        ("sell", 8.99, "inside", "低于最低接受价"),
    ],
)
def test_leader_limit_rejects_price_and_time_outside_envelope(
    tmp_path, monkeypatch, side, price, when, message,
):
    paper.create_account(tmp_path, 100_000)
    # Seed a sellable lot through a prior-day paper buy for sell-side boundaries.
    if side == "sell":
        paper._append_fill(tmp_path, {
            "seq": 1, "ts": "2025-03-02T15:00:00+08:00", "date": "2025-03-02",
            "order_id": "seed", "symbol": SYM, "asset_type": "stock", "side": "buy",
            "qty": 100, "price": 10.0, "fee": 5.0, "kind": "fill",
        })
        paper.rebuild_positions(tmp_path)
        monkeypatch.setattr(paper, "cn_today", lambda: date(2025, 3, 3))
    order, created, *_ = _created_order(tmp_path, monkeypatch, side=side)
    if when == "inside":
        current = created.replace(hour=10, minute=5)
    elif when == "after_close":
        current = created.replace(hour=15, minute=1)
    else:
        current = created.replace(day=4, hour=10, minute=5)
    with pytest.raises(ValueError, match=message):
        paper.match_leader_limit(tmp_path, order["id"], price, current)
    assert paper.get_order(tmp_path, order["id"])["status"] == "pending"


def test_leader_limit_order_requires_internal_time_and_price_constraints(tmp_path):
    paper.create_account(tmp_path, 10_000)
    order, error = paper.create_order(
        tmp_path, SYM, "buy", qty=100, order_type="leader_limit", ref_price=11,
        source=f"{paper.STRATEGY_EXECUTION_SOURCE_PREFIX}leader:test",
    )
    assert order is None
    assert "约束" in error

    order, error = paper.create_order(
        tmp_path, SYM, "buy", qty=100, order_type="leader_limit", ref_price=11,
        execution_constraints={
            "leader_created_at": "2025-03-03T10:00:00+08:00",
            "leader_expires_at": "2025-03-03T15:00:00+08:00",
            "leader_limit_up": 11,
            "leader_limit_down": 9,
        },
    )
    assert order is None
    assert "仅允许策略执行服务" in error


def test_leader_limit_expiration_is_typed_and_idempotent(tmp_path, monkeypatch):
    paper.create_account(tmp_path, 10_000)
    order, *_ = _created_order(tmp_path, monkeypatch)
    expired, error = paper.expire_leader_limit(tmp_path, order["id"], "盘口消失")
    assert error is None
    assert expired["status"] == "expired"
    again, error = paper.expire_leader_limit(tmp_path, order["id"], "再次过期")
    assert error is None
    assert again["reason"] == "盘口消失"
    assert paper.expire_leader_limit(tmp_path, "missing", "x")[0] is None
