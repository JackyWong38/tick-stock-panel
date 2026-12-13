from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace

import polars as pl

from app.services.ext_data import ExtConfig, ExtConfigStore, ExtField
from app.strategy.book_groups import sentiment_context as context
from app.strategy.book_groups.sentiment_rules import (
    INDEX_STATE_FIELD,
    SENTIMENT_FIELD,
    THEME_BREADTH_FIELD,
    THEME_RANK_FIELD,
    THEME_SCORE_FIELD,
)


def _overview(as_of="2026-12-09"):
    return {
        "as_of": as_of,
        "breadth": {"up": 1200, "down": 800},
        "limit": {
            "limit_up": 80,
            "limit_down": 2,
            "broken": 20,
            "seal_rate": 80.0,
            "max_boards": 5,
            "tiers": [{"boards": 2, "count": 4}],
        },
        "indices": [
            {"symbol": "000016.SH", "close": 101, "ma20": 100, "ma60": 99},
            {"symbol": "000001.SH", "close": 101, "ma20": 100, "ma60": 102},
            {"symbol": "399006.SZ", "close": 99, "ma20": 100, "ma60": 101},
        ],
        "concept_rank": {
            "leading": [
                {
                    "name": "算力",
                    "count": 12,
                    "avg_pct": 3.2,
                    "up_count": 9,
                    "down_count": 3,
                    "amount": 2_500_000_000,
                    "source_field": "themes.concept",
                    "leader": {"symbol": "300001.SZ", "change_pct": 0.2},
                }
            ],
            "lagging": [],
        },
        "industry_rank": {"leading": [], "lagging": []},
    }


def test_context_reuses_real_overview_but_does_not_infer_missing_strategy_inputs():
    result = context.build_sentiment_context(
        target_trade_date=date(2026, 12, 9),
        market_overview=_overview(),
        auction_benchmark=None,
    )

    assert result["market"]["as_of"] == "2026-12-09"
    assert result["market"]["metrics"]["seal_rate"] == 0.8
    assert result["market"]["metrics"]["consecutive_limit_up_count"] == 4
    assert result["market"]["metrics"]["highest_board_equiv"] is None
    assert result["market"]["index_state"] == 1
    assert result["market"]["score"] is None
    assert "yesterday_limit_up_premium_pct" in result["market"]["missing_inputs"]
    assert result["themes"][0]["name"] == "算力"
    assert result["themes"][0]["rank"] == 1
    assert result["themes"][0]["limit_up_count"] is None
    assert result["symbol_features"] == []


def test_strategy_index_state_uses_three_documented_indices_and_as_of_closes():
    seen = {}
    close_lists = {
        "000016.SH": [110.0, *([100.0] * 59)],
        "000001.SH": [110.0, *([100.0] * 59)],
        "399006.SZ": [90.0, *([100.0] * 59)],
    }

    class Repo:
        def execute_all(self, sql, params):
            seen["sql"] = sql
            seen["params"] = params
            return [
                (symbol, f"2026-12-{9 - index:02d}", close)
                for symbol, closes in close_lists.items()
                for index, close in enumerate(closes)
            ]

    snapshots = context._sentiment_indices_from_repo(Repo(), date(2026, 12, 9))
    assert seen["params"] == ["000016.SH", "000001.SH", "399006.SZ", date(2026, 12, 9)]
    assert [row["symbol"] for row in snapshots] == ["000016.SH", "000001.SH", "399006.SZ"]
    assert snapshots[0]["ma60"] == 100.0 + 10.0 / 60
    result = context.build_sentiment_context(
        target_trade_date="2026-12-09",
        market_overview={**_overview(), "indices": []},
        auction_benchmark=None,
        sentiment_indices=snapshots,
    )
    assert result["market"]["index_state"] == 2

    overview_only = context.build_sentiment_context(
        target_trade_date="2026-12-09",
        market_overview={**_overview(), "indices": [{"close": 101, "ma20": 100, "ma60": 99}]},
        auction_benchmark=None,
    )
    assert overview_only["market"]["index_state"] is None


