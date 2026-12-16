"""Launch DSA with Panel's shared model and local data-source defaults."""

from __future__ import annotations

import argparse
import os
import runpy
import secrets
import sys
import tempfile
from collections.abc import Mapping
from functools import wraps
from pathlib import Path

import yaml

from dsa_free_search import configure_search_environment, install_search_api, search_base

TOKEN_FILENAME = ".tsp-ai-bridge-token"
CONFIG_FILENAME = ".tsp-litellm-config.yaml"
# DSA qualifies the screening model by provider before its exact router lookup.
ROUTE_ALIAS = "openai/tsp-shared"
SCREENING_SOURCE_KEY = "SNAPSHOT_SOURCE_PRIORITY"


def screening_defaults(env: Mapping[str, str]) -> dict[str, str]:
    # The direct Datacenter feed includes volume ratio, which Sina's feed lacks.
    sources = "em_datacenter,sina,efinance,akshare_em"
    if any(env.get(key, "").strip() for key in ("TUSHARE_TOKEN", "TUSHARE_API_TOKEN")):
        sources = f"tushare,{sources}"
    defaults = {
        SCREENING_SOURCE_KEY: sources,
        # A full candidate ranking can exceed the upstream 2,048-token default.
        "LLM_MAX_TOKENS": "6144",
        "LLM_TIMEOUT_SEC": "150",
    }
    return {key: value for key, value in defaults.items() if not env.get(key)}


def _read_or_create_token(path: Path) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("x", encoding="ascii", newline="\n") as token_file:
            token = secrets.token_urlsafe(48)
            token_file.write(token + "\n")
            token_file.flush()
            os.fsync(token_file.fileno())
            return token
    except FileExistsError:
        token = path.read_text(encoding="ascii").strip()
        if len(token) != 64 or not token.isascii() or any(character.isspace() for character in token):
            raise ValueError(f"The existing bridge token is invalid: {path}")
        return token


def _write_config(path: Path, config: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    serialized = yaml.safe_dump(config, allow_unicode=True, sort_keys=False)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f"{path.name}.", suffix=".tmp", dir=path.parent
    )
    temporary_path = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as config_file:
            config_file.write(serialized)
            config_file.flush()
            os.fsync(config_file.fileno())
        os.replace(temporary_path, path)
    finally:
        temporary_path.unlink(missing_ok=True)


def prepare(checkout: Path, backend_port: int) -> tuple[Path, str]:
    data_directory = checkout / "data"
    token_path = checkout / TOKEN_FILENAME
    config_path = data_directory / CONFIG_FILENAME
    token = _read_or_create_token(token_path)
    base_url = (
        f"http://127.0.0.1:{backend_port}/api/custom/"
        "daily-stock-analysis/v1"
    )
    config = {
        "model_list": [
            {
                "model_name": ROUTE_ALIAS,
                "litellm_params": {
                    "model": ROUTE_ALIAS,
                    "api_base": base_url,
                    "api_key": "os.environ/TSP_AI_BRIDGE_TOKEN",
                    "timeout": 180,
                },
                "model_info": {"supports_function_calling": True, "supports_response_schema": True},
            }
        ],
        "litellm_settings": {"drop_params": True},
    }
    _write_config(config_path, config)
    return config_path, token


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--checkout", required=True, type=Path)
    parser.add_argument("--backend-port", required=True, type=int)
    parser.add_argument("--web-port", required=True, type=int)
    arguments = parser.parse_args()

    if not all(1 <= port <= 65535 for port in (arguments.backend_port, arguments.web_port)):
        parser.error("ports must be between 1 and 65535")

    checkout = arguments.checkout.resolve()
    config_path, token = prepare(checkout, arguments.backend_port)
    overrides = {
        "TSP_AI_BRIDGE_TOKEN": token,
        "LITELLM_CONFIG": str(config_path),
        "LITELLM_MODEL": ROUTE_ALIAS,
        "LITELLM_FALLBACK_MODELS": "",
        "AGENT_LITELLM_MODEL": ROUTE_ALIAS,
        "AGENT_BACKEND": "litellm",
        "AGENT_GENERATION_BACKEND": "auto",
        "VISION_MODEL": "",
        "OPENAI_VISION_MODEL": "",
    }
    os.environ.update(overrides)

    sys.path.insert(0, str(checkout))
    from src import config  # The original DSA checkout is installed alongside Panel.
    from src.services.screening.config import resolve_screening_env

    setup_env = config.setup_env
    applied_screening_defaults: dict[str, str] = {}

    @wraps(setup_env)
    def setup_shared_env(override: bool = False):
        nonlocal applied_screening_defaults
        if os.environ.get("SEARXNG_BASE_URLS") == search_base(arguments.web_port):
            os.environ.pop("SEARXNG_BASE_URLS", None)
        for key, value in applied_screening_defaults.items():
            if os.environ.get(key) == value:
                os.environ.pop(key)
        result = setup_env(override=override)
        # DSA reloads .env after its settings page saves unrelated settings.
        os.environ.update(overrides)
        applied_screening_defaults = screening_defaults(resolve_screening_env())
        os.environ.update(applied_screening_defaults)
        configure_search_environment(arguments.web_port)
        return result

    config.setup_env = setup_shared_env
    setup_shared_env()
    from api.app import app

    install_search_api(app)
    entrypoint = checkout / "main.py"
    sys.argv = [str(entrypoint), "--serve-only", "--host", "127.0.0.1", "--port", str(arguments.web_port)]
    runpy.run_path(str(entrypoint), run_name="__main__")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
