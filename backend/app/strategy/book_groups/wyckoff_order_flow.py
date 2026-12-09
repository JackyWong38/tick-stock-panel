"""Wyckoff 2.0 profile and order-flow primitives for normalized trade ticks.

The canonical input is a sequence of records with ``symbol``, Beijing-local
naive ``timestamp``, raw unadjusted ``price``, ``volume`` in shares, and an
optional canonical ``aggressor_side`` (``buy``/``sell``).  Callers must convert
vendor units and side conventions at the provider boundary (``buy`` means an
aggressive ask-side fill; ``sell`` means an aggressive bid-side fill).
Price-profile functions need price and volume only; footprint/Delta functions
fail closed when aggressor side is missing or ``unknown``. No OHLCV bar is
expanded into synthetic ticks.
"""

from __future__ import annotations

import heapq
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation


class TradeDataError(ValueError):
    """The supplied tape does not meet the normalized real-trade contract."""


@dataclass(frozen=True)
class TradeTick:
    symbol: str
    timestamp: datetime
    price: Decimal
    volume_shares: int
    aggressor_side: str | None = None


def _decimal(value: object, field: str) -> Decimal:
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise TradeDataError(f"{field} must be a finite number") from exc
    if not result.is_finite():
        raise TradeDataError(f"{field} must be a finite number")
    return result


def _parse_tick(row: TradeTick | Mapping[str, object]) -> TradeTick:
    if isinstance(row, TradeTick):
        tick = row
    elif isinstance(row, Mapping):
        symbol = row.get("symbol")
        timestamp = row.get("timestamp")
        if not isinstance(symbol, str) or not symbol.strip():
            raise TradeDataError("symbol must be a non-empty string")
        if not isinstance(timestamp, datetime):
            raise TradeDataError("timestamp must be a Beijing-local datetime")
        price = _decimal(row.get("price"), "price")
        raw_volume = _decimal(row.get("volume"), "volume")
        side = row.get("aggressor_side")
        if isinstance(side, str):
            side = side.strip().lower()
        tick = TradeTick(
            symbol.strip(),
            timestamp,
            price,
            int(raw_volume) if raw_volume == raw_volume.to_integral_value() else -1,
            side if isinstance(side, str) else None,
        )
    else:
        raise TradeDataError("each trade must be TradeTick or a normalized mapping")

    if tick.timestamp.tzinfo is not None and tick.timestamp.utcoffset() is not None:
        raise TradeDataError("timestamp must use naive Beijing wall-clock time")
    if not tick.symbol.strip():
        raise TradeDataError("symbol must be a non-empty string")
    if not tick.price.is_finite() or tick.price <= 0:
        raise TradeDataError("price must be positive and finite")
    if tick.volume_shares <= 0:
        raise TradeDataError("volume must be a positive whole number of shares")
    if tick.aggressor_side not in {None, "buy", "sell", "unknown"}:
        raise TradeDataError("aggressor_side must be canonical 'buy', 'sell', or 'unknown'")
    _continuous_market_minute(tick.timestamp)
    return tick


def normalize_trades(
    rows: Iterable[TradeTick | Mapping[str, object]], *, require_aggressor: bool = False
) -> list[TradeTick]:
    """Validate normalized ticks; mapping ``volume`` is always shares, never lots."""
    result = [_parse_tick(row) for row in rows]
    if not result:
        raise TradeDataError("trade tape is empty")
    symbols = {row.symbol for row in result}
    if len(symbols) != 1:
        raise TradeDataError("one calculation must contain exactly one symbol")
    if require_aggressor and any(row.aggressor_side not in {"buy", "sell"} for row in result):
        raise TradeDataError("aggressor_side is required for Delta and footprint calculations")
    return sorted(result, key=lambda row: row.timestamp)


def _continuous_market_minute(timestamp: datetime) -> int:
    """Return continuous-session minute 0..239, rejecting auctions and lunch."""
    current = timestamp.time()
    morning_open = time(9, 30)
    morning_close = time(11, 30)
    afternoon_open = time(13, 0)
    afternoon_close = time(14, 57)
    if morning_open <= current <= morning_close:
        elapsed = (timestamp.hour * 60 + timestamp.minute) - (9 * 60 + 30)
        return min(119, elapsed)
    if afternoon_open <= current < afternoon_close:
        elapsed = (timestamp.hour * 60 + timestamp.minute) - (13 * 60)
        return 120 + min(119, elapsed)
    raise TradeDataError("trade timestamp is outside A-share continuous sessions")


def _tick_size(value: object) -> Decimal:
    size = _decimal(value, "tick_size")
    if size <= 0:
        raise TradeDataError("tick_size must be positive")
    return size


def _price_to_tick(price: Decimal, tick_size: Decimal) -> int:
    units = price / tick_size
    integral = units.to_integral_value()
    if units != integral:
        raise TradeDataError(f"price {price} is not aligned to tick_size {tick_size}")
    return int(integral)


def _tick_to_price(tick: int, tick_size: Decimal) -> Decimal:
    return tick_size * tick


@dataclass(frozen=True)
class VolumeProfile:
    symbol: str
    tick_size: Decimal
    total_volume_shares: int
    price_volume_shares: Mapping[int, int]
    last_trade_at: Mapping[int, datetime]
    poc_tick: int
    val_tick: int
    vah_tick: int
    hvn_ticks: tuple[int, ...]
    lvn_ticks: tuple[int, ...]

    @property
    def poc(self) -> Decimal:
        return _tick_to_price(self.poc_tick, self.tick_size)

    @property
    def val(self) -> Decimal:
        return _tick_to_price(self.val_tick, self.tick_size)

    @property
    def vah(self) -> Decimal:
        return _tick_to_price(self.vah_tick, self.tick_size)

    def price_at(self, tick: int) -> Decimal:
        return _tick_to_price(tick, self.tick_size)


def _value_area(volumes: Mapping[int, int], poc_tick: int, total: int) -> tuple[int, int]:
    """Expand from POC through adjacent bins until at least 68.2% is covered."""
    target = (total * 682 + 999) // 1000
    low = high = poc_tick
    included = volumes[poc_tick]
    while included < target:
        lower_volume = volumes.get(low - 1, 0)
        upper_volume = volumes.get(high + 1, 0)
        if lower_volume > upper_volume:
            low -= 1
            included += lower_volume
        elif upper_volume > lower_volume:
            high += 1
            included += upper_volume
        else:
            # Equal neighbors are both included; ties are deterministic and
            # keep the value area contiguous rather than preferring a direction.
            low -= 1
            high += 1
            included += lower_volume + upper_volume
    return low, high


def build_volume_profile(
    rows: Iterable[TradeTick | Mapping[str, object]], *, tick_size: object
) -> VolumeProfile:
    """Build a raw-trade price profile.  Does not use bar ranges or bar volume."""
    trades = normalize_trades(rows)
    size = _tick_size(tick_size)
    volumes: dict[int, int] = defaultdict(int)
    last_trade_at: dict[int, datetime] = {}
    for trade in trades:
        price_tick = _price_to_tick(trade.price, size)
        volumes[price_tick] += trade.volume_shares
        last_trade_at[price_tick] = trade.timestamp

    poc_tick = min(volumes, key=lambda tick: (-volumes[tick], tick))
    val_tick, vah_tick = _value_area(volumes, poc_tick, sum(volumes.values()))
    min_tick, max_tick = min(volumes), max(volumes)
    expanded = range(min_tick, max_tick + 1)
    hvn_ticks = tuple(
        tick
        for tick in expanded
        if volumes.get(tick, 0) > 0
        and volumes.get(tick, 0) > volumes.get(tick - 1, 0)
        and volumes.get(tick, 0) > volumes.get(tick + 1, 0)
    )
    lvn_ticks = tuple(
        tick
        for tick in expanded
        if volumes.get(tick, 0) < volumes.get(tick - 1, 0)
        and volumes.get(tick, 0) < volumes.get(tick + 1, 0)
    )
    return VolumeProfile(
        trades[0].symbol,
        size,
        sum(volumes.values()),
        dict(volumes),
        dict(last_trade_at),
        poc_tick,
        val_tick,
        vah_tick,
        hvn_ticks,
        lvn_ticks,
    )


