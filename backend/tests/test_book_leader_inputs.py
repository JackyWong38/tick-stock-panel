from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import Mock

import polars as pl
import pytest

from app.market_time import CN_TZ
from app.strategy.book_groups import leader_inputs
from app.strategy.book_groups.sentiment_rules import (
    INDEX_STATE_FIELD,
    SENTIMENT_FIELD,
    THEME_BREADTH_FIELD,
    THEME_RANK_FIELD,
)

DAY = date(2026, 12, 9)


def _frames():
    frame = pl.DataFrame({
        "symbol": ["600001.SH", "600002.SH", "600003.SH"], "date": [DAY] * 3,
        "raw_close": [11.0, 12.0, 13.0], "signal_limit_up": [True, True, False],
    })
    sentiment = frame.select("symbol", "date").with_columns(
        pl.lit(61).alias(SENTIMENT_FIELD), pl.lit(1).alias(INDEX_STATE_FIELD),
        pl.lit(1).alias(THEME_RANK_FIELD), pl.lit(3).alias(THEME_BREADTH_FIELD),
    )
    return frame, sentiment


def test_confirmation_cross_checks_seal_money_with_local_close(monkeypatch, tmp_path):
    current, sentiment = _frames()
    repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    monkeypatch.setattr(leader_inputs, "cn_now", lambda: datetime(2026, 12, 9, 15, 6, tzinfo=CN_TZ))
    pool = Mock(return_value=[
        {"thscode": "600001.SH", "last_price": 11.0, "seal_money": 6e7, "is_st": False},
        {"thscode": "600002.SH", "last_price": 10.0, "seal_money": 49_999_999.0, "is_st": False},
        {"thscode": "600003.SH", "last_price": 13.0, "seal_money": 9e7, "is_st": False},
    ])
    monkeypatch.setattr(leader_inputs, "_fetch_pool", pool)

    features, notes = leader_inputs.close_confirmation_features(repo, current, sentiment, DAY)

    assert not notes
    assert features["blc_limit_up_verified"].to_list() == [True, False, False]
    assert features["blc_seal_ok"].to_list() == [True, False, True]
    assert features["blc_inputs_ready"].all()
    pool.assert_called_once_with(tmp_path, DAY)


def test_unavailable_inputs_do_not_look_like_a_valid_empty_session(monkeypatch, tmp_path):
    current, sentiment = _frames()
    repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    monkeypatch.setattr(leader_inputs, "cn_now", lambda: datetime(2026, 12, 9, 14, 59, tzinfo=CN_TZ))
    pool = Mock(return_value=None)
    monkeypatch.setattr(leader_inputs, "_fetch_pool", pool)
    features, notes = leader_inputs.close_confirmation_features(repo, current, sentiment, DAY)
    assert not features["blc_inputs_ready"].any() and notes
    pool.assert_not_called()

    monkeypatch.setattr(leader_inputs, "cn_now", lambda: datetime(2026, 12, 9, 15, 6, tzinfo=CN_TZ))
    features, notes = leader_inputs.close_confirmation_features(repo, current, sentiment, DAY)
    assert not features["blc_inputs_ready"].any() and notes

    pool.return_value = []
    features, notes = leader_inputs.close_confirmation_features(repo, current, sentiment, DAY)
    assert features["blc_inputs_ready"].all() and not notes
    assert not features["blc_limit_up_verified"].any()


def test_incomplete_or_duplicated_pool_is_rejected(monkeypatch):
    monkeypatch.setattr(leader_inputs, "_PAGE_SIZE", 1)
    item = {"thscode": "600001.SH"}
    client = SimpleNamespace(_get=Mock(side_effect=[
        {"pagination": {"total": 2, "page": 1}, "item": [item]},
        {"pagination": {"total": 2, "page": 2}, "item": [item]},
    ]))
    with pytest.raises(ValueError, match="duplicated"):
        leader_inputs._read_limit_up_pool(client, DAY)