def test_explicit_market_metrics_fill_only_their_named_score_inputs():
    complete = {
        "limit_up_count": 100,
        "limit_down_count": 2,
        "seal_rate": 0.80,
        "yesterday_limit_up_premium_pct": 3.0,
        "highest_board_equiv": 6,
        "consecutive_limit_up_count": 20,
        "advance_decline_ratio": 2.0,
        "turnover_vs_20d": 1.15,
    }
    result = context.build_sentiment_context(
        target_trade_date="2026-12-09",
        market_overview=_overview(),
        auction_benchmark=None,
        market_metrics=complete,
    )
    assert result["market"]["score"] == 100
    assert result["market"]["missing_inputs"] == []

    percent_instead_of_ratio = context.build_sentiment_context(
        target_trade_date="2026-12-09",
        market_overview=_overview(),
        auction_benchmark=None,
        market_metrics={**complete, "seal_rate": 80},
    )
    assert percent_instead_of_ratio["market"]["score"] is None
    assert "seal_rate" in percent_instead_of_ratio["market"]["missing_inputs"]


def test_same_day_auction_is_an_observation_and_fallback_is_rejected():
    payload = {
        "state": "ok",
        "trade_date": "2026-12-09",
        "items": [
            {"thscode": "300001.SZ", "auction_pct": 4.25, "tags": ["算力"]},
            {"thscode": "600001.SH", "auction_pct": None, "tags": []},
        ],
    }
    result = context.build_sentiment_context(
        target_trade_date="2026-12-09",
        market_overview=_overview(),
        auction_benchmark=payload,
    )
    assert result["auction"]["same_day_available"] is True
    assert result["auction"]["items"] == [
        {
            "symbol": "300001.SZ",
            "auction_pct": 4.25,
            "auction_pct_unit": "percent",
            "tags": ["算力"],
            "observation_only": True,
        }
    ]
    assert result["auction"]["e10_formal_ready"] is False
    assert "auction_volume" in result["auction"]["e10_missing_inputs"]

    fallback = context.build_sentiment_context(
        target_trade_date="2026-12-09",
        market_overview=_overview(),
        auction_benchmark={**payload, "state": "fallback_prev", "trade_date": "2026-12-08"},
    )
    assert fallback["auction"]["same_day_available"] is False
    assert fallback["auction"]["items"] == []


def test_same_day_theme_members_only_inject_explicit_board_and_rank_fields():
    result = context.build_sentiment_context(
        target_trade_date="2026-12-09",
        market_overview=_overview(),
        auction_benchmark=None,
        theme_snapshots=[
            {
                "theme_id": "concept:算力",
                "name": "算力",
                "trade_date": "2026-12-09",
                "rank": 1,
                "novelty_points": 25,
                "level_points": 18,
                "imagination_points": 20,
                "index_above_ma20": True,
                "turnover_vs_20d": 1.3,
                "members": [
                    {"symbol": "300001.SZ", "is_limit_up": True, "theme_rank": 1},
                    {"symbol": "300002.SZ", "is_limit_up": True, "theme_rank": 2},
                    {"symbol": "300003.SZ", "is_limit_up": False, "theme_rank": 3},
                ],
            }
        ],
    )

    theme = result["themes"][-1]
    assert theme["limit_up_count"] == 2
    assert theme["score"] == 55
    assert theme["grade"] == "C"
    first, second, third = result["symbol_features"]
    assert first["symbol"] == "300001.SZ"
    assert first["date"] == "2026-12-09"
    assert first[THEME_RANK_FIELD] == 1
    assert first[THEME_BREADTH_FIELD] == 2
    assert first[THEME_SCORE_FIELD] == 55
    assert first[SENTIMENT_FIELD] is None
    assert first[INDEX_STATE_FIELD] == 1
    assert second["symbol"] == "300002.SZ"
    assert third["symbol"] == "300003.SZ"

    stale = context.build_sentiment_context(
        target_trade_date="2026-12-09",
        market_overview=_overview(),
        auction_benchmark=None,
        theme_snapshots=[{"name": "旧题材", "trade_date": "2026-12-08", "members": []}],
    )
    assert stale["stale_theme_snapshots"] == ["旧题材"]


