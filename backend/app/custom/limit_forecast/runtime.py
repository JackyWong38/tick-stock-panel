from __future__ import annotations

import json
import logging
import sqlite3
import time
import zlib
from collections import Counter
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from datetime import time as clock
from pathlib import Path

import polars as pl
from tivelo_contracts.errors import TiveloError
from tivelo_market_cn.calendar import CNCalendar
from tivelo_market_cn.presets import compile_calendar, installed_calendar_presets

from app.custom.limit_forecast import context, model
from app.market_time import CN_TZ, cn_now
from app.services import ai_provider
from app.services.rps_rotation import _load_concept_map_df

logger = logging.getLogger(__name__)
# The existing A-share pipeline waits for fixed-price after-hours trading.
_CLOSE_READY = clock(15, 40)
_FIELDS = ("as_of", "feature_date", "target_date", "model_version", "covered", "universe")
_MODEL_FAMILY = "cohort-v3"


def _pack(value) -> bytes:
    return zlib.compress(
        json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode(), level=1
    )


def _unpack(value: bytes):
    return json.loads(zlib.decompress(value))


def _sessions(now: datetime) -> list[date]:
    today = now.date()
    for preset in installed_calendar_presets():
        years = {entry.year for entry in preset.contents.years if entry.venue_id == "XSHG"}
        if today.year not in years:
            continue
        first = today - timedelta(days=135)
        last = today + timedelta(days=16)
        if first.year not in years:
            first = date(today.year, 1, 1)
        if last.year not in years:
            last = date(today.year, 12, 31)
        try:
            version = compile_calendar(preset, venue_id="XSHG", start=first, end=last)
            return [
                day.trading_date for day in CNCalendar(version).trading_days(first, last, as_of=now)
            ]
        except TiveloError:
            logger.debug("Forecast calendar preset unavailable", exc_info=True)
    return []


def _trading_time(now: datetime) -> bool:
    current = now.time()
    return clock(9, 30) <= current <= clock(11, 30) or clock(13) <= current <= clock(15)


@dataclass(frozen=True)
class Snapshot:
    as_of: str
    feature_date: str
    target_date: str
    model_version: str
    covered: int
    universe: int
    ranked: tuple[dict, ...]
    closed: bool = False
    threshold: float = model.THRESHOLD

    def public(self, symbols: set[str], *, state: str) -> dict:
        result = {key: getattr(self, key) for key in _FIELDS}
        return {
            **result,
            "state": state,
            "threshold": self.threshold,
            "snapshot_kind": "close" if self.closed else "intraday",
            "rows": [row for row in self.ranked if row["probability"] > self.threshold],
            "requested": [row for row in self.ranked if row["symbol"] in symbols],
        }


def outcome_rows(
    predictions: list[dict],
    labels: dict[str, bool],
    names: dict[str, str],
    *,
    threshold: float = model.THRESHOLD,
) -> list[dict]:
    picked = {row["symbol"]: row for row in predictions}
    rows = []
    for symbol, actual in labels.items():
        row = picked.get(symbol, {})
        probability = row.get("probability")
        selected = probability is not None and probability > threshold
        if actual or selected:
            outcome = "hit" if selected and actual else "missed" if actual else "false_positive"
            rows.append(
                {
                    "symbol": symbol,
                    "name": row.get("name") or names.get(symbol, symbol),
                    "probability": probability,
                    "outcome": outcome,
                    **({"reasons": row["reasons"]} if "reasons" in row else {}),
                }
            )
    order = {"hit": 0, "missed": 1, "false_positive": 2}
    return sorted(
        rows, key=lambda row: (order[row["outcome"]], -(row["probability"] or 0), row["symbol"])
    )


