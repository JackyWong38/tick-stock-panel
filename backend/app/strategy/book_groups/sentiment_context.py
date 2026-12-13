"""Read-only adapters for real market, theme, and auction context."""

from __future__ import annotations

import json
import logging
import math
from collections.abc import Mapping, Sequence
from contextlib import suppress
from datetime import UTC, date, datetime
from pathlib import Path
from threading import Lock
from typing import Any
from zoneinfo import ZoneInfo

import polars as pl

from app.market_time import cn_now, cn_today
from app.services.auction_benchmark import get_auction_benchmark
from app.services.ext_data import ExtConfigStore
from app.services.market_overview_builder import (
    _dimension_field,
    _dimension_values,
    _ext_files,
    _read_ext_rows,
    _symbol_keys,
    build_market_overview,
)
from app.strategy.book_groups.sentiment_rules import (
    INDEX_STATE_FIELD,
    SENTIMENT_FIELD,
    THEME_BREADTH_FIELD,
    THEME_RANK_FIELD,
    THEME_SCORE_FIELD,
    index_state_from_moving_averages,
    score_market_sentiment,
    score_theme,
    theme_grade,
)

_AUCTION_E10_MISSING = (
    "market_phase",
    "yesterday_limit_up_premium_pct",
    "candidate_leader_status",
    "price_limit_pct",
    "auction_phase_final_ready",
    "auction_price_pct",
    "auction_volume",
    "auction_yesterday_ratio_pct",
    "auction_low",
    "post_open_min_low",
    "post_open_snapshot_time",
)

_AUCTION_SNAPSHOT_PATH = "/api/a-share/auction/snapshot"
_AUCTION_SNAPSHOT_BATCH = 100
_FINAL_AUCTION_STATES = frozenset({("final", "ready"), ("closed", "final")})
_SENTIMENT_INDEX_SYMBOLS = ("000016.SH", "000001.SH", "399006.SZ")
_SENTIMENT_METRIC_KEYS = (
    "limit_up_count",
    "limit_down_count",
    "seal_rate",
    "yesterday_limit_up_premium_pct",
    "highest_board_equiv",
    "consecutive_limit_up_count",
    "advance_decline_ratio",
    "turnover_vs_20d",
)
_BJ = ZoneInfo("Asia/Shanghai")
logger = logging.getLogger(__name__)
_AUCTION_CACHE_LOCK = Lock()


def _auction_detail_cache_path(data_dir: Path, target_trade_date: str) -> Path:
    return data_dir / "sentiment_context" / f"auction_snapshot_date={target_trade_date}.json"


def _final_auction_ready(phase: Any, status: Any) -> bool:
    """Accept documented and live-observed final status pairs; reject unknown enums."""
    return (str(phase or "").lower(), str(status or "").lower()) in _FINAL_AUCTION_STATES


def _load_auction_detail_cache(path: Path, target_trade_date: str) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"trade_date": target_trade_date, "items": {}}
    if (
        not isinstance(payload, dict)
        or payload.get("trade_date") != target_trade_date
        or not _final_auction_ready(payload.get("auction_phase"), payload.get("data_status"))
        or not isinstance(payload.get("items"), dict)
    ):
        return {"trade_date": target_trade_date, "items": {}}
    if not isinstance(payload.get("queried_symbols"), list):
        payload["queried_symbols"] = list(payload["items"])
    return payload


def _store_auction_detail_cache(path: Path, payload: Mapping[str, Any]) -> None:
    temporary = path.with_name(path.name + ".part")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        temporary.replace(path)
    except OSError as exc:
        with suppress(OSError):
            temporary.unlink(missing_ok=True)
        logger.debug("E10 竞价日缓存写入失败 (%s)", type(exc).__name__)


def _configured_fuyao_provider():
    """Use the already configured Fuyao provider; this helper never reads the key."""
    from app.data_providers import custom as custom_sources

    if not custom_sources.is_custom_provider("fuyao"):
        return None
    return custom_sources.get_provider("fuyao")


def _request_auction_snapshot(provider, symbols: Sequence[str]) -> dict[str, Any]:
    """Call the official endpoint through Fuyao's authenticated client."""
    client = provider._get_client()
    return client._get(
        _AUCTION_SNAPSHOT_PATH,
        {"thscodes": ",".join(symbols), "stage": "final"},
    )


def _normalize_symbols(values: Sequence[str] | None) -> list[str]:
    output: list[str] = []
    seen: set[str] = set()
    for value in values or ():
        symbol = str(value or "").strip().upper()
        if symbol and symbol not in seen:
            seen.add(symbol)
            output.append(symbol)
    return output


def load_auction_snapshot(
    data_dir: Path,
    *,
    target_trade_date: date,
    candidate_symbols: Sequence[str],
    allow_request: bool = True,
) -> dict[str, Any]:
    # The E10 scanner and scheduled leader collector can update the same day file.
    with _AUCTION_CACHE_LOCK:
        return _load_auction_snapshot(data_dir, target_trade_date, candidate_symbols, allow_request)


