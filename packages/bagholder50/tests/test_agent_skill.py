from __future__ import annotations

import hashlib
import importlib.util
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "skills" / "toocoldcc-bagholder50" / "scripts" / "fetch_bagholder50.py"


def _load_validator():
    spec = importlib.util.spec_from_file_location("bagholder50_skill_validator", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _rows() -> list[dict]:
    return [
        {
            "ts_code": f"{rank:06d}.SZ",
            "name": f"stock-{rank}",
            "today_return": 0.0,
            "bagholder_rank": rank,
            "bagholder_score": 1 - rank / 100,
        }
        for rank in range(1, 51)
    ]


def _calendar() -> dict:
    contract = {
        "source": "tushare.trade_cal",
        "coverage_start": "2026-07-01",
        "coverage_end": "2026-08-01",
        "open_dates": ["2026-07-17", "2026-07-20", "2026-07-21", "2026-07-22", "2026-07-24"],
    }
    canonical = json.dumps(contract, ensure_ascii=False, separators=(",", ":")).encode()
    return {
        **contract,
        "sha256": hashlib.sha256(canonical).hexdigest(),
        "hash_scope": "canonical_calendar_contract_without_hash_fields",
    }


def _feed(*, avoidance_status: str = "ready") -> dict:
    calendar = _calendar()
    return {
        "schema_version": 1,
        "data_product": "bagholder50_agent_feed",
        "generated_at_utc": "2026-07-20T12:00:00Z",
        "canonical_url": "https://indices-toocoldcc.pages.dev/data/agent/bagholder50.json",
        "index": {
            "index_name_cn": "冷西西韭菜50指数",
            "index_name_en": "Bagholder 50",
            "internal_code": "bagholder50_index",
            "constituent_count": 50,
            "data_end_date": "2026-07-20",
            "summary": {
                "latest_date": "2026-07-20",
                "latest_point": 1020.0,
                "annualized_return": -0.25,
                "recent_returns": {
                    "1d": {"return": 0.01, "start_date": "2026-07-17", "end_date": "2026-07-20"},
                    "5d": {"return": 0.02, "start_date": "2026-07-13", "end_date": "2026-07-20"},
                    "20d": {"return": -0.1, "start_date": "2026-06-22", "end_date": "2026-07-20"},
                },
            },
        },
        "selection_policy": {
            "timezone": "UTC+08:00",
            "market_close": "15:00:00",
            "expected_update_time": "20:00:00",
            "calendar": calendar,
        },
        "views": {
            "holdings_today": {
                "status": "ready",
                "signal_date": "2026-07-17",
                "trade_date": "2026-07-20",
                "items": _rows(),
            },
            "avoid_tomorrow": {
                "status": avoidance_status,
                "signal_date": "2026-07-20",
                "trade_date": "2026-07-21",
                "items": _rows() if avoidance_status == "ready" else [],
            },
        },
        "provenance": {
            "bagholder50": {"sha256": "a" * 64},
            "calendar": {"sha256": calendar["sha256"]},
        },
    }


def _normalize(validator, payload: dict, *, view: str = "holdings_today", **kwargs):
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
    return validator.normalize(payload, validator.DEFAULT_URL, body, view, **kwargs)


def _beijing(hour: int, minute: int = 0, second: int = 0, *, day: int = 20) -> datetime:
    return datetime(
        2026,
        7,
        day,
        hour,
        minute,
        second,
        tzinfo=timezone(timedelta(hours=8)),
    )


def test_auto_view_uses_today_holdings_before_close() -> None:
    validator = _load_validator()
    result = _normalize(validator, _feed(), view="auto", now=_beijing(10))
    assert result["selection"]["source_view"] == "holdings_today"
    assert result["selection"]["trade_date"] == "2026-07-20"
    assert len(result["items"]) == 50


@pytest.mark.parametrize("hour,minute", [(15, 0), (16, 0)])
def test_auto_view_uses_avoidance_at_or_after_close(hour: int, minute: int) -> None:
    validator = _load_validator()
    result = _normalize(validator, _feed(), view="auto", now=_beijing(hour, minute))
    assert result["selection"]["source_view"] == "avoid_tomorrow"
    assert result["selection"]["target_trade_date"] == "2026-07-21"


def test_auto_view_rolls_yesterdays_avoidance_into_today_holdings_before_close() -> None:
    validator = _load_validator()
    payload = _feed()
    payload["views"]["avoid_tomorrow"]["signal_date"] = "2026-07-17"
    payload["views"]["avoid_tomorrow"]["trade_date"] = "2026-07-20"
    result = _normalize(validator, payload, view="auto", now=_beijing(14, 59, 59))
    assert result["selection"]["source_view"] == "avoid_tomorrow"


def test_auto_view_uses_prior_close_list_after_midnight() -> None:
    validator = _load_validator()
    result = _normalize(validator, _feed(), view="auto", now=_beijing(0, 5, day=21))
    assert result["selection"]["source_view"] == "avoid_tomorrow"
    assert result["selection"]["target_trade_date"] == "2026-07-21"
    assert len(result["items"]) == 50


def test_auto_view_is_not_ready_after_midnight_when_prior_close_list_is_pending() -> None:
    validator = _load_validator()
    result = _normalize(
        validator,
        _feed(avoidance_status="pending"),
        view="auto",
        now=_beijing(0, 5, day=21),
    )
    assert result["selection"]["status"] == "not_ready"
    assert result["selection"]["target_trade_date"] == "2026-07-21"
    assert result["items"] == []


def test_auto_view_uses_next_open_date_on_weekend() -> None:
    validator = _load_validator()
    payload = _feed()
    payload["views"]["avoid_tomorrow"]["signal_date"] = "2026-07-17"
    payload["views"]["avoid_tomorrow"]["trade_date"] = "2026-07-20"
    result = _normalize(validator, payload, view="auto", now=_beijing(10, day=18))
    assert result["selection"]["today_is_trading_day"] is False
    assert result["selection"]["target_trade_date"] == "2026-07-20"
    assert result["selection"]["source_view"] == "avoid_tomorrow"


def test_auto_view_does_not_substitute_old_list_after_close() -> None:
    validator = _load_validator()
    result = _normalize(
        validator,
        _feed(avoidance_status="pending"),
        view="auto",
        now=_beijing(16),
    )
    assert result["selection"]["status"] == "not_ready"
    assert result["selection"]["target_trade_date"] == "2026-07-21"
    assert result["items"] == []


def test_explicit_pending_view_has_message_and_no_items() -> None:
    validator = _load_validator()
    result = _normalize(validator, _feed(avoidance_status="pending"), view="avoid_tomorrow")
    assert result["selection"]["status"] == "not_ready"
    assert result["selection"]["source_view"] is None
    assert result["items"] == []
    assert "2026-07-21" in result["selection"]["message"]


def test_validator_rejects_stale_calendar() -> None:
    validator = _load_validator()
    with pytest.raises(validator.CalendarError, match="does not cover"):
        _normalize(validator, _feed(), view="auto", now=_beijing(16, day=2).replace(month=8))


def test_validator_rejects_duplicate_constituents() -> None:
    validator = _load_validator()
    payload = _feed()
    payload["views"]["holdings_today"]["items"][1]["ts_code"] = "000001.SZ"
    with pytest.raises(validator.SchemaError, match="duplicate ts_code"):
        _normalize(validator, payload)


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("ts_code", "1.SZ", "invalid ts_code"),
        ("name", " ", "invalid name"),
        ("today_return", float("nan"), "today_return"),
        ("bagholder_rank", 1.0, "invalid rank"),
        ("bagholder_score", 1.1, "outside"),
    ],
)
def test_validator_rejects_invalid_constituent_fields(
    field: str,
    value: object,
    message: str,
) -> None:
    validator = _load_validator()
    payload = _feed()
    payload["views"]["holdings_today"]["items"][0][field] = value
    with pytest.raises(validator.SchemaError, match=message):
        _normalize(validator, payload)


