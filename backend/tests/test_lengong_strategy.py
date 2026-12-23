import json
from datetime import date, timedelta

import polars as pl
import pytest

from app.services.screener import ScreenerService
from app.strategy.engine import StrategyDataContext, StrategyEngine
from app.strategy.lengong_inputs import (
    FACTOR_NAMES,
    LENGONG_UNAVAILABLE_PREFIX,
    PARAMETERS,
    STRATEGY_ID,
    WEIGHTS,
    prepare_lengong_observations,
    source_fingerprint,
    validate_report,
)
from app.strategy.lengong_install import configure_source, strategy_group

DAY = date(2026, 12, 18)


def report(day=DAY, codes=("600583", "601330")):
    final = []
    for rank, code in enumerate(codes, start=1):
        v = .7 - rank * .1
        contributions = {f"c_{'sec' if k == 'sector' else k}": w * v for k, w in WEIGHTS.items()}
        raw = sum(contributions.values())
        final.append({"rank": rank, "code": code, "name": code, "score": round(raw, 6),
                      "score_stored_f64": raw, "close": 10., "factors": {k: v for k in FACTOR_NAMES.values()},
                      "contributions": contributions, "tie": 0., "sw_l1": "测试行业"})
    ds = day.isoformat()
    return {"meta": {"variant": "v1.2", "date": ds, "data_end": ds, "params": PARAMETERS.copy()},
            "score_verify": {"passed": True, "order_match": True, "final_set_match": True,
                             "weights": {f"w_{k}": v for k, v in WEIGHTS.items()},
                             "stored_final_codes": list(codes), "recomputed_final_codes": list(codes)},
            "funnel_counts": {"final": len(final)}, "final_list": final,
            "trade_plan": {"basis_date": ds, "t_plus_1_date": (day + timedelta(days=3)).isoformat(),
                           "plans": [{"code": code} for code in codes]}}


def write_report(source, data, day=DAY):
    source.mkdir(exist_ok=True)
    (source / f"scan_v12_{day:%Y%m%d}.json").write_text(json.dumps(data), encoding="utf-8")


def test_exact_date_and_source_version(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    configure_source(tmp_path, source)
    old = source_fingerprint(tmp_path, DAY)
    write_report(source, report())
    assert source_fingerprint(tmp_path, DAY) != old
    current = pl.DataFrame({"symbol": ["600583.SH", "601330.SH"], "date": [DAY, DAY], "raw_close": [10., 10.]})
    rows, notes = prepare_lengong_observations(tmp_path, current, DAY)
    assert [row["symbol"] for row in rows] == ["600583.SH", "601330.SH"]
    assert rows[0]["lg_score"] == pytest.approx(.78)
    assert rows[0]["raw_close"] == 10
    assert "验算通过" in notes[0]
    rows, notes = prepare_lengong_observations(tmp_path, current, DAY + timedelta(days=3))
    assert rows == [] and notes[0].startswith(LENGONG_UNAVAILABLE_PREFIX)


def test_verified_empty_and_invalid_report_are_distinct(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    configure_source(tmp_path, source)
    write_report(source, report(codes=()))
    rows, notes = prepare_lengong_observations(tmp_path, None, DAY)
    assert rows == [] and not notes[0].startswith(LENGONG_UNAVAILABLE_PREFIX)
    invalid = report()
    invalid["meta"]["params"]["w_sector"] = .5
    write_report(source, invalid)
    rows, notes = prepare_lengong_observations(tmp_path, None, DAY)
    assert rows == [] and notes[0].startswith(LENGONG_UNAVAILABLE_PREFIX)
    invalid = report()
    invalid["final_list"][0]["contributions"]["c_env"] = 0
    with pytest.raises(ValueError):
        validate_report(invalid, DAY)


def test_group_resource_supports_current_engine_and_prepared_observations(tmp_path):
    rows = validate_report(report(), DAY)
    group = strategy_group(rows)
    assert group.name == "冷宫" and group.strategy_ids == [STRATEGY_ID]
    for filename, source in group.files.items():
        (tmp_path / filename).write_text(source, encoding="utf-8")
    engine = StrategyEngine([tmp_path])
    current = pl.DataFrame({"symbol": ["600583.SH", "601330.SH", "600000.SH"], "date": [DAY] * 3,
                            "close": [10., 10., 12.]})
    # Install-time verified fallback is usable before the service reloads.
    context = StrategyDataContext("stock", "1d", DAY, current=current, history=current)
    result = engine.run(STRATEGY_ID, context)
    assert [row["symbol"] for row in result.rows] == ["600583.SH", "601330.SH"]
    assert result.rows[0]["lg_score"] == pytest.approx(.78)
    context.prepared_observations[STRATEGY_ID] = rows[:1]
    result = engine.run(STRATEGY_ID, context)
    assert len(result.rows) == 1
    assert engine.get(STRATEGY_ID).meta["screener_only"] is True


def test_screener_context_reads_current_verified_report(tmp_path, monkeypatch):
    from types import SimpleNamespace

    source = tmp_path / "source"
    source.mkdir()
    configure_source(tmp_path, source)
    write_report(source, report())
    strategy_dir = tmp_path / "strategies"
    strategy_dir.mkdir()
    for name, code in strategy_group().files.items():
        (strategy_dir / name).write_text(code, encoding="utf-8")
    engine = StrategyEngine([strategy_dir])
    current = pl.DataFrame({"symbol": ["600583.SH", "601330.SH"], "date": [DAY, DAY], "close": [10., 10.]})
    repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    screener = ScreenerService(repo)
    monkeypatch.setattr(screener, "_assert_integrity", lambda *_: None)
    monkeypatch.setattr(screener, "_load_enriched_history", lambda *_: current)
    context = screener.build_strategy_context(engine, DAY, [STRATEGY_ID], current=current)
    assert len(context.prepared_observations[STRATEGY_ID]) == 2
    assert [row["symbol"] for row in engine.run(STRATEGY_ID, context).rows] == ["600583.SH", "601330.SH"]