class ForecastRuntime:
    def __init__(self, repo, data_dir: Path):
        self.repo = repo
        self.path = data_dir / "limit_forecast.sqlite3"
        self.latest: Snapshot | None = None
        self.live_stamp: str | None = None
        self.calendar_date: date | None = None
        self.sessions: list[date] = []
        self.model: model.CohortModel | None = None
        self.model_day: date | None = None
        self.model_version = ""
        self.daily_key: tuple | None = None
        self.prior_key: date | None = None
        self.prior_features = pl.DataFrame()
        self.membership_day: date | None = None
        self.membership = pl.DataFrame()
        self.next_maintenance = 0.0
        self.next_train = 0.0
        with closing(self._db()) as db, db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS intraday (
                    as_of TEXT PRIMARY KEY, day TEXT NOT NULL, snapshot BLOB NOT NULL
                );
                CREATE TABLE IF NOT EXISTS close_forecast (
                    target TEXT PRIMARY KEY, feature TEXT NOT NULL, snapshot BLOB NOT NULL
                );
                CREATE TABLE IF NOT EXISTS review (
                    target TEXT PRIMARY KEY, feature TEXT NOT NULL, result BLOB NOT NULL
                );
                CREATE TABLE IF NOT EXISTS shadow_review (
                    target TEXT PRIMARY KEY, scores BLOB NOT NULL
                );
                CREATE TABLE IF NOT EXISTS weekly (
                    week TEXT PRIMARY KEY, metrics BLOB NOT NULL, report TEXT, last_attempt TEXT
                );
                CREATE TABLE IF NOT EXISTS sector_membership (
                    feature TEXT PRIMARY KEY, members BLOB NOT NULL
                );
            """)
            old = db.execute(
                "SELECT snapshot FROM close_forecast ORDER BY feature DESC LIMIT 1"
            ).fetchone()
        if old:
            saved = _unpack(old[0])
            self.latest = Snapshot(
                **{key: saved[key] for key in (*_FIELDS, "ranked")},
                closed=True,
                threshold=saved.get("threshold", model.LEGACY_THRESHOLD),
            )

    def _db(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=5)

    def active_view(self, symbols: set[str], now: datetime | None = None) -> dict:
        now = now or cn_now()
        snapshot = self.latest
        if snapshot is None:
            return {
                "as_of": None,
                "feature_date": None,
                "target_date": None,
                "model_version": None,
                "covered": 0,
                "universe": 0,
                "rows": [],
                "requested": [],
                "state": "warming",
                "threshold": model.THRESHOLD,
            }
        elapsed = now - datetime.fromisoformat(snapshot.as_of)
        fresh = (
            snapshot.feature_date == now.date().isoformat()
            and elapsed >= timedelta(0)
            and (snapshot.closed or elapsed <= timedelta(minutes=5))
        )
        return snapshot.public(symbols, state="ready" if fresh else "stale")

    def review(
        self, requested: date | None, *, previous: bool = False, now: datetime | None = None
    ) -> dict:
        expected_target = expected_feature = None
        if previous and requested is None:
            now = now or cn_now()
            sessions = (
                self.sessions
                if self.calendar_date == now.date() and self.sessions
                else _sessions(now)
            )
            ready = [day for day in sessions if day <= now.date()]
            if len(ready) >= 2:
                expected_feature, expected_target = (day.isoformat() for day in ready[-2:])
        with closing(self._db()) as db:
            dates = [
                row[0]
                for row in db.execute("SELECT target FROM review ORDER BY target DESC LIMIT 90")
            ]
            target = (
                requested.isoformat()
                if requested
                else expected_target
                if previous
                else next(iter(dates), None)
            )
            found = db.execute(
                "SELECT feature, result FROM review WHERE target=?", (target,)
            ).fetchone()
            pending = (
                db.execute(
                    "SELECT feature, snapshot FROM close_forecast WHERE target=?", (target,)
                ).fetchone()
                if previous and not found
                else None
            )
            weekly = db.execute(
                "SELECT week, metrics, report FROM weekly ORDER BY week DESC LIMIT 1"
            ).fetchone()
        rows = []
        threshold = None
        state = "unavailable"
        feature = expected_feature
        if found:
            feature, blob = found
            archive = _unpack(blob)
            rows, threshold = (
                (archive, model.LEGACY_THRESHOLD)
                if isinstance(archive, list)
                else (archive["rows"], archive["threshold"])
            )
            state = "settled"
        elif pending:
            feature, blob = pending
            archive = _unpack(blob)
            threshold = archive.get("threshold", model.LEGACY_THRESHOLD)
            rows = [
                {**row, "outcome": "pending"}
                for row in archive["ranked"]
                if row["probability"] > threshold
            ]
            state = "pending"
        counts = Counter(row["outcome"] for row in rows)
        return {
            "dates": dates,
            "date": target if found or previous else None,
            "feature_date": feature,
            "rows": rows,
            "threshold": threshold,
            "state": state,
            "counts": {key: counts[key] for key in ("hit", "missed", "false_positive", "pending")},
            "weekly": {"week": weekly[0], **_unpack(weekly[1]), "report": weekly[2]}
            if weekly
            else None,
        }

    def run(self) -> None:
        now = cn_now()
        today = now.date()
        if self.calendar_date != today:
            self.sessions = _sessions(now)
            self.calendar_date = today
        if not self.sessions:
            return

        monotonic = time.monotonic()
        if monotonic >= self.next_maintenance:
            self.next_maintenance = monotonic + 180
            self._settle(today, now.time() >= _CLOSE_READY)

        next_days = dict(zip(self.sessions, self.sessions[1:], strict=False))
        target = next_days.get(today)
        if target is None:
            return
        live = _trading_time(now)
        final = now.time() >= _CLOSE_READY
        after_session = clock(15) < now.time() < _CLOSE_READY
        preopen = clock(9) <= now.time() < clock(9, 30)
        if not live and not final and not preopen and not after_session:
            return
        if final:
            with closing(self._db()) as db:
                if db.execute(
                    "SELECT 1 FROM close_forecast WHERE target=?", (target.isoformat(),)
                ).fetchone():
                    return

        if self.model_day != today and monotonic >= self.next_train:
            self.next_train = monotonic + 180
            self._train(today, next_days)
        if self.model is None or self.model_day != today:
            return
        if preopen:
            return
        if live or after_session:
            frame, feature_day = self.repo.get_enriched_latest()
            if feature_day != today or "quote_ts" not in frame.columns:
                return
            floor = int(datetime.combine(today, clock(9, 15), tzinfo=CN_TZ).timestamp() * 1000)
            ceiling = int((now + timedelta(seconds=15)).timestamp() * 1000)
            frame = frame.filter(pl.col("quote_ts").is_between(floor, ceiling))
            newest = frame["quote_ts"].max()
            if not newest:
                return
            as_of = datetime.fromtimestamp(newest / 1000, tz=CN_TZ)
            # A restart before the daily close is confirmed may reuse the last
            # regular-session quote, but the response keeps its original stale timestamp.
            end = now if live else datetime.combine(today, clock(15), tzinfo=CN_TZ)
            if end - as_of > timedelta(minutes=5) or self.live_stamp == as_of.isoformat():
                return
            frame = frame.filter(pl.col("quote_ts") >= newest - 300_000)
        else:
            frame = self.repo.get_enriched_range(today, today, columns=model.FEATURE_COLUMNS)
            if frame is None:
                return
            as_of = now
        self._capture(frame, today, target, as_of, final=final)

    def _train(self, today: date, next_days: dict[date, date]) -> None:
        span = self.repo.get_enriched_history_span()
        if not span:
            return
        cutoff = min(span[1], today - timedelta(days=1))
        sessions = [day for day in self.sessions if span[0] <= day <= cutoff][-65:]
        if len(sessions) < 13:
            return
        frame = self.repo.get_enriched_range(
            sessions[0], sessions[-1], columns=model.FEATURE_COLUMNS
        )
        if frame is None or frame.is_empty():
            return
        pairs = {
            day: next_days[day] for day in sessions if day in next_days and next_days[day] <= cutoff
        }
        membership = self._historical_memberships(sessions[0], sessions[-1])
        training = model.examples(frame, pairs, membership)
        if training.is_empty() or training.height < 500 or not training["actual"].any():
            return
        monday = today - timedelta(days=today.weekday())
        week = (monday - timedelta(days=7)).isoformat()
        with closing(self._db()) as db, db:
            previous = db.execute(
                "SELECT week, metrics, report FROM weekly ORDER BY week DESC LIMIT 1"
            ).fetchone()
            prior_metrics = _unpack(previous[1]) if previous else {}
            variant = prior_metrics.get("variant", "cohort")
            if variant not in model.VARIANTS:
                variant = "cohort"
            upgrade = (
                previous
                and previous[0] == week
                and prior_metrics.get("model_family") != _MODEL_FAMILY
            )
            if not previous or previous[0] < week or upgrade:
                completed = training.filter(pl.col("target") < monday)
                weekly = model.weekly_candidate(completed, variant)
                if weekly:
                    observed = self._shadow_scores(
                        db, week, monday.isoformat(), variant, weekly["candidate"]
                    )
                    if observed:
                        weekly["observed"] = observed
                        if (
                            observed["samples"] >= 500
                            and observed["positives"] >= 20
                            and (
                                observed["brier"] > observed["baseline_brier"]
                                or observed["precision"] < observed["baseline_precision"]
                                or observed["hits"] < observed["baseline_hits"]
                            )
                        ):
                            weekly["adopted"] = False
                            weekly["variant"] = variant
                    weekly.update(model_family=_MODEL_FAMILY, threshold=model.THRESHOLD)
                    if upgrade:
                        weekly["prior_evaluation"] = {**prior_metrics, "report": previous[2]}
                        db.execute(
                            "UPDATE weekly SET metrics=?, report=NULL, last_attempt=NULL WHERE week=? AND metrics=?",
                            (_pack(weekly), week, previous[1]),
                        )
                    else:
                        db.execute(
                            "INSERT OR IGNORE INTO weekly(week, metrics) VALUES (?, ?)",
                            (week, _pack(weekly)),
                        )
                    variant = weekly["variant"]
        self.model = model.fit(training, variant)
        self.model_day = today
        self.model_version = f"{_MODEL_FAMILY}/{variant}/{cutoff.isoformat()}"

    @staticmethod
    def _membership_frame(day: date, rows: list) -> pl.DataFrame:
        return pl.DataFrame(rows, schema=["symbol", "sector"], orient="row").with_columns(
            pl.lit(day).alias("date"),
        )

    def _historical_memberships(self, start: date, end: date) -> pl.DataFrame:
        with closing(self._db()) as db:
            records = db.execute(
                "SELECT feature, members FROM sector_membership WHERE feature BETWEEN ? AND ?",
                (start.isoformat(), end.isoformat()),
            ).fetchall()
        return pl.concat([
            self._membership_frame(date.fromisoformat(day), _unpack(saved)) for day, saved in records
        ]) if records else pl.DataFrame()

    def _day_membership(self, day: date) -> pl.DataFrame:
        if self.membership_day == day:
            return self.membership
        self.membership = self._historical_memberships(day, day)
        if self.membership.is_empty() and getattr(self.repo, "store", None) is not None:
            try:
                industries, _ = _load_concept_map_df(self.repo, "industry")
            except (OSError, pl.exceptions.PolarsError):
                logger.warning("Forecast industry membership unavailable")
                industries = pl.DataFrame()
            if not industries.is_empty():
                valid = (
                    industries.filter(pl.col("_sym_up").str.contains(r"^\d{6}\.(SH|SZ|BJ)$"))
                    .select(pl.col("_sym_up").alias("symbol"),
                            pl.col("industry").str.split("-").list.first().str.strip_chars().alias("sector"))
                    .filter(pl.col("sector").str.len_chars() > 0)
                    .group_by("symbol").agg(pl.col("sector").unique())
                    .filter(pl.col("sector").list.len() == 1)
                    .with_columns(pl.col("sector").list.first())
                )
                if not valid.is_empty():
                    with closing(self._db()) as db, db:
                        db.execute("INSERT OR IGNORE INTO sector_membership VALUES (?, ?)",
                                   (day.isoformat(), _pack(valid.rows())))
                        db.execute("DELETE FROM sector_membership WHERE feature < ?",
                                   ((day - timedelta(days=180)).isoformat(),))
                    self.membership = self._historical_memberships(day, day)
        self.membership_day = day
        return self.membership

    def _previous_features(self, day: date) -> pl.DataFrame:
        if self.prior_key == day:
            return self.prior_features
        previous = max((session for session in self.sessions if session < day), default=None)
        if previous is None:
            return pl.DataFrame()
        frame = self.repo.get_enriched_range(previous, previous, columns=model.FEATURE_COLUMNS)
        if frame is not None and not frame.is_empty():
            observed = model.features(frame)
            if not observed.is_empty():
                rows = observed.filter(pl.col("date") == previous)
                if not rows.is_empty():
                    self.prior_features = rows
                    self.prior_key = day
                    return rows
        return pl.DataFrame()

    def _capture(
        self, frame: pl.DataFrame, day: date, target: date, as_of: datetime, *, final: bool
    ) -> None:
        model_ = self.model
        if model_ is None:
            return
        feature_rows = model.features(frame)
        if feature_rows.is_empty():
            return
        feature_rows = feature_rows.filter(pl.col("date") == day)
        if self.daily_key is None or self.daily_key[0] != day:
            names = self.repo.get_name_map()
            universe = self.repo.get_instruments().height
            self.daily_key = (day, names, universe)
        _, names, universe = self.daily_key
        if final and universe and feature_rows.height < universe * 0.85:
            return
        alternatives = (
            tuple(replace(model_, variant=variant) for variant in model.VARIANTS) if final else ()
        )
        previous = self._previous_features(day)
        membership = self._day_membership(day)
        if previous.is_empty():
            feature_rows = context.enrich(feature_rows, {}, membership)
            prior = {}
        else:
            feature_rows = context.enrich(
                pl.concat([previous, feature_rows], how="vertical_relaxed"),
                {day: previous["date"][0]}, membership,
            ).filter(pl.col("date") == day)
            prior = dict(previous.select("symbol", "cohort").iter_rows())
        shadow = {}
        rows = []
        for row in feature_rows.iter_rows(named=True):
            symbol = row["symbol"]
            row["prior_cohort"] = prior.get(symbol, "unknown")
            params = (row["cohort"], row["streak"], *(row[key] for key in model.CONTEXT_COLUMNS))
            scored = model_.estimate(*params)
            if scored:
                probability, samples, used = scored
                rows.append(
                    {
                        "symbol": symbol,
                        "name": names.get(symbol, symbol),
                        "probability": probability,
                        "samples": samples,
                        "reasons": model.reasons(row, used, samples),
                    }
                )
                if final:
                    shadow[symbol] = [
                        alternative.estimate(*params)[0] for alternative in alternatives
                    ]
        if not rows:
            return
        rows.sort(key=lambda row: (-row["probability"], row["symbol"]))
        as_of_text, day_text, target_text = as_of.isoformat(), day.isoformat(), target.isoformat()
        snapshot = Snapshot(
            as_of_text,
            day_text,
            target_text,
            self.model_version,
            len(rows),
            max(universe, len(rows)),
            tuple(rows),
            closed=final,
        )
        with closing(self._db()) as db, db:
            if final:
                payload = {key: getattr(snapshot, key) for key in _FIELDS} | {
                    "ranked": rows,
                    "shadow": shadow,
                    "threshold": snapshot.threshold,
                }
                inserted = db.execute(
                    "INSERT OR IGNORE INTO close_forecast VALUES (?, ?, ?)",
                    (target_text, day_text, _pack(payload)),
                )
                if not inserted.rowcount:
                    return
            else:
                summary = snapshot.public(set(), state="ready")
                db.execute(
                    "INSERT OR IGNORE INTO intraday VALUES (?, ?, ?)",
                    (as_of_text, day_text, _pack(summary)),
                )
                if self.live_stamp is None or not self.live_stamp.startswith(day_text):
                    db.execute(
                        "DELETE FROM intraday WHERE day < ?",
                        ((day - timedelta(days=21)).isoformat(),),
                    )
                self.live_stamp = as_of_text
        self.latest = snapshot

    def _settle(self, today: date, include_today: bool) -> None:
        cutoff = today if include_today else today - timedelta(days=1)
        with closing(self._db()) as db:
            due = db.execute(
                """
                SELECT c.target, c.feature, c.snapshot FROM close_forecast c
                LEFT JOIN review r ON c.target=r.target
                WHERE c.target <= ? AND r.target IS NULL ORDER BY c.target DESC LIMIT 15
            """,
                (cutoff.isoformat(),),
            ).fetchall()
        for target, feature, saved in due:
            day = date.fromisoformat(target)
            frame = self.repo.get_enriched_range(day, day, columns=model.FEATURE_COLUMNS)
            if frame is None:
                continue
            actual = model.features(frame)
            if actual.is_empty():
                continue
            actual = actual.filter(pl.col("date") == day)
            snapshot = _unpack(saved)
            if actual.height < snapshot["universe"] * 0.85:
                continue
            labels = dict(actual.select("symbol", "limit_up").iter_rows())
            threshold = snapshot.get("threshold", model.LEGACY_THRESHOLD)
            rows = outcome_rows(
                snapshot["ranked"], labels, self.repo.get_name_map(), threshold=threshold
            )
            comparisons = [
                [int(labels[symbol]), *probabilities]
                for symbol, probabilities in snapshot.get("shadow", {}).items()
                if symbol in labels
            ]
            with closing(self._db()) as db, db:
                db.execute(
                    "INSERT OR IGNORE INTO review VALUES (?, ?, ?)",
                    (target, feature, _pack({"rows": rows, "threshold": threshold})),
                )
                db.execute(
                    "INSERT OR IGNORE INTO shadow_review VALUES (?, ?)",
                    (target, _pack(comparisons)),
                )

    @staticmethod
    def _shadow_scores(
        db: sqlite3.Connection, start: str, end: str, baseline: str, candidate: str
    ) -> dict | None:
        matched = db.execute(
            "SELECT scores FROM shadow_review WHERE target>=? AND target<?", (start, end)
        ).fetchall()
        last_column = 1 + max(model.VARIANTS.index(baseline), model.VARIANTS.index(candidate))
        samples = [row for (blob,) in matched for row in _unpack(blob) if len(row) > last_column]
        if not samples:
            return None
        results: dict = {"samples": len(samples), "positives": sum(row[0] for row in samples)}
        for prefix, variant in (("baseline_", baseline), ("", candidate)):
            column = 1 + model.VARIANTS.index(variant)
            picks = [row for row in samples if row[column] > model.THRESHOLD]
            hits = sum(row[0] for row in picks)
            results.update(
                {
                    f"{prefix}brier": sum((row[0] - row[column]) ** 2 for row in samples)
                    / len(samples),
                    f"{prefix}hits": hits,
                    f"{prefix}precision": hits / max(1, len(picks)),
                }
            )
        return results

    async def weekly_report(self) -> None:
        if not ai_provider.ai_configured():
            return
        now = cn_now()
        week_start = now.date() - timedelta(days=now.weekday() + 7)
        week_end = week_start + timedelta(days=7)
        week = week_start.isoformat()
        with closing(self._db()) as db, db:
            selected = db.execute(
                "SELECT metrics FROM weekly WHERE week=? AND report IS NULL", (week,)
            ).fetchone()
            if not selected:
                return
            results = db.execute(
                "SELECT result FROM review WHERE target>=? AND target<?",
                (week, week_end.isoformat()),
            ).fetchall()
            if not results:
                return
            claim = db.execute(
                """
                UPDATE weekly SET last_attempt=? WHERE week=? AND report IS NULL
                AND (last_attempt IS NULL OR last_attempt < ?)
            """,
                (now.isoformat(), week, (now - timedelta(hours=12)).isoformat()),
            )
            if claim.rowcount != 1:
                return
        aggregates = (_unpack(result) for (result,) in results)
        counts = Counter(
            row["outcome"]
            for archive in aggregates
            for row in (archive if isinstance(archive, list) else archive["rows"])
        )
        evidence = {
            "completed_week": week,
            "reviewed_days": len(results),
            "observed_outcomes": counts,
            "same_holdout_comparison": _unpack(selected[0]),
        }
        try:
            report = await ai_provider.generate_ai_text(
                [
                    {
                        "role": "system",
                        "content": "你是概率预测复盘分析员。仅使用给定的聚合统计，用中文简短解释错误分布、样本局限、Brier 变化以及下周可检验的候选改动。不得提供个股操作建议或承诺正确率。",
                    },
                    {"role": "user", "content": json.dumps(evidence, ensure_ascii=False)},
                ],
                max_tokens=1800,
                timeout=120,
            )
        except Exception:  # noqa: BLE001 — optional external AI audit is retried independently of quotes
            logger.warning("Forecast weekly AI review unavailable")
            return
        with closing(self._db()) as db, db:
            db.execute("UPDATE weekly SET report=? WHERE week=?", (report[:8000], week))