def test_validator_rejects_scores_out_of_rank_order() -> None:
    validator = _load_validator()
    payload = _feed()
    payload["views"]["holdings_today"]["items"][1]["bagholder_score"] = 1.0
    with pytest.raises(validator.SchemaError, match="not descending"):
        _normalize(validator, payload)


def test_validator_emits_only_the_public_constituent_fields() -> None:
    validator = _load_validator()
    payload = _feed()
    payload["views"]["holdings_today"]["items"][0]["unexpected"] = "not public output"
    result = _normalize(validator, payload)
    assert set(result["items"][0]) == {
        "ts_code",
        "name",
        "today_return",
        "bagholder_rank",
        "bagholder_score",
    }


def test_validator_rejects_pending_status_with_rows() -> None:
    validator = _load_validator()
    payload = _feed(avoidance_status="pending")
    payload["views"]["avoid_tomorrow"]["items"] = _rows()
    with pytest.raises(validator.SchemaError, match="must be empty"):
        _normalize(validator, payload)


def test_validator_rejects_summary_date_mismatch() -> None:
    validator = _load_validator()
    payload = _feed()
    payload["index"]["summary"]["latest_date"] = "2026-07-19"
    with pytest.raises(validator.SchemaError, match="does not match"):
        _normalize(validator, payload)


