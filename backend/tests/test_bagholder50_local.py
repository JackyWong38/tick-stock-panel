import json
import runpy
import threading
import time
from datetime import date
from io import BytesIO

import polars as pl
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.custom import _bagholder50_api as api
from app.custom._bagholder50_research import UPSTREAM, BagholderResearch


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.delenv("TUSHARE_TOKEN", raising=False)
    monkeypatch.delenv("BAGHOLDER50_DATA_ROOT", raising=False)
    service = BagholderResearch(tmp_path)
    monkeypatch.setattr(api, "_workspace", lambda: service)
    return service


@pytest.fixture
def client(workspace):
    app = FastAPI()
    app.include_router(api.router)
    return TestClient(app, base_url="http://testserver/api/custom/bagholder50/local/")


def _wait_job(client):
    expires = time.monotonic() + 5
    while time.monotonic() < expires:
        status = client.get("status").json()["job"]
        if status["status"] != "running":
            return status
        time.sleep(0.02)
    raise AssertionError("job did not complete")


def test_table_upload_checks_columns_and_partition_dates(client, workspace):
    required = {"table": "daily_basic", "trade_date": "2026-12-15"}
    invalid = client.post("inputs", data=required, files={"file": ("bad.csv", b"ts_code,trade_date\n")})
    assert invalid.status_code == 422
    assert "turnover_rate" in invalid.json()["detail"]
    body = b"ts_code,trade_date,turnover_rate\n000001.SZ,20261214,0.9\n"
    invalid = client.post("inputs", data=required, files={"file": ("daily.csv", body)})
    assert invalid.status_code == 422
    assert not workspace.raw.joinpath("tables", "daily_basic", "trade_date=20261215", "data.parquet").exists()
    response = client.post("inputs", data=required, files={"file": ("daily.csv", body.replace(b"20261214", b"20261215"))})
    assert response.json() == {"table": "daily_basic", "rows": 1}
    path = workspace.raw / "tables" / "daily_basic" / "trade_date=20261215" / "data.parquet"
    assert pl.read_parquet(path).to_dicts() == [{"ts_code": "000001.SZ", "turnover_rate": 0.9}]
    flat = client.post("inputs", data={"table": "daily_basic"}, files={"file": ("daily.csv", body)})
    assert flat.status_code == 409
    assert client.get("status").json()["tables"][2] == {
        "name": "daily_basic", "format": "partitioned", "partitions": 1,
    }


def test_download_requires_token_and_serializes_mutations(client, workspace, monkeypatch):
    draft = {"start": "2026-12-10", "end": "2026-12-15", "tables": ["top_list"]}
    assert client.post("download", json=draft).status_code == 422
    started, finish = threading.Event(), threading.Event()

    def stub_run(script, *args, token, timeout):
        assert script == "fetch_tushare.py"
        assert token == "demo-tushare-token"
        assert "--force" in args
        started.set()
        assert finish.wait(4)
        workspace.raw.mkdir(parents=True, exist_ok=True)
        (workspace.raw / "fetch_manifest.json").write_text('{"provider":"Tushare Pro"}', encoding="utf-8")

    monkeypatch.setattr(workspace, "_run", stub_run)
    response = client.post("download", json={**draft, "token": "demo-tushare-token", "force": True})
    try:
        assert response.status_code == 202
        assert started.wait(1)
        assert client.post("build", json={"end": "2026-12-15"}).status_code == 409
    finally:
        finish.set()
    assert _wait_job(client)["status"] == "succeeded"
    assert "demo-tushare-token" not in workspace.job_file.read_text(encoding="utf-8")
    assert client.get("fetch-manifest").json() == {"provider": "Tushare Pro"}


def test_missing_build_inputs_and_restart_are_explicit(client, workspace):
    assert client.post("build", json={"end": "2015-12-31"}).status_code == 422
    assert client.post("build", json={"end": "2026-12-16"}).status_code == 202
    failed = _wait_job(client)
    assert failed["status"] == "failed"
    assert "moneyflow" in failed["message"]
    assert client.get("status").json()["builds"] == []
    workspace.job_file.write_text(json.dumps({**failed, "status": "running"}), encoding="utf-8")
    recovered = BagholderResearch(workspace.root).status()["job"]
    assert recovered["status"] == "failed"
    assert "重启" in recovered["message"]


