"""Offline tests for date-safe multi-platform heat-list consensus."""
from datetime import date, datetime, timedelta

import httpx

from app.market_time import CN_TZ
from app.services import market_recap_long_hot as hot

AS_OF = date(2026, 12, 8)
NOW = datetime(2026, 12, 8, 20, 0, tzinfo=CN_TZ)


class FakeRepo:
    def __init__(self, changes=None):
        self.changes = changes or {}

    def get_name_map(self, symbols):
        return {symbol: "北交所样例" for symbol in symbols if symbol.endswith(".BJ")}

    def execute_all(self, sql, params=None):
        symbols, target = params[:-1], params[-1]
        rows = []
        for symbol in symbols:
            close_pair = self.changes.get(symbol)
            if not close_pair:
                continue
            latest, previous = close_pair
            rows.extend([
                (symbol, target, latest, 1),
                (symbol, target - timedelta(days=1), previous, 2),
            ])
        return rows


def _eastmoney_response(items):
    return httpx.Response(
        200,
        json={"data": items},
        request=httpx.Request("POST", "https://emappdata.eastmoney.com/stockrank/getAllCurrentList"),
    )


def test_same_day_sources_merge_platform_duplicates_and_local_change(monkeypatch):
    fuyao_calls = []

    def fuyao_data(path, params):
        fuyao_calls.append((path, params))
        assert path == hot._FUYAO_CURRENT_PATH
        assert params == {"period": "day", "limit": 30}
        stamp = int(NOW.timestamp() * 1000)
        return {"timestamp": stamp, "item": [
            {"thscode": "000001.SZ", "name": "平安银行", "rank": 5},
            {"ticker": "000001", "name": "平安银行", "rank": 2},
            {"thscode": "600000.SH", "name": "浦发银行", "rank": 1},
            {"thscode": "830001.BJ", "name": "北交所样例", "rank": 5},
            {"thscode": "not-a-code", "name": "无效代码", "rank": 1},
        ]}

    monkeypatch.setattr(hot, "cn_now", lambda: NOW)
    monkeypatch.setattr(hot, "_fuyao_client_data", fuyao_data)
    monkeypatch.setattr(hot.httpx, "post", lambda *_args, **_kwargs: _eastmoney_response([
        {"sc": "SZ000001", "rk": "4"},
        {"sc": "SH600000", "rk": "1"},
        {"sc": "SH600000", "rk": "7"},
        {"sc": "BJ830001", "rk": "3"},
        {"sc": "SZ000002", "rk": "1"},
        {"sc": "SZ000003", "rk": "31"},  # Eastmoney contributes only its Top 30.
    ]))
    repo = FakeRepo({"000001.SZ": (11.0, 10.0), "600000.SH": (20.0, 19.0)})

    section = hot.build_hot_section(repo, AS_OF)

    assert len(fuyao_calls) == 1
    assert section["title"] == "多平台热股共识"
    assert "2/2" in section["paragraphs"][0]
    assert len(section["rows"]) == 4
    assert section["rows"][0] == ["浦发银行（600000.SH）", "同花顺、东方财富", "2", "1", "1", "+5.26%"]
    assert section["rows"][1] == ["平安银行（000001.SZ）", "同花顺、东方财富", "2", "2", "4", "+10.00%"]
    assert section["rows"][2][0:5] == ["北交所样例（830001.BJ）", "同花顺、东方财富", "2", "5", "3"]
    assert section["rows"][3][0:5] == ["000002.SZ（000002.SZ）", "东方财富", "1", "—", "1"]
    assert "接口未返回榜单日期" in section["note"]
    assert "北京时间" in section["note"]
    assert NOW.isoformat(timespec="seconds") in section["note"]


def test_historical_report_uses_exact_fuyao_date_and_never_current_eastmoney(monkeypatch):
    historical = AS_OF - timedelta(days=1)

    def fuyao_data(path, params):
        assert path == hot._FUYAO_HISTORY_PATH
        assert params == {"date": historical.isoformat()}
        return {"date": historical.isoformat(), "item": [
            {"ticker": "600000", "name": "浦发银行", "rank": 3},
        ]}

    monkeypatch.setattr(hot, "cn_now", lambda: NOW)
    monkeypatch.setattr(hot, "_fuyao_client_data", fuyao_data)
    monkeypatch.setattr(
        hot.httpx, "post", lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("must not query current Eastmoney"))
    )

    section = hot.build_hot_section(FakeRepo(), historical)

    assert "1/2" in section["paragraphs"][0]
    assert section["rows"] == [["浦发银行（600000.SH）", "同花顺", "1", "3", "—", "—"]]
    assert "历史日期未借用新榜单" in section["note"]


