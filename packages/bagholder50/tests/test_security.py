from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_no_real_token_literals_in_tracked_source() -> None:
    forbidden_literals = (
        "pro_api(" + '"',
        "pro_api(" + "'",
    )
    token_assignment = re.compile(r"(?:TUSHARE_TOKEN|tushare_token)\s*=\s*['\"]?[A-Za-z0-9_-]{20,}")
    paths = [
        *ROOT.glob("*.md"),
        *ROOT.glob("*.txt"),
        *ROOT.glob("*.toml"),
        *ROOT.glob("docs/*.md"),
        *ROOT.glob("scripts/*.py"),
        *ROOT.glob("src/bagholder50/*.py"),
        *ROOT.glob("config/*.json"),
        *ROOT.glob("skills/**/*.py"),
        *ROOT.glob("skills/**/*.md"),
        *ROOT.glob("skills/**/*.yaml"),
        *ROOT.glob("tests/*.py"),
    ]
    paths = [path for path in paths if path.resolve() != Path(__file__).resolve()]
    for path in paths:
        text = path.read_text(encoding="utf-8")
        assert token_assignment.search(text) is None, f"token-like assignment in {path}"
        for marker in forbidden_literals:
            assert marker not in text, f"secret-like literal in {path}: {marker}"


def test_env_example_is_empty() -> None:
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert ("TUSHARE_" + "TOKEN=") in text
    assert ("TUSHARE_" + "TOKEN=gho_") not in text
    assert ("TUSHARE_" + "TOKEN=ey") not in text
