import pytest

from app.custom.paper_execution.snapshot import make_snapshot
from app.strategy import leader_board
from app.strategy.engine import StrategyEngine
from app.strategy.leader_board_install import strategy_group


@pytest.fixture
def board_engine(tmp_path):
    directory = tmp_path / "strategies" / "custom"
    directory.mkdir(parents=True)
    for name, content in strategy_group().files.items():
        (directory / name).write_text(content, encoding="utf-8")
    ordinary = directory / "ordinary_minute.py"
    ordinary.write_text(
        "META = {'id': 'ordinary_minute', 'name': '普通分钟策略', 'asset_types': ['stock'], "
        "'timeframes': ['1m']}\nEXECUTION_BACKEND = 'minute_filter'\n"
        "ENTRY_SIGNALS = []\nEXIT_SIGNALS = []\n"
        "def filter_minute_history(minutes, params, *, daily=None): return minutes\n",
        encoding="utf-8",
    )
    return tmp_path, StrategyEngine([directory])


@pytest.mark.parametrize("strategy_id", leader_board.STRATEGY_IDS)
def test_leader_board_snapshot_is_explicitly_intraday_and_capped(board_engine, strategy_id):
    data_dir, engine = board_engine
    board_count = {**leader_board.STRATEGIES, **leader_board.FLOW_STRATEGIES}[strategy_id]
    cap = 0.02 if board_count == 1 else 0.01
    result = make_snapshot(
        data_dir,
        engine,
        {
            "strategy_id": strategy_id,
            "execution_mode": "intraday",
            "entry_pct_equity": 50,
            "max_positions": 5,
            "cooldown_days": 5,
        },
    )

    snapshot = result["snapshot"]
    assert snapshot["paper_leader_board"] == board_count
    assert type(snapshot["paper_leader_board"]) is int
    assert snapshot["entry_fill"] == snapshot["exit_fill"] == "leader_limit"
    assert snapshot["entry_pct_equity"] == cap * 100
    assert snapshot["paper_max_position_pct"] == cap
    assert snapshot["max_exposure_pct"] == 0.05
    assert any("打板策略专属判定" in difference for difference in result["differences"])
    assert any("每日新开最多 2 只、同题材最多 1 只" in difference for difference in result["differences"])
    assert any("当日新鲜对手盘口深度足够整笔" in difference for difference in result["differences"])


@pytest.mark.parametrize("source", [
    {"strategy_id": "leader_board_1_to_2"},
    {"strategy_id": "leader_board_1_to_2", "execution_mode": "close"},
    {"strategy_id": "leader_board_1_to_2", "execution_mode": "intraday", "config": {}},
    {"strategy_id": "leader_board_1_to_2", "execution_mode": "intraday", "candidate_id": "candidate"},
])
def test_leader_board_snapshot_rejects_close_or_non_current_sources(board_engine, source):
    data_dir, engine = board_engine
    source = {"entry_pct_equity": 50, "max_positions": 5, "cooldown_days": 5, **source}
    with pytest.raises(ValueError, match=r"打板观察卡|盘中模式"):
        make_snapshot(data_dir, engine, source)


def test_other_minute_strategy_snapshot_keeps_market_mode_and_has_no_leader_field(board_engine):
    data_dir, engine = board_engine
    result = make_snapshot(
        data_dir,
        engine,
        {
            "strategy_id": "ordinary_minute",
            "execution_mode": "intraday",
            "entry_pct_equity": 50,
            "max_positions": 5,
            "cooldown_days": 5,
        },
    )

    snapshot = result["snapshot"]
    assert "paper_leader_board" not in snapshot
    assert snapshot["entry_fill"] == snapshot["exit_fill"] == "market"
    assert snapshot["entry_pct_equity"] == 50
    assert snapshot["max_exposure_pct"] == 1


def test_non_leader_screener_only_strategy_stays_unavailable(board_engine):
    data_dir, engine = board_engine
    directory = data_dir / "strategies" / "custom"
    (directory / "observation_only.py").write_text(
        "META = {'id': 'observation_only', 'name': '观察策略', 'screener_only': True, "
        "'asset_types': ['stock'], 'timeframes': ['1m']}\n"
        "EXECUTION_BACKEND = 'minute_filter'\nENTRY_SIGNALS = []\nEXIT_SIGNALS = []\n"
        "def filter_minute_history(minutes, params, *, daily=None): return minutes\n",
        encoding="utf-8",
    )
    engine.reload()
    with pytest.raises(ValueError, match="仅用于选股观察"):
        make_snapshot(
            data_dir,
            engine,
            {
                "strategy_id": "observation_only",
                "execution_mode": "intraday",
                "entry_pct_equity": 50,
                "max_positions": 5,
                "cooldown_days": 5,
            },
        )