def test_mismatched_history_date_and_snapshot_timestamp_are_rejected(monkeypatch):
    def fuyao_data(path, params):
        if path == hot._FUYAO_CURRENT_PATH:
            stale_stamp = int((NOW - timedelta(days=1)).timestamp() * 1000)
            return {"timestamp": stale_stamp, "item": [{"ticker": "600000", "rank": 1}]}
        assert path == hot._FUYAO_HISTORY_PATH
        return {"date": "2026-12-07", "item": [{"ticker": "600000", "rank": 1}]}

    monkeypatch.setattr(hot, "cn_now", lambda: NOW)
    monkeypatch.setattr(hot, "_fuyao_client_data", fuyao_data)
    monkeypatch.setattr(hot.httpx, "post", lambda *_args, **_kwargs: _eastmoney_response([]))

    section = hot.build_hot_section(FakeRepo(), AS_OF)

    assert "0/2" in section["paragraphs"][0]  # Empty lists do not count as effective platforms.
    assert section["rows"] == []
    assert "单平台候选" not in section["paragraphs"][1]
    assert "同花顺当前快照时间戳或历史榜单日期均无法匹配目标日" in section["note"]


def test_failed_sources_return_empty_section_without_fabricating_old_ranks(monkeypatch):
    historical = AS_OF - timedelta(days=2)
    monkeypatch.setattr(hot, "cn_now", lambda: NOW)
    monkeypatch.setattr(hot, "_fuyao_client_data", lambda *_args: None)
    monkeypatch.setattr(hot.httpx, "post", lambda *_args, **_kwargs: _eastmoney_response([]))

    section = hot.build_hot_section(FakeRepo(), historical)

    assert "0/2" in section["paragraphs"][0]
    assert section["rows"] == []
    assert "当前榜单，本次历史日期未借用新榜单" in section["note"]


def test_matching_historical_archive_retains_a_two_source_table_without_stale_ai(monkeypatch):
    monkeypatch.setattr(hot, "cn_now", lambda: NOW + timedelta(days=1))
    monkeypatch.setattr(hot, "_fetch_fuyao_history", lambda _day: None)
    previous = {
        "title": "多平台热股共识",
        "platform_count": 2,
        "rows": [["浦发银行（600000.SH）", "同花顺、东方财富", "2", "1", "2", "+1.50%"]],
        "paragraphs": ["历史榜覆盖", "并榜口径", "旧 AI 解读"],
        "note": "两平台同日归档",
    }
    archived = {"as_of": AS_OF.isoformat(), "sections": [previous]}

    result = hot.build_hot_section(FakeRepo(), AS_OF, archived)

    assert result["rows"] == previous["rows"]
    assert result["paragraphs"] == ["历史榜覆盖", "并榜口径"]
    assert len(previous["paragraphs"]) == 3
    assert hot.build_hot_section(FakeRepo(), AS_OF - timedelta(days=1), archived)["rows"] == []


def test_undated_current_response_is_rejected_if_it_returns_after_midnight(monkeypatch):
    times = iter([NOW, NOW + timedelta(days=1)])
    monkeypatch.setattr(hot, "cn_now", lambda: next(times))
    monkeypatch.setattr(hot, "_fetch_fuyao_current", lambda _day: None)
    monkeypatch.setattr(hot, "_fetch_fuyao_history", lambda _day: None)
    monkeypatch.setattr(hot, "_fetch_eastmoney_current", lambda: [{"symbol": "600000.SH", "rank": 1}])

    result = hot.build_hot_section(FakeRepo(), AS_OF)

    assert result["platform_count"] == 0
    assert "跨日" in result["note"]


def test_symbol_normalizer_handles_exchange_forms_and_rejects_invalid_codes():
    assert hot._normalise_symbol("600000") == "600000.SH"
    assert hot._normalise_symbol("SZ000001") == "000001.SZ"
    assert hot._normalise_symbol("830001.BJ") == "830001.BJ"
    assert hot._normalise_symbol("920001") == "920001.BJ"
    assert hot._normalise_symbol("BJ000001.SH") is None
    assert hot._normalise_symbol("HKG0005") is None
