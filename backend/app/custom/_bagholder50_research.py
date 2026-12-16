"""Local data and versioned build artifacts for the Bagholder 50 extension."""
from __future__ import annotations

import csv
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import threading
from collections.abc import Callable
from datetime import UTC, date, datetime
from functools import lru_cache
from pathlib import Path
from typing import BinaryIO
from uuid import uuid4

import polars as pl
import pyarrow.parquet as pq

from app.config import _PROJECT_ROOT
from app.services.fs_utils import atomic_write_text
from app.services.heavy_job_limiter import shared_heavy_job_limiter

BASE_DATE = date(2016, 1, 4)
TABLE_FIELDS = {
    "daily": ("ts_code", "trade_date", "open", "high", "close", "pre_close", "pct_chg", "amount"),
    "adj_factor": ("ts_code", "trade_date", "adj_factor"),
    "daily_basic": ("ts_code", "trade_date", "turnover_rate"),
    "stk_limit": ("ts_code", "trade_date", "up_limit"),
    "moneyflow": (
        "ts_code", "trade_date", "buy_sm_amount", "sell_sm_amount", "buy_md_amount", "sell_md_amount",
        "buy_lg_amount", "sell_lg_amount", "buy_elg_amount", "sell_elg_amount",
    ),
    "top_list": ("ts_code", "trade_date"),
    "stock_basic": ("ts_code", "name", "list_date", "delist_date", "list_status", "market"),
    "namechange": ("ts_code", "name", "start_date", "end_date"),
    "trade_cal": ("cal_date", "is_open"),
}
ARTIFACTS = (
    "selection.csv", "daily_returns.csv", "index_ohlc.csv", "index_nav.csv",
    "metadata.json", "manifest.json", "selection_factors.csv", "scores_latest.csv",
)
FACTOR_FIELDS = ("price_chase_20", "turn_spike", "toplist_cnt_20", "elg_net_20")
PARTITIONED = frozenset(name for name, fields in TABLE_FIELDS.items() if "trade_date" in fields)
MAX_UPLOAD_BYTES = 1024 * 1024 * 1024
UPSTREAM = _PROJECT_ROOT / "packages" / "bagholder50"
_LOG = logging.getLogger(__name__)
_BUILD_ID = re.compile(r"[0-9a-f]{32}")


class ResearchBusyError(ValueError):
    pass


def _iso(value: str) -> str:
    return date.fromisoformat(value).isoformat()


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _optional_float(value: str | None) -> float | None:
    return float(value) if value else None


def _server_token() -> str:
    return os.environ.get("TUSHARE_TOKEN", "").strip()


def _external_data_root() -> Path | None:
    value = os.environ.get("BAGHOLDER50_DATA_ROOT", "").strip()
    return Path(value).expanduser().resolve() if value else None