@dataclass(frozen=True)
class ProfileLocation:
    price: Decimal
    above_poc: bool
    below_poc: bool
    at_poc: bool
    inside_value_area: bool
    outside_value_area: bool
    at_val: bool
    at_vah: bool


def locate_in_profile(profile: VolumeProfile, price: object) -> ProfileLocation:
    tick = _price_to_tick(_decimal(price, "price"), profile.tick_size)
    return ProfileLocation(
        _tick_to_price(tick, profile.tick_size),
        tick > profile.poc_tick,
        tick < profile.poc_tick,
        tick == profile.poc_tick,
        profile.val_tick <= tick <= profile.vah_tick,
        tick < profile.val_tick or tick > profile.vah_tick,
        tick == profile.val_tick,
        tick == profile.vah_tick,
    )


@dataclass(frozen=True)
class ProfileEdgeEvidence:
    val_rejection: bool
    vah_rejection: bool
    target_after_val_rejection: Decimal | None
    target_after_vah_rejection: Decimal | None


def profile_edge_rejection(
    profile: VolumeProfile, *, high: object, low: object, close: object
) -> ProfileEdgeEvidence:
    """Exact-tick VA edge rejection evidence; no invented proximity buffer."""
    high_tick = _price_to_tick(_decimal(high, "high"), profile.tick_size)
    low_tick = _price_to_tick(_decimal(low, "low"), profile.tick_size)
    close_tick = _price_to_tick(_decimal(close, "close"), profile.tick_size)
    val_rejected = low_tick <= profile.val_tick and close_tick > profile.val_tick
    vah_rejected = high_tick >= profile.vah_tick and close_tick < profile.vah_tick
    return ProfileEdgeEvidence(
        val_rejected,
        vah_rejected,
        profile.poc if val_rejected else None,
        profile.poc if vah_rejected else None,
    )


@dataclass(frozen=True)
class ValueMigration:
    direction: str
    poc_moved_up: bool
    poc_moved_down: bool
    value_area_overlaps: bool


def compare_value_profiles(previous: VolumeProfile, current: VolumeProfile) -> ValueMigration:
    if previous.symbol != current.symbol or previous.tick_size != current.tick_size:
        raise TradeDataError("profiles must use the same symbol and tick size")
    overlaps = max(previous.val_tick, current.val_tick) <= min(previous.vah_tick, current.vah_tick)
    if current.val_tick > previous.val_tick and current.vah_tick > previous.vah_tick:
        direction = "higher"
    elif current.val_tick < previous.val_tick and current.vah_tick < previous.vah_tick:
        direction = "lower"
    elif overlaps:
        direction = "overlap"
    else:
        direction = "mixed"
    return ValueMigration(
        direction,
        current.poc_tick > previous.poc_tick,
        current.poc_tick < previous.poc_tick,
        overlaps,
    )


def build_session_profiles(
    rows: Iterable[TradeTick | Mapping[str, object]], *, tick_size: object
) -> dict[date, VolumeProfile]:
    trades = normalize_trades(rows)
    by_date: dict[date, list[TradeTick]] = defaultdict(list)
    for trade in trades:
        by_date[trade.timestamp.date()].append(trade)
    return {
        day: build_volume_profile(day_trades, tick_size=tick_size)
        for day, day_trades in sorted(by_date.items())
    }


@dataclass(frozen=True)
class UntestedVPOC:
    source_date: date
    price: Decimal
    source: str


def find_naked_vpocs(
    completed_session_profiles: Mapping[date, VolumeProfile],
    later_trades: Iterable[TradeTick | Mapping[str, object]],
) -> tuple[UntestedVPOC, ...]:
    """Return completed-session VPOCs with no later executed print at that price."""
    trades = normalize_trades(later_trades)
    symbol = trades[0].symbol
    profiles = tuple(completed_session_profiles.values())
    if profiles and any(
        profile.symbol != symbol or profile.tick_size != profiles[0].tick_size
        for profile in profiles
    ):
        raise TradeDataError("all profiles and later trades must use one symbol and tick size")
    size = profiles[0].tick_size if profiles else None
    tested = (
        {(trade.timestamp.date(), _price_to_tick(trade.price, size)) for trade in trades}
        if size is not None
        else set()
    )
    result = []
    for session_date, profile in sorted(completed_session_profiles.items()):
        if any(day > session_date and tick == profile.poc_tick for day, tick in tested):
            continue
        result.append(UntestedVPOC(session_date, profile.poc, "naked_vpoc"))
    return tuple(result)


@dataclass(frozen=True)
class DevelopingVPOC:
    session_date: date
    price: Decimal
    started_at: datetime
    ended_at: datetime
    tested_after_exit: bool


def find_untested_developing_vpocs(
    rows: Iterable[TradeTick | Mapping[str, object]], *, tick_size: object
) -> tuple[DevelopingVPOC, ...]:
    """Find past developing POCs not revisited after ceasing to be the POC.

    The currently developing POC is omitted because its profile is unfinished
    and cannot be treated as a historical magnet.
    """
    trades = normalize_trades(rows)
    size = _tick_size(tick_size)
    by_day: dict[date, list[TradeTick]] = defaultdict(list)
    for trade in trades:
        by_day[trade.timestamp.date()].append(trade)
    result: list[DevelopingVPOC] = []
    for day, session_trades in sorted(by_day.items()):
        counts: dict[int, int] = defaultdict(int)
        heap: list[tuple[int, int]] = []
        price_ticks: list[int] = []
        segments: list[tuple[int, int, int]] = []
        current_tick: int | None = None
        segment_start = 0
        for index, trade in enumerate(session_trades):
            tick = _price_to_tick(trade.price, size)
            price_ticks.append(tick)
            counts[tick] += trade.volume_shares
            heapq.heappush(heap, (-counts[tick], tick))
            while heap and -heap[0][0] != counts[heap[0][1]]:
                heapq.heappop(heap)
            new_poc = heap[0][1]
            if current_tick is None:
                current_tick = new_poc
                segment_start = index
            elif new_poc != current_tick:
                segments.append((current_tick, segment_start, index - 1))
                current_tick = new_poc
                segment_start = index
        latest: dict[int, tuple[int, int]] = {}
        for poc_tick, start_index, end_index in segments:
            latest[poc_tick] = (start_index, end_index)
        current_poc = current_tick
        last_trade_index: dict[int, int] = {}
        for index, tick in enumerate(price_ticks):
            last_trade_index[tick] = index
        for poc_tick, (start_index, end_index) in sorted(latest.items()):
            if poc_tick == current_poc:
                continue
            tested = last_trade_index.get(poc_tick, -1) > end_index
            result.append(
                DevelopingVPOC(
                    day,
                    _tick_to_price(poc_tick, size),
                    session_trades[start_index].timestamp,
                    session_trades[end_index].timestamp,
                    tested,
                )
            )
    return tuple(item for item in result if not item.tested_after_exit)


@dataclass(frozen=True)
class VwapValue:
    symbol: str
    anchor: str
    period: str
    vwap: Decimal
    volume_shares: int


def _period_key(timestamp: datetime, anchor: str) -> str:
    if anchor == "session":
        return timestamp.date().isoformat()
    if anchor == "week":
        iso = timestamp.date().isocalendar()
        return f"{iso.year}-W{iso.week:02d}"
    if anchor == "month":
        return timestamp.strftime("%Y-%m")
    raise TradeDataError("anchor must be 'session', 'week', or 'month'")


