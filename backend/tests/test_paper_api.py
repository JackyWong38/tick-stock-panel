"""虚拟账户 API 契约测试 — 成功/无数据/错误响应 (per CONTRIBUTING API 契约矩阵)。

镜像 test_alerts_query_bounds.py: 只挂本路由的裸 FastAPI app, 不经过主应用
全局中间件 (访问密码门是部署层关注点, 不属于本契约)。
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import polars as pl
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.paper import router
from app.strategy import paper


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    app = FastAPI()
    app.include_router(router)
    app.state.repo = SimpleNamespace(
        store=SimpleNamespace(data_dir=tmp_path),
        resolve_asset_type=lambda s: "etf" if s.split(".")[0].startswith(("51", "56", "58", "15")) else "stock",
    )
    return TestClient(app)


def test_overview_before_init(client: TestClient):
    r = client.get("/api/paper/overview")
    assert r.status_code == 200
    assert r.json() == {"initialized": False, "account_id": "default"}


def test_multi_account_isolation_and_settings(client: TestClient):
    """双账户隔离: 订单/概览互不可见; settings 端点切换涨跌停排队。"""
    client.post("/api/paper/account", json={"initial_cash": 1000000})  # default
    r = client.post("/api/paper/account", json={"initial_cash": 500000, "account_id": "acc_a", "name": "策略A"})
    assert r.status_code == 200 and r.json()["account"]["name"] == "策略A"

    # 账户列表
    ids = {a["id"] for a in client.get("/api/paper/accounts").json()["accounts"]}
    assert ids == {"default", "acc_a"}

    # 订单隔离: 同一笔下单只出现在对应账户
    assert client.post("/api/paper/orders?account=acc_a", json={"symbol": "600519.SH", "side": "buy", "qty": 100, "ref_price": 1500.0}).status_code == 200
    assert len(client.get("/api/paper/orders?account=acc_a").json()["orders"]) == 1
    assert len(client.get("/api/paper/orders").json()["orders"]) == 0

    # 概览隔离: acc_a 有 pending 单不影响 default 的现金展示
    assert client.get("/api/paper/overview?account=acc_a").json()["initial_cash"] == 500000
    assert client.get("/api/paper/overview").json()["initial_cash"] == 1000000

    # settings: 开启涨跌停排队 → 账户字段更新
    r = client.post("/api/paper/settings?account=acc_a", json={"queue_limit_orders": True})
    assert r.status_code == 200 and r.json()["account"]["queue_limit_orders"] is True
    assert client.get("/api/paper/overview?account=acc_a").json()["queue_limit_orders"] is True
    assert client.get("/api/paper/overview").json()["queue_limit_orders"] is False

    # 非法账户 id → 400 (路径穿越防护)
    assert client.get("/api/paper/overview?account=../x").status_code == 400


def test_account_create_idempotent(client: TestClient):
    r1 = client.post("/api/paper/account", json={"initial_cash": 500000})
    assert r1.status_code == 200
    r2 = client.post("/api/paper/account", json={"initial_cash": 900000})
    assert r2.status_code == 200
    assert r2.json()["account"]["cash"] == 500000  # 幂等: 不覆盖


def test_account_rejects_non_positive_cash(client: TestClient):
    assert client.post("/api/paper/account", json={"initial_cash": 0}).status_code == 400
    assert client.post("/api/paper/account", json={"initial_cash": -1}).status_code == 400


def test_order_create_list_cancel_flow(client: TestClient):
    client.post("/api/paper/account", json={"initial_cash": 1000000})
    r = client.post("/api/paper/orders", json={"symbol": "600519.SH", "side": "buy", "qty": 100, "ref_price": 1500.0})
    assert r.status_code == 200
    order = r.json()["order"]
    assert order["status"] == "pending"
    assert order["trade_reason"] == {"code": "manual_order", "label": "手动下单"}
    assert order["execution_at"] is None
    assert order["execution_time_kind"] == "unknown"

    # 非百股整数倍 → 400
    assert client.post("/api/paper/orders", json={"symbol": "600519.SH", "side": "buy", "qty": 150}).status_code == 400
    # 超资金 → 400
    assert client.post("/api/paper/orders", json={"symbol": "600519.SH", "side": "buy", "qty": 100000, "ref_price": 1500.0}).status_code == 400
    # 卖出无持仓 → 400
    assert client.post("/api/paper/orders", json={"symbol": "600519.SH", "side": "sell", "qty": 100}).status_code == 400

    # 列表 + 撤单
    assert len(client.get("/api/paper/orders?status=pending").json()["orders"]) == 1
    r = client.delete(f"/api/paper/orders/{order['id']}")
    assert r.status_code == 200 and r.json()["order"]["status"] == "cancelled"
    assert r.json()["order"]["reason"] == "manual cancel"
    assert r.json()["order"]["trade_reason"]["code"] == "manual_order"
    # 已撤不可再撤
    assert client.delete(f"/api/paper/orders/{order['id']}").status_code == 400


def test_order_amount_mode_auto_converts(client: TestClient):
    client.post("/api/paper/account", json={"initial_cash": 1000000})
    r = client.post("/api/paper/orders", json={"symbol": "600519.SH", "side": "buy", "amount": 200000, "ref_price": 1500.0})
    assert r.status_code == 200
    assert r.json()["order"]["qty"] == 100  # 20万 / 1500 = 133 股 → 向下取整百 = 100
    # 无参考价的金额单 → 400
    assert client.post("/api/paper/orders", json={"symbol": "600519.SH", "side": "buy", "amount": 100}).status_code == 400


def test_freeze_blocks_new_orders(client: TestClient):
    client.post("/api/paper/account", json={"initial_cash": 100000})
    assert client.post("/api/paper/freeze?frozen=true").status_code == 200
    r = client.post("/api/paper/orders", json={"symbol": "600519.SH", "side": "buy", "qty": 100, "ref_price": 10.0})
    assert r.status_code == 400 and "冻结" in r.json()["detail"]
    # 解冻恢复
    assert client.post("/api/paper/freeze?frozen=false").status_code == 200
    assert client.post("/api/paper/orders", json={"symbol": "600519.SH", "side": "buy", "qty": 100, "ref_price": 10.0}).status_code == 200


def test_freeze_before_init_rejected(client: TestClient):
    assert client.post("/api/paper/freeze?frozen=true").status_code == 400


def test_trades_nav_stats_empty(client: TestClient):
    client.post("/api/paper/account", json={"initial_cash": 100000})
    assert client.get("/api/paper/trades").json() == {"fills": []}
    assert client.get("/api/paper/nav").json() == {"nav": []}
    stats = client.get("/api/paper/stats").json()
    assert stats["rounds"] == 0 and stats["win_rate"] == 0.0


def test_legacy_market_trade_exposes_recorded_time_without_guessing_market_time(client: TestClient, tmp_path: Path):
    client.post("/api/paper/account", json={"initial_cash": 100000})
    stamp = "2026-09-24T09:31:33+08:00"
    order = {
        "id": "order_legacy", "source": f"{paper.STRATEGY_EXECUTION_SOURCE_PREFIX}token:signal",
        "side": "buy", "order_type": "market", "status": "filled",
        "created_at": stamp, "filled_at": stamp,
    }
    paper.save_order(tmp_path, order)
    paper._append_fill(tmp_path, {
        "seq": 1, "ts": stamp, "date": "2026-09-24", "order_id": order["id"],
        "symbol": "600519.SH", "asset_type": "stock", "side": "buy", "qty": 100,
        "price": 10.005, "fee": 5.0, "kind": "fill",
    })

    fill = client.get("/api/paper/trades").json()["fills"][0]
    assert fill["booked_at"] == stamp
    assert fill["execution_at"] is None
    assert fill["execution_time_kind"] == "unknown"
    assert fill["trade_reason"]["code"] == "strategy_signal"
    order_view = client.get("/api/paper/orders").json()["orders"][0]
    assert order_view["execution_at"] is None
    assert order_view["trade_reason"]["label"] == "策略买入信号"


def test_settings_updates_fees(client: TestClient):
    """费用三参数可经 settings 端点调整; 超范围 → 400; 未知字段忽略。"""
    client.post("/api/paper/account", json={"initial_cash": 1000000})
    r = client.post("/api/paper/settings", json={
        "commission_pct": 0.0003, "stamp_tax_pct": 0.0005, "slippage_bps": 8,
    })
    assert r.status_code == 200
    acc = r.json()["account"]
    assert acc["commission_pct"] == 0.0003
    assert acc["stamp_tax_pct"] == 0.0005
    assert acc["slippage_bps"] == 8
    # 超范围
    r = client.post("/api/paper/settings", json={"commission_pct": 0.5})
    assert r.status_code == 400 and "超出合理范围" in r.json()["detail"]
    # 部分更新: 只改滑点, 佣金不动
    r = client.post("/api/paper/settings", json={"slippage_bps": 3})
    acc = r.json()["account"]
    assert acc["slippage_bps"] == 3 and acc["commission_pct"] == 0.0003


def test_compare_accounts(client: TestClient):
    """/compare: 逐账户概览+统计+净值; 未初始化的空壳账户不出现。"""
    # 只有懒创建的空壳目录时 → 空列表
    assert client.get("/api/paper/compare").json()["accounts"] == []

    client.post("/api/paper/account", json={"initial_cash": 1000000, "name": "甲"})
    client.post("/api/paper/account", json={"initial_cash": 500000, "account_id": "acc_b", "name": "乙"})
    rows = client.get("/api/paper/compare").json()["accounts"]
    assert [r["account"] for r in rows] == ["default", "acc_b"]
    row = rows[0]
    assert row["name"] == "甲" and row["initial_cash"] == 1000000
    assert row["total"] == pytest.approx(1000000)
    assert row["pnl_pct"] == 0.0
    assert row["fees"]["commission_pct"] == pytest.approx(0.00025)
    assert row["rounds"] == 0 and row["win_rate"] == 0.0
    assert row["nav"] == []  # 尚无定版净值
    # 字段完整性 (对比表依赖)
    for key in ("cash", "market_value", "total_pnl", "profit_loss_ratio", "max_drawdown", "avg_holding_days", "realized_pnl"):
        assert key in row


def test_live_valuations_share_stock_and_etf_marks_and_fall_back_per_holding(client, monkeypatch, tmp_path):
    now = datetime(2026, 12, 8, 11, 29, tzinfo=paper.CN_TZ)
    stamp = int(now.timestamp() * 1000) - 5_000
    monkeypatch.setattr(paper, "cn_now", lambda: now)
    client.post("/api/paper/account", json={"initial_cash": 100_000})
    client.post("/api/paper/account", json={"initial_cash": 100_000, "account_id": "empty"})
    marks = [
        ("600000.SH", "stock", 20.0),
        ("510300.SH", "etf", 5.0),
        ("600001.SH", "stock", 30.0),
        ("600002.SH", "stock", 10.0),
        ("600003.SH", "stock", 10.0),
    ]
    for seq, (symbol, asset, cost) in enumerate(marks, start=1):
        paper._append_fill(tmp_path, {
            "seq": seq, "date": "2026-12-07", "symbol": symbol, "asset_type": asset,
            "side": "buy", "qty": 100, "price": cost, "fee": 0.0, "kind": "fill",
        })
    paper.rebuild_positions(tmp_path)
    paper._write_nav_line(tmp_path, "2026-12-07", {"date": "2026-12-07", "nav": 98_000})
    paper._write_nav_line(tmp_path, "2026-12-08", {"date": "2026-12-08", "nav": 101_000})

    def display(asset, *, refresh):
        assert refresh is False
        columns = (
            {
                "symbol": ["600000.SH", "600001.SH", "600002.SH", "600003.SH"],
                "raw_close": [22.5, 99.0, 70.0, float("nan")],
                "quote_ts": [stamp, stamp - 600_000, None, stamp],
            } if asset == "stock" else {"symbol": ["510300.SH"], "raw_close": [5.125], "quote_ts": [stamp - 1_000]}
        )
        return pl.DataFrame(columns), now.date()

    client.app.state.quote_service = SimpleNamespace(get_display_enriched=display)
    closes = {
        "600000.SH": 20.0, "510300.SH": 5.0, "600001.SH": 31.0,
        "600002.SH": 11.0, "600003.SH": 10.0,
    }
    monkeypatch.setattr(paper, "latest_close_prices", lambda _dir, symbols: {s: closes[s] for s in symbols})

    overview = client.get("/api/paper/overview").json()
    assert overview["estimating"] is True and overview["live_quote_at_ms"] == stamp
    assert overview["day_pnl"] == {
        "as_of": "2026-12-08", "baseline_date": "2026-12-07", "source": "estimate",
        "amount": 2462.5, "pct": 2.51,
    }
    holdings = {row["symbol"]: row for row in overview["holdings"]}
    assert holdings["600000.SH"]["last_price"] == 22.5
    assert holdings["510300.SH"]["last_price"] == 5.125
    assert holdings["510300.SH"]["quote_at_ms"] == stamp - 1_000
    assert holdings["600001.SH"]["last_price"] == 31.0
    assert holdings["600002.SH"]["last_price"] == 11.0
    assert holdings["600003.SH"]["last_price"] == 10.0
    assert "quote_at_ms" not in holdings["600001.SH"]
    assert client.get("/api/paper/positions").json()["holdings"] == overview["holdings"]

    compare = client.get("/api/paper/compare").json()["accounts"]
    assert compare[0]["live_total"] == overview["total"]
    assert compare[0]["day_change_pct"] == 3.06
    assert compare[0]["day_pnl"]["source"] == "settled"
    assert compare[1]["estimating"] is False

    def no_history(*_args, **_kwargs):
        raise AssertionError("the intraday request must not scan performance history")

    monkeypatch.setattr(paper, "stats", no_history)
    monkeypatch.setattr(paper, "load_nav", no_history)
    assert client.get("/api/paper/valuations").json() == {"accounts": [{
        "account": "default", "live_total": overview["total"],
        "live_pnl_pct": round(overview["total_pnl"] / overview["initial_cash"] * 100, 2),
        "live_quote_at_ms": stamp,
        "day_pnl": overview["day_pnl"],
    }, {
        "account": "empty", "live_total": None, "live_pnl_pct": None, "day_pnl": {
            "as_of": "2026-12-08", "baseline_date": None, "source": "cash",
            "amount": 0.0, "pct": 0.0,
        },
    }]}

    now = datetime(2026, 12, 8, 12, tzinfo=paper.CN_TZ)
    midday = client.get("/api/paper/valuations").json()["accounts"][0]
    assert midday["day_pnl"] == overview["day_pnl"]
    assert midday["live_quote_at_ms"] == stamp

    # After the last holding is sold, today's gains/losses still update from the ledger.
    now = datetime(2026, 12, 8, 13, 30, tzinfo=paper.CN_TZ)
    for seq, (symbol, asset, cost) in enumerate(marks, start=6):
        paper._append_fill(tmp_path, {
            "seq": seq, "date": "2026-12-08", "symbol": symbol, "asset_type": asset,
            "side": "sell", "qty": 100, "price": cost, "fee": 1.0, "kind": "fill",
        })
    paper.rebuild_positions(tmp_path)
    closed = client.get("/api/paper/valuations").json()["accounts"][0]
    assert closed["day_pnl"] == {
        "as_of": "2026-12-08", "baseline_date": "2026-12-07", "source": "cash",
        "amount": 1995.0, "pct": 2.04,
    }
    now = datetime(2026, 12, 8, 16, tzinfo=paper.CN_TZ)
    assert client.get("/api/paper/valuations").json() == {"accounts": []}
    assert client.get("/api/paper/overview").json()["day_pnl"] == compare[0]["day_pnl"]


def test_live_valuations_are_empty_outside_session(client, monkeypatch):
    client.post("/api/paper/account", json={"initial_cash": 100_000})
    monkeypatch.setattr(paper, "cn_now", lambda: datetime(2026, 12, 8, 12, tzinfo=paper.CN_TZ))
    assert client.get("/api/paper/valuations").json() == {"accounts": []}
    assert client.get("/api/paper/overview").json()["estimating"] is False


def test_holding_daily_pnl_uses_remaining_yesterday_and_today_lots(client, monkeypatch, tmp_path):
    now = datetime(2026, 12, 8, 10, 0, tzinfo=paper.CN_TZ)
    monkeypatch.setattr(paper, "cn_now", lambda: now)
    monkeypatch.setattr(paper, "intraday_quote_marks", lambda _qs, _held: {})
    client.post("/api/paper/account", json={"initial_cash": 100_000})

    fills = [
        ("600000.SH", "2026-12-07", "buy", 300, 10.0, 0.0),
        # FIFO sells reduce yesterday's lot; today's buy remains separately costed.
        ("600000.SH", "2026-12-08", "sell", 100, 11.5, 0.0),
        ("600000.SH", "2026-12-08", "buy", 100, 12.0, 10.0),
        ("600001.SH", "2026-12-07", "buy", 100, 10.0, 0.0),
        ("600003.SH", "2026-12-07", "buy", 100, 10.0, 0.0),
        # A same-day-only position needs no prior close.
        ("600002.SH", "2026-12-08", "buy", 100, 20.0, 10.0),
    ]
    for seq, (symbol, day, side, qty, price, fee) in enumerate(fills, start=1):
        paper._append_fill(tmp_path, {
            "seq": seq, "date": day, "symbol": symbol, "asset_type": "stock",
            "side": side, "qty": qty, "price": price, "fee": fee, "kind": "fill",
        })
    paper.rebuild_positions(tmp_path)
    monkeypatch.setattr(paper, "latest_close_prices", lambda _dir, symbols: {
        "600000.SH": 13.0, "600001.SH": 12.0, "600002.SH": 21.0, "600003.SH": 12.0,
    })

    def daily_closes(_dir, symbols, day, *, before=False):
        assert day == "2026-12-08"
        if before:
            return {symbol: 11.0 for symbol in symbols if symbol == "600000.SH"}
        return {symbol: price for symbol, price in {
            "600000.SH": 13.0, "600002.SH": 21.0, "600003.SH": 12.0,
        }.items() if symbol in symbols}

    monkeypatch.setattr(paper, "daily_close_prices", daily_closes)

    overview = client.get("/api/paper/overview").json()
    holdings = {row["symbol"]: row for row in overview["holdings"]}
    assert holdings["600000.SH"]["qty"] == 300
    assert holdings["600000.SH"]["daily_pnl"] == 490.0
    assert holdings["600000.SH"]["daily_pnl_pct"] == 14.37
    # No current-day quote/bar: leave the daily fields blank even though portfolio
    # valuation can still use its existing latest-price fallback.
    assert holdings["600001.SH"]["daily_pnl"] is None
    assert holdings["600001.SH"]["daily_pnl_pct"] is None
    # A current mark without the required previous close is also not estimable.
    assert holdings["600003.SH"]["daily_pnl"] is None
    assert holdings["600003.SH"]["daily_pnl_pct"] is None
    assert holdings["600002.SH"]["daily_pnl"] == 90.0
    assert holdings["600002.SH"]["daily_pnl_pct"] == 4.48
    assert client.get("/api/paper/positions").json()["holdings"] == overview["holdings"]