def _load_auction_snapshot(
    data_dir: Path, target_trade_date: date, candidate_symbols: Sequence[str], allow_request: bool,
) -> dict[str, Any]:
    """Load final auction details for at most 100 candidates, caching ready data per day.

    The official snapshot endpoint has no historical-date argument, so only today's
    cache miss may issue a request. Past dates are served from an exact-date cache only.
    """
    target = target_trade_date.isoformat()
    requested = _normalize_symbols(candidate_symbols)[:_AUCTION_SNAPSHOT_BATCH]
    path = _auction_detail_cache_path(data_dir, target)
    cached = _load_auction_detail_cache(path, target)
    cached_items = cached.get("items", {})
    queried_symbols = set(_normalize_symbols(cached.get("queried_symbols", [])))
    missing = [symbol for symbol in requested if symbol not in queried_symbols]

    response_meta: dict[str, Any] = {
        "trade_date": target,
        "requested_symbols": requested,
        "items": [cached_items[symbol] for symbol in requested if symbol in cached_items],
        "unavailable_symbols": [
            symbol for symbol in requested if symbol in queried_symbols and symbol not in cached_items
        ],
        "auction_phase": cached.get("auction_phase"),
        "data_status": cached.get("data_status"),
        "timestamp": cached.get("timestamp"),
        "state": "ready" if requested and not missing else "partial",
        "cache_hit": bool(requested) and not missing,
        "missing_symbols": missing,
        "scope_limited": len(_normalize_symbols(candidate_symbols)) > len(requested),
        "source": "fuyao:/api/a-share/auction/snapshot?stage=final",
    }
    if not requested:
        response_meta["state"] = "no_candidates"
        return response_meta
    if not missing:
        return response_meta
    if not allow_request or target != cn_today().isoformat():
        response_meta["state"] = "no_historical_endpoint"
        return response_meta

    provider = _configured_fuyao_provider()
    if provider is None:
        response_meta["state"] = "source_unavailable"
        return response_meta

    try:
        raw = _request_auction_snapshot(provider, missing)
        received_at = cn_now().isoformat(timespec="milliseconds")
    except Exception as exc:  # noqa: BLE001 — optional data must not break strategy context.
        logger.info("E10 竞价快照不可用 (%s)", type(exc).__name__)
        response_meta["state"] = "request_failed"
        return response_meta

    raw = raw if isinstance(raw, Mapping) else {}
    phase = str(raw.get("auction_phase") or "unknown")
    status = str(raw.get("data_status") or "unknown")
    try:
        timestamp = int(raw.get("timestamp")) if raw.get("timestamp") is not None else None
    except (TypeError, ValueError):
        timestamp = None
    raw_items = raw.get("item") if isinstance(raw.get("item"), list) else []
    received = {
        str(item.get("thscode") or "").strip().upper(): dict(item)
        for item in raw_items
        if isinstance(item, Mapping) and item.get("thscode")
    }
    ready = _final_auction_ready(phase, status)
    if ready:
        for symbol, item in received.items():
            cached_items[symbol] = {
                "item": item,
                "auction_phase": phase,
                "data_status": status,
                "timestamp": timestamp,
                "received_at": received_at,
            }
        queried_symbols.update(missing)
        # Persist only immutable, final, ready snapshots. Temporary not_ready results retry next call.
        _store_auction_detail_cache(
            path,
            {
                "trade_date": target,
                "auction_phase": phase,
                "data_status": status,
                "timestamp": timestamp,
                "items": cached_items,
                "queried_symbols": sorted(queried_symbols),
            },
        )

    response_meta.update(
        {
            "items": [cached_items[symbol] for symbol in requested if symbol in cached_items]
            if ready
            else [
                {
                    "item": item,
                    "auction_phase": phase,
                    "data_status": status,
                    "timestamp": timestamp,
                }
                for item in received.values()
            ],
            "auction_phase": phase,
            "data_status": status,
            "timestamp": timestamp,
            "state": "ready" if ready else "not_ready",
            "cache_hit": False,
            "missing_symbols": [symbol for symbol in requested if symbol not in queried_symbols],
            "unavailable_symbols": [
                symbol for symbol in requested if symbol in queried_symbols and symbol not in cached_items
            ],
        }
    )
    return response_meta


def _iso_day(value: Any) -> str | None:
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if value is None:
        return None
    text = str(value).strip()
    try:
        return date.fromisoformat(text[:10]).isoformat()
    except ValueError:
        return None


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _sentiment_indices_from_repo(repo, as_of: date) -> list[dict[str, Any]]:
    """Build the strategy's fixed 50/Shanghai/ChiNext MA snapshots from daily index data."""
    if repo is None:
        return []
    placeholders = ", ".join("?" for _ in _SENTIMENT_INDEX_SYMBOLS)
    try:
        rows = repo.execute_all(
            f"""
            SELECT symbol, date, close FROM (
                SELECT symbol, date, close,
                       row_number() OVER (PARTITION BY symbol ORDER BY date DESC) AS rn
                FROM kline_index_daily
                WHERE symbol IN ({placeholders}) AND date <= ?
            ) ranked
            WHERE rn <= 60
            ORDER BY symbol, date DESC
            """,
            [*_SENTIMENT_INDEX_SYMBOLS, as_of],
        )
    except Exception:  # noqa: BLE001 — index history is optional context.
        return []
    by_symbol: dict[str, list[float]] = {symbol: [] for symbol in _SENTIMENT_INDEX_SYMBOLS}
    for symbol, _day, close in rows:
        value = _number(close)
        if symbol in by_symbol and value is not None:
            by_symbol[symbol].append(value)
    snapshots = []
    for symbol in _SENTIMENT_INDEX_SYMBOLS:
        closes = by_symbol[symbol]
        snapshots.append(
            {
                "symbol": symbol,
                "close": closes[0] if closes else None,
                "ma20": sum(closes[:20]) / 20 if len(closes) >= 20 else None,
                "ma60": sum(closes[:60]) / 60 if len(closes) >= 60 else None,
            }
        )
    return snapshots