def calculate_vwap(
    rows: Iterable[TradeTick | Mapping[str, object]], *, anchor: str = "session"
) -> tuple[VwapValue, ...]:
    """Calculate session/week/month VWAP from actual trade prices and shares."""
    trades = normalize_trades(rows)
    totals: dict[str, list[Decimal | int]] = defaultdict(lambda: [Decimal(0), 0])
    for trade in trades:
        period = _period_key(trade.timestamp, anchor)
        totals[period][0] += trade.price * trade.volume_shares
        totals[period][1] += trade.volume_shares
    return tuple(
        VwapValue(trades[0].symbol, anchor, period, price_volume / volume, int(volume))
        for period, (price_volume, volume) in sorted(totals.items())
    )


@dataclass
class FootprintBar:
    symbol: str
    session_date: date
    bucket: int
    start_at: datetime
    tick_size: Decimal
    open_tick: int
    high_tick: int
    low_tick: int
    close_tick: int
    bid_volume_shares: dict[int, int]
    ask_volume_shares: dict[int, int]

    @property
    def total_volume_shares(self) -> int:
        return sum(self.bid_volume_shares.values()) + sum(self.ask_volume_shares.values())

    @property
    def delta_shares(self) -> int:
        return sum(self.ask_volume_shares.values()) - sum(self.bid_volume_shares.values())

    @property
    def close_location(self) -> float:
        span = self.high_tick - self.low_tick
        return 0.5 if span == 0 else (self.close_tick - self.low_tick) / span

    def price_at(self, tick: int) -> Decimal:
        return _tick_to_price(tick, self.tick_size)


@dataclass(frozen=True)
class ImbalanceCluster:
    direction: str
    ticks: tuple[int, ...]
    ratio: Decimal


def diagonal_imbalance_clusters(
    bar: FootprintBar, *, ratio: object = 2
) -> tuple[ImbalanceCluster, ...]:
    """Compare ask[p] to bid[p-1] and bid[p] to ask[p+1] (diagonal reading)."""
    threshold = _decimal(ratio, "imbalance_ratio")
    if threshold < 2 or threshold not in {Decimal(2), Decimal(3), Decimal(4)}:
        raise TradeDataError("imbalance ratio must be one of the documented 2, 3, or 4")
    all_ticks = set(bar.bid_volume_shares) | set(bar.ask_volume_shares)
    if not all_ticks:
        return ()
    low, high = min(all_ticks), max(all_ticks)
    bullish = []
    bearish = []
    for tick in range(low, high + 1):
        ask = bar.ask_volume_shares.get(tick, 0)
        lower_bid = bar.bid_volume_shares.get(tick - 1, 0)
        bid = bar.bid_volume_shares.get(tick, 0)
        higher_ask = bar.ask_volume_shares.get(tick + 1, 0)
        if ask > 0 and lower_bid > 0 and Decimal(ask) >= threshold * lower_bid:
            bullish.append(tick)
        if bid > 0 and higher_ask > 0 and Decimal(bid) >= threshold * higher_ask:
            bearish.append(tick)

    clusters: list[ImbalanceCluster] = []
    for direction, candidates in (("buy", bullish), ("sell", bearish)):
        run: list[int] = []
        for tick in candidates:
            if run and tick != run[-1] + 1:
                clusters.append(ImbalanceCluster(direction, tuple(run), threshold))
                run = []
            run.append(tick)
        if run:
            clusters.append(ImbalanceCluster(direction, tuple(run), threshold))
    return tuple(clusters)


def _bucket_start(day: date, bucket: int, interval_minutes: int) -> datetime:
    morning_buckets = 120 // interval_minutes
    if bucket < morning_buckets:
        start = datetime.combine(day, time(9, 30))
        return start + timedelta(minutes=bucket * interval_minutes)
    start = datetime.combine(day, time(13, 0))
    return start + timedelta(minutes=(bucket - morning_buckets) * interval_minutes)


def build_footprint(
    rows: Iterable[TradeTick | Mapping[str, object]],
    *,
    tick_size: object,
    interval_minutes: int = 5,
) -> tuple[FootprintBar, ...]:
    """Aggregate actual classified trades into session-aligned footprint bars."""
    if interval_minutes <= 0 or 120 % interval_minutes:
        raise TradeDataError(
            "interval_minutes must be a positive divisor of the 120-minute session half"
        )
    trades = normalize_trades(rows, require_aggressor=True)
    size = _tick_size(tick_size)
    grouped: dict[tuple[date, int], list[tuple[int, TradeTick]]] = defaultdict(list)
    for trade in trades:
        market_minute = _continuous_market_minute(trade.timestamp)
        bucket = market_minute // interval_minutes
        grouped[(trade.timestamp.date(), bucket)].append((_price_to_tick(trade.price, size), trade))
    result = []
    for (day, bucket), items in sorted(grouped.items()):
        items.sort(key=lambda item: item[1].timestamp)
        bid: dict[int, int] = defaultdict(int)
        ask: dict[int, int] = defaultdict(int)
        for price_tick, trade in items:
            target = ask if trade.aggressor_side == "buy" else bid
            target[price_tick] += trade.volume_shares
        prices = [item[0] for item in items]
        result.append(
            FootprintBar(
                items[0][1].symbol,
                day,
                bucket,
                _bucket_start(day, bucket, interval_minutes),
                size,
                prices[0],
                max(prices),
                min(prices),
                prices[-1],
                dict(bid),
                dict(ask),
            )
        )
    return tuple(result)


@dataclass(frozen=True)
class DeltaDivergence:
    bullish_absorption_candidate: bool
    bearish_absorption_candidate: bool
    support_prices: tuple[Decimal, ...]
    resistance_prices: tuple[Decimal, ...]


def delta_divergence_at_structure(
    bar: FootprintBar,
    *,
    support_prices: Sequence[object] = (),
    resistance_prices: Sequence[object] = (),
) -> DeltaDivergence:
    """W23 evidence: positive Delta on a red bar at resistance, inverse at support."""
    support = tuple(
        _decimal(price, "support_price")
        for price in support_prices
        if bar.low_tick
        <= _price_to_tick(_decimal(price, "support_price"), bar.tick_size)
        <= bar.high_tick
    )
    resistance = tuple(
        _decimal(price, "resistance_price")
        for price in resistance_prices
        if bar.low_tick
        <= _price_to_tick(_decimal(price, "resistance_price"), bar.tick_size)
        <= bar.high_tick
    )
    bearish_candle = bar.close_tick < bar.open_tick
    bullish_candle = bar.close_tick > bar.open_tick
    return DeltaDivergence(
        bullish_candle and bar.delta_shares < 0 and bool(support),
        bearish_candle and bar.delta_shares > 0 and bool(resistance),
        support,
        resistance,
    )


@dataclass(frozen=True)
class FootprintEvidence:
    imbalance_clusters: tuple[ImbalanceCluster, ...]
    buy_initiative_candidate: bool
    sell_initiative_candidate: bool
    buy_absorption_candidate: bool
    sell_absorption_candidate: bool


@dataclass(frozen=True)
class ControlTestSequence:
    control_confirmed: bool
    test_touches_control_zone: bool
    initiative_confirmed: bool
    qualified: bool
    zone_low: Decimal | None
    zone_high: Decimal | None


def footprint_evidence(
    bar: FootprintBar,
    *,
    ratio: object = 2,
    high_volume: bool = False,
) -> FootprintEvidence:
    """W24 candidates. Caller supplies contextual high-volume qualification."""
    clusters = diagonal_imbalance_clusters(bar, ratio=ratio)
    buy_cluster = any(item.direction == "buy" for item in clusters)
    sell_cluster = any(item.direction == "sell" for item in clusters)
    upper_third = bar.close_location >= 2 / 3
    lower_third = bar.close_location <= 1 / 3
    # Aggressive buying that fails to lift a high close, or aggressive selling
    # that fails to push a low close, is only a candidate until structure agrees.
    buy_absorption = high_volume and bar.delta_shares < 0 and upper_third
    sell_absorption = high_volume and bar.delta_shares > 0 and lower_third
    return FootprintEvidence(
        clusters,
        high_volume and buy_cluster and upper_third,
        high_volume and sell_cluster and lower_third,
        buy_absorption,
        sell_absorption,
    )


