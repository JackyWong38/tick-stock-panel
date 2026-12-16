import importlib
from pathlib import Path

import yaml


def test_screening_uses_provider_qualified_router_alias(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[1]))
    bootstrap = importlib.import_module("dsa_ai_config")

    path, _ = bootstrap.prepare(tmp_path, 3018)
    deployment, = yaml.safe_load(path.read_text(encoding="utf-8"))["model_list"]

    assert bootstrap.ROUTE_ALIAS == "openai/tsp-shared"
    assert deployment["model_name"] == deployment["litellm_params"]["model"] == bootstrap.ROUTE_ALIAS


def test_screening_default_prefers_snapshot_with_volume_ratio(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[1]))
    bootstrap = importlib.import_module("dsa_ai_config")

    assert bootstrap.screening_defaults({}) == {
        "SNAPSHOT_SOURCE_PRIORITY": "em_datacenter,sina,efinance,akshare_em",
        "LLM_MAX_TOKENS": "6144",
        "LLM_TIMEOUT_SEC": "150",
    }
    assert bootstrap.screening_defaults({"TUSHARE_API_TOKEN": "configured"})[
        "SNAPSHOT_SOURCE_PRIORITY"
    ] == "tushare,em_datacenter,sina,efinance,akshare_em"
    assert bootstrap.screening_defaults({
        "SNAPSHOT_SOURCE_PRIORITY": "efinance,akshare_em",
        "TUSHARE_TOKEN": "configured",
        "LLM_MAX_TOKENS": "4096",
        "LLM_TIMEOUT_SEC": "90",
    }) == {}
