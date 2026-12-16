from __future__ import annotations

import json
from io import BytesIO
from pathlib import Path
from urllib.request import Request

import pandas as pd
import pytest

import scripts.fetch_tushare as fetcher
from bagholder50.data import DataStore


class _FakePro:
    def __init__(self) -> None:
        self.daily_calls = 0

    def query(self, api_name: str, **_: object) -> pd.DataFrame:
        assert api_name == "daily"
        self.daily_calls += 1
        raise AssertionError("an existing partition must not be fetched again")


class _FakeResponse(BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def test_rest_client_posts_to_fixed_https_endpoint_and_normalizes_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: list[tuple[Request, dict]] = []

    class FakeOpener:
        def open(self, request: Request, timeout: float):
            assert timeout == 30
            body = json.loads(request.data)
            captured.append((request, body))
            return _FakeResponse(json.dumps({
                "code": 0,
                "data": {"fields": ["ts_code", "open"], "items": [["000001.SZ", 10.2]]},
            }).encode())

    client = fetcher.TushareRestClient("private-token")
    client._opener = FakeOpener()
    frame = client.query("daily", fields="ts_code,open", trade_date="20260105")

    request, body = captured[0]
    assert request.full_url == "https://api.tushare.pro"
    assert request.method == "POST"
    assert request.headers["Content-type"] == "application/json"
    assert body == {
        "api_name": "daily",
        "token": "private-token",
        "params": {"trade_date": "20260105"},
        "fields": "ts_code,open",
    }
    assert frame.to_dict("records") == [{"ts_code": "000001.SZ", "open": 10.2}]


def test_rest_client_hides_token_from_api_errors() -> None:
    class FakeOpener:
        def open(self, *_args, **_kwargs):
            return _FakeResponse(json.dumps({"code": 2002, "msg": "permission error"}).encode())

    client = fetcher.TushareRestClient("private-token")
    client._opener = FakeOpener()
    with pytest.raises(fetcher.TushareApiError, match="code 2002") as error:
        client.query("moneyflow", fields="ts_code")
    assert "private-token" not in str(error.value)


def test_existing_partition_is_skipped_before_api_call(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = fetcher._partition_target(tmp_path, "daily", "20260105")
    target.parent.mkdir(parents=True)
    pd.DataFrame({"ts_code": ["000001.SZ"], "open": [10.0]}).to_parquet(target, index=False)
    pro = _FakePro()
    monkeypatch.setattr(fetcher, "TushareRestClient", lambda _: pro)
    monkeypatch.setattr(fetcher, "_token", lambda: "test-token")
    monkeypatch.setattr(fetcher, "_trade_dates", lambda *_: ["20260105"])

    fetcher.fetch("20260105", "20260105", tmp_path, {"daily"}, 0.0, False)

    assert pro.daily_calls == 0


def test_nonempty_partition_response_requires_all_fields(tmp_path: Path) -> None:
    frame = pd.DataFrame({"ts_code": ["000001.SZ"], "trade_date": ["20260105"]})

    with pytest.raises(RuntimeError, match="missing required fields"):
        fetcher._write_partition(
            tmp_path,
            "daily",
            "20260105",
            frame,
            fetcher.REQUIRED_TABLES["daily"][1],
        )


def test_empty_partition_distinguishes_missing_data_from_no_toplist_hits(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="daily returned no rows"):
        fetcher._write_partition(tmp_path, "daily", "20260105", pd.DataFrame(), fetcher.REQUIRED_TABLES["daily"][1])
    assert not fetcher._partition_target(tmp_path, "daily", "20260105").exists()
    fetcher._write_partition(tmp_path, "top_list", "20260105", pd.DataFrame(), fetcher.REQUIRED_TABLES["top_list"][1])
    top_list = pd.read_parquet(fetcher._partition_target(tmp_path, "top_list", "20260105"))
    assert list(top_list.columns) == ["ts_code"]
    assert top_list.empty
    frame = pd.DataFrame({"ts_code": ["000001.SZ"], "trade_date": ["20260106"]})
    fetcher._write_partition(tmp_path, "top_list", "20260106", frame, fetcher.REQUIRED_TABLES["top_list"][1])
    actual = DataStore(tmp_path).read_table("top_list", ["ts_code", "trade_date"])
    assert actual.to_dict("records") == [{"ts_code": "000001.SZ", "trade_date": "20260106"}]


def test_partition_write_preserves_old_file_on_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    columns = fetcher.REQUIRED_TABLES["daily"][1]
    frame = pd.DataFrame({
        column: (["000001.SZ"] if column == "ts_code" else ["20260105"] if column == "trade_date" else [10.0])
        for column in columns
    })
    target = fetcher._partition_target(tmp_path, "daily", "20260105")
    target.parent.mkdir(parents=True)
    target.write_bytes(b"previous complete partition")

    def fail_write(*_args, **_kwargs):
        raise OSError("simulated disk failure")

    monkeypatch.setattr(pd.DataFrame, "to_parquet", fail_write)
    with pytest.raises(OSError, match="simulated"):
        fetcher._write_partition(tmp_path, "daily", "20260105", frame, columns)
    assert target.read_bytes() == b"previous complete partition"
    assert list(target.parent.glob(f".{target.name}.*")) == []