def test_loader_uses_existing_market_overview_and_auction_services(monkeypatch):
    seen = {}

    def overview_loader(repo, *, quote_service, depth_service, as_of):
        seen["overview"] = (repo, quote_service, depth_service, as_of)
        return _overview("2026-12-08")

    def auction_loader(data_dir, target):
        seen["auction"] = (data_dir, target)
        return {"state": "ok", "trade_date": "2026-12-09", "items": []}

    monkeypatch.setattr(context, "build_market_overview", overview_loader)
    monkeypatch.setattr(context, "get_auction_benchmark", auction_loader)
    repo = SimpleNamespace(store=SimpleNamespace(data_dir=Path("data")))
    quote, depth = object(), object()
    result = context.load_sentiment_context(
        repo,
        target_trade_date=date(2026, 12, 9),
        market_as_of=date(2026, 12, 8),
        quote_service=quote,
        depth_service=depth,
    )

    assert seen["overview"] == (repo, quote, depth, date(2026, 12, 8))
    assert seen["auction"] == (Path("data"), date(2026, 12, 9))
    assert result["market"]["as_of"] == "2026-12-08"
    assert result["auction"]["trade_date"] == "2026-12-09"
    assert result["auction"]["same_day_available"] is True
    assert result["symbol_features"] == []


def test_official_auction_snapshot_uses_configured_provider_and_date_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(context, "cn_today", lambda: date(2026, 12, 9))

    class Client:
        def __init__(self):
            self.calls = []

        def _get(self, path, params):
            self.calls.append((path, params))
            return {
                "timestamp": 1796808300000,
                "auction_phase": "closed",
                "data_status": "final",
                "total": 1,
                "item": [
                    {
                        "thscode": "600001.SH",
                        "auction_price": 10.3,
                        "auction_pct": 3.0,
                        "auction_volume": 3000,
                        "auction_amount": 30900,
                        "auction_unmatched": 300,
                        "auction_turnover_pct": 0.01,
                        "auction_yesterday_ratio_pct": 6.0,
                        "auction_volume_ratio": 1.2,
                        "pre_close_price": 10.0,
                        "open_price": 10.3,
                        "last_price": 10.3,
                    }
                ],
            }

    client = Client()
    monkeypatch.setattr(context, "_configured_fuyao_provider", lambda: SimpleNamespace(_get_client=lambda: client))
    first = context.load_auction_snapshot(
        tmp_path, target_trade_date=date(2026, 12, 9), candidate_symbols=["600001.SH"]
    )
    assert first["state"] == "ready"
    assert first["items"][0]["item"]["auction_yesterday_ratio_pct"] == 6.0
    assert client.calls == [
        (
            "/api/a-share/auction/snapshot",
            {"thscodes": "600001.SH", "stage": "final"},
        )
    ]
    cached = context.load_auction_snapshot(
        tmp_path, target_trade_date=date(2026, 12, 9), candidate_symbols=["600001.SH"]
    )
    assert cached["cache_hit"] is True
    assert len(client.calls) == 1

    historical = context.load_auction_snapshot(
        tmp_path, target_trade_date=date(2026, 12, 8), candidate_symbols=["600001.SH"]
    )
    assert historical["state"] == "no_historical_endpoint"
    assert len(client.calls) == 1


