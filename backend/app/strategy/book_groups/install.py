"""Import the three strategy groups through the panel's versioned resource API."""
from __future__ import annotations

import argparse
import io
import json
import re
from dataclasses import dataclass
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from app.strategy.book_tactics.install import POOL_PATH, RESOURCE_PATH, LocalTspClient


@dataclass(frozen=True)
class Group:
    name: str
    files: dict[str, str]

    @property
    def strategy_ids(self) -> list[str]:
        return [name[:-3] for name in self.files if not name.startswith("_")]


def groups() -> tuple[Group, ...]:
    from . import price_action, sentiment, wyckoff

    return tuple(Group(module.GROUP_NAME, module.resources()) for module in (wyckoff, price_action, sentiment))


def build_pack(selected: tuple[Group, ...]) -> bytes:
    buffer = io.BytesIO()
    seen: set[str] = set()
    group_names: set[str] = set()
    with ZipFile(buffer, "w", ZIP_DEFLATED) as pack:
        for group in selected:
            if group.name.casefold() in group_names or not group.strategy_ids:
                raise ValueError(f"策略组名称重复或为空：{group.name}")
            group_names.add(group.name.casefold())
            for name, source in sorted(group.files.items()):
                if not re.fullmatch(r"_?[a-z][a-z0-9_]*\.py", name) or name in seen:
                    raise ValueError(f"无效或重复的策略资源：{name}")
                seen.add(name)
                pack.writestr(f"strategies/custom/{name}", source)
    return buffer.getvalue()


def _find_group(state: dict, name: str) -> dict | None:
    return next((item for item in state["groups"] if item["name"].casefold() == name.casefold()), None)


def _inspect(client: LocalTspClient, pack: bytes, selected: tuple[Group, ...]) -> dict:
    result = client.call(f"{RESOURCE_PATH}/inspect", pack=pack)
    entries = result["entries"]
    expected = {sid for group in selected for sid in group.strategy_ids}
    actual = {entry["id"] for entry in entries if entry["kind"] == "strategy"}
    reasons = [
        f"{entry['id']}：{reason}"
        for entry in entries
        for reason in entry.get("issues", [])
    ]
    reasons.extend(f"{entry['id']} 已有不同版本" for entry in entries if entry["action"] == "conflict")
    if expected != actual:
        reasons.append("策略包声明和预检结果不一致：" + "、".join(sorted(expected ^ actual)))
    if not result.get("revision"):
        reasons.append("预检未返回资源校验版本")
    if reasons:
        raise ValueError("资源预检失败\n" + "\n".join(reasons))
    return result


def _assign_groups(client: LocalTspClient, selected: tuple[Group, ...], drafts: set[str]) -> list[dict]:
    state = client.call(POOL_PATH)
    reports = []
    pool_candidates: dict[str, str] = {}
    for spec in selected:
        group = _find_group(state, spec.name)
        if group is None:
            try:
                created = client.call(f"{POOL_PATH}/groups", payload={"name": spec.name})
                state, group = created, created["group"]
            except RuntimeError:
                state = client.call(POOL_PATH)
                group = _find_group(state, spec.name)
                if group is None:
                    raise
        active, preserved, research = [], [], []
        for sid in spec.strategy_ids:
            if sid in drafts:
                research.append(sid)
                continue
            record = state["meta"].get(sid, {})
            current = record.get("group")
            if record.get("archived") or current not in (None, group["id"]):
                preserved.append(sid)
                continue
            if current is None:
                state = client.call(f"{POOL_PATH}/strategies/{sid}/group", payload={"group": group["id"]})
            active.append(sid)
        pool_candidates.update(dict.fromkeys(active, group["id"]))
        reports.append({
            "name": group["name"], "id": group["id"], "ids": active,
            "research": research, "preserved": preserved,
        })

    # The strategy page displays group tabs from its scanning pool. This does not bind paper accounts.
    for attempt in range(3):
        state = client.call(POOL_PATH)
        add = [
            sid for sid, group_id in pool_candidates.items() if sid not in state["pool"]
            and not state["meta"].get(sid, {}).get("archived")
            and state["meta"].get(sid, {}).get("group") == group_id
        ]
        if not add:
            break
        try:
            client.call(f"{POOL_PATH}/entries", method="PUT", payload={
                "pool": [*state["pool"], *add], "expected_revision": state["revision"],
            })
            break
        except RuntimeError as exc:
            if "策略池已在其他窗口更新" not in str(exc) or attempt == 2:
                raise
    return reports


def import_groups(client: LocalTspClient, selected: tuple[Group, ...], *, apply: bool) -> dict:
    pack = build_pack(selected)
    preview = _inspect(client, pack, selected)
    if not apply:
        return {
            "groups": [{"name": group.name, "ids": group.strategy_ids} for group in selected],
            "entries": len(preview["entries"]),
            "revision": preview["revision"],
        }
    imported = client.call(f"{RESOURCE_PATH}/apply", payload={
        "selected": json.dumps([f"strategy:{sid}" for group in selected for sid in group.strategy_ids]),
        "revision": preview["revision"],
    }, pack=pack)
    reports = _assign_groups(client, selected, set(imported.get("drafts", [])))
    return {"groups": reports, "imported_files": imported["imported"], "reused_files": imported["reused"]}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:3018")
    parser.add_argument("--install", action="store_true", help="Import, group and add to the strategy-page pool")
    parser.add_argument("--output", type=Path, help="Write an importable ZIP without calling the panel")
    options = parser.parse_args()
    selected = groups()
    if options.output:
        options.output.write_bytes(build_pack(selected))
        print(options.output)
        return
    result = import_groups(LocalTspClient(options.base_url), selected, apply=options.install)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