def _market_context(
    overview: Mapping[str, Any] | None,
    sentiment_indices: Sequence[Mapping[str, Any]] | None = None,
    market_metrics: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    if not isinstance(overview, Mapping):
        metrics: dict[str, float | int | None] = {key: None for key in _SENTIMENT_METRIC_KEYS}
        as_of = None
        indices = list(sentiment_indices or ())
        source = "market_overview_builder.build_market_overview"
    else:
        breadth = overview.get("breadth") if isinstance(overview.get("breadth"), Mapping) else {}
        limits = overview.get("limit") if isinstance(overview.get("limit"), Mapping) else {}
        tiers = limits.get("tiers") if isinstance(limits.get("tiers"), list) else []
        consecutive = 0
        for tier in tiers:
            if not isinstance(tier, Mapping):
                continue
            boards = _number(tier.get("boards"))
            count = _number(tier.get("count"))
            if boards is not None and boards >= 2 and count is not None:
                consecutive += int(count)

        up = _number(breadth.get("up"))
        down = _number(breadth.get("down"))
        seal_rate_pct = _number(limits.get("seal_rate"))
        metrics = {
            "limit_up_count": _number(limits.get("limit_up")),
            "limit_down_count": _number(limits.get("limit_down")),
            # market_overview emits percentage units (80 means 80%); the strategy
            # scorer consumes a decimal ratio (0.8), so convert at this boundary.
            "seal_rate": seal_rate_pct / 100 if seal_rate_pct is not None else None,
            "yesterday_limit_up_premium_pct": None,
            # max_boards mixes 10%, 20%, and 30% boards; it is not equivalent board count.
            "highest_board_equiv": None,
            "consecutive_limit_up_count": consecutive,
            "advance_decline_ratio": (
                up / down if up is not None and down is not None and down > 0 else None
            ),
            # activity.vol_ratio is average stock volume, not market amount / 20d mean.
            "turnover_vs_20d": None,
        }
        as_of = _iso_day(overview.get("as_of"))
        if sentiment_indices is not None:
            indices = list(sentiment_indices)
        else:
            source_indices = overview.get("indices") if isinstance(overview.get("indices"), list) else []
            by_symbol = {
                str(row.get("symbol") or "").upper(): row
                for row in source_indices
                if isinstance(row, Mapping)
            }
            indices = [by_symbol[symbol] for symbol in _SENTIMENT_INDEX_SYMBOLS if symbol in by_symbol]
        source = "market_overview_builder.build_market_overview"

    for key in _SENTIMENT_METRIC_KEYS:
        override = _number((market_metrics or {}).get(key))
        if override is not None:
            metrics[key] = override
    if metrics["seal_rate"] is not None and not 0 <= metrics["seal_rate"] <= 1:
        metrics["seal_rate"] = None
    index_state = index_state_from_moving_averages(indices)
    score = score_market_sentiment(metrics)
    return {
        "as_of": as_of,
        "metrics": metrics,
        "score": score,
        "index_state": index_state,
        "missing_inputs": [key for key, value in metrics.items() if value is None],
        "source": source,
    }


def _theme_rows(
    overview: Mapping[str, Any] | None,
    snapshots: Sequence[Mapping[str, Any]] | None,
    expected_theme_date: str | None,
) -> tuple[list[dict[str, Any]], list[str]]:
    rows: list[dict[str, Any]] = []
    stale: list[str] = []
    if isinstance(overview, Mapping):
        for kind in ("concept", "industry"):
            container = overview.get(f"{kind}_rank")
            if not isinstance(container, Mapping):
                continue
            for side in ("leading", "lagging"):
                items = container.get(side)
                if not isinstance(items, list):
                    continue
                for rank, item in enumerate(items, start=1):
                    if not isinstance(item, Mapping) or not item.get("name"):
                        continue
                    rows.append(
                        {
                            "theme_id": None,
                            "name": str(item["name"]),
                            "kind": kind,
                            "side": side,
                            "rank": rank,
                            "trade_date": _iso_day(overview.get("as_of")),
                            "member_count": _number(item.get("count")),
                            "avg_pct": _number(item.get("avg_pct")),
                            "up_count": _number(item.get("up_count")),
                            "down_count": _number(item.get("down_count")),
                            "amount": _number(item.get("amount")),
                            "source_field": item.get("source_field"),
                            "leader": item.get("leader"),
                            # Aggregated overview rows do not expose sealed limit-up count.
                            "limit_up_count": None,
                            "score": None,
                            "grade": None,
                            "source": "market_overview_builder",
                        }
                    )

    for snapshot in snapshots or ():
        if not isinstance(snapshot, Mapping):
            continue
        snapshot_day = _iso_day(snapshot.get("trade_date"))
        if expected_theme_date and snapshot_day != expected_theme_date:
            stale.append(str(snapshot.get("name") or snapshot.get("theme_id") or "unknown"))
            continue
        members = snapshot.get("members") if isinstance(snapshot.get("members"), list) else []
        member_flags = [member.get("is_limit_up") for member in members if isinstance(member, Mapping)]
        if members and len(member_flags) == len(members) and all(isinstance(flag, bool) for flag in member_flags):
            limit_up_count = sum(member_flags)
        else:
            # Only a provider-declared count is accepted; OHLCV must not stand in for board events.
            limit_up_count = snapshot.get("limit_up_count")

        inputs = {
            "novelty_points": _number(snapshot.get("novelty_points")),
            "level_points": _number(snapshot.get("level_points")),
            "imagination_points": _number(snapshot.get("imagination_points")),
            "limit_up_count": _number(limit_up_count),
            "index_above_ma20": snapshot.get("index_above_ma20")
            if isinstance(snapshot.get("index_above_ma20"), bool)
            else None,
            "turnover_vs_20d": _number(snapshot.get("turnover_vs_20d")),
        }
        score = score_theme(**inputs)
        rows.append(
            {
                "theme_id": snapshot.get("theme_id"),
                "name": snapshot.get("name"),
                "kind": snapshot.get("kind", "concept"),
                "trade_date": snapshot_day,
                "rank": _number(snapshot.get("rank")),
                "member_count": len(members) if members else _number(snapshot.get("member_count")),
                "limit_up_count": int(inputs["limit_up_count"])
                if inputs["limit_up_count"] is not None
                else None,
                "score": score,
                "grade": theme_grade(score),
                "score_inputs": inputs,
                "members": members,
                "source": snapshot.get("source", "provided_theme_snapshot"),
                "member_ranks": {
                    str(member.get("symbol") or "").strip().upper(): _number(member.get("theme_rank"))
                    for member in members
                    if isinstance(member, Mapping)
                    and member.get("symbol")
                    and member.get("theme_rank") is not None
                },
            }
        )
    return rows, stale


def _path_partition_date(path: Path) -> str | None:
    for parent in path.parents:
        if parent.name.startswith("date="):
            return _iso_day(parent.name[5:])
    return None


def _theme_snapshots_from_repo(
    repo, enriched_frame: pl.DataFrame, trade_date: date
) -> tuple[list[dict[str, Any]], list[str]]:
    """Join the current enriched rows to the same concept membership used by overview."""
    if enriched_frame is None or enriched_frame.is_empty() or "symbol" not in enriched_frame.columns:
        return [], ["enriched_frame_empty_or_missing_symbol"]
    if "date" not in enriched_frame.columns:
        return [], ["enriched_frame_missing_date"]

    try:
        frame = enriched_frame.filter(pl.col("date").cast(pl.Date) == pl.lit(trade_date))
    except (pl.exceptions.PolarsError, TypeError):
        return [], ["enriched_frame_date_invalid"]
    if frame.is_empty():
        return [], ["enriched_frame_date_mismatch"]
    columns = [
        key
        for key in (
            "symbol",
            "date",
            "name",
            "change_pct",
            "amount",
            "consecutive_limit_ups",
            "signal_limit_up",
            "price_limit_pct",
        )
        if key in frame.columns
    ]
    stock_rows = frame.select(columns).to_dicts()
    quote_map: dict[str, dict[str, Any]] = {}
    for row in stock_rows:
        symbol = str(row.get("symbol") or "").strip().upper()
        if symbol:
            quote_map[symbol] = row
            quote_map[symbol.split(".", 1)[0]] = row

    data_dir = repo.store.data_dir
    groups: dict[str, dict[str, dict[str, Any]]] = {}
    sources: dict[str, str] = {}
    stale: list[str] = []
    for config in ExtConfigStore(data_dir).load_all():
        if config.market_level:
            continue
        field = _dimension_field(config, "concept")
        if not field:
            continue
        files = _ext_files(data_dir, config)
        if not files:
            continue
        if config.mode == "timeseries":
            dates = [_path_partition_date(Path(filename)) for filename in files]
            source_date = max((day for day in dates if day), default=None)
            if source_date != trade_date.isoformat():
                stale.append(f"{config.id}.{field}:{source_date or 'unknown'}")
                continue
        for ext_row in _read_ext_rows(data_dir, config, field):
            row = next((quote_map[key] for key in _symbol_keys(ext_row, config) if key in quote_map), None)
            if row is None:
                continue
            symbol = str(row.get("symbol") or "").strip().upper()
            for name in _dimension_values(ext_row.get(field)):
                groups.setdefault(name, {})[symbol] = row
                sources.setdefault(name, f"{config.id}.{field}")

    summaries: list[tuple[str, float | None, dict[str, dict[str, Any]]]] = []
    for name, members in groups.items():
        changes = [_number(row.get("change_pct")) for row in members.values()]
        changes = [value for value in changes if value is not None]
        avg_pct = sum(changes) / len(changes) if changes else None
        summaries.append((name, avg_pct, members))
    summaries.sort(
        key=lambda item: (item[1] is not None, item[1] if item[1] is not None else float("-inf"), item[0]),
        reverse=True,
    )

    snapshots: list[dict[str, Any]] = []
    for rank, (name, avg_pct, members) in enumerate(summaries[:5], start=1):
        limit_flags = [row.get("signal_limit_up") for row in members.values()]
        limit_up_count = (
            sum(flag is True for flag in limit_flags)
            if limit_flags and all(isinstance(flag, bool) for flag in limit_flags)
            else None
        )
        def member_sort_key(pair: tuple[str, Mapping[str, Any]]) -> tuple[float, float, float, str]:
            symbol, row = pair
            boards = _number(row.get("consecutive_limit_ups"))
            change = _number(row.get("change_pct"))
            amount = _number(row.get("amount"))
            return (
                -(boards if boards is not None else 0.0),
                -(change if change is not None else float("-inf")),
                -(amount if amount is not None else 0.0),
                symbol,
            )

        ranked = sorted(members.items(), key=member_sort_key)
        member_rows = [
            {
                "symbol": symbol,
                "is_limit_up": row.get("signal_limit_up")
                if isinstance(row.get("signal_limit_up"), bool)
                else None,
                "theme_rank": position,
                "change_pct": _number(row.get("change_pct")),
                "consecutive_boards": _number(row.get("consecutive_limit_ups")),
                "amount": _number(row.get("amount")),
                "price_limit_pct": _number(row.get("price_limit_pct")),
            }
            for position, (symbol, row) in enumerate(ranked, start=1)
        ]
        snapshots.append(
            {
                "theme_id": f"concept:{name}",
                "name": name,
                "kind": "concept",
                "trade_date": trade_date.isoformat(),
                "rank": rank,
                "avg_pct": avg_pct,
                "member_count": len(members),
                "limit_up_count": limit_up_count,
                "members": member_rows,
                "source": sources.get(name),
            }
        )
    return snapshots, stale


def _auction_context(
    payload: Mapping[str, Any] | None, target_trade_date: str | None
) -> dict[str, Any]:
    if not isinstance(payload, Mapping):
        return {
            "state": "unavailable",
            "trade_date": None,
            "items": [],
            "source": "auction_benchmark.get_auction_benchmark",
            "e10_formal_ready": False,
            "e10_missing_inputs": list(_AUCTION_E10_MISSING),
        }

    source_day = _iso_day(payload.get("trade_date"))
    state = str(payload.get("state") or "unknown")
    same_day = bool(target_trade_date and source_day == target_trade_date and state == "ok")
    items: list[dict[str, Any]] = []
    raw_items = payload.get("items")
    if same_day and isinstance(raw_items, list):
        for item in raw_items:
            if not isinstance(item, Mapping):
                continue
            symbol = str(item.get("thscode") or "").strip().upper()
            auction_pct = _number(item.get("auction_pct"))
            if not symbol or auction_pct is None:
                continue
            items.append(
                {
                    "symbol": symbol,
                    "auction_pct": auction_pct,
                    "auction_pct_unit": "percent",
                    "tags": [str(tag) for tag in item.get("tags", []) if tag is not None]
                    if isinstance(item.get("tags"), list)
                    else [],
                    "observation_only": True,
                }
            )
    return {
        "state": state,
        "trade_date": source_day,
        "same_day_available": same_day,
        "provider_capture_time": None,
        "scope": "curated_watchlist_not_full_market",
        "items": items,
        "e10_formal_ready": False,
        "e10_missing_inputs": list(_AUCTION_E10_MISSING),
        "source": "auction_benchmark.get_auction_benchmark",
    }


def build_sentiment_context(
    *,
    target_trade_date: date | str,
    market_overview: Mapping[str, Any] | None,
    auction_benchmark: Mapping[str, Any] | None,
    theme_snapshots: Sequence[Mapping[str, Any]] | None = None,
    sentiment_indices: Sequence[Mapping[str, Any]] | None = None,
    market_metrics: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Normalize real source payloads while preserving their individual dates."""
    target = _iso_day(target_trade_date)
    market = _market_context(market_overview, sentiment_indices, market_metrics)
    theme_day = market["as_of"] or target
    themes, stale_themes = _theme_rows(market_overview, theme_snapshots, theme_day)
    auction = _auction_context(auction_benchmark, target)
    feature_date = market["as_of"]
    symbol_features: dict[str, dict[str, Any]] = {}
    # Unknown fields stay absent so consumers cannot mistake missing sources for zeroes.
    for theme in themes:
        if theme.get("trade_date") != feature_date or not theme.get("members"):
            continue
        for member in theme["members"]:
            if not isinstance(member, Mapping) or not member.get("symbol"):
                continue
            symbol = str(member["symbol"]).strip().upper()
            feature = symbol_features.setdefault(
                symbol,
                {
                    "symbol": symbol,
                    "date": feature_date,
                    SENTIMENT_FIELD: market["score"],
                    INDEX_STATE_FIELD: market["index_state"],
                },
            )
            member_rank = theme.get("member_ranks", {}).get(symbol)
            if member_rank is not None:
                feature.setdefault(THEME_RANK_FIELD, member_rank)
            if theme.get("limit_up_count") is not None:
                feature.setdefault(THEME_BREADTH_FIELD, theme["limit_up_count"])
            if theme.get("score") is not None:
                feature.setdefault(THEME_SCORE_FIELD, theme["score"])
    return {
        "schema": "book_sentiment_context.v1",
        "target_trade_date": target,
        "market": market,
        "themes": themes,
        "stale_theme_snapshots": stale_themes,
        "auction": auction,
        # Feature rows are only produced for same-day sector-member snapshots.
        # Auction observations remain separate because the strategy needs post-open evidence.
        "symbol_features": list(symbol_features.values()),
        "auction_observations": auction["items"],
    }


def load_sentiment_context(
    repo,
    *,
    target_trade_date: date,
    market_as_of: date | None = None,
    quote_service=None,
    depth_service=None,
    theme_snapshots: Sequence[Mapping[str, Any]] | None = None,
    sentiment_indices: Sequence[Mapping[str, Any]] | None = None,
    market_metrics: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Load existing providers; market and auction dates remain independently visible."""
    overview = build_market_overview(
        repo,
        quote_service=quote_service,
        depth_service=depth_service,
        as_of=market_as_of,
    )
    auction = get_auction_benchmark(repo.store.data_dir, target_trade_date)
    overview_day = _iso_day(overview.get("as_of")) if isinstance(overview, Mapping) else None
    try:
        index_day = market_as_of or date.fromisoformat(overview_day or "")
    except ValueError:
        index_day = target_trade_date
    indices = sentiment_indices if sentiment_indices is not None else _sentiment_indices_from_repo(repo, index_day)
    return build_sentiment_context(
        target_trade_date=target_trade_date,
        market_overview=overview,
        auction_benchmark=auction,
        theme_snapshots=theme_snapshots,
        sentiment_indices=indices,
        market_metrics=market_metrics,
    )


def _frame_trade_date(frame: pl.DataFrame, fallback: date) -> date:
    if frame is None or frame.is_empty() or "date" not in frame.columns:
        return fallback
    try:
        value = frame.get_column("date").cast(pl.Date).max()
    except (pl.exceptions.PolarsError, TypeError):
        return fallback
    return value if isinstance(value, date) else fallback


def _auction_check(
    *,
    symbol: str,
    item: Mapping[str, Any],
    detail_meta: Mapping[str, Any],
    price_limit_pct: float | None,
    market_phase: str | None,
    yesterday_limit_up_premium_pct: float | None,
    is_theme_leader: bool | None,
    post_open_evidence: Mapping[str, Any] | None,
    target_trade_date: str,
) -> dict[str, Any]:
    auction_pct = _number(item.get("auction_pct"))
    volume_ratio = _number(item.get("auction_yesterday_ratio_pct"))
    phase = str(detail_meta.get("auction_phase") or "unknown")
    data_status = str(detail_meta.get("data_status") or "unknown")
    final_ready: bool | None = True if _final_auction_ready(phase, data_status) else None
    if price_limit_pct is None or auction_pct is None:
        price_band_ok = None
    elif 0 < price_limit_pct <= 0.15:
        price_band_ok = 2 <= auction_pct <= 7
    elif 0.15 < price_limit_pct <= 0.25:
        price_band_ok = 4 <= auction_pct <= 10
    else:
        price_band_ok = False
    auction_volume_ok = volume_ratio >= 5 if volume_ratio is not None else None
    phase_ok = market_phase in {"复苏", "升温"} if market_phase is not None else None
    premium = _number(yesterday_limit_up_premium_pct)
    premium_ok = premium >= 2 if premium is not None else None

    if post_open_evidence is None:
        post_open_ok = None
    else:
        evidence_day = _iso_day(post_open_evidence.get("trade_date"))
        auction_low = _number(post_open_evidence.get("auction_low"))
        post_open_min_low = _number(post_open_evidence.get("post_open_min_low"))
        as_of_raw = post_open_evidence.get("as_of")
        try:
            observed_at = datetime.fromisoformat(str(as_of_raw))
            observed_at = observed_at.replace(tzinfo=_BJ) if observed_at.tzinfo is None else observed_at.astimezone(_BJ)
            observed_after_open = (
                observed_at.date().isoformat() == target_trade_date
                and datetime.strptime("09:30", "%H:%M").time()
                <= observed_at.time()
                <= datetime.strptime("15:00", "%H:%M").time()
            )
        except (TypeError, ValueError):
            observed_after_open = False
        post_open_ok = (
            post_open_min_low >= auction_low
            if observed_after_open
            and evidence_day == target_trade_date
            and auction_low is not None
            and post_open_min_low is not None
            else None
        )

    checks = {
        "market_phase": phase_ok,
        "yesterday_limit_up_premium_pct": premium_ok,
        "candidate_leader_status": is_theme_leader,
        "auction_phase_final_ready": final_ready,
        "auction_price_range": price_band_ok,
        "auction_volume_ratio": auction_volume_ok,
        "post_open_above_auction_low": post_open_ok,
    }
    missing = [key for key, value in checks.items() if value is None]
    failed = [key for key, value in checks.items() if value is False]
    confirmed: bool | None = False if failed else True if not missing else None
    auction_setup = (
        False
        if final_ready is False or price_band_ok is False or auction_volume_ok is False
        else True
        if final_ready is True and price_band_ok is True and auction_volume_ok is True
        else None
    )
    return {
        "symbol": symbol,
        "e10_auction_setup_ready": auction_setup,
        "e10_entry_confirmed": confirmed,
        "e10_status": "confirmed" if confirmed is True else "rejected" if confirmed is False else "observed",
        "e10_missing_inputs": missing,
        "e10_failed_conditions": failed,
        "e10_is_theme_leader": is_theme_leader,
        "e10_market_phase": market_phase,
        "e10_yesterday_limit_up_premium_pct": premium,
    }


def prepare_sentiment_context(
    repo,
    enriched_frame: pl.DataFrame,
    *,
    target_trade_date: date,
    market_as_of: date | None = None,
    market_overview: Mapping[str, Any] | None = None,
    auction_benchmark: Mapping[str, Any] | None = None,
    candidate_symbols: Sequence[str] | None = None,
    leader_symbols: Sequence[str] | None = None,
    candidate_limit_pcts: Mapping[str, float] | None = None,
    theme_snapshots: Sequence[Mapping[str, Any]] | None = None,
    sentiment_indices: Sequence[Mapping[str, Any]] | None = None,
    market_metrics: Mapping[str, Any] | None = None,
    market_phase: str | None = None,
    yesterday_limit_up_premium_pct: float | None = None,
    post_open_evidence: Mapping[str, Mapping[str, Any]] | None = None,
    fetch_auction: bool = True,
    quote_service=None,
    depth_service=None,
) -> dict[str, Any]:
    """Prepare dated daily features and joinable E10 auction fields for a current context.

    ``candidate_symbols`` should contain real theme candidates in priority order;
    final auction details are fetched only for those, derived theme leaders, and the
    same-day benchmark list, capped at the vendor's 100-symbol request limit.
    ``candidate_limit_pcts`` uses the enriched ``price_limit_pct`` decimal unit.
    """
    market_day = market_as_of or _frame_trade_date(enriched_frame, target_trade_date)
    if market_overview is None:
        market_overview = build_market_overview(
            repo,
            quote_service=quote_service,
            depth_service=depth_service,
            as_of=market_day,
        )
    if auction_benchmark is None and fetch_auction:
        auction_benchmark = get_auction_benchmark(repo.store.data_dir, target_trade_date)

    themes, stale_membership = _theme_snapshots_from_repo(repo, enriched_frame, market_day)
    all_themes = [*(theme_snapshots or ()), *themes]
    indices = sentiment_indices if sentiment_indices is not None else _sentiment_indices_from_repo(repo, market_day)
    current_metrics = dict(market_metrics or {})
    if yesterday_limit_up_premium_pct is not None:
        current_metrics.setdefault("yesterday_limit_up_premium_pct", yesterday_limit_up_premium_pct)
    context = build_sentiment_context(
        target_trade_date=target_trade_date,
        market_overview=market_overview,
        auction_benchmark=auction_benchmark,
        theme_snapshots=all_themes,
        sentiment_indices=indices,
        market_metrics=current_metrics,
    )
    daily_rows = context["symbol_features"]

    ranked_leaders = [
        member["symbol"]
        for theme in all_themes
        for member in theme.get("members", [])
        if isinstance(member, Mapping) and member.get("theme_rank") == 1
    ]
    resolved_leaders = set(_normalize_symbols(leader_symbols) if leader_symbols is not None else ranked_leaders)
    benchmark_symbols = [item.get("symbol") for item in context["auction"]["items"]]
    requested_symbols = _normalize_symbols(
        [*(candidate_symbols or ()), *ranked_leaders, *benchmark_symbols]
    )

    limit_pct_by_symbol = {
        str(symbol).strip().upper(): _number(value)
        for symbol, value in (candidate_limit_pcts or {}).items()
        if symbol
    }
    for theme in all_themes:
        for member in theme.get("members", []):
            if not isinstance(member, Mapping):
                continue
            symbol = str(member.get("symbol") or "").strip().upper()
            limit_pct = _number(member.get("price_limit_pct"))
            if symbol and symbol not in limit_pct_by_symbol and limit_pct is not None:
                limit_pct_by_symbol[symbol] = limit_pct

    details = load_auction_snapshot(
        repo.store.data_dir,
        target_trade_date=target_trade_date,
        candidate_symbols=requested_symbols,
    ) if fetch_auction else {}
    detail_by_symbol: dict[str, Mapping[str, Any]] = {}
    for wrapper in details.get("items", []):
        if not isinstance(wrapper, Mapping):
            continue
        actual = wrapper.get("item")
        if isinstance(actual, Mapping):
            symbol = str(actual.get("thscode") or "").strip().upper()
            if symbol:
                detail_by_symbol[symbol] = wrapper

    benchmark_by_symbol = {
        item["symbol"]: item
        for item in context["auction"]["items"]
        if item.get("symbol")
    }
    minute_rows: list[dict[str, Any]] = []
    all_symbols = _normalize_symbols([*requested_symbols, *benchmark_by_symbol.keys(), *detail_by_symbol.keys()])
    post_open_evidence = post_open_evidence or {}
    for symbol in all_symbols:
        wrapper = detail_by_symbol.get(symbol, {})
        item = wrapper.get("item") if isinstance(wrapper.get("item"), Mapping) else {}
        benchmark = benchmark_by_symbol.get(symbol, {})
        source_meta = wrapper or details
        auction_pct = _number(item.get("auction_pct"))
        if auction_pct is None:
            auction_pct = _number(benchmark.get("auction_pct"))
        check = _auction_check(
            symbol=symbol,
            item={**item, "auction_pct": auction_pct},
            detail_meta=source_meta,
            price_limit_pct=limit_pct_by_symbol.get(symbol),
            market_phase=market_phase,
            yesterday_limit_up_premium_pct=yesterday_limit_up_premium_pct,
            is_theme_leader=(symbol in resolved_leaders)
            if symbol in resolved_leaders or leader_symbols is not None or ranked_leaders
            else None,
            post_open_evidence=post_open_evidence.get(symbol),
            target_trade_date=target_trade_date.isoformat(),
        )
        timestamp_ms = source_meta.get("timestamp")
        try:
            captured_at = datetime.fromtimestamp(int(timestamp_ms) / 1000, UTC).astimezone(_BJ).isoformat()
        except (TypeError, ValueError, OSError, OverflowError):
            captured_at = None
        minute_rows.append(
            {
                "symbol": symbol,
                "date": target_trade_date.isoformat(),
                "auction_snapshot_at": captured_at,
                "auction_snapshot_timestamp_ms": timestamp_ms,
                "auction_phase": source_meta.get("auction_phase"),
                "auction_data_status": source_meta.get("data_status"),
                # This is the response assembly time; the server does not expose upstream tick time.
                "auction_price": _number(item.get("auction_price")),
                "auction_pct": auction_pct,
                "auction_pct_unit": "percent",
                "auction_volume": _number(item.get("auction_volume")),
                "auction_amount": _number(item.get("auction_amount")),
                "auction_unmatched": _number(item.get("auction_unmatched")),
                "auction_turnover_pct": _number(item.get("auction_turnover_pct")),
                "auction_yesterday_ratio_pct": _number(item.get("auction_yesterday_ratio_pct")),
                "auction_volume_ratio": _number(item.get("auction_volume_ratio")),
                "pre_close_price": _number(item.get("pre_close_price")),
                "open_price": _number(item.get("open_price")),
                "snapshot_last_price": _number(item.get("last_price")),
                "benchmark_auction_pct": _number(benchmark.get("auction_pct")),
                "auction_tags": benchmark.get("tags", []),
                **check,
            }
        )

    context.update(
        {
            "theme_membership_stale": stale_membership,
            "auction_snapshot": details,
            "daily_feature_rows": daily_rows,
            "minute_feature_rows": minute_rows,
            "e10_confirmation_available": any(row["e10_entry_confirmed"] is True for row in minute_rows),
        }
    )
    context["daily_features"] = pl.DataFrame(daily_rows) if daily_rows else pl.DataFrame()
    # Benchmark rows can follow 100 candidates with no auction values or tags.
    context["minute_features"] = (
        pl.DataFrame(minute_rows, infer_schema_length=None) if minute_rows else pl.DataFrame()
    )
    return context


def attach_e10_minute_features(minute_frame: pl.DataFrame, prepared: Mapping[str, Any]) -> pl.DataFrame:
    """Join prepared per-symbol auction fields onto minute rows for the same trade date."""
    features = prepared.get("minute_features") if isinstance(prepared, Mapping) else None
    if minute_frame is None or minute_frame.is_empty() or not isinstance(features, pl.DataFrame) or features.is_empty():
        return minute_frame
    if "symbol" not in minute_frame.columns:
        return minute_frame
    if "date" in minute_frame.columns:
        join_date = pl.col("date").cast(pl.Date)
    elif "datetime" in minute_frame.columns:
        join_date = pl.col("datetime").cast(pl.Datetime).dt.date()
    else:
        return minute_frame
    left = minute_frame.with_columns(join_date.alias("_sentiment_trade_date"))
    feature_date_expr = (
        pl.col("date").str.to_date()
        if features.schema.get("date") == pl.String
        else pl.col("date").cast(pl.Date)
    )
    right = features.with_columns(feature_date_expr.alias("_sentiment_trade_date")).drop("date")
    return (
        left.join(right, on=["symbol", "_sentiment_trade_date"], how="left", suffix="_sentiment")
        .drop("_sentiment_trade_date")
    )
