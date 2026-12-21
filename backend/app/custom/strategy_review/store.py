"""Durable storage for strategy review runs and daily pick observations."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import date, datetime
from pathlib import Path

_SCHEMA_VERSION = 1
_PUBLIC_FIELDS = (
    "symbol",
    "name",
    "signal_date",
    "status",
    "entry_date",
    "entry_price",
    "last_date",
    "last_price",
    "hold_days",
    "exit_date",
    "exit_price",
    "exit_reason",
    "return_pct",
    "issue",
    "rules",
    "observation_only",
    "reconstructed",
    "stop_price",
    "target_price",
)
_PICK_SORT_EXPRESSIONS = {
    "signal_date": "p.signal_date",
    "strategy_name": "r.strategy_name",
    "stock": "json_extract(p.payload_json, '$.symbol')",
    "status": "p.status",
    "entry_date": "json_extract(p.payload_json, '$.entry_date')",
    "return_pct": "json_extract(p.payload_json, '$.return_pct')",
    "stop_price": "json_extract(p.payload_json, '$.stop_price')",
    "target_price": "json_extract(p.payload_json, '$.target_price')",
    "hold_days": "json_extract(p.payload_json, '$.hold_days')",
}
_PICK_SORT_DIRECTIONS = {"asc": "ASC", "desc": "DESC"}


def _day(value: date, field: str) -> str:
    if isinstance(value, datetime) or not isinstance(value, date):
        raise TypeError(f"{field} must be a date")
    return value.isoformat()


def _parse_day(value: str | None, field: str) -> date | None:
    if value is None:
        return None
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"invalid stored {field}") from exc


def _dump(value: dict) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise ValueError("review data must be finite JSON data") from exc


def _load(value: str) -> dict:
    def reject_constant(constant: str):
        raise ValueError(f"invalid JSON constant: {constant}")

    try:
        result = json.loads(value, parse_constant=reject_constant)
    except (TypeError, ValueError) as exc:
        raise ValueError("stored review data is invalid") from exc
    if not isinstance(result, dict):
        raise ValueError("stored review data is not an object")
    return result


class ReviewStore:
    """SQLite store for archived strategy signals and completed OHLC observations."""

    def __init__(self, data_dir: Path, activated_on: date):
        self.root = Path(data_dir) / "user_data" / "extensions" / "strategy_review"
        self.root.mkdir(parents=True, exist_ok=True)
        self.database = self.root / "review.sqlite3"
        requested_activation = _day(activated_on, "activated_on")
        self._initialize(requested_activation)
        with closing(self._connect()) as db:
            row = db.execute("SELECT activated_on FROM state WHERE id = 1").fetchone()
            if row is None:
                raise ValueError("strategy review state is missing")
            activated = _parse_day(row["activated_on"], "activated_on")
        if activated is None:
            raise ValueError("strategy review activation date is missing")
        self.activated_on: date = activated

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.database, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("PRAGMA busy_timeout = 10000")
        return db

    def _initialize(self, activated_on: str) -> None:
        with closing(self._connect()) as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            tables = {
                row[0]
                for row in db.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
                )
            }
            if version not in {0, _SCHEMA_VERSION}:
                raise ValueError(
                    f"unsupported strategy review schema version {version}; "
                    f"expected {_SCHEMA_VERSION}"
                )
            required = {"state", "runs", "picks", "observations"}
            if (version == 0 and tables) or (version == _SCHEMA_VERSION and tables != required):
                raise ValueError("strategy review database schema is incomplete or unknown")
            db.execute("PRAGMA journal_mode = WAL")
            db.execute("PRAGMA synchronous = FULL")
            db.execute("BEGIN IMMEDIATE")
            try:
                version = db.execute("PRAGMA user_version").fetchone()[0]
                tables = {
                    row[0]
                    for row in db.execute(
                        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
                    )
                }
                if version == 0:
                    if tables:
                        raise ValueError(
                            "unversioned strategy review database; refusing to modify it"
                        )
                    self._create_schema(db, activated_on)
                    db.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")
                elif version != _SCHEMA_VERSION:
                    raise ValueError(
                        f"unsupported strategy review schema version {version}; "
                        f"expected {_SCHEMA_VERSION}"
                    )
                else:
                    if tables != required:
                        raise ValueError("strategy review database schema is incomplete or unknown")
                    state = db.execute("SELECT activated_on FROM state WHERE id = 1").fetchone()
                    if state is None:
                        raise ValueError("strategy review state is missing")
                    _parse_day(state["activated_on"], "activated_on")
                db.commit()
            except BaseException:
                db.rollback()
                raise

    @staticmethod
    def _create_schema(db: sqlite3.Connection, activated_on: str) -> None:
        statements = (
            """CREATE TABLE state (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                activated_on TEXT NOT NULL,
                observed_through TEXT
            )""",
            """CREATE TABLE runs (
                strategy_id TEXT NOT NULL,
                run_date TEXT NOT NULL,
                strategy_name TEXT NOT NULL,
                revision TEXT NOT NULL,
                status TEXT NOT NULL CHECK (status IN ('ok', 'error')),
                error TEXT,
                PRIMARY KEY (strategy_id, run_date)
            )""",
            """CREATE TABLE picks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                strategy_id TEXT NOT NULL,
                signal_date TEXT NOT NULL,
                symbol TEXT NOT NULL,
                status TEXT NOT NULL CHECK (status IN ('pending', 'observing', 'closed', 'unfilled')),
                payload_json TEXT NOT NULL,
                eligible_return REAL GENERATED ALWAYS AS (
                    CASE WHEN status = 'closed'
                              AND NOT coalesce(json_extract(payload_json, '$.rules.observation_only'), 0)
                              AND NOT coalesce(json_extract(payload_json, '$.rules.reconstructed'), 0)
                              AND NOT coalesce(json_extract(payload_json, '$.signal_gap'), 0)
                              AND json_type(payload_json, '$.return_pct') IN ('integer', 'real')
                         THEN json_extract(payload_json, '$.return_pct') END
                ) STORED,
                UNIQUE (strategy_id, signal_date, symbol),
                FOREIGN KEY (strategy_id, signal_date)
                    REFERENCES runs(strategy_id, run_date)
            )""",
            """CREATE TABLE observations (
                pick_id INTEGER NOT NULL REFERENCES picks(id) ON DELETE CASCADE,
                observation_date TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                PRIMARY KEY (pick_id, observation_date)
            )""",
            "CREATE INDEX picks_by_active_date ON picks(status, signal_date, id)",
            "CREATE INDEX picks_by_strategy_date ON picks(strategy_id, signal_date DESC, id DESC)",
            "CREATE INDEX picks_by_date ON picks(signal_date DESC, id DESC)",
            "CREATE INDEX picks_for_summary ON picks(strategy_id, status, eligible_return)",
        )
        for statement in statements:
            db.execute(statement)
        db.execute(
            "INSERT INTO state(id, activated_on, observed_through) VALUES (1, ?, NULL)",
            (activated_on,),
        )

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db
                db.commit()
            except BaseException:
                db.rollback()
                raise

    def observed_through(self) -> date | None:
        with closing(self._connect()) as db:
            row = db.execute("SELECT observed_through FROM state WHERE id = 1").fetchone()
        if row is None:
            raise ValueError("strategy review state is missing")
        return _parse_day(row["observed_through"], "observed_through")

    def run_status(self, day: date) -> dict[str, str]:
        run_date = _day(day, "day")
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT strategy_id, status FROM runs WHERE run_date = ? ORDER BY strategy_id",
                (run_date,),
            ).fetchall()
        return {row["strategy_id"]: row["status"] for row in rows}

    def run_pick_counts(self, day: date) -> dict[str, int]:
        """Return unique saved picks per strategy for one signal day."""
        run_date = _day(day, "day")
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT strategy_id, COUNT(*) AS picks FROM picks WHERE signal_date = ? GROUP BY strategy_id",
                (run_date,),
            ).fetchall()
        return {str(row["strategy_id"]): int(row["picks"]) for row in rows}

    def save_run(
        self,
        day: date,
        sid: str,
        name: str,
        revision: str,
        picks: list[dict],
        *,
        error: str | None = None,
    ) -> None:
        run_date = _day(day, "day")
        if not sid or not isinstance(sid, str):
            raise ValueError("sid must be a non-empty string")
        if not isinstance(name, str) or not isinstance(revision, str):
            raise TypeError("name and revision must be strings")
        if error is not None and not isinstance(error, str):
            raise TypeError("error must be a string or None")
        if not isinstance(picks, list) or any(not isinstance(pick, dict) for pick in picks):
            raise TypeError("picks must be a list of objects")
        status = "error" if error is not None else "ok"
        with self._write() as db:
            existing = db.execute(
                "SELECT status FROM runs WHERE strategy_id = ? AND run_date = ?",
                (sid, run_date),
            ).fetchone()
            if existing is not None and existing["status"] == "ok":
                return
            if existing is None:
                db.execute(
                    """INSERT INTO runs
                       (strategy_id, run_date, strategy_name, revision, status, error)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (sid, run_date, name, revision, status, error),
                )
            else:
                db.execute(
                    """UPDATE runs SET strategy_name = ?, revision = ?, status = ?, error = ?
                       WHERE strategy_id = ? AND run_date = ?""",
                    (name, revision, status, error, sid, run_date),
                )
                db.execute(
                    "DELETE FROM picks WHERE strategy_id = ? AND signal_date = ?",
                    (sid, run_date),
                )
            for pick in picks:
                payload = dict(pick)
                pick_status = payload.get("status", "pending")
                if not isinstance(pick_status, str):
                    raise TypeError("pick status must be a string")
                payload.pop("id", None)
                payload.pop("revision", None)
                payload.update(
                    strategy_id=sid,
                    strategy_name=name,
                    signal_date=run_date,
                    status=pick_status,
                )
                symbol = payload.get("symbol")
                db.execute(
                    """INSERT INTO picks
                       (strategy_id, signal_date, symbol, status, payload_json)
                       VALUES (?, ?, ?, ?, ?)""",
                    (sid, run_date, symbol, pick_status, _dump(payload)),
                )

    def active_before(self, day: date) -> list[dict]:
        target = _day(day, "day")
        with closing(self._connect()) as db:
            rows = db.execute(
                """SELECT p.id, p.strategy_id, p.signal_date, p.status, p.payload_json,
                          r.strategy_name, r.revision
                   FROM picks p JOIN runs r
                     ON r.strategy_id = p.strategy_id AND r.run_date = p.signal_date
                   WHERE p.signal_date < ? AND p.status IN ('pending', 'observing')
                   ORDER BY p.signal_date, p.id""",
                (target,),
            ).fetchall()
        return [self._internal_pick(row) for row in rows]

    @staticmethod
    def _internal_pick(row: sqlite3.Row) -> dict:
        payload = _load(row["payload_json"])
        payload.update(
            id=row["id"],
            strategy_id=row["strategy_id"],
            strategy_name=row["strategy_name"],
            signal_date=row["signal_date"],
            status=row["status"],
            revision=row["revision"],
        )
        return payload

    def save_day(
        self,
        day: date,
        updates: list[tuple[dict, dict | None]],
        *,
        expected_previous: date | None,
    ) -> bool:
        target = _day(day, "day")
        expected = _day(expected_previous, "expected_previous") if expected_previous else None
        if not isinstance(updates, list):
            raise TypeError("updates must be a list")
        with self._write() as db:
            row = db.execute("SELECT observed_through FROM state WHERE id = 1").fetchone()
            if row is None:
                raise ValueError("strategy review state is missing")
            current = row["observed_through"]
            if current != expected or (current is not None and target <= current):
                return False
            for update in updates:
                if (
                    not isinstance(update, tuple)
                    or len(update) != 2
                    or not isinstance(update[0], dict)
                    or (update[1] is not None and not isinstance(update[1], dict))
                ):
                    raise TypeError("each update must be a (pick_state, observation) pair")
                pick_state, observation = update
                pick_id = pick_state.get("id")
                if isinstance(pick_id, bool) or not isinstance(pick_id, int):
                    raise ValueError("updated pick must contain an integer id")
                stored = db.execute(
                    """SELECT p.payload_json, p.strategy_id, p.signal_date, p.status,
                              r.strategy_name, r.revision
                       FROM picks p JOIN runs r
                         ON r.strategy_id = p.strategy_id AND r.run_date = p.signal_date
                       WHERE p.id = ?""",
                    (pick_id,),
                ).fetchone()
                if stored is None:
                    raise ValueError(f"unknown review pick id {pick_id}")
                payload = _load(stored["payload_json"])
                payload.update(pick_state)
                payload.pop("id", None)
                payload.pop("revision", None)
                payload.update(
                    strategy_id=stored["strategy_id"],
                    strategy_name=stored["strategy_name"],
                    signal_date=stored["signal_date"],
                )
                status = payload.get("status", stored["status"])
                if not isinstance(status, str):
                    raise TypeError("pick status must be a string")
                payload["status"] = status
                db.execute(
                    "UPDATE picks SET status = ?, payload_json = ? WHERE id = ?",
                    (status, _dump(payload), pick_id),
                )
                if observation is not None:
                    observation_date = observation.get("date", target)
                    if isinstance(observation_date, str):
                        try:
                            observation_date = date.fromisoformat(observation_date)
                        except ValueError as exc:
                            raise ValueError("observation date must be a valid ISO date") from exc
                    observation_iso = _day(observation_date, "observation date")
                    if observation_iso != target:
                        raise ValueError("observation date must match the saved day")
                    observation_payload = dict(observation)
                    observation_payload["date"] = target
                    db.execute(
                        """INSERT INTO observations(pick_id, observation_date, payload_json)
                           VALUES (?, ?, ?)""",
                        (pick_id, target, _dump(observation_payload)),
                    )
            db.execute(
                "UPDATE state SET observed_through = ? WHERE id = 1",
                (target,),
            )
        return True

    def summaries(self) -> list[dict]:
        with closing(self._connect()) as db:
            rows = db.execute("""
                WITH latest AS (
                    SELECT strategy_id, max(run_date) AS run_date FROM runs GROUP BY strategy_id
                ), totals AS (
                    SELECT strategy_id, count(*) AS total,
                        count(*) FILTER (WHERE status = 'pending') AS pending,
                        count(*) FILTER (WHERE status = 'observing') AS observing,
                        count(*) FILTER (WHERE status = 'closed') AS closed,
                        count(*) FILTER (WHERE status = 'unfilled') AS unfilled,
                        count(*) FILTER (WHERE coalesce(json_extract(payload_json, '$.rules.observation_only'), 0)) AS observation_count,
                        count(*) FILTER (WHERE coalesce(json_extract(payload_json, '$.rules.reconstructed'), 0)) AS reconstructed_count,
                        count(*) FILTER (WHERE status = 'closed' AND
                            NOT coalesce(json_extract(payload_json, '$.rules.observation_only'), 0) AND
                            NOT coalesce(json_extract(payload_json, '$.rules.reconstructed'), 0) AND
                            (coalesce(json_extract(payload_json, '$.signal_gap'), 0) OR
                             coalesce(json_type(payload_json, '$.return_pct'), 'missing') NOT IN ('integer', 'real'))) AS incomplete,
                        count(*) FILTER (WHERE NOT coalesce(json_extract(payload_json, '$.rules.observation_only'), 0) AND
                            NOT coalesce(json_extract(payload_json, '$.rules.reconstructed'), 0) AND eligible_return > 0) AS wins,
                        count(*) FILTER (WHERE NOT coalesce(json_extract(payload_json, '$.rules.observation_only'), 0) AND
                            NOT coalesce(json_extract(payload_json, '$.rules.reconstructed'), 0) AND eligible_return < 0) AS losses,
                        count(*) FILTER (WHERE NOT coalesce(json_extract(payload_json, '$.rules.observation_only'), 0) AND
                            NOT coalesce(json_extract(payload_json, '$.rules.reconstructed'), 0) AND eligible_return = 0) AS flat,
                        avg(CASE WHEN NOT coalesce(json_extract(payload_json, '$.rules.observation_only'), 0) AND
                            NOT coalesce(json_extract(payload_json, '$.rules.reconstructed'), 0) THEN eligible_return END) AS avg_return,
                        1.0 * count(*) FILTER (WHERE NOT coalesce(json_extract(payload_json, '$.rules.observation_only'), 0) AND
                            NOT coalesce(json_extract(payload_json, '$.rules.reconstructed'), 0) AND eligible_return > 0) /
                            nullif(count(CASE WHEN NOT coalesce(json_extract(payload_json, '$.rules.observation_only'), 0) AND
                                NOT coalesce(json_extract(payload_json, '$.rules.reconstructed'), 0) THEN eligible_return END), 0) AS win_rate
                    FROM picks GROUP BY strategy_id
                ), observation_results AS (
                    SELECT strategy_id, count(*) AS observation_settled,
                        avg(json_extract(payload_json, '$.return_pct')) AS observation_avg_return,
                        1.0 * count(*) FILTER (WHERE json_extract(payload_json, '$.return_pct') > 0)
                            / count(*) AS observation_up_rate
                    FROM picks WHERE status = 'closed'
                        AND coalesce(json_extract(payload_json, '$.rules.observation_only'), 0)
                        AND NOT coalesce(json_extract(payload_json, '$.data_gap'), 0)
                        AND json_type(payload_json, '$.return_pct') IN ('integer', 'real')
                    GROUP BY strategy_id
                )
                SELECT r.strategy_id, r.strategy_name AS name, r.run_date AS last_run_date,
                    r.status AS last_run_status, r.error AS last_error,
                    coalesce(t.total, 0) AS total, coalesce(t.pending, 0) AS pending,
                    coalesce(t.observing, 0) AS observing, coalesce(t.closed, 0) AS closed,
                    coalesce(t.unfilled, 0) AS unfilled, coalesce(t.incomplete, 0) AS incomplete,
                    coalesce(t.observation_count, 0) AS observation_count,
                    coalesce(t.reconstructed_count, 0) AS reconstructed_count,
                    coalesce(t.wins, 0) AS wins, coalesce(t.losses, 0) AS losses, coalesce(t.flat, 0) AS flat,
                    t.avg_return, t.win_rate,
                    coalesce(o.observation_settled, 0) AS observation_settled,
                    o.observation_avg_return, o.observation_up_rate
                FROM latest JOIN runs r USING (strategy_id, run_date)
                LEFT JOIN totals t USING (strategy_id)
                LEFT JOIN observation_results o USING (strategy_id)
                ORDER BY r.run_date DESC, r.strategy_id
            """).fetchall()
        return [dict(row) for row in rows]

    def picks(
        self,
        strategy_id: str | None,
        signal_date: date | None,
        status: str | None,
        limit: int,
        offset: int,
        sort_by: str = "signal_date",
        sort_dir: str = "desc",
    ) -> dict:
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
            raise ValueError("limit must be a non-negative integer")
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            raise ValueError("offset must be a non-negative integer")
        sort_expression = _PICK_SORT_EXPRESSIONS.get(sort_by)
        if sort_expression is None:
            raise ValueError("unsupported pick sort field")
        direction = _PICK_SORT_DIRECTIONS.get(sort_dir)
        if direction is None:
            raise ValueError("unsupported pick sort direction")
        clauses: list[str] = []
        params: list[str | int] = []
        if strategy_id is not None:
            clauses.append("p.strategy_id = ?")
            params.append(strategy_id)
        if signal_date is not None:
            clauses.append("p.signal_date = ?")
            params.append(_day(signal_date, "signal_date"))
        if status is not None:
            clauses.append("p.status = ?")
            params.append(status)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        query = (
            "SELECT p.id, p.strategy_id, p.signal_date, p.status, p.payload_json, r.strategy_name "
            "FROM picks p JOIN runs r ON r.strategy_id = p.strategy_id "
            "AND r.run_date = p.signal_date"
        )
        if sort_by == "signal_date" and sort_dir == "desc":
            order_by = "p.signal_date DESC, p.id DESC"
        else:
            order_by = (
                f"({sort_expression} IS NULL) ASC, {sort_expression} {direction}, "
                "p.signal_date DESC, p.id DESC"
            )
        with closing(self._connect()) as db:
            total = db.execute("SELECT COUNT(*) FROM picks p" + where, params).fetchone()[0]
            rows = db.execute(
                query + where + " ORDER BY " + order_by + " LIMIT ? OFFSET ?",
                [*params, limit, offset],
            ).fetchall()
        items = []
        for row in rows:
            payload = _load(row["payload_json"])
            item = {
                "id": row["id"],
                "strategy_id": row["strategy_id"],
                "strategy_name": row["strategy_name"],
            }
            item.update({key: payload.get(key) for key in _PUBLIC_FIELDS})
            if "signal_gap" in payload:
                item["signal_gap"] = payload["signal_gap"]
            items.append(item)
        return {"items": items, "total": total}

    def observations(self, id: int) -> list[dict] | None:
        if isinstance(id, bool) or not isinstance(id, int):
            raise TypeError("id must be an integer")
        with closing(self._connect()) as db:
            exists = db.execute("SELECT 1 FROM picks WHERE id = ?", (id,)).fetchone()
            if exists is None:
                return None
            rows = db.execute(
                """SELECT observation_date, payload_json FROM observations
                   WHERE pick_id = ? ORDER BY observation_date""",
                (id,),
            ).fetchall()
        result = []
        required = (
            "open",
            "high",
            "low",
            "close",
            "return_pct",
            "stop_price",
            "target_price",
            "event",
        )
        for row in rows:
            payload = _load(row["payload_json"])
            item = {"date": row["observation_date"]}
            item.update({key: payload.get(key) for key in required})
            result.append(item)
        return result
