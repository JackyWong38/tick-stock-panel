import hashlib
import json
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.custom.paper_execution.routes import build_router
from app.custom.paper_execution.service import ExecutionService
from app.strategy import config, paper
from app.strategy.engine import StrategyEngine


def _write_strategy(directory, strategy_id, *, research_only=False, risk=False, minute=False):
    directory.mkdir(parents=True, exist_ok=True)
    if minute:
        (directory / f"{strategy_id}.py").write_text(
            "import polars as pl\n"
            f"META = {{'id': {strategy_id!r}, 'name': {('策略 ' + strategy_id)!r}, 'asset_types': ['stock'], 'timeframes': ['1m']}}\n"
            "EXECUTION_BACKEND = 'minute_filter'\n"
            "BASIC_FILTER = {'enabled': False}\nENTRY_SIGNALS = []\nEXIT_SIGNALS = []\n"
            "def filter_minute_history(df, params):\n"
            "    return df.group_by('symbol').agg(close=pl.col('close').last(), last_datetime=pl.col('datetime').max())\n",
            encoding="utf-8",
        )
        return
    flags = "\nSTOP_LOSS = 0.05\nTAKE_PROFIT = 0.1" if risk else ""
    (directory / f"{strategy_id}.py").write_text(
        "import polars as pl\n"
        f"META = {{'id': {strategy_id!r}, 'name': {('策略 ' + strategy_id)!r}, 'limit': 1, 'research_only': {research_only!r}}}\n"
        "BASIC_FILTER = {'enabled': False}\n"
        "ENTRY_SIGNALS = []\nEXIT_SIGNALS = []\n"
        "def filter(df, params):\n    return pl.lit(True)\n" + flags,
        encoding="utf-8",
    )


def _service(tmp_path, strategy_ids, *, minute_strategy_ids=()):
    strategy_dir = tmp_path / "strategies" / "custom"
    for strategy_id in strategy_ids:
        _write_strategy(
            strategy_dir,
            strategy_id,
            research_only=strategy_id == "research",
            risk=strategy_id == "first",
            minute=strategy_id in minute_strategy_ids,
        )
    engine = StrategyEngine([strategy_dir])
    service = ExecutionService(tmp_path, engine, SimpleNamespace())
    return service


