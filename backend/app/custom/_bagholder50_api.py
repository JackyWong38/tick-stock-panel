"""Same-origin interface for the local Bagholder 50 workspace."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import date
from typing import Annotated, Literal

import polars as pl
import pyarrow as pa
from fastapi import APIRouter, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, SecretStr

from app.config import settings
from app.custom._bagholder50_research import ResearchBusyError, research_workspace

router = APIRouter(prefix="/api/custom/bagholder50/local")


class DownloadRequest(BaseModel):
    start: date
    end: date
    tables: list[str] = Field(default_factory=list, max_length=9)
    token: SecretStr | None = None
    force: bool = False
    sleep_seconds: float = Field(default=0.2, ge=0, le=60)


class BuildRequest(BaseModel):
    end: date
    source: Literal["managed", "external"] = "managed"


def _workspace():
    return research_workspace(settings.data_dir)


@contextmanager
def _translate_errors():
    try:
        yield
    except FileNotFoundError as exc:
        raise HTTPException(404, detail="指定的归档、交易日或文件不可用") from exc
    except ResearchBusyError as exc:
        raise HTTPException(409, detail=str(exc)) from exc
    except (pl.exceptions.PolarsError, pa.ArrowException, UnicodeError) as exc:
        raise HTTPException(422, detail="文件内容与 CSV 或 Parquet 数据契约不符") from exc
    except ValueError as exc:
        raise HTTPException(422, detail=str(exc)) from exc


@router.get("/status")
def status() -> dict:
    with _translate_errors():
        return _workspace().status()


@router.post("/inputs")
def import_table(
    table: Annotated[str, Form(max_length=32)],
    file: Annotated[UploadFile, File()],
    trade_date: Annotated[date | None, Form()] = None,
) -> dict:
    with _translate_errors():
        return _workspace().import_table(table, file.filename or "", file.file, trade_date)


@router.post("/download", status_code=202)
def download(body: DownloadRequest) -> dict:
    with _translate_errors():
        return _workspace().download(
            body.start, body.end, body.tables, body.force, body.token.get_secret_value() if body.token else "",
            body.sleep_seconds,
        )


@router.post("/build", status_code=202)
def build(body: BuildRequest) -> dict:
    with _translate_errors():
        return _workspace().build(body.end, external=body.source == "external")


@router.get("/fetch-manifest")
def fetch_manifest() -> FileResponse:
    with _translate_errors():
        return FileResponse(_workspace().fetch_manifest(), filename="fetch_manifest.json")


@router.post("/builds/{build_id}/verify", status_code=202)
def verify(build_id: str) -> dict:
    with _translate_errors():
        return _workspace().verify(build_id)


@router.get("/builds/{build_id}")
def details(build_id: str) -> dict:
    with _translate_errors():
        return _workspace().details(build_id)


@router.get("/builds/{build_id}/selection")
def selection(build_id: str, date: date) -> dict:
    with _translate_errors():
        return _workspace().selection(build_id, date)


@router.get("/builds/{build_id}/scores")
def scores(
    build_id: str, query: str = Query("", max_length=80),
    offset: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=200),
) -> dict:
    with _translate_errors():
        return _workspace().scores(build_id, query, offset, limit)


@router.get("/builds/{build_id}/files/{name}")
def artifact(build_id: str, name: str) -> FileResponse:
    with _translate_errors():
        return FileResponse(_workspace().artifact(build_id, name), filename=name)