def test_build_is_published_only_after_verification(client, workspace, monkeypatch, tmp_path):
    external = tmp_path / "source"
    external.mkdir()
    monkeypatch.setenv("BAGHOLDER50_DATA_ROOT", str(external))
    verify_passes = False

    def stub_run(script, *args):
        build_dir = type(external)(args[args.index("--output-dir") + 1])
        if script == "verify_output.py":
            if not verify_passes:
                raise ValueError("SHA-256 mismatch")
            return
        assert args[args.index("--data-root") + 1] == str(external)
        assert "--research-exports" in args
        build_dir.mkdir()
        files = {
            "manifest.json": '{"index_start":"2016-01-04","index_end":"2016-01-07"}',
            "metadata.json": "{}",
            "selection.csv": "signal_date,rank,ts_code,score\n20160107,1,000001.SZ,0.99\n",
            "selection_factors.csv": "signal_date,rank,ts_code,score,turn_spike\n20160107,1,000001.SZ,0.99,0.98\n",
            "scores_latest.csv": "signal_date,rank,ts_code,score,name\n20160107,1,000001.SZ,0.99,示例\n",
            "daily_returns.csv": "signal_date,entry_date,exit_date,long_return,turnover\n20160104,20160105,20160106,0.10,\n",
            "index_nav.csv": "date,open,close,cumulative_return,drawdown\n2016-01-07,1000,1100,0.1,0\n",
        }
        for filename, content in files.items():
            (build_dir / filename).write_text(content, encoding="utf-8")

    monkeypatch.setattr(workspace, "_run", stub_run)
    request = {"end": "2016-01-07", "source": "external"}
    assert client.post("build", json=request).status_code == 202
    assert _wait_job(client)["status"] == "failed"
    assert client.get("status").json()["builds"] == []
    verify_passes = True
    assert client.post("build", json=request).status_code == 202
    complete = _wait_job(client)
    assert complete["status"] == "succeeded"
    build_id = complete["build_id"]
    details = client.get(f"builds/{build_id}").json()
    assert details["build"]["start"] == "2016-01-04"
    assert details["dates"] == ["2016-01-07"]
    assert details["points"][0]["cum_return"] == 0.1
    assert details["daily_returns"][0]["turnover"] is None
    selection = client.get(f"builds/{build_id}/selection?date=2016-01-07").json()
    assert selection["items"][0]["turn_spike"] == 0.98
    assert client.get(f"builds/{build_id}/scores?query=000001").json()["items"][0]["name"] == "示例"
    assert client.get(f"builds/{build_id}/files/tsp_build.json").status_code == 404
    assert client.get(f"builds/{build_id}/files/selection.csv").status_code == 200
    assert client.post(f"builds/{build_id}/verify").status_code == 202
    assert _wait_job(client)["status"] == "succeeded"


def test_uploaded_filename_cannot_select_destination(workspace, tmp_path):
    with pytest.raises(ValueError, match="未知"):
        workspace.import_table("../daily", "../../input.csv", BytesIO(b"test"), date(2026, 12, 16))
    assert not (tmp_path / "input.csv").exists()


def test_real_reproduction_uses_pinned_upstream(client, workspace, tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(UPSTREAM / "src"))
    fixture = runpy.run_path(str(UPSTREAM / "tests" / "test_model.py"))["_write_inputs"]
    external = tmp_path / "upstream-data"
    external.mkdir()
    fixture(external, "20160630")
    monkeypatch.setenv("BAGHOLDER50_DATA_ROOT", str(external))
    assert client.post("build", json={"end": "2016-06-30", "source": "external"}).status_code == 202
    expires = time.monotonic() + 60
    while time.monotonic() < expires:
        status = client.get("status").json()["job"]
        if status["status"] != "running":
            break
        time.sleep(0.1)
    assert status["status"] == "succeeded", status["message"]
    build = status["build_id"]
    result = client.get(f"builds/{build}").json()
    assert result["points"][0]["date"] == "2016-01-04"
    assert result["points"][0]["close"] == 1000
    assert result["daily_returns"][0]["signal_date"] == "2016-01-04"
    assert result["daily_returns"][0]["entry_date"] == "2016-01-05"
    assert result["daily_returns"][0]["exit_date"] == "2016-01-06"
    assert result["manifest"]["files"]["scores_latest.csv"]["sha256"]
    latest = result["dates"][-1]
    selection = client.get(f"builds/{build}/selection", params={"date": latest}).json()
    scores = client.get(f"builds/{build}/scores").json()
    assert len(selection["items"]) == 50
    assert scores["signal_date"] == latest
    assert scores["total"] == 60
    assert [row["ts_code"] for row in selection["items"]] == [row["ts_code"] for row in scores["items"][:50]]