def _write_group(data_dir, members, *, archived=(), group_id="grp1", name="测试组"):
    path = data_dir / "user_data" / "strategy_pool.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "version": 2,
                "revision": 7,
                "groups": [{"id": group_id, "name": name}],
                # Deliberately leave out of pool: group membership lives in meta.
                "pool": [],
                "meta": {
                    strategy_id: {
                        "group": group_id,
                        "archived": strategy_id in archived,
                        "archived_at": "2026-12-01" if strategy_id in archived else None,
                        "added_at": "2026-11-01",
                    }
                    for strategy_id in members
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return path


def _options(**kwargs):
    return {"group_id": "grp1", "initial_cash": 100_000.0, **kwargs}


def _target_account(group_id, strategy_id, prefix):
    raw = f"{group_id}\0{strategy_id}\0{prefix}".encode()
    return "grp_" + hashlib.sha256(raw).hexdigest()[:24]


def test_group_preview_returns_all_29_meta_members_without_creating_accounts(tmp_path):
    strategy_ids = [f"strategy_{index:02}" for index in range(29)]
    service = _service(tmp_path, strategy_ids)
    _write_group(tmp_path, strategy_ids)

    preview = service.preview_group(_options())

    assert preview["group_id"] == "grp1"
    assert preview["group_name"] == "测试组"
    assert len(preview["rows"]) == 29
    assert {row["status"] for row in preview["rows"]} == {"ready"}
    assert not paper.accounts_base(tmp_path).exists()


def test_six_minute_strategy_group_is_available_only_in_intraday_mode(tmp_path):
    strategy_ids = [f"minute_{index}" for index in range(6)]
    service = _service(tmp_path, strategy_ids, minute_strategy_ids=strategy_ids)
    _write_group(tmp_path, strategy_ids, group_id="claude-neighbor", name="claude领居大爷")

    close_preview = service.preview_group(_options(group_id="claude-neighbor"))
    assert {row["status"] for row in close_preview["rows"]} == {"unsupported"}
    assert all("盘中执行模式" in row["reason"] for row in close_preview["rows"])

    options = _options(
        group_id="claude-neighbor", execution_mode="intraday", max_positions=5,
        entry_pct_equity=10.0, cooldown_days=5,
    )
    preview = service.preview_group(options)
    assert {row["status"] for row in preview["rows"]} == {"ready"}
    created = service.create_group(options, preview["revision"])["created"]
    assert len(created) == 6
    assert all(service.get(row["account"])["snapshot"]["timeframe"] == "1m" for row in created)


def test_group_realtime_symbol_pool_applies_only_to_minute_strategies(tmp_path):
    service = _service(tmp_path, ["daily", "minute"], minute_strategy_ids=["minute"])
    _write_group(tmp_path, ["daily", "minute"])
    symbols = ["600000.SH", "000001.SZ"]
    options = _options(execution_mode="intraday", symbols=symbols)
    preview = service.preview_group(options)
    assert {row["status"] for row in preview["rows"]} == {"ready"}
    created = service.create_group(options, preview["revision"])["created"]
    snapshots = {row["strategy_id"]: service.get(row["account"])["snapshot"] for row in created}
    assert snapshots["minute"]["symbols"] == symbols
    assert snapshots["daily"]["symbols"] is None


def test_group_creation_freezes_each_strategy_and_preserves_skipped_rows(tmp_path):
    strategy_ids = ["first", "second", "research", "archived"]
    service = _service(tmp_path, strategy_ids[:-1])
    _write_group(tmp_path, strategy_ids, archived={"archived"})
    config.save_override(tmp_path, "first", {"stop_loss": 0.08, "take_profit": 0.15})
    options = _options(
        name_prefix="分组账户",
        commission_pct=0.0003,
        stamp_tax_pct=0.002,
        slippage_bps=8.0,
        execution_mode="intraday",
        max_positions=4,
        entry_pct_equity=10.0,
        cooldown_days=3,
    )

    preview = service.preview_group(options)
    rows = {row["strategy_id"]: row for row in preview["rows"]}
    assert rows["first"]["status"] == "ready"
    assert rows["second"]["status"] == "ready"
    assert rows["research"]["status"] == "unsupported"
    assert "不支持" in rows["research"]["reason"]
    assert rows["archived"]["status"] == "unsupported"
    assert "归档" in rows["archived"]["reason"]

    result = service.create_group(options, preview["revision"])

    assert {row["strategy_id"] for row in result["created"]} == {"first", "second"}
    first = next(row for row in result["created"] if row["strategy_id"] == "first")
    account = paper.get_account(tmp_path, first["account"])
    assert account["name"] == first["name"]
    assert account["initial_cash"] == 100_000.0
    assert account["commission_pct"] == 0.0003
    assert account["stamp_tax_pct"] == 0.002
    assert account["slippage_bps"] == 8.0
    state = service.get(first["account"])
    assert state["enabled"] is True
    assert state["snapshot"]["overrides"]["stop_loss"] == 0.08
    assert state["snapshot"]["overrides"]["take_profit"] == 0.15
    assert state["snapshot"]["entry_pct_equity"] == 10.0
    assert state["snapshot"]["max_positions"] == 4


def test_group_create_revalidates_revision_and_same_prefix_retry_is_safe(tmp_path):
    service = _service(tmp_path, ["first"])
    pool_path = _write_group(tmp_path, ["first"])
    options = _options(name_prefix="Run A")
    preview = service.preview_group(options)

    created = service.create_group(options, preview["revision"])["created"]
    assert len(created) == 1
    with pytest.raises(ValueError, match="重新预览"):
        service.create_group(options, preview["revision"])
    repeated = service.preview_group(options)
    assert repeated["rows"][0]["status"] == "existing"
    assert service.create_group(options, repeated["revision"])["created"] == []
    assert len(paper.list_account_ids(tmp_path)) == 1

    # An unrelated library revision does not invalidate this group's preview.
    fresh = service.preview_group(_options(name_prefix="Run B"))
    raw = json.loads(pool_path.read_text(encoding="utf-8"))
    raw["revision"] += 1
    pool_path.write_text(json.dumps(raw), encoding="utf-8")
    assert service.create_group(_options(name_prefix="Run B"), fresh["revision"])["created"]


def test_group_batch_never_adopts_an_existing_target_account(tmp_path):
    service = _service(tmp_path, ["first"])
    _write_group(tmp_path, ["first"])
    account_id = _target_account("grp1", "first", "测试组")
    incumbent = paper.create_account(tmp_path, 7777, account_id=account_id, name="手工账户")

    preview = service.preview_group(_options())

    assert preview["rows"][0]["status"] == "existing"
    assert "已存在" in preview["rows"][0]["reason"]
    assert service.create_group(_options(), preview["revision"])["created"] == []
    assert paper.get_account(tmp_path, account_id) == incumbent
    assert service.get(account_id) is None


def test_partial_batch_failure_rolls_back_only_new_accounts(tmp_path, monkeypatch):
    service = _service(tmp_path, ["first", "second"])
    _write_group(tmp_path, ["first", "second"])
    options = _options()
    preview = service.preview_group(options)
    original_bind = service.bind
    calls = 0

    def fail_second(account, source, revision, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("simulated bind failure")
        return original_bind(account, source, revision, **kwargs)

    monkeypatch.setattr(service, "bind", fail_second)
    with pytest.raises(RuntimeError, match="simulated"):
        service.create_group(options, preview["revision"])

    assert paper.list_account_ids(tmp_path) == []
    assert not list(service.root.glob("grp_*.json"))
    retried = service.preview_group(options)
    assert {row["status"] for row in retried["rows"]} == {"ready"}
    assert len(service.create_group(options, retried["revision"])["created"]) == 2


def test_group_routes_require_confirmation_and_do_not_duplicate_accounts(tmp_path, monkeypatch):
    service = _service(tmp_path, ["first"])
    _write_group(tmp_path, ["first"])
    monkeypatch.setattr(ExecutionService, "tick", lambda *_: None)
    app = FastAPI()
    app.state.repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    app.state.strategy_engine = service.engine
    app.include_router(build_router())
    prefix = "/api/custom/paper-execution"
    options = _options(execution_mode="intraday", entry_pct_equity=10, sizing_mode="risk_adjusted",
                       sizing_config={"risk_budget_pct": 0.75})

    with TestClient(app) as client:
        preview = client.post(f"{prefix}/group-preview", json=options)
        assert preview.status_code == 200
        assert preview.json()["rows"][0]["status"] == "ready"
        assert paper.list_account_ids(tmp_path) == []
        request = {**options, "revision": preview.json()["revision"]}
        created = client.post(f"{prefix}/group-create", json=request)
        assert created.status_code == 200
        account = created.json()["created"][0]["account"]
        binding = client.get(f"{prefix}/state", params={"account": account}).json()["binding"]
        assert binding["enabled"] is True
        assert binding["snapshot"]["strategy_id"] == "first"
        assert binding["snapshot"]["sizing_mode"] == "risk_adjusted"
        assert binding["snapshot"]["sizing_config"]["risk_budget_pct"] == 0.75
        result = client.patch(f"{prefix}/binding-sizing", params={"account": account},
                              json={"revision": binding["revision"], "sizing_mode": "score_tier"})
        assert result.status_code == 200
        assert result.json()["binding"]["snapshot"]["sizing_mode"] == "score_tier"
        assert client.patch(f"{prefix}/binding-sizing", params={"account": account},
                            json={"revision": binding["revision"], "sizing_mode": "fixed"}).status_code == 409
        assert client.post(f"{prefix}/group-create", json=request).status_code == 409
        assert paper.list_account_ids(tmp_path) == [account]