class BagholderResearch:
    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.raw = self.root / "raw"
        self.builds = self.root / "builds"
        self.job_file = self.root / "last-job.json"
        self.lock = threading.Lock()
        self.job: dict | None = None
        self.importing = False

    def _under_root(self, path: Path) -> Path:
        if not path.resolve().is_relative_to(self.root):
            raise ValueError("数据目录或产物路径超出韭菜50工作目录")
        return path

    def _format(self, name: str) -> str | None:
        if self._under_root(self.raw / "tables" / name).is_dir():
            return "partitioned"
        for suffix in ("parquet", "csv"):
            if self._under_root(self.raw / f"{name}.{suffix}").is_file():
                return suffix
        return None

    def _load_job(self) -> dict | None:
        with self.lock:
            if self.job is not None:
                return self.job.copy()
            try:
                last_job = json.loads(self._under_root(self.job_file).read_text(encoding="utf-8"))
            except FileNotFoundError:
                return None
            if last_job["status"] == "running":
                last_job.update(status="failed", finished_at=_now(), message="TSP 已重启，可重新提交任务")
            return last_job

    def status(self) -> dict:
        tables = []
        for name in TABLE_FIELDS:
            fmt = self._format(name)
            table = self.raw / "tables" / name
            partitions = sum(1 for file in table.glob("trade_date=*/data.parquet") if file.is_file()) if fmt == "partitioned" else 0
            tables.append({"name": name, "format": fmt, "partitions": partitions})
        builds = [
            self._build_info(folder)
            for folder in self._under_root(self.builds).glob("*")
            if _BUILD_ID.fullmatch(folder.name) and self._under_root(folder / "tsp_build.json").is_file()
        ]
        fetch_manifest = self._under_root(self.raw / "fetch_manifest.json")
        return {
            "tables": tables, "token_configured": bool(_server_token()), "job": self._load_job(),
            "builds": sorted(builds, key=lambda build: build["created_at"], reverse=True),
            "external_data_configured": _external_data_root() is not None,
            "fetch_manifest": json.loads(fetch_manifest.read_text(encoding="utf-8")) if fetch_manifest.is_file() else None,
        }

    def _ensure_idle(self) -> None:
        if self.importing or (self.job is not None and self.job["status"] == "running"):
            raise ResearchBusyError("韭菜50正在处理另一项任务，请等待完成")

    def import_table(self, table: str, name: str, binary: BinaryIO, trade_date: date | None) -> dict:
        if table not in TABLE_FIELDS:
            raise ValueError("未知的输入表")
        suffix = Path(name).suffix.lower()
        if suffix not in {".csv", ".parquet"}:
            raise ValueError("请选择 CSV 或 Parquet 文件")
        if trade_date is not None and table not in PARTITIONED:
            raise ValueError("该表只支持整表导入")
        incoming_format = "partitioned" if trade_date else suffix[1:]
        with self.lock:
            self._ensure_idle()
            current_format = self._format(table)
            if current_format and current_format != incoming_format:
                raise ResearchBusyError(f"{table} 已有 {current_format} 数据，请沿用相同的存储格式")
            self.importing = True
        try:
            dest = (
                self.raw / "tables" / table / f"trade_date={trade_date:%Y%m%d}" / "data.parquet"
                if trade_date else self.raw / f"{table}{suffix}"
            )
            self._under_root(dest)
            self.raw.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=self.raw, prefix=".import-") as temporary:
                incoming = Path(temporary) / f"source{suffix}"
                with incoming.open("wb") as output:
                    total = 0
                    while chunk := binary.read(1024 * 1024):
                        total += len(chunk)
                        if total > MAX_UPLOAD_BYTES:
                            raise ValueError("单个文件最多 1 GiB，请改用按交易日分区导入")
                        output.write(chunk)
                prepared, rows = self._validate_input(incoming, table, trade_date)
                dest.parent.mkdir(parents=True, exist_ok=True)
                prepared.replace(dest)
            return {"table": table, "rows": rows}
        finally:
            with self.lock:
                self.importing = False

    def _validate_input(self, source: Path, table: str, trade_date: date | None) -> tuple[Path, int]:
        is_parquet = source.suffix == ".parquet"
        data = pl.scan_parquet(source) if is_parquet else pl.scan_csv(source, infer_schema=False)
        schema = data.collect_schema()
        required = TABLE_FIELDS[table]
        stored_fields = tuple(field for field in required if field != "trade_date") if trade_date else required
        missing = [field for field in stored_fields if field not in schema]
        if missing:
            raise ValueError(f"{table} 缺少字段 {', '.join(missing)}")
        if trade_date is None:
            rows = pq.ParquetFile(source).metadata.num_rows if is_parquet else data.select(pl.len()).collect().item()
            return source, rows
        if "trade_date" in schema:
            normalized_date = pl.col("trade_date").cast(pl.String).str.replace_all("-", "").str.slice(0, 8)
            invalid = data.select((normalized_date.fill_null("") != trade_date.strftime("%Y%m%d")).any()).collect().item()
            if invalid:
                raise ValueError("文件内的交易日期与分区日期不一致")
        columns = [
            pl.col(field).cast(pl.String if field == "ts_code" else pl.Float64)
            for field in stored_fields
        ]
        prepared = source.with_name("partition.parquet")
        frame = data.select(columns).collect()
        frame.write_parquet(prepared)
        return prepared, frame.height

    def _persist_job(self, job: dict) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        atomic_write_text(self._under_root(self.job_file), json.dumps(job, ensure_ascii=False))
        self.job = job

    def _submit(self, kind: str, action: Callable[[], str], build_id: str | None = None) -> dict:
        job = {
            "id": uuid4().hex, "kind": kind, "status": "running", "started_at": _now(), "finished_at": None,
            "message": {"download": "正在下载 Tushare 数据", "build": "正在构建并校验指数", "verify": "正在校验归档"}[kind],
            "build_id": build_id,
        }
        with self.lock:
            self._ensure_idle()
            self._persist_job(job)
            threading.Thread(
                target=self._finish, args=(job, action), name=f"bagholder50-{kind}", daemon=True,
            ).start()
        return job

    def _finish(self, job: dict, action: Callable[[], str]) -> None:
        try:
            message = action()
            state = "succeeded"
        except (ValueError, RuntimeError, TimeoutError, OSError) as exc:
            message, state = str(exc), "failed"
        except Exception:  # noqa: BLE001 - job boundary must publish a terminal state
            _LOG.exception("Bagholder50 local job failed")
            message, state = "韭菜50任务未能完成", "failed"
        result = {**job, "status": state, "finished_at": _now(), "message": message}
        with self.lock:
            self.job = result
            try:
                self._persist_job(result)
            except OSError:
                _LOG.exception("Bagholder50 could not persist local job status")

    def _run(self, script: str, *args: str, token: str = "", timeout: int = 3600) -> str:
        runner = UPSTREAM / "scripts" / script
        if not runner.is_file() or getattr(sys, "frozen", False):
            raise ValueError("当前安装缺少韭菜50复现工具，请使用 TSP 源码运行版本")
        env = os.environ.copy()
        env.pop("TUSHARE_TOKEN", None)
        if token:
            env["TUSHARE_TOKEN"] = token
        env["PYTHONUTF8"] = "1"
        for key in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
            env[key] = "2"
        try:
            result = subprocess.run(
                [sys.executable, str(runner), *args],
                check=False, capture_output=True, encoding="utf-8", errors="replace",
                env=env, timeout=timeout, cwd=UPSTREAM,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except subprocess.TimeoutExpired as exc:
            raise ValueError("任务运行超时，可分批下载或补齐数据后重试") from exc
        if result.returncode:
            details = (result.stderr or result.stdout).strip().splitlines()
            message = details[-1][:500] if details else "上游程序未返回可用结果"
            if token:
                message = message.replace(token, "[已隐藏]")
            message = message.replace(str(self.root), "韭菜50数据目录")
            raise ValueError(message)
        return result.stdout

    def download(self, start: date, end: date, tables: list[str], force: bool, token: str, sleep_seconds: float) -> dict:
        if start > end:
            raise ValueError("起始日期不能晚于结束日期")
        selected = list(dict.fromkeys(tables)) or list(TABLE_FIELDS)
        if set(selected) - TABLE_FIELDS.keys():
            raise ValueError("未知的 Tushare 数据表")
        token = token.strip() or _server_token()
        if not token:
            raise ValueError("请提供具备所选接口权限的 Tushare Token")

        def action() -> str:
            conflicts = [name for name in selected if self._format(name) in {"csv", "parquet"}
                         and (name in PARTITIONED or self._format(name) == "csv")]
            if conflicts:
                raise ValueError(f"下列表已有整表导入数据，请在下载时取消勾选 {', '.join(conflicts)}")
            args = [
                "--start", f"{start:%Y%m%d}", "--end", f"{end:%Y%m%d}", "--output-dir", str(self._under_root(self.raw)),
                "--tables", ",".join(selected), "--sleep", str(sleep_seconds),
            ]
            if force:
                args.append("--force")
            self._run("fetch_tushare.py", *args, token=token, timeout=86_400)
            return "Tushare 数据下载完成"

        return self._submit("download", action)

    def build(self, end: date, *, external: bool = False) -> dict:
        if end < BASE_DATE:
            raise ValueError("结束日期不能早于 2016-01-04")
        data_root = _external_data_root() if external else self._under_root(self.raw)
        if data_root is None or (external and not data_root.is_dir()):
            raise ValueError("BAGHOLDER50_DATA_ROOT 未指向现有数据目录")
        build_id = uuid4().hex

        def action() -> str:
            if not external:
                missing = [table for table in TABLE_FIELDS if table != "trade_cal" and not self._format(table)]
                if missing:
                    raise ValueError(f"请先补齐输入表 {', '.join(missing)}")
            self._under_root(self.builds).mkdir(parents=True, exist_ok=True)
            with shared_heavy_job_limiter.slot("normal", timeout=600), tempfile.TemporaryDirectory(
                dir=self.builds, prefix=".build-",
            ) as staging:
                output = Path(staging) / "verified"
                self._run(
                    "build_index.py", "--data-root", str(data_root), "--start", "20160104",
                    "--end", f"{end:%Y%m%d}", "--output-dir", str(output), "--research-exports",
                )
                self._run("verify_output.py", "--output-dir", str(output))
                manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
                receipt = {
                    "id": build_id, "created_at": _now(), "start": _iso(manifest["index_start"]),
                    "end": _iso(manifest["index_end"]), "source": "external" if external else "managed",
                }
                atomic_write_text(output / "tsp_build.json", json.dumps(receipt, ensure_ascii=False))
                output.rename(self.builds / build_id)
            return "指数构建及完整性校验完成"

        return self._submit("build", action, build_id)

    def _build_path(self, build_id: str) -> Path:
        if not _BUILD_ID.fullmatch(build_id):
            raise FileNotFoundError(build_id)
        folder = self._under_root(self.builds / build_id)
        if not self._under_root(folder / "tsp_build.json").is_file():
            raise FileNotFoundError(build_id)
        return folder

    def _build_info(self, folder: Path) -> dict:
        return json.loads(self._under_root(folder / "tsp_build.json").read_text(encoding="utf-8"))

    def verify(self, build_id: str) -> dict:
        folder = self._build_path(build_id)

        def action() -> str:
            with shared_heavy_job_limiter.slot("normal", timeout=600):
                self._run("verify_output.py", "--output-dir", str(folder))
            return "归档文件、收益口径和 SHA-256 校验通过"

        return self._submit("verify", action, build_id)

    def artifact(self, build_id: str, name: str) -> Path:
        if name not in ARTIFACTS:
            raise FileNotFoundError(name)
        file = self._under_root(self._build_path(build_id) / name)
        if not file.is_file():
            raise FileNotFoundError(name)
        return file

    def fetch_manifest(self) -> Path:
        file = self._under_root(self.raw / "fetch_manifest.json")
        if not file.is_file():
            raise FileNotFoundError(file.name)
        return file

    def _rows(self, folder: Path, name: str):
        with self._under_root(folder / name).open(encoding="utf-8-sig", newline="") as handle:
            yield from csv.DictReader(handle)

    def details(self, build_id: str) -> dict:
        folder = self._build_path(build_id)
        dates = [_iso(row["signal_date"]) for row in self._rows(folder, "selection.csv") if row["rank"] == "1"]
        return {
            "build": self._build_info(folder), "dates": dates,
            "points": [
                {"date": _iso(row["date"]), "open": float(row["open"]), "close": float(row["close"]),
                 "cum_return": float(row["cumulative_return"]), "drawdown": float(row["drawdown"])}
                for row in self._rows(folder, "index_nav.csv")
            ],
            "daily_returns": [
                {"signal_date": _iso(row["signal_date"]), "entry_date": _iso(row["entry_date"]), "exit_date": _iso(row["exit_date"]),
                 "long_return": float(row["long_return"]), "turnover": _optional_float(row.get("turnover"))}
                for row in self._rows(folder, "daily_returns.csv")
            ],
            "metadata": json.loads(self.artifact(build_id, "metadata.json").read_text(encoding="utf-8")),
            "manifest": json.loads(self.artifact(build_id, "manifest.json").read_text(encoding="utf-8")),
            "files": [name for name in ARTIFACTS if self._under_root(folder / name).is_file()],
        }

    def selection(self, build_id: str, signal_date: date) -> dict:
        folder = self._build_path(build_id)
        name = "selection_factors.csv" if self._under_root(folder / "selection_factors.csv").is_file() else "selection.csv"
        items = [
            {"ts_code": row["ts_code"], "rank": int(row["rank"]), "score": float(row["score"]),
             **{field: _optional_float(row.get(field)) for field in FACTOR_FIELDS}}
            for row in self._rows(folder, name) if _iso(row["signal_date"]) == signal_date.isoformat()
        ]
        if not items:
            raise FileNotFoundError(signal_date)
        return {"signal_date": signal_date, "items": items}

    def scores(self, build_id: str, query: str, offset: int, limit: int) -> dict:
        folder = self._build_path(build_id)
        date_string = self._build_info(folder)["end"]
        key = query.strip().casefold()
        matches = [
            {"ts_code": row["ts_code"], "name": row.get("name") or None, "rank": int(row["rank"]), "score": float(row["score"])}
            for row in self._rows(folder, "scores_latest.csv")
            if key in (row["ts_code"] + " " + (row.get("name") or "")).casefold()
        ]
        return {"signal_date": date_string, "total": len(matches), "items": matches[offset:offset + limit]}


@lru_cache(maxsize=1)
def research_workspace(data_dir: Path) -> BagholderResearch:
    return BagholderResearch(data_dir / "bagholder50")