def control_test_sequence(
    control_bar: FootprintBar,
    test_bar: FootprintBar,
    trigger_bar: FootprintBar,
    *,
    direction: str,
    control_high_volume: bool,
    test_low_volume: bool,
    ratio: object = 2,
) -> ControlTestSequence:
    """W24 continuation: high-volume control, low-volume retest, new initiative.

    Volume regime flags are supplied by the caller because the book defines no
    numeric high/low-volume cutoff.  The cluster zone itself comes from exact
    diagonal footprint levels.
    """
    if direction not in {"buy", "sell"}:
        raise TradeDataError("direction must be 'buy' or 'sell'")
    control_clusters = [
        item
        for item in diagonal_imbalance_clusters(control_bar, ratio=ratio)
        if item.direction == direction
    ]
    trigger_clusters = [
        item
        for item in diagonal_imbalance_clusters(trigger_bar, ratio=ratio)
        if item.direction == direction
    ]
    close_favorable = (
        control_bar.close_location >= 2 / 3
        if direction == "buy"
        else control_bar.close_location <= 1 / 3
    )
    control_confirmed = control_high_volume and bool(control_clusters) and close_favorable
    all_control_ticks = [tick for cluster in control_clusters for tick in cluster.ticks]
    if all_control_ticks:
        zone_low_tick, zone_high_tick = min(all_control_ticks), max(all_control_ticks)
        touches_zone = test_bar.low_tick <= zone_high_tick and test_bar.high_tick >= zone_low_tick
        zone_low = control_bar.price_at(zone_low_tick)
        zone_high = control_bar.price_at(zone_high_tick)
    else:
        touches_zone = False
        zone_low = zone_high = None
    test_confirmed = test_low_volume and touches_zone
    trigger_favorable = (
        trigger_bar.close_location >= 2 / 3
        if direction == "buy"
        else trigger_bar.close_location <= 1 / 3
    )
    initiative_confirmed = bool(trigger_clusters) and trigger_favorable
    return ControlTestSequence(
        control_confirmed,
        touches_zone,
        initiative_confirmed,
        control_confirmed and test_confirmed and initiative_confirmed,
        zone_low,
        zone_high,
    )


def order_flow_confirmation(*, location_preselected: bool, trigger_present: bool) -> bool:
    """W25 gate: order flow counts only after context and location are selected."""
    return bool(location_preselected and trigger_present)


@dataclass(frozen=True)
class WyckoffChecklist:
    what: bool
    where: bool
    scenario: bool
    trigger: bool

    @property
    def complete(self) -> bool:
        return self.what and self.where and self.scenario and self.trigger


def checklist_complete(*, what: bool, where: bool, scenario: bool, trigger: bool) -> bool:
    """W27: all four explicit fields are required before a trigger is qualified."""
    return WyckoffChecklist(what, where, scenario, trigger).complete


def structural_stop_candidates(
    *,
    direction: str,
    signal_low: object,
    signal_high: object,
    structure_low: object,
    structure_high: object,
    lvn_prices: Sequence[object] = (),
) -> tuple[Decimal, ...]:
    """W28 reference levels only; no buffer, position size, or fill guarantee."""
    if direction not in {"long", "short"}:
        raise TradeDataError("direction must be 'long' or 'short'")
    signal_edge = _decimal(signal_low if direction == "long" else signal_high, "signal_edge")
    structure_edge = _decimal(
        structure_low if direction == "long" else structure_high, "structure_edge"
    )
    lvns = tuple(_decimal(price, "lvn_price") for price in lvn_prices)
    if direction == "long":
        candidates = [
            signal_edge,
            structure_edge,
            *(price for price in lvns if price <= structure_edge),
        ]
        return (min(candidates),)
    candidates = [
        signal_edge,
        structure_edge,
        *(price for price in lvns if price >= structure_edge),
    ]
    return (max(candidates),)


def integrated_case_qualified(
    *,
    wyckoff_event_present: bool,
    profile_location_confirmed: bool,
    footprint_trigger_present: bool,
) -> bool:
    """W29: require structural event, profile location, and actual flow trigger."""
    return bool(wyckoff_event_present and profile_location_confirmed and footprint_trigger_present)


def _as_date(value: object) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            return None
    return None


def _daily_row_matches(
    row: Mapping[str, object] | None, *, symbol: str, requested_date: date, previous: bool = False
) -> tuple[Mapping[str, object] | None, str | None]:
    if row is None:
        return None, "daily_bar_missing"
    row_symbol = row.get("symbol")
    if row_symbol is not None and str(row_symbol) != symbol:
        return None, "daily_bar_symbol_mismatch"
    row_date = _as_date(row.get("date"))
    if row_date is not None:
        if previous and row_date >= requested_date:
            return None, "previous_daily_bar_date_mismatch"
        if not previous and row_date != requested_date:
            return None, "daily_bar_date_mismatch"
    return row, None


def _close_value(row: Mapping[str, object] | None) -> object | None:
    return _daily_price_value(row, "close")


def _daily_price_value(row: Mapping[str, object] | None, field: str) -> Decimal | None:
    if row is None:
        return None
    raw_value = row.get(f"raw_{field}")
    if raw_value is None and row.get("price_basis") == "raw":
        raw_value = row.get(field)
    if raw_value is None:
        return None
    try:
        value = _decimal(raw_value, f"raw_{field}")
    except TradeDataError:
        return None
    return value if value > 0 else None


def _profile_evidence(profile: VolumeProfile) -> dict[str, object]:
    return {
        "poc": str(profile.poc),
        "val": str(profile.val),
        "vah": str(profile.vah),
        "total_volume_shares": profile.total_volume_shares,
        "value_area_volume_pct": round(
            sum(
                volume
                for tick, volume in profile.price_volume_shares.items()
                if profile.val_tick <= tick <= profile.vah_tick
            )
            / profile.total_volume_shares
            * 100,
            4,
        ),
        "hvn_prices": [str(profile.price_at(tick)) for tick in profile.hvn_ticks],
        "lvn_prices": [str(profile.price_at(tick)) for tick in profile.lvn_ticks],
    }


def _base_observation(
    *,
    requested_date: date,
    symbol: str,
    close: object | None,
    rule_id: str,
    status: str,
    observation: str,
    evidence: Mapping[str, object] | None = None,
) -> dict[str, object]:
    display_close = float(close) if isinstance(close, Decimal) else close
    return {
        "date": requested_date.isoformat(),
        "symbol": symbol,
        "strategy_id": rule_id,
        "close": display_close,
        "observation_status": status,
        "observation": observation,
        "evidence": dict(evidence or {}),
    }


def _missing_observation(
    *, requested_date: date, symbol: str, close: object | None, rule_id: str, missing: str
) -> dict[str, object]:
    return _base_observation(
        requested_date=requested_date,
        symbol=symbol,
        close=close,
        rule_id=rule_id,
        status="missing",
        observation=f"数据不足：{missing}",
        evidence={"missing": missing},
    )