def test_not_ready_auction_snapshot_is_not_cached(tmp_path, monkeypatch):
    monkeypatch.setattr(context, "cn_today", lambda: date(2026, 12, 9))

    class Client:
        def _get(self, _path, _params):
            return {
                "timestamp": 1796808300000,
                "auction_phase": "live",
                "data_status": "not_ready",
                "item": [{"thscode": "600001.SH", "auction_price": 10.2, "auction_pct": 2.0}],
            }

    monkeypatch.setattr(context, "_configured_fuyao_provider", lambda: SimpleNamespace(_get_client=Client))
    result = context.load_auction_snapshot(
        tmp_path, target_trade_date=date(2026, 12, 9), candidate_symbols=["600001.SH"]
    )
    assert result["state"] == "not_ready"
    assert result["items"][0]["auction_phase"] == "live"
    assert not (tmp_path / "sentiment_context" / "auction_snapshot_date=2026-12-09.json").exists()


def test_e10_auction_conditions_confirm_only_with_all_real_evidence():
    detail = {"auction_phase": "closed", "data_status": "final", "timestamp": 1796808300000}
    item = {"auction_pct": 3.0, "auction_yesterday_ratio_pct": 5.0}
    evidence = {
        "trade_date": "2026-12-09",
        "auction_low": 10.1,
        "post_open_min_low": 10.1,
        "as_of": "2026-12-09T09:35:00",
    }
    common = {
        "symbol": "600001.SH",
        "item": item,
        "detail_meta": detail,
        "price_limit_pct": 0.10,
        "market_phase": "升温",
        "yesterday_limit_up_premium_pct": 2.0,
        "is_theme_leader": True,
        "target_trade_date": "2026-12-09",
    }
    confirmed = context._auction_check(**common, post_open_evidence=evidence)
    assert confirmed["e10_auction_setup_ready"] is True
    assert confirmed["e10_entry_confirmed"] is True
    assert confirmed["e10_status"] == "confirmed"

    broken = context._auction_check(
        **common,
        post_open_evidence={**evidence, "post_open_min_low": 10.0},
    )
    assert broken["e10_entry_confirmed"] is False
    assert "post_open_above_auction_low" in broken["e10_failed_conditions"]

    missing_low = context._auction_check(**common, post_open_evidence=None)
    assert missing_low["e10_entry_confirmed"] is None
    assert missing_low["e10_status"] == "observed"
    assert "post_open_above_auction_low" in missing_low["e10_missing_inputs"]

    twenty_pct = context._auction_check(
        **{**common, "item": {**item, "auction_pct": 9.0}, "price_limit_pct": 0.20},
        post_open_evidence=evidence,
    )
    assert twenty_pct["e10_auction_setup_ready"] is True


