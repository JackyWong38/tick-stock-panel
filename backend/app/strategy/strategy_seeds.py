"""首次初始化时将原内置策略补入用户策略库。"""
from __future__ import annotations

import logging
from pathlib import Path

from app.services.fs_utils import atomic_write_text

logger = logging.getLogger(__name__)

SEEDS_DIR = Path(__file__).resolve().parent / "seeds"


def _existing_strategy_ids(strategies_dir: Path) -> set[str]:
    from app.strategy.ai_generator import AIStrategyGenerator

    ids: set[str] = set()
    for source in ("custom", "ai", "composite"):
        for path in (strategies_dir / source).glob("*.py"):
            if path.name.startswith("_"):
                continue
            try:
                meta = AIStrategyGenerator._extract_meta(path.read_text(encoding="utf-8-sig"))
            except (ValueError, SyntaxError):
                ids.add(path.stem)
            else:
                ids.add(str(meta.get("id", path.stem)))
    return ids


def seed_missing_builtins(data_dir: Path) -> int:
    """把缺失的原内置策略一次性写入 data/strategies/custom。

    旧版跳过初始化的标记允许补种。完成标记保留用户之后的删除操作。
    """
    strategies_dir = data_dir / "strategies"
    custom_dir = strategies_dir / "custom"
    custom_dir.mkdir(parents=True, exist_ok=True)
    marker = custom_dir / ".seeded_v1"
    if marker.exists() and marker.read_text(encoding="utf-8").strip() != "skipped: fresh install":
        return 0

    from app.strategy.ai_generator import AIStrategyGenerator

    existing_ids = _existing_strategy_ids(strategies_dir)
    written = 0
    for seed in sorted(SEEDS_DIR.glob("*.py")):
        # 跳过 _ 前缀 (包的 __init__.py 等): 引擎把 _*.py 当依赖文件, 不是策略
        if seed.name.startswith("_"):
            continue
        target = custom_dir / seed.name
        if seed.stem in existing_ids or target.exists():
            continue
        code = seed.read_text(encoding="utf-8")
        try:
            AIStrategyGenerator._validate_safety(code)
        except (ValueError, SyntaxError) as e:
            logger.warning("strategy seed %s skipped (validation): %s", seed.name, e)
            continue
        atomic_write_text(target, code)
        written += 1
    atomic_write_text(marker, f"seeded: {written}\n")
    if written:
        logger.info("strategy seeds: wrote %d builtin strategies to custom", written)
    return written