def evaluate_order_flow(
    trades: Iterable[TradeTick | Mapping[str, object]],
    *,
    requested_date: date | str,
    tick_size: object | None,
    symbol: str | None = None,
    daily_row: Mapping[str, object] | None = None,
    previous_daily_row: Mapping[str, object] | None = None,
    interval_minutes: int = 5,
    session_complete: bool = False,
    context: Mapping[str, object] | None = None,
) -> list[dict[str, object]]:
    """Evaluate W17–W29 for one symbol using only normalized actual trades.

    ``context`` may include explicitly selected ``support_levels``,
    ``resistance_levels``, ``structure_low/high``, W27 checklist fields,
    ``wyckoff_event_present``, ``profile_location_confirmed``, W24 volume-regime
    qualifications, ``footprint_trigger_present``, ``history_complete``, and
    W26 ``vwap_anchor``/``vwap_period_complete``, and optionally ``bar_complete``.
    Daily rows and structure prices must be raw/unadjusted; ``price_basis='raw'``
    is required for bare OHLC keys. The function emits one display-ready row per
    rule; incomplete prerequisites
    produce ``observation_status='missing'`` instead of an inferred value.
    """
    target_date = _as_date(requested_date)
    if target_date is None:
        raise TradeDataError("requested_date must be a date or ISO date")
    source_rows = list(trades)
    if symbol is None:
        symbol = next(
            (
                row.symbol if isinstance(row, TradeTick) else row.get("symbol")
                for row in source_rows
            ),
            None,
        )
    if not isinstance(symbol, str) or not symbol.strip():
        raise TradeDataError("symbol is required when the trade tape is empty")
    symbol = symbol.strip()

    matched_daily, daily_error = _daily_row_matches(
        daily_row, symbol=symbol, requested_date=target_date
    )
    matched_previous, previous_error = _daily_row_matches(
        previous_daily_row, symbol=symbol, requested_date=target_date, previous=True
    )
    close = _close_value(matched_daily)
    ctx = context or {}
    input_error: str | None = None
    all_trades: list[TradeTick] = []
    try:
        if source_rows:
            all_trades = normalize_trades(source_rows)
            if all_trades[0].symbol != symbol:
                raise TradeDataError("trade tape symbol does not match requested symbol")
            # A batch Parquet may include later dates; never let those leak into
            # the requested observation.
            all_trades = [trade for trade in all_trades if trade.timestamp.date() <= target_date]
    except TradeDataError as exc:
        input_error = str(exc)

    history = all_trades
    current_trades = [trade for trade in history if trade.timestamp.date() == target_date]
    prior_trades = [trade for trade in history if trade.timestamp.date() < target_date]
    profile: VolumeProfile | None = None
    profile_error: str | None = None
    if current_trades:
        try:
            if tick_size is None:
                raise TradeDataError("tick_size_missing")
            profile = build_volume_profile(current_trades, tick_size=tick_size)
        except TradeDataError as exc:
            profile_error = str(exc)
    elif input_error:
        profile_error = input_error
    else:
        profile_error = "requested_date_trade_tape_missing"

    footprints: tuple[FootprintBar, ...] = ()
    footprint_error: str | None = None
    if current_trades:
        try:
            if tick_size is None:
                raise TradeDataError("tick_size_missing")
            footprints = build_footprint(
                current_trades, tick_size=tick_size, interval_minutes=interval_minutes
            )
        except TradeDataError as exc:
            footprint_error = str(exc)
    elif input_error:
        footprint_error = input_error
    else:
        footprint_error = "requested_date_trade_tape_missing"
    last_footprint = footprints[-1] if footprints else None

    output: list[dict[str, object]] = []
    profile_evidence = _profile_evidence(profile) if profile is not None else None
    close_tick: int | None = None
    if close is not None and tick_size is not None:
        try:
            close_tick = _price_to_tick(close, _tick_size(tick_size))
        except TradeDataError:
            close_tick = None

    # W17: VPOC control, exact value-area location, and edge rejection.
    rule = "book_wyckoff_w17"
    if profile is None:
        output.append(
            _missing_observation(
                requested_date=target_date,
                symbol=symbol,
                close=close,
                rule_id=rule,
                missing=profile_error or "profile_missing",
            )
        )
    elif close_tick is None:
        output.append(
            _base_observation(
                requested_date=target_date,
                symbol=symbol,
                close=close,
                rule_id=rule,
                status="warning",
                observation="已计算逐笔 Profile；缺少有效收盘价，无法判断收盘相对位置。",
                evidence={"profile": profile_evidence, "last_trade": str(current_trades[-1].price)},
            )
        )
    else:
        location = locate_in_profile(profile, close)
        edge = None
        daily_high = _daily_price_value(matched_daily, "high")
        daily_low = _daily_price_value(matched_daily, "low")
        daily_close = _daily_price_value(matched_daily, "close")
        if daily_high is not None and daily_low is not None and daily_close is not None:
            try:
                edge = profile_edge_rejection(
                    profile, high=daily_high, low=daily_low, close=daily_close
                )
            except TradeDataError:
                edge = None
        output.append(
            _base_observation(
                requested_date=target_date,
                symbol=symbol,
                close=close,
                rule_id=rule,
                status="computed" if session_complete else "warning",
                observation="逐笔成交 Profile 位置已计算；VPOC 附近避开入场，VAH/VAL 回归只作位置观察。"
                if session_complete
                else "已计算当日开发中 Profile；session 未标记完成，价值区会继续变化。",
                evidence={
                    "profile": profile_evidence,
                    "profile_complete": bool(session_complete),
                    "location": {
                        "above_poc": location.above_poc,
                        "below_poc": location.below_poc,
                        "at_poc": location.at_poc,
                        "inside_value_area": location.inside_value_area,
                        "outside_value_area": location.outside_value_area,
                    },
                    "edge_rejection": None
                    if edge is None
                    else {"val": edge.val_rejection, "vah": edge.vah_rejection},
                },
            )
        )

    # W18: profile extrema are raw local nodes; no smoothing/prominence threshold is invented.
    rule = "book_wyckoff_w18"
    if profile is None:
        output.append(
            _missing_observation(
                requested_date=target_date,
                symbol=symbol,
                close=close,
                rule_id=rule,
                missing=profile_error or "profile_missing",
            )
        )
    else:
        latest_hvn = (
            max(profile.hvn_ticks, key=lambda tick: profile.last_trade_at.get(tick, datetime.min))
            if profile.hvn_ticks
            else None
        )
        output.append(
            _base_observation(
                requested_date=target_date,
                symbol=symbol,
                close=close,
                rule_id=rule,
                status="computed" if session_complete else "warning",
                observation="HVN/LVN 为逐笔 Profile 的严格局部极值候选；节点宽度/显著性未由原书定义。"
                if session_complete
                else "已计算开发中 Profile 的局部极值候选；节点会随新成交变化。",
                evidence={
                    "hvn_prices": [str(profile.price_at(tick)) for tick in profile.hvn_ticks],
                    "lvn_prices": [str(profile.price_at(tick)) for tick in profile.lvn_ticks],
                    "last_traded_hvn_candidate": None
                    if latest_hvn is None
                    else str(profile.price_at(latest_hvn)),
                    "node_method": "unsmoothed_strict_local_extrema",
                    "profile_complete": bool(session_complete),
                },
            )
        )

    # W19: prior completed session POCs and developing POCs are tested only by later prints.
    rule = "book_wyckoff_w19"
    if tick_size is None:
        output.append(
            _missing_observation(
                requested_date=target_date,
                symbol=symbol,
                close=close,
                rule_id=rule,
                missing="tick_size_missing",
            )
        )
    elif not current_trades:
        output.append(
            _missing_observation(
                requested_date=target_date,
                symbol=symbol,
                close=close,
                rule_id=rule,
                missing="requested_date_trade_tape_missing",
            )
        )
    elif not prior_trades:
        output.append(
            _missing_observation(
                requested_date=target_date,
                symbol=symbol,
                close=close,
                rule_id=rule,
                missing="prior_session_trade_tape_missing",
            )
        )
    else:
        try:
            prior_profiles = build_session_profiles(prior_trades, tick_size=tick_size)
            naked = find_naked_vpocs(prior_profiles, history)
            dvpoc = find_untested_developing_vpocs(history, tick_size=tick_size)
            targets = [item for item in dvpoc if item.session_date <= target_date]
            output.append(
                _base_observation(
                    requested_date=target_date,
                    symbol=symbol,
                    close=close,
                    rule_id=rule,
                    status="computed" if ctx.get("history_complete") is True else "warning",
                    observation="输入历史范围内未被后续逐笔成交触及的 VPOC/DVPOC 可作磁铁目标候选；不是保证目标。"
                    if ctx.get("history_complete") is True
                    else "在当前输入历史范围内标记未测试 VPOC/DVPOC；历史覆盖未确认，遗漏区间仍可能已触及。",
                    evidence={
                        "naked_vpocs": [
                            {"date": item.source_date.isoformat(), "price": str(item.price)}
                            for item in naked
                        ],
                        "untested_dvpocs": [
                            {
                                "date": item.session_date.isoformat(),
                                "price": str(item.price),
                                "ended_at": item.ended_at.isoformat(),
                            }
                            for item in targets
                        ],
                        "history_start": history[0].timestamp.date().isoformat(),
                        "history_complete": ctx.get("history_complete") is True,
                    },
                )
            )
        except TradeDataError as exc:
            output.append(
                _missing_observation(
                    requested_date=target_date,
                    symbol=symbol,
                    close=close,
                    rule_id=rule,
                    missing=str(exc),
                )
            )

    # W20: compare complete session profiles only; the caller attests completeness.
    rule = "book_wyckoff_w20"
    if profile is None:
        output.append(
            _missing_observation(
                requested_date=target_date,
                symbol=symbol,
                close=close,
                rule_id=rule,
                missing=profile_error or "profile_missing",
            )
        )
    elif not session_complete:
        output.append(
            _missing_observation(
                requested_date=target_date,
                symbol=symbol,
                close=close,
                rule_id=rule,
                missing="current_session_not_marked_complete",
            )
        )
    elif not prior_trades:
        output.append(
            _missing_observation(
                requested_date=target_date,
                symbol=symbol,
                close=close,
                rule_id=rule,
                missing="previous_session_trade_tape_missing",
            )
        )
    elif matched_previous is None or _as_date(matched_previous.get("date")) is None:
        output.append(
            _missing_observation(
                requested_date=target_date,
                symbol=symbol,
                close=close,
                rule_id=rule,
                missing=previous_error or "previous_daily_bar_date_required",
            )
        )
    else:
        try:
            previous_profiles = build_session_profiles(prior_trades, tick_size=tick_size)
            previous_date = _as_date(matched_previous.get("date"))
            previous_profile = previous_profiles.get(previous_date)
            if previous_profile is None:
                output.append(
                    _missing_observation(
                        requested_date=target_date,
                        symbol=symbol,
                        close=close,
                        rule_id=rule,
                        missing="previous_session_trade_tape_missing",
                    )
                )
            else:
                migration = compare_value_profiles(previous_profile, profile)
                output.append(
                    _base_observation(
                        requested_date=target_date,
                        symbol=symbol,
                        close=close,
                        rule_id=rule,
                        status="computed",
                        observation="价值迁移使用前一交易日与当日完成的逐笔 VPOC/价值区比较；重叠或逆移是风险提示。",
                        evidence={
                            "previous_profile": _profile_evidence(previous_profile),
                            "current_profile": profile_evidence,
                            "direction": migration.direction,
                            "poc_moved_up": migration.poc_moved_up,
                            "poc_moved_down": migration.poc_moved_down,
                            "value_area_overlaps": migration.value_area_overlaps,
                        },
                    )
                )
        except TradeDataError as exc:
            output.append(
                _missing_observation(
                    requested_date=target_date,
                    symbol=symbol,
                    close=close,
                    rule_id=rule,
                    missing=str(exc),
                )
            )

    # W21: all supplied history is the explicitly variable composite window.
    rule = "book_wyckoff_w21"
    if tick_size is None:
        output.append(
            _missing_observation(
                requested_date=target_date,
                symbol=symbol,
                close=close,
                rule_id=rule,
                missing="tick_size_missing",
            )
        )
    elif not history:
        output.append(
            _missing_observation(
                requested_date=target_date,
                symbol=symbol,
                close=close,
                rule_id=rule,
                missing="trade_tape_missing",
            )
        )
    else:
        try:
            start_date = _as_date(ctx.get("composite_start_date"))
            selected = [
                trade
                for trade in history
                if start_date is None or trade.timestamp.date() >= start_date
            ]
            composite = build_volume_profile(selected, tick_size=tick_size)
            output.append(
                _base_observation(
                    requested_date=target_date,
                    symbol=symbol,
                    close=close,
                    rule_id=rule,
                    status="computed" if ctx.get("history_complete") is True else "warning",
                    observation="复合 Profile 由当前输入的真实逐笔成交构建；回看范围需按交易风格解释。",
                    evidence={
                        "profile": _profile_evidence(composite),
                        "window_start": start_date.isoformat()
                        if start_date
                        else selected[0].timestamp.date().isoformat(),
                        "window_end": target_date.isoformat(),
                        "profile_complete": ctx.get("history_complete") is True,
                    },
                )
            )
        except TradeDataError as exc:
            output.append(
                _missing_observation(
                    requested_date=target_date,
                    symbol=symbol,
                    close=close,
                    rule_id=rule,
                    missing=str(exc),
                )
            )

    # W22: factual value-area transitions and rejection; the historical 80% phrase is not a guarantee.
    rule = "book_wyckoff_w22"
    if profile is None:
        output.append(
            _missing_observation(
                requested_date=target_date,
                symbol=symbol,
                close=close,
                rule_id=rule,
                missing=profile_error or "profile_missing",
            )
        )
    elif close_tick is None or matched_previous is None or _close_value(matched_previous) is None:
        missing = previous_error or (daily_error or "current_or_previous_close_missing")
        output.append(
            _missing_observation(
                requested_date=target_date,
                symbol=symbol,
                close=close,
                rule_id=rule,
                missing=missing,
            )
        )
    else:
        previous_close = _close_value(matched_previous)
        previous_tick = _price_to_tick(previous_close, profile.tick_size)
        reentered_from_above = previous_tick > profile.vah_tick and close_tick <= profile.vah_tick
        reentered_from_below = previous_tick < profile.val_tick and close_tick >= profile.val_tick
        poc_rejected_down = False
        poc_rejected_up = False
        edge = None
        daily_high = _daily_price_value(matched_daily, "high")
        daily_low = _daily_price_value(matched_daily, "low")
        daily_close = _daily_price_value(matched_daily, "close")
        if daily_high is not None and daily_low is not None and daily_close is not None:
            try:
                edge = profile_edge_rejection(
                    profile, high=daily_high, low=daily_low, close=daily_close
                )
                if previous_tick > profile.poc_tick:
                    poc_rejected_down = daily_high >= profile.poc and close <= profile.poc
                elif previous_tick < profile.poc_tick:
                    poc_rejected_up = daily_low <= profile.poc and close >= profile.poc
            except TradeDataError:
                edge = None
        output.append(
            _base_observation(
                requested_date=target_date,
                symbol=symbol,
                close=close,
                rule_id=rule,
                status="computed",
                observation="已按真实逐笔 VAH/VAL/VPOC 标记回归、边缘拒绝与价值区外收盘；80% 仅为原书规则表述。",
                evidence={
                    "reentered_from_above": reentered_from_above,
                    "reentered_from_below": reentered_from_below,
                    "outside_value_area_close": close_tick < profile.val_tick
                    or close_tick > profile.vah_tick,
                    "target_opposite_edge": str(
                        profile.val if reentered_from_above else profile.vah
                    )
                    if reentered_from_above or reentered_from_below
                    else None,
                    "poc_rejected_down": poc_rejected_down,
                    "poc_rejected_up": poc_rejected_up,
                    "edge_rejection": None
                    if edge is None
                    else {"val": edge.val_rejection, "vah": edge.vah_rejection},
                },
            )
        )

    # W23/W24/W25 share classified real-trade footprint bars; unknown aggressor rows fail closed.
    if last_footprint is not None:
        bar_complete = session_complete or ctx.get("bar_complete") is True
        footprint_summary = {
            "bar_start": last_footprint.start_at.isoformat(),
            "bar_interval_minutes": interval_minutes,
            "bar_complete": bar_complete,
            "delta_shares": last_footprint.delta_shares,
            "total_volume_shares": last_footprint.total_volume_shares,
            "close_location": round(last_footprint.close_location, 4),
        }
    else:
        footprint_summary = {}

    rule = "book_wyckoff_w23"
    supports = ctx.get("support_levels")
    resistances = ctx.get("resistance_levels")
    if footprint_error:
        output.append(
            _missing_observation(
                requested_date=target_date,
                symbol=symbol,
                close=close,
                rule_id=rule,
                missing=footprint_error,
            )
        )
    elif (
        not isinstance(supports, Sequence)
        or isinstance(supports, (str, bytes))
        or not isinstance(resistances, Sequence)
        or isinstance(resistances, (str, bytes))
    ):
        output.append(
            _missing_observation(
                requested_date=target_date,
                symbol=symbol,
                close=close,
                rule_id=rule,
                missing="support_levels_and_resistance_levels_required",
            )
        )
    else:
        divergence = delta_divergence_at_structure(
            last_footprint, support_prices=supports, resistance_prices=resistances
        )
        output.append(
            _base_observation(
                requested_date=target_date,
                symbol=symbol,
                close=close,
                rule_id=rule,
                status="computed" if bar_complete else "warning",
                observation="真实主动成交 Delta 只在已选结构支撑/阻力处确认，不单独入场。",
                evidence={
                    **footprint_summary,
                    "bullish_absorption_candidate": divergence.bullish_absorption_candidate,
                    "bearish_absorption_candidate": divergence.bearish_absorption_candidate,
                    "support_prices_touched": [str(value) for value in divergence.support_prices],
                    "resistance_prices_touched": [
                        str(value) for value in divergence.resistance_prices
                    ],
                    "bar_complete": bar_complete,
                },
            )
        )

    rule = "book_wyckoff_w24"
    if footprint_error:
        output.append(
            _missing_observation(
                requested_date=target_date,
                symbol=symbol,
                close=close,
                rule_id=rule,
                missing=footprint_error,
            )
        )
    else:
        high_volume = ctx.get("high_volume")
        control_missing = []
        control_test = None
        flow_direction = ctx.get("flow_direction")
        if len(footprints) < 3:
            control_missing.append("three_footprint_bars_required")
        if not isinstance(ctx.get("control_high_volume"), bool):
            control_missing.append("control_high_volume")
        if not isinstance(ctx.get("test_low_volume"), bool):
            control_missing.append("test_low_volume")
        if flow_direction not in ("buy", "sell"):
            control_missing.append("flow_direction")
        try:
            evidence = footprint_evidence(
                last_footprint, ratio=ctx.get("imbalance_ratio", 2), high_volume=high_volume is True
            )
            if not control_missing:
                control_test = control_test_sequence(
                    footprints[-3],
                    footprints[-2],
                    footprints[-1],
                    direction=flow_direction,
                    control_high_volume=ctx["control_high_volume"],
                    test_low_volume=ctx["test_low_volume"],
                    ratio=ctx.get("imbalance_ratio", 2),
                )
            item = _base_observation(
                requested_date=target_date,
                symbol=symbol,
                close=close,
                rule_id=rule,
                status="computed" if isinstance(high_volume, bool) and bar_complete else "warning",
                observation="Footprint 按对角档位比较真实 BID/ASK 成交量；吸收/主动仅为候选，仍需位置和背景确认。"
                if isinstance(high_volume, bool)
                else "已计算对角失衡；缺少高量基线，未判定吸收或主动候选。",
                evidence={
                    **footprint_summary,
                    "imbalance_ratio": str(ctx.get("imbalance_ratio", 2)),
                    "imbalance_clusters": [
                        {
                            "direction": cluster.direction,
                            "prices": [
                                str(last_footprint.price_at(tick)) for tick in cluster.ticks
                            ],
                            "ratio": str(cluster.ratio),
                        }
                        for cluster in evidence.imbalance_clusters
                    ],
                    "high_volume": high_volume if isinstance(high_volume, bool) else None,
                    "buy_initiative_candidate": evidence.buy_initiative_candidate
                    if isinstance(high_volume, bool)
                    else None,
                    "sell_initiative_candidate": evidence.sell_initiative_candidate
                    if isinstance(high_volume, bool)
                    else None,
                    "buy_absorption_candidate": evidence.buy_absorption_candidate
                    if isinstance(high_volume, bool)
                    else None,
                    "sell_absorption_candidate": evidence.sell_absorption_candidate
                    if isinstance(high_volume, bool)
                    else None,
                    "control_test_missing": control_missing,
                    "control_test_sequence": None
                    if control_test is None
                    else {
                        "control_confirmed": control_test.control_confirmed,
                        "test_touches_control_zone": control_test.test_touches_control_zone,
                        "initiative_confirmed": control_test.initiative_confirmed,
                        "qualified": control_test.qualified,
                        "zone_low": str(control_test.zone_low)
                        if control_test.zone_low is not None
                        else None,
                        "zone_high": str(control_test.zone_high)
                        if control_test.zone_high is not None
                        else None,
                    },
                },
            )
            output.append(item)
        except TradeDataError as exc:
            output.append(
                _missing_observation(
                    requested_date=target_date,
                    symbol=symbol,
                    close=close,
                    rule_id=rule,
                    missing=str(exc),
                )
            )

    rule = "book_wyckoff_w25"
    if footprint_error:
        output.append(
            _missing_observation(
                requested_date=target_date,
                symbol=symbol,
                close=close,
                rule_id=rule,
                missing=footprint_error,
            )
        )
    else:
        location_preselected = ctx.get("location_preselected") is True
        trigger_present = ctx.get("trigger_present") is True and bool(
            footprint_summary.get("bar_complete")
        )
        eligible = order_flow_confirmation(
            location_preselected=location_preselected, trigger_present=trigger_present
        )
        output.append(
            _base_observation(
                requested_date=target_date,
                symbol=symbol,
                close=close,
                rule_id=rule,
                status="computed" if eligible else "warning",
                observation="订单流仅作预选位置的触发确认；不把盘口挂单量作为供需证据。",
                evidence={
                    **footprint_summary,
                    "location_preselected": location_preselected,
                    "flow_trigger_observed": trigger_present,
                    "confirmation_eligible": eligible,
                    "level2_required": False,
                },
            )
        )

    # W26: session/week/month VWAP is weighted from actual trades only.
    rule = "book_wyckoff_w26"
    if not current_trades:
        output.append(
            _missing_observation(
                requested_date=target_date,
                symbol=symbol,
                close=close,
                rule_id=rule,
                missing="requested_date_trade_tape_missing",
            )
        )
    else:
        try:
            anchor = ctx.get("vwap_anchor", "session")
            if anchor not in ("session", "week", "month"):
                raise TradeDataError("vwap_anchor must be 'session', 'week', or 'month'")
            target_period = _period_key(datetime.combine(target_date, time(12)), anchor)
            vwap_trades = (
                current_trades
                if anchor == "session"
                else [
                    trade
                    for trade in history
                    if _period_key(trade.timestamp, anchor) == target_period
                ]
            )
            vwap = next(
                (
                    value
                    for value in calculate_vwap(vwap_trades, anchor=anchor)
                    if value.period == target_period
                ),
                None,
            )
            if vwap is None:
                raise TradeDataError(f"{anchor}_vwap_trade_tape_missing")
            can_compare = close is not None and profile is not None
            period_complete = (
                session_complete if anchor == "session" else ctx.get("vwap_period_complete") is True
            )
            output.append(
                _base_observation(
                    requested_date=target_date,
                    symbol=symbol,
                    close=close,
                    rule_id=rule,
                    status="computed" if can_compare and period_complete else "warning",
                    observation=f"{anchor} VWAP 按真实逐笔成交价与成交股数计算。"
                    if can_compare
                    else f"已计算真实逐笔 {anchor} VWAP；缺少日线收盘或 VPOC，无法评估共振。",
                    evidence={
                        "anchor": anchor,
                        "period": vwap.period,
                        "period_complete": bool(period_complete),
                        "vwap": str(vwap.vwap),
                        "volume_shares": vwap.volume_shares,
                        "close_above_vwap": close > vwap.vwap if close is not None else None,
                        "close_above_vpoc": close > profile.poc
                        if close is not None and profile is not None
                        else None,
                        "vwap_poc_distance": str(vwap.vwap - profile.poc)
                        if profile is not None
                        else None,
                    },
                )
            )
        except TradeDataError as exc:
            output.append(
                _missing_observation(
                    requested_date=target_date,
                    symbol=symbol,
                    close=close,
                    rule_id=rule,
                    missing=str(exc),
                )
            )

    # W27: all checklist answers are explicit user/context facts.
    rule = "book_wyckoff_w27"
    checklist_fields = ("what", "where", "scenario", "trigger")
    missing_fields = [field for field in checklist_fields if ctx.get(field) in (None, "", False)]
    output.append(
        _base_observation(
            requested_date=target_date,
            symbol=symbol,
            close=close,
            rule_id=rule,
            status="missing" if missing_fields else "computed",
            observation="整合清单未补齐：" + ", ".join(missing_fields)
            if missing_fields
            else "What/Where/Scenario/Trigger 四项均已显式填写。",
            evidence={
                "checklist": {field: ctx.get(field) for field in checklist_fields},
                "missing_fields": missing_fields,
                "complete": not missing_fields,
            },
        )
    )

    # W28: expose a structural stop reference only; no size formula or fill assumption.
    rule = "book_wyckoff_w28"
    direction = ctx.get("direction")
    struct_low = ctx.get("structure_low")
    struct_high = ctx.get("structure_high")
    signal_low = _daily_price_value(matched_daily, "low")
    signal_high = _daily_price_value(matched_daily, "high")
    if direction not in {"long", "short"} or any(
        value is None for value in (signal_low, signal_high, struct_low, struct_high)
    ):
        output.append(
            _missing_observation(
                requested_date=target_date,
                symbol=symbol,
                close=close,
                rule_id=rule,
                missing="direction_signal_bar_and_structure_boundaries_required",
            )
        )
    else:
        try:
            lvn_prices = (
                [profile.price_at(tick) for tick in profile.lvn_ticks]
                if profile is not None
                else []
            )
            stops = structural_stop_candidates(
                direction=direction,
                signal_low=signal_low,
                signal_high=signal_high,
                structure_low=struct_low,
                structure_high=struct_high,
                lvn_prices=lvn_prices,
            )
            output.append(
                _base_observation(
                    requested_date=target_date,
                    symbol=symbol,
                    close=close,
                    rule_id=rule,
                    status="computed" if profile is not None else "warning",
                    observation="止损参考来自信号K、结构边界及真实逐笔 LVN；不含缓冲、仓位规模或成交保证。",
                    evidence={
                        "direction": direction,
                        "stop_reference": str(stops[0]),
                        "profile_lvn_prices": [str(value) for value in lvn_prices],
                        "target_hvn_prices": [
                            str(profile.price_at(tick)) for tick in profile.hvn_ticks
                        ]
                        if profile is not None
                        else [],
                        "previous_high": str(_daily_price_value(matched_previous, "high"))
                        if _daily_price_value(matched_previous, "high") is not None
                        else None,
                        "previous_low": str(_daily_price_value(matched_previous, "low"))
                        if _daily_price_value(matched_previous, "low") is not None
                        else None,
                    },
                )
            )
        except TradeDataError as exc:
            output.append(
                _missing_observation(
                    requested_date=target_date,
                    symbol=symbol,
                    close=close,
                    rule_id=rule,
                    missing=str(exc),
                )
            )

    # W29: case synthesis needs an explicit structure event and selected profile location.
    rule = "book_wyckoff_w29"
    event_present = ctx.get("wyckoff_event_present")
    location_confirmed = ctx.get("profile_location_confirmed")
    flow_trigger = ctx.get("footprint_trigger_present")
    missing = []
    if not isinstance(event_present, bool):
        missing.append("wyckoff_event_present")
    if not isinstance(location_confirmed, bool):
        missing.append("profile_location_confirmed")
    if not isinstance(flow_trigger, bool):
        missing.append("footprint_trigger_present")
    if not footprint_error and not (session_complete or ctx.get("bar_complete") is True):
        missing.append("footprint_bar_not_complete")
    if missing:
        output.append(
            _missing_observation(
                requested_date=target_date,
                symbol=symbol,
                close=close,
                rule_id=rule,
                missing=",".join(missing),
            )
        )
    elif profile is None or footprint_error:
        output.append(
            _missing_observation(
                requested_date=target_date,
                symbol=symbol,
                close=close,
                rule_id=rule,
                missing=profile_error or footprint_error or "profile_or_footprint_missing",
            )
        )
    else:
        qualified = integrated_case_qualified(
            wyckoff_event_present=event_present,
            profile_location_confirmed=location_confirmed,
            footprint_trigger_present=flow_trigger,
        )
        output.append(
            _base_observation(
                requested_date=target_date,
                symbol=symbol,
                close=close,
                rule_id=rule,
                status="computed" if qualified else "warning",
                observation="案例整合检查已结合显式威科夫事件、真实 Profile 与真实 Footprint 触发。"
                if qualified
                else "事件、位置或订单流触发未同时成立；不产生整合候选。",
                evidence={
                    "wyckoff_event_present": event_present,
                    "profile_location_confirmed": location_confirmed,
                    "footprint_trigger_present": flow_trigger,
                    "qualified": qualified,
                    "profile": profile_evidence,
                    **footprint_summary,
                },
            )
        )

    return output


