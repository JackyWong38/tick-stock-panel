from types import SimpleNamespace

import numpy as np
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.custom.strategy_observation.routes import _near_gate, _supported_source, router
from app.custom.strategy_observation.rules import PROBES


def test_observation_applies_one_gate_and_standard_eligibility():
    probe = SimpleNamespace(
        eligible=np.array([True, True, False, True, True, True]),
        actual=np.array([39.0, 34.9, 42.0, 44.0, 45.0, 43.0]),
        threshold=45.0,
        unit="percent",
        comparison="gte",
    )
    matches, actual, threshold, gap = _near_gate(
        probe,
        np.array([True, True, True, False, True, True]),
        np.array([0, 0, 0, 0, 0, 1], dtype=np.uint8),
    )
    assert matches.tolist() == [0]
    assert (actual[0], threshold[0], gap[0]) == (39, 45, 6)


def test_breakout_price_can_equal_the_original_strictly_greater_boundary():
    probe = SimpleNamespace(
        eligible=np.ones(4, dtype=bool),
        actual=np.array([100, 99.6, 99.4, 101]),
        threshold=100,
        unit="price",
        comparison="gt",
    )
    matches, *_ = _near_gate(probe, np.ones(4, dtype=bool), np.zeros(4, dtype=bool))
    assert matches.tolist() == [0, 1]


def test_edited_strategy_source_fails_closed(tmp_path):
    path = tmp_path / "strategy.py"
    path.write_text("edited", encoding="utf-8")
    assert (
        _supported_source(
            SimpleNamespace(execution_backend="matrix_native", file_path=path), "long_leg"
        )
        is None
    )


def test_loop_probe_uses_only_matching_windows_and_preserves_later_guards():
    source = """
class VolumePriceStrategy:
    def compute_signals(self, market, params):
        close = market.close
        entry = np.zeros(close.shape, dtype=bool)
        for index in range(2):
            pullback_high = market.levels[index]
            entry |= market.ready[index] & (close > pullback_high)
        entry &= market.valid
        return SimpleNamespace(entry=entry)
"""

    class OriginalMethod:
        def compute_signals(self, market, _params):
            strict = (market.ready & (market.close > market.levels)).any(axis=0)
            return SimpleNamespace(entry=strict & market.valid)

    market = SimpleNamespace(
        close=np.array([[9.95, 9.96, 9.96, 10.05]]),
        levels=np.array([[[10.0, 10.0, 10.0, 10.0]], [[10.1, 10.1, 10.1, 10.1]]]),
        ready=np.array([[[False, True, True, True]], [[True, True, True, True]]]),
        valid=np.array([[True, True, False, True]]),
    )
    strategy = SimpleNamespace(matrix_strategy=OriginalMethod())
    probe = PROBES["n_reclaim"](strategy, source, market, {}, 0)
    official = strategy.matrix_strategy.compute_signals(market, {}).entry[0]
    selected, _, thresholds, _ = _near_gate(probe, np.ones(4, dtype=bool), official)
    assert selected.tolist() == [1]
    assert thresholds[[0, 1]].tolist() == [10.1, 10.0]


def test_observation_lists_installed_strategies_and_rejects_unknown_ids():
    app = FastAPI()
    app.include_router(router)
    app.state.repo = object()
    app.state.strategy_engine = SimpleNamespace(
        list_strategies=lambda: [
            {"id": "custom_douyin335_long_leg", "name": "突破次日大长腿"},
            {"id": "unrelated", "name": "其他策略"},
        ]
    )
    client = TestClient(app)
    assert client.get("/api/custom/strategy-observation/strategies").json() == {
        "strategies": [{"strategy_id": "custom_douyin335_long_leg", "name": "突破次日大长腿"}]
    }
    assert (
        client.post(
            "/api/custom/strategy-observation/scan", json={"strategy_id": "unrelated"}
        ).status_code
        == 404
    )
