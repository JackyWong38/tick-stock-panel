"""Data loading helpers for the public Bagholder 50 repository.

The repository deliberately does not ship a market-data snapshot.  A user can
point the builder at either flat ``*.parquet``/``*.csv`` files or at the
partitioned ``tables/<table>/trade_date=YYYYMMDD/*.parquet`` layout produced by
``scripts/fetch_tushare.py``.  The latter is also compatible with the local
Tushare database layout used by the original research project.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from pathlib import Path

import pandas as pd

try:
    import pyarrow.dataset as ds
except ImportError:  # pragma: no cover - the project dependency includes it
    ds = None


class DataContractError(RuntimeError):
    """Raised when a required input table or field is unavailable."""


def _normalise_date(value: object) -> str:
    return str(value).replace("-", "")[:8]


def _date_series(frame: pd.DataFrame, column: str) -> pd.Series:
    return frame[column].map(_normalise_date)


class DataStore:
    """Read the small, explicit data contract required by Bagholder 50."""

    def __init__(self, root: str | Path):
        self.root = Path(root).expanduser().resolve()

    def _candidates(self, table: str) -> list[Path]:
        return [
            self.root / "tables" / table,
            self.root / table,
            self.root / "tables" / f"{table}.parquet",
            self.root / f"{table}.parquet",
            self.root / "tables" / f"{table}.csv",
            self.root / f"{table}.csv",
        ]

    def table_path(self, table: str) -> Path:
        for path in self._candidates(table):
            if path.exists():
                return path
        expected = ", ".join(str(p) for p in self._candidates(table))
        raise DataContractError(f"missing table {table!r}; checked: {expected}")

    def _read_path(
        self,
        path: Path,
        columns: list[str] | None,
        *,
        date_column: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pd.DataFrame:
        if path.is_file():
            if path.suffix.lower() == ".csv":
                return pd.read_csv(path, usecols=columns)
            return pd.read_parquet(path, columns=columns)

        parquet_files = list(path.rglob("*.parquet"))
        if not parquet_files:
            csv_files = list(path.rglob("*.csv"))
            if not csv_files:
                raise DataContractError(f"table directory has no parquet/csv files: {path}")
            frames = [pd.read_csv(file, usecols=columns) for file in sorted(csv_files)]
            return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=columns)

        if ds is not None:
            dataset = ds.dataset(str(path), format="parquet", partitioning="hive")
            available = set(dataset.schema.names)
            missing = [column for column in (columns or []) if column not in available]
            if missing:
                raise DataContractError(f"{path} is missing fields: {missing}")
            try:
                date_filter = None
                if date_column and date_column in available and (start_date is not None or end_date is not None):
                    field_type = str(dataset.schema.field(date_column).type)

                    def arrow_date(value: str) -> object:
                        normalized = _normalise_date(value)
                        if "int" in field_type:
                            return int(normalized)
                        if "date" in field_type:
                            return pd.Timestamp(normalized).date()
                        return normalized

                    field = ds.field(date_column)
                    if start_date is not None:
                        date_filter = field >= arrow_date(start_date)
                    if end_date is not None:
                        upper = field <= arrow_date(end_date)
                        date_filter = upper if date_filter is None else date_filter & upper
                return dataset.to_table(columns=columns, filter=date_filter).to_pandas()
            except Exception:  # noqa: BLE001 - Arrow version/type failures vary
                # Some older Parquet writers encode a partition field with an
                # incompatible type.  Reading without an Arrow filter remains
                # a safe fallback; date filtering happens after this method.
                return dataset.to_table(columns=columns).to_pandas()

        frames = [pd.read_parquet(file, columns=columns) for file in sorted(parquet_files)]
        return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=columns)

    def read_table(
        self,
        table: str,
        columns: Iterable[str],
        *,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pd.DataFrame:
        """Read and date-filter a table while enforcing requested columns."""

        requested = list(dict.fromkeys(columns))
        path = self.table_path(table)
        date_column = "trade_date" if "trade_date" in requested else "cal_date" if "cal_date" in requested else None
        frame = self._read_path(
            path,
            requested,
            date_column=date_column,
            start_date=start_date,
            end_date=end_date,
        )
        missing = [column for column in requested if column not in frame.columns]
        if missing:
            raise DataContractError(f"{table} is missing fields: {missing}")
        frame = frame[requested].copy()
        for column in frame.columns:
            if column in {"trade_date", "cal_date", "list_date", "delist_date", "start_date", "end_date"}:
                frame[column] = frame[column].map(lambda value: "" if pd.isna(value) else _normalise_date(value))

        date_column = (
            "trade_date" if "trade_date" in frame.columns else "cal_date" if "cal_date" in frame.columns else None
        )
        if date_column is not None and (start_date is not None or end_date is not None):
            dates = _date_series(frame, date_column)
            mask = pd.Series(True, index=frame.index)
            if start_date is not None:
                mask &= dates >= _normalise_date(start_date)
            if end_date is not None:
                mask &= dates <= _normalise_date(end_date)
            frame = frame.loc[mask]
        return frame.reset_index(drop=True)

    def partition_dates(self, table: str) -> set[str]:
        """Return known ``trade_date=YYYYMMDD`` partitions when available."""

        path = self.table_path(table)
        dates: set[str] = set()
        if path.is_dir():
            for child in path.rglob("trade_date=*"):
                match = re.fullmatch(r"trade_date=(\d{8})", child.name)
                if match and child.is_dir():
                    dates.add(match.group(1))
        return dates

    def require_trade_date_coverage(self, table: str, dates: Iterable[str]) -> None:
        """Fail closed when a required daily table has missing dates."""

        expected = {_normalise_date(value) for value in dates}
        if not expected:
            return
        known = self.partition_dates(table)
        if not known:
            frame = self.read_table(table, ["trade_date"], start_date=min(expected), end_date=max(expected))
            known = set(_date_series(frame, "trade_date"))
        missing = sorted(expected - known)
        if missing:
            preview = ", ".join(missing[:5])
            suffix = "..." if len(missing) > 5 else ""
            raise DataContractError(f"{table} has no data for {len(missing)} required trading dates: {preview}{suffix}")


def wide_matrix(
    frame: pd.DataFrame,
    field: str,
    dates: pd.Index,
    codes: pd.Index,
    *,
    fill_value: float | None = None,
) -> pd.DataFrame:
    """Pivot one long field to the shared date x stock grid."""

    if frame.empty:
        matrix = pd.DataFrame(index=dates, columns=codes, dtype="float32")
    else:
        work = frame[["trade_date", "ts_code", field]].copy()
        work["trade_date"] = work["trade_date"].map(_normalise_date)
        work["ts_code"] = work["ts_code"].astype(str)
        work[field] = pd.to_numeric(work[field], errors="coerce")
        work = work.drop_duplicates(["trade_date", "ts_code"], keep="last")
        matrix = work.pivot(index="trade_date", columns="ts_code", values=field)
        matrix = matrix.reindex(index=dates, columns=codes)
    if fill_value is not None:
        matrix = matrix.fillna(fill_value)
    return matrix.astype("float32")