def test_prepare_builds_same_day_theme_features_and_joinable_e10_minute_fields(
    tmp_path, monkeypatch
):
    day = date(2026, 12, 9)
    monkeypatch.setattr(context, "cn_today", lambda: day)
    monkeypatch.setattr(context, "build_market_overview", lambda *args, **kwargs: _overview())
    monkeypatch.setattr(
        context,
        "get_auction_benchmark",
        lambda *_args: {
            "state": "ok",
            "trade_date": "2026-12-09",
            "items": [{"thscode": "600001.SH", "auction_pct": 3.0, "tags": ["算力"]}],
        },
    )

    class Client:
        def _get(self, _path, params):
            symbols = params["thscodes"].split(",")
            return {
                "timestamp": 1796808300000,
                "auction_phase": "final",
                "data_status": "ready",
                "item": [
                    {
                        "thscode": symbol,
                        "auction_price": 10.3,
                        "auction_pct": 3.0,
                        "auction_volume": 3000,
                        "auction_amount": 30900,
                        "auction_unmatched": 300,
                        "auction_turnover_pct": 0.01,
                        "auction_yesterday_ratio_pct": 6.0,
                        "auction_volume_ratio": 1.2,
                        "pre_close_price": 10.0,
                        "open_price": 10.3,
                        "last_price": 10.3,
                    }
                    for symbol in symbols
                ],
            }

    monkeypatch.setattr(context, "_configured_fuyao_provider", lambda: SimpleNamespace(_get_client=Client))

    store = ExtConfigStore(tmp_path)
    store.upsert(
        ExtConfig(
            id="concepts",
            label="概念",
            mode="snapshot",
            fields=[ExtField("concept", "string", "概念")],
        )
    )
    ext_dir = tmp_path / "ext_data" / "concepts"
    ext_dir.mkdir(parents=True, exist_ok=True)
    pl.DataFrame(
        {"symbol": ["600001.SH", "600002.SH", "600003.SH"], "concept": ["算力", "算力", "算力"]}
    ).write_parquet(ext_dir / "part.parquet")

    enriched = pl.DataFrame(
        {
            "symbol": ["600001.SH", "600002.SH", "600003.SH"],
            "date": [day, day, day],
            "change_pct": [0.10, 0.08, 0.03],
            "amount": [3_000_000.0, 2_000_000.0, 1_000_000.0],
            "consecutive_limit_ups": [2, 1, 0],
            "signal_limit_up": [True, True, False],
            "price_limit_pct": [0.10, 0.10, 0.10],
        }
    )
    repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    prepared = context.prepare_sentiment_context(
        repo,
        enriched,
        target_trade_date=day,
        candidate_symbols=["600001.SH"],
        market_phase="升温",
        yesterday_limit_up_premium_pct=2.0,
        post_open_evidence={
            "600001.SH": {
                "trade_date": "2026-12-09",
                "auction_low": 10.2,
                "post_open_min_low": 10.25,
                "as_of": "2026-12-09T09:35:00",
            }
        },
    )

    assert prepared["daily_features"].height == 3
    feature = next(row for row in prepared["daily_feature_rows"] if row["symbol"] == "600001.SH")
    assert feature[THEME_RANK_FIELD] == 1
    assert feature[THEME_BREADTH_FIELD] == 2
    assert feature[SENTIMENT_FIELD] is None
    minute_feature = prepared["minute_features"].to_dicts()[0]
    assert minute_feature["auction_volume"] == 3000
    assert minute_feature["auction_yesterday_ratio_pct"] == 6.0
    assert minute_feature["e10_entry_confirmed"] is True

    minute = pl.DataFrame(
        {
            "symbol": ["600001.SH"],
            "datetime": [datetime(2026, 12, 9, 9, 35)],
            "close": [10.5],
        }
    )
    joined = context.attach_e10_minute_features(minute, prepared)
    assert joined["auction_volume"].item() == 3000
    assert joined["e10_entry_confirmed"].item() is True


def test_prepare_minute_features_keeps_auction_fields_after_sparse_candidates(tmp_path, monkeypatch):
    day = date(2026, 12, 9)
    candidates = [f"{600000 + offset:06}.SH" for offset in range(100)]
    late_symbol = "601999.SH"
    repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    monkeypatch.setattr(context, "_theme_snapshots_from_repo", lambda *_: ([], False))

    prepared = context.prepare_sentiment_context(
        repo,
        pl.DataFrame(),
        target_trade_date=day,
        market_overview=_overview(),
        auction_benchmark={
            "state": "ok", "trade_date": day.isoformat(),
            "items": [{"thscode": late_symbol, "auction_pct": 9.988, "tags": ["算力"]}],
        },
        candidate_symbols=candidates,
        sentiment_indices=[],
        fetch_auction=False,
    )

    features = prepared["minute_features"]
    assert features.height == 101
    assert features["auction_pct"].null_count() == 100
    joined = context.attach_e10_minute_features(pl.DataFrame({
        "symbol": [late_symbol],
        "datetime": [datetime(2026, 12, 9, 9, 35)],
    }), prepared)
    row = joined.row(0, named=True)
    assert row["auction_pct"] == 9.988
    assert row["benchmark_auction_pct"] == 9.988
    assert row["auction_tags"] == ["算力"]
    assert row["e10_entry_confirmed"] is None