def evaluate_order_flow_batch(
    trades: Iterable[TradeTick | Mapping[str, object]],
    *,
    requested_date: date | str,
    tick_sizes: Mapping[str, object],
    daily_rows: Mapping[str, Mapping[str, object]] | None = None,
    previous_daily_rows: Mapping[str, Mapping[str, object]] | None = None,
    contexts: Mapping[str, Mapping[str, object]] | None = None,
    interval_minutes: int = 5,
    session_complete_by_symbol: Mapping[str, bool] | None = None,
    symbols: Iterable[str] | None = None,
) -> list[dict[str, object]]:
    """Batch adapter returning the same W17–W29 rows as ``evaluate_order_flow``."""
    grouped: dict[str, list[TradeTick | Mapping[str, object]]] = defaultdict(list)
    for row in trades:
        row_symbol = row.symbol if isinstance(row, TradeTick) else row.get("symbol")
        if isinstance(row_symbol, str) and row_symbol.strip():
            grouped[row_symbol.strip()].append(row)
    requested_symbols = set(symbols or ()) | set(tick_sizes) | set(grouped)
    daily_rows = daily_rows or {}
    previous_daily_rows = previous_daily_rows or {}
    contexts = contexts or {}
    session_complete_by_symbol = session_complete_by_symbol or {}
    result: list[dict[str, object]] = []
    for symbol in sorted(requested_symbols):
        result.extend(
            evaluate_order_flow(
                grouped.get(symbol, ()),
                requested_date=requested_date,
                tick_size=tick_sizes.get(symbol),
                symbol=symbol,
                daily_row=daily_rows.get(symbol),
                previous_daily_row=previous_daily_rows.get(symbol),
                interval_minutes=interval_minutes,
                session_complete=session_complete_by_symbol.get(symbol, False),
                context=contexts.get(symbol),
            )
        )
    return result