def test_validator_rejects_unknown_feed_schema() -> None:
    validator = _load_validator()
    payload = _feed()
    payload["schema_version"] = 2
    with pytest.raises(validator.SchemaError, match="unsupported"):
        _normalize(validator, payload)


def test_validator_rejects_calendar_hash_mismatch() -> None:
    validator = _load_validator()
    payload = _feed()
    payload["selection_policy"]["calendar"]["sha256"] = "0" * 64
    with pytest.raises(validator.CalendarError, match="sha256"):
        _normalize(validator, payload)


def test_default_output_is_compact_and_versioned() -> None:
    validator = _load_validator()
    result = _normalize(validator, _feed())
    assert result["schema_version"] == 1
    assert result["tool_version"] == validator.TOOL_VERSION
    assert "feed_metadata" not in result
    assert "views" not in result


def test_verbose_and_all_views_expose_diagnostics_only_when_requested() -> None:
    validator = _load_validator()
    verbose = _normalize(validator, _feed(), verbose=True)
    all_views = _normalize(validator, _feed(), view="all")
    assert "feed_metadata" in verbose
    assert "views" not in verbose
    assert set(all_views["views"]) == {"holdings_today", "avoid_tomorrow"}
    assert all_views["feed_metadata"]["selection_policy"]["calendar"]["open_dates"] is None


class _FakeResponse:
    def __init__(
        self,
        body: bytes,
        *,
        url: str,
        status: int = 200,
        content_type: str = "application/json",
        content_length: str | None = None,
    ) -> None:
        self.body = body
        self.url = url
        self.status = status
        self.headers = {"Content-Type": content_type}
        if content_length is not None:
            self.headers["Content-Length"] = content_length

    def __enter__(self):
        return self

    def __exit__(self, *_args) -> None:
        return None

    def geturl(self) -> str:
        return self.url

    def read(self, size: int = -1) -> bytes:
        return self.body if size < 0 else self.body[:size]


def test_fetch_rejects_noncanonical_url_and_redirect(monkeypatch: pytest.MonkeyPatch) -> None:
    validator = _load_validator()
    with pytest.raises(validator.EndpointPolicyError, match="approved"):
        validator.fetch("http://127.0.0.1/private")
    monkeypatch.setattr(
        validator,
        "open_url",
        lambda *_args, **_kwargs: _FakeResponse(b"{}", url="https://example.test/redirected.json"),
    )
    with pytest.raises(validator.EndpointPolicyError, match="redirected"):
        validator.fetch()


def test_redirect_handler_rejects_before_following() -> None:
    validator = _load_validator()
    handler = validator._RejectRedirects()
    with pytest.raises(validator.EndpointPolicyError, match="not allowed"):
        handler.redirect_request(None, None, 302, "Found", {}, "https://example.test/redirected.json")


def test_fetch_rejects_oversized_response(monkeypatch: pytest.MonkeyPatch) -> None:
    validator = _load_validator()
    monkeypatch.setattr(
        validator,
        "open_url",
        lambda *_args, **_kwargs: _FakeResponse(
            b"{}",
            url=validator.DEFAULT_URL,
            content_length=str(validator.MAX_RESPONSE_BYTES + 1),
        ),
    )
    with pytest.raises(validator.FetchError, match="exceeds"):
        validator.fetch()


def test_fetch_retries_one_transient_network_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    validator = _load_validator()
    attempts = 0

    def fake_urlopen(*_args, **_kwargs):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise validator.URLError("temporary")
        return _FakeResponse(b"{}", url=validator.DEFAULT_URL)

    monkeypatch.setattr(validator, "open_url", fake_urlopen)
    monkeypatch.setattr(validator.time_module, "sleep", lambda _seconds: None)
    body, _ = validator.fetch()
    assert body == b"{}"
    assert attempts == 2


def test_error_payload_has_stable_machine_readable_code() -> None:
    validator = _load_validator()
    payload = validator._error_payload(validator.SchemaError("bad payload"))
    assert payload["error"] == {"code": "SCHEMA_MISMATCH", "message": "bad payload"}


def test_cli_has_one_fixed_source_and_no_test_overrides() -> None:
    text = SCRIPT.read_text(encoding="utf-8")
    assert 'parser.add_argument("--url"' not in text
    assert 'parser.add_argument("--calendar-url"' not in text
    assert 'parser.add_argument("--now"' not in text
    assert "raw.githubusercontent.com/akfamily" not in text
    assert "/data/agent/bagholder50.json" in text
