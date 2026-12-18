import pytest

from app.custom.paper_execution.snapshot import make_snapshot
from app.strategy.engine import StrategyEngine
from app.strategy.wj_install import strategy_group


@pytest.fixture
def wj_engine(tmp_path):
    directory = tmp_path / "strategies" / "custom"
    directory.mkdir(parents=True)
    for name, content in strategy_group().files.items():
        (directory / name).write_text(content, encoding="utf-8")
    return tmp_path, StrategyEngine([directory])


@pytest.mark.parametrize(("strategy_id", "max_positions", "exposure", "name_cap"), [
    ("book_sentiment_wj01_strongest_core", 2, 0.40, 0.20),
    ("book_sentiment_wj02_panic_reversal", 1, 0.25, 0.24),
    ("book_sentiment_wj03_ipo_effect", 2, 0.40, 0.20),
    ("book_sentiment_wj04_fold_reversal", 1, 0.20, 0.18),
])
def test_wj_daily_snapshot_has_strategy_specific_risk_caps(
    wj_engine, strategy_id, max_positions, exposure, name_cap,
):
    data_dir, engine = wj_engine
    preview = make_snapshot(data_dir, engine, {"strategy_id": strategy_id, "execution_mode": "close"})
    snapshot = preview["snapshot"]
    assert snapshot["paper_wj_strategy"] == strategy_id
    assert snapshot["execution_mode"] == "close"
    assert snapshot["timeframe"] == "1d"
    assert snapshot["max_positions"] == max_positions
    assert snapshot["max_exposure_pct"] == exposure
    assert snapshot["paper_max_position_pct"] == name_cap
    assert snapshot["entry_fill"] == "open_t+1"
    assert snapshot["exit_fill"] == "close_t"
    assert snapshot["overrides"]["max_hold_days"] is not None
    assert "手动打板、加仓、做 T" in " ".join(preview["differences"])


def test_wj05_snapshot_is_intraday_and_enforces_conservative_limits(wj_engine):
    data_dir, engine = wj_engine
    preview = make_snapshot(data_dir, engine, {
        "strategy_id": "book_sentiment_wj05_intraday_breakout",
        "execution_mode": "intraday",
        "entry_pct_equity": 90,
        "max_positions": 12,
        "cooldown_days": 0,
    })
    snapshot = preview["snapshot"]
    assert snapshot["paper_wj_strategy"] == "book_sentiment_wj05_intraday_breakout"
    assert snapshot["timeframe"] == "1m"
    assert snapshot["execution_mode"] == "intraday"
    assert snapshot["max_positions"] == 1
    assert snapshot["max_exposure_pct"] == 0.20
    assert snapshot["paper_max_position_pct"] == 0.20
    assert snapshot["entry_pct_equity"] == 20
    assert snapshot["cooldown_days"] == 0
    assert snapshot["overrides"]["stop_loss"] is None
    assert snapshot["overrides"]["max_hold_days"] is None
    assert "目标交易日的首次分钟信号" in " ".join(preview["differences"])
    assert "下一分钟内使用新鲜实时报价" in " ".join(preview["differences"])


@pytest.mark.parametrize(("strategy_id", "mode"), [
    ("book_sentiment_wj01_strongest_core", "intraday"),
    ("book_sentiment_wj02_panic_reversal", "intraday"),
    ("book_sentiment_wj03_ipo_effect", "intraday"),
    ("book_sentiment_wj04_fold_reversal", "intraday"),
    ("book_sentiment_wj05_intraday_breakout", "close"),
])
def test_wj_snapshot_rejects_wrong_execution_mode(wj_engine, strategy_id, mode):
    data_dir, engine = wj_engine
    with pytest.raises(ValueError, match="WJ 执行卡"):
        make_snapshot(data_dir, engine, {"strategy_id": strategy_id, "execution_mode": mode})


def test_wj_snapshot_rejects_imported_backtest_config(wj_engine):
    data_dir, engine = wj_engine
    with pytest.raises(ValueError, match="WJ 执行卡"):
        make_snapshot(data_dir, engine, {
            "strategy_id": "book_sentiment_wj01_strongest_core",
            "execution_mode": "close",
            "config": {"strategy_id": "book_sentiment_wj01_strongest_core"},
        })
