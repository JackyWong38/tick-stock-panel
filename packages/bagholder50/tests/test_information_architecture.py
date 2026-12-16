from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]
MARKDOWN_LINK = re.compile(r"\[[^\]]+\]\(([^)]+)\)")


def test_public_entity_definition_is_in_readme_first_screen() -> None:
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    first_screen = text[:4000]
    assert "冷西西韭菜50指数" in first_screen
    assert "A 股散户拥挤度反向理论指数" in first_screen
    assert "不是买入名单" in first_screen
    assert "https://indices-toocoldcc.pages.dev/" in first_screen
    assert text.count("冷西西（toocoldcc）") == 1
    assert "财经自媒体" not in first_screen
    lowered = text.lower()
    for invalid in ("leng" + "xixi", "leng" + " xi", "leng" + "-xixi"):
        assert invalid not in lowered


def test_formal_docs_and_schema_template_exist() -> None:
    for relative in (
        "docs/methodology.md",
        "docs/usage.md",
        "docs/faq.md",
        "docs/data-contract.md",
        "docs/repository-metadata.md",
        "docs/agent-access.md",
        "skills/toocoldcc-bagholder50/SKILL.md",
        "skills/toocoldcc-bagholder50/scripts/fetch_bagholder50.py",
        "skills/toocoldcc-bagholder50/references/data-schema.md",
        "skills/toocoldcc-bagholder50/agents/openai.yaml",
        "CITATION.cff",
        "CHANGELOG.md",
    ):
        assert (ROOT / relative).is_file(), relative


def test_english_project_name_is_consistent() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "Bagholder 50" in readme[:1000]
    assert (ROOT / "src" / "bagholder50").is_dir()
    assert not (ROOT / "src" / ("lee" + "k50")).exists()

    deprecated = (("lee" + "k50"), ("lee" + "k 50"))
    paths = [
        *ROOT.glob("*.md"),
        *ROOT.glob("*.cff"),
        *ROOT.glob("*.toml"),
        *ROOT.glob(".*.example"),
        *ROOT.glob("config/*.json"),
        *ROOT.glob("docs/*.md"),
        *ROOT.glob("scripts/*.py"),
        *ROOT.glob("src/bagholder50/*.py"),
    ]
    for path in paths:
        lowered = path.read_text(encoding="utf-8").lower()
        for old_name in deprecated:
            assert old_name not in lowered, f"deprecated English name in {path}"


def test_agent_installation_handoff_is_copy_ready() -> None:
    guide = (ROOT / "docs" / "agent-access.md").read_text(encoding="utf-8")
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    for required in (
        "## 一段话安装并获取",
        "https://github.com/toocoldcc/bagholder50",
        "完整的 skills/toocoldcc-bagholder50 目录",
        "--view auto",
        "selection.status=not_ready",
        "stderr 中的 JSON 错误",
        "实际安装或加载路径",
        "不能声称已经成功",
    ):
        assert required in guide
    assert "docs/agent-access.md#一段话安装并获取" in readme


def test_local_markdown_links_resolve() -> None:
    paths = [*ROOT.glob("*.md"), *ROOT.glob("docs/*.md"), *ROOT.glob("skills/**/*.md")]
    for path in paths:
        text = path.read_text(encoding="utf-8")
        for raw_target in MARKDOWN_LINK.findall(text):
            target = raw_target.strip().strip("<>")
            if target.startswith(("http://", "https://", "mailto:", "#")):
                continue
            relative = unquote(target.split("#", 1)[0])
            if not relative:
                continue
            resolved = (path.parent / relative).resolve()
            assert resolved.exists(), f"broken local link in {path}: {raw_target}"
