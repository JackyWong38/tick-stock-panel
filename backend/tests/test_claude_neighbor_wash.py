from datetime import date, timedelta

import polars as pl
import pytest

from app.backtest.matrix import build_market_data_matrix
from app.strategy.claude_neighbor._claude_neighbor_wash import (
    WASH_VARIANTS,
    NeighborWashMatrixStrategy,
)


def _matrix(bars):
    start = date(2025, 1, 2)
    return build_market_data_matrix(
        pl.DataFrame(
            [
                {
                    "symbol": "600000.SH",
                    "date": start + timedelta(days=offset),
                    "open": open_,
                    "high": high,
                    "low": low,
                    "close": close,
                    "volume": volume,
                    "amount": 300_000_000.0,
                }
                for offset, (open_, high, low, close, volume) in enumerate(bars)
            ]
        ),
        field_columns={"amount"},
    )


def _flat(count, price=10.0, volume=1_000.0):
    return [(price, price * 1.01, price * 0.99, price, volume) for _ in range(count)]


@pytest.mark.parametrize(
    ("variant", "bars"),
    [
        (
            "intraday",
            [*_flat(65, 20.0), (21.7, 22.0, 20.15, 20.3, 3000.0), (20.7, 22.3, 20.6, 21.9, 1500.0)],
        ),
        (
            "structure",
            [
                *_flat(60),
                (10.0, 10.7, 9.95, 10.6, 80000.0),
                (10.55, 10.62, 10.52, 10.6, 1000.0),
                (10.6, 10.66, 10.57, 10.64, 1000.0),
                (10.64, 10.66, 10.56, 10.6, 1000.0),
                (10.6, 10.67, 10.58, 10.65, 1000.0),
                (10.65, 10.68, 10.59, 10.62, 1000.0),
                (10.62, 10.67, 10.58, 10.64, 1000.0),
                (10.64, 10.68, 10.6, 10.66, 1000.0),
                (10.66, 10.9, 10.64, 10.84, 2000.0),
            ],
        ),
        (
            "second_wave",
            [
                *_flat(60),
                (10.0, 13.1, 9.95, 13.0, 60000.0),
                (11.48, 11.58, 11.4, 11.52, 1000.0),
                (11.52, 11.6, 11.42, 11.55, 1000.0),
                (11.55, 11.59, 11.41, 11.5, 1000.0),
                (11.5, 11.58, 11.43, 11.54, 1000.0),
                (11.54, 11.6, 11.42, 11.52, 1000.0),
                (11.52, 11.58, 11.4, 11.5, 1000.0),
                (11.5, 11.95, 11.48, 11.82, 2000.0),
            ],
        ),
        (
            "air_pocket",
            [
                *_flat(58),
                (10.0, 15.1, 9.95, 15.0, 60000.0),
                (14.7, 14.9, 14.66, 14.85, 1000.0),
                (14.85, 15.0, 14.8, 14.95, 1000.0),
                (14.95, 15.02, 14.82, 14.9, 1000.0),
                (14.9, 14.98, 14.84, 14.96, 1000.0),
                (14.96, 15.05, 14.89, 15.0, 1000.0),
                (15.0, 15.04, 14.86, 14.92, 1000.0),
                (14.92, 15.1, 14.9, 15.03, 1000.0),
                (15.03, 15.35, 15.0, 15.25, 2000.0),
            ],
        ),
        (
            "golden_pit",
            [
                *_flat(60),
                (10.0, 12.0, 9.95, 11.9, 10000.0),
                (11.5, 11.6, 11.1, 11.2, 1000.0),
                (11.2, 11.3, 10.8, 10.9, 1000.0),
                (10.9, 11.0, 10.45, 10.55, 1000.0),
                (10.55, 10.65, 10.2, 10.3, 1000.0),
                (10.3, 10.4, 10.2, 10.25, 1000.0),
                (10.2, 10.8, 10.2, 10.65, 3000.0),
            ],
        ),
    ],
)
def test_each_wash_variant_emits_its_candidate_signal(variant, bars):
    signal = NeighborWashMatrixStrategy(variant).compute_signals(_matrix(bars), {})

    assert signal.entry[-1, 0] == 1
    assert signal.entry_signal_ids == (WASH_VARIANTS[variant]["entry_signal"],)
    assert signal.exit_signal_ids == (WASH_VARIANTS[variant]["exit_signal"],)


def test_wash_variants_fail_closed_without_enough_history():
    market = _matrix(_flat(40))

    for variant in WASH_VARIANTS:
        signal = NeighborWashMatrixStrategy(variant).compute_signals(market, {})
        assert not signal.entry.any()


def test_unknown_wash_variant_is_rejected():
    with pytest.raises(ValueError, match="unknown neighbor wash variant"):
        NeighborWashMatrixStrategy("not-a-variant")
