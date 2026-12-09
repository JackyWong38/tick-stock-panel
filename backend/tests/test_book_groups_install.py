from unittest.mock import Mock

import pytest

from app.backtest.strategy import StrategyBacktestService
from app.config import settings
from app.services.resource_bundle import apply_resources, inspect_resources
from app.strategy.book_groups import install
from app.strategy.engine import StrategyEngine


def test_combined_pack_imports_every_document_rule(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    groups = install.groups()
    assert [len(group.strategy_ids) for group in groups] == [30, 11, 12]
    uploads = [("book-groups.zip", install.build_pack(groups))]
    preview = inspect_resources(uploads)
    assert all(not entry["issues"] for entry in preview["entries"])
    engine = StrategyEngine([tmp_path / "strategies" / "custom"])
    applied = apply_resources(
        uploads, selected=[f"strategy:{sid}" for group in groups for sid in group.strategy_ids],
        overwrite=[], revision=preview["revision"], engine=engine,
    )
    assert applied["counts"]["strategy"] == 53 and not engine.load_errors()
    assert len(engine.list_strategies()) == 53
    assert engine.get("book_sentiment_e10").meta["timeframes"] == ["1m"]
    assert engine.get("book_sentiment_e06").meta["screener_only"] is True
    backtest = StrategyBacktestService(None, engine)
    with pytest.raises(ValueError, match="仅用于选股观察"):
        backtest._get_backtest_strategy("book_sentiment_e06")
    with pytest.raises(ValueError, match="次日开盘价格校验"):
        backtest._get_backtest_strategy("book_sentiment_e02_close_confirmation")
    assert backtest._get_backtest_strategy("book_wyckoff_w07").meta["id"] == "book_wyckoff_w07"


def test_pool_assignment_preserves_existing_user_membership():
    group = install.Group("价格行为选股体系", dict.fromkeys(
        ("book_new.py", "book_archive.py", "book_existing.py"), "source",
    ))
    state = {
        "groups": [{"name": group.name, "id": "group_price"}], "pool": ["old_strategy"], "revision": 12,
        "meta": {"book_archive": {"archived": True}, "book_existing": {"group": "user_group"}, "book_new": {}},
    }
    client = Mock()

    def call(path, *, payload=None, method=None):
        if path.endswith("/book_new/group"):
            state["meta"]["book_new"]["group"] = payload["group"]
        if path.endswith("/entries"):
            assert method == "PUT"
            assert payload == {"pool": ["old_strategy", "book_new"], "expected_revision": 12}
        return state

    client.call.side_effect = call
    report = install._assign_groups(client, (group,), set())[0]
    assert report["ids"] == ["book_new"]
    assert report["preserved"] == ["book_archive", "book_existing"]
