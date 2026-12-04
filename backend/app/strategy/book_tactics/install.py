"""Preflight or install the three candidate strategies through local TSP APIs.

Default mode only inspects the resource bundle and current strategy groups.
Pass ``--install`` to write new strategy files and assign an ungrouped,
unarchived strategy to the named group. The strategy pool is never activated.
"""

from __future__ import annotations

import argparse
import io
import json
from pathlib import Path
from pprint import pformat
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile

from .catalog import GROUP_NAME, STRATEGIES, Strategy

POOL_PATH = "/api/strategy-pool"
RESOURCE_PATH = "/api/definitions/resources"


def render_strategy(spec: Strategy) -> str:
    meta = {
        "id": spec.id,
        "name": spec.name,
        "description": spec.description,
        "tags": [GROUP_NAME],
        "asset_types": ["stock"],
        "timeframes": [spec.timeframe],
        "order_by": "score",
        "descending": True,
        "limit": 100,
        "params": [],
    }
    if spec.id == "book_tactics_c1_keypoint_daily":
        meta["params"] = [
            {
                "id": "breakout_buffer_pct",
                "label": "前一根高点上破幅度（%）",
                "type": "float",
                "default": 0.1,
                "min": 0.0,
                "max": 2.0,
                "step": 0.05,
            }
        ]
        return (
            "from _book_tactics_c1_matrix import KeypointBuyMatrixStrategy\n\n"
            f"META = {pformat(meta, sort_dicts=False, width=100)}\n"
            "EXECUTION_BACKEND = 'matrix_native'\n"
            "MATRIX_STRATEGY = KeypointBuyMatrixStrategy()\n"
            f"ENTRY_SIGNALS = [{spec.entry_signal!r}]\n"
            "EXIT_SIGNALS = []\n"
        )

    meta["daily_history_bars"] = 2
    meta["exact_minute_date"] = True
    meta["minute_entry_fill"] = "next_open"
    buffer_param = {
        "id": "breakout_buffer_pct",
        "label": "突破与保护参考缓冲（%）",
        "type": "float",
        "default": 0.1,
        "min": 0.01,
        "max": 2.0,
        "step": 0.01,
    }
    if spec.id == "book_tactics_c2_opening_gap_30m":
        meta["params"] = [
            {
                "id": "gap_min_pct",
                "label": "相对前收最低跳空幅度（%）",
                "type": "float",
                "default": 4.0,
                "min": 0.0,
                "max": 20.0,
                "step": 0.5,
            },
            buffer_param,
            {
                "id": "max_gap_retrace_pct",
                "label": "开盘后第10–20分钟最大缺口回吐（%）",
                "type": "float",
                "default": 60.0,
                "min": 0.0,
                "max": 100.0,
                "step": 1.0,
            },
        ]
        function = "filter_opening_gap_30m"
    else:
        meta["params"] = [
            {
                "id": "max_range_pct",
                "label": "90个交易分钟整理区间上限（%）",
                "type": "float",
                "default": 2.0,
                "min": 0.1,
                "max": 15.0,
                "step": 0.1,
            },
            {
                "id": "near_high_pct",
                "label": "收盘距盘中高点上限（%）",
                "type": "float",
                "default": 1.0,
                "min": 0.0,
                "max": 10.0,
                "step": 0.1,
            },
            buffer_param,
        ]
        function = "filter_tail_breakout"

    return (
        f"from _book_tactics_c2_c3_minute import {function}\n\n"
        f"META = {pformat(meta, sort_dicts=False, width=100)}\n"
        "EXECUTION_BACKEND = 'minute_filter'\n"
        "ENTRY_SIGNALS = []\nEXIT_SIGNALS = []\n"
        f"filter_minute_history = {function}\n"
    )


def build_pack() -> bytes:
    buffer = io.BytesIO()
    source_dir = Path(__file__).parent
    with ZipFile(buffer, "w", ZIP_DEFLATED) as archive:
        archive.write(
            source_dir / "matrix.py",
            "strategies/custom/_book_tactics_c1_matrix.py",
        )
        archive.write(
            source_dir / "minute.py",
            "strategies/custom/_book_tactics_c2_c3_minute.py",
        )
        for spec in STRATEGIES:
            archive.writestr(
                f"strategies/custom/{spec.id}.py",
                render_strategy(spec),
            )
    return buffer.getvalue()


def _multipart(pack: bytes, fields: dict[str, str]) -> tuple[bytes, str]:
    boundary = uuid4().hex
    parts = [
        (
            f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"'
            f"\r\n\r\n{value}\r\n"
        ).encode()
        for name, value in fields.items()
    ]
    parts.extend(
        [
            (
                f'--{boundary}\r\nContent-Disposition: form-data; name="files"; '
                'filename="book-tactics.zip"\r\nContent-Type: application/zip\r\n\r\n'
            ).encode(),
            pack,
            f"\r\n--{boundary}--\r\n".encode(),
        ]
    )
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


class LocalTspClient:
    def __init__(self, base_url: str, cookie: str | None = None) -> None:
        self.base_url = base_url.rstrip("/")
        self.cookie = cookie
        # The target is an explicit loopback service; do not send local API
        # requests through the configured outbound network proxy.
        self.opener = build_opener(ProxyHandler({}))

    def call(
        self,
        path: str,
        *,
        payload: dict | None = None,
        pack: bytes | None = None,
        method: str | None = None,
    ) -> dict:
        headers = {"Cookie": self.cookie} if self.cookie else {}
        body = None
        if pack is not None:
            body, headers["Content-Type"] = _multipart(pack, payload or {})
        elif payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = Request(
            self.base_url + path,
            data=body,
            headers=headers,
            method=method,
        )
        try:
            with self.opener.open(request, timeout=90) as response:
                return json.load(response)
        except HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"{path}: HTTP {exc.code} {detail}") from exc


def _existing_group(state: dict) -> dict | None:
    return next(
        (
            group
            for group in state.get("groups", [])
            if str(group.get("name", "")).casefold() == GROUP_NAME.casefold()
        ),
        None,
    )


def _inspect(client: LocalTspClient, pack: bytes, state: dict) -> dict:
    preview = client.call(f"{RESOURCE_PATH}/inspect", pack=pack)
    by_id = {spec.id: spec for spec in STRATEGIES}
    all_entries = preview.get("entries", [])
    entries = {
        item["id"]: item
        for item in all_entries
        if item.get("kind") == "strategy"
    }
    reasons = []
    for item in all_entries:
        if item.get("issues"):
            reasons.append(
                f"{item.get('kind')}:{item.get('id')}: " + "; ".join(item["issues"])
            )
    for sid in by_id:
        item = entries.get(sid)
        if item is None:
            reasons.append(f"预检响应缺少策略 {sid}")
            continue
    for item in all_entries:
        if item.get("action") == "conflict":
            reasons.append(
                f"同 ID 已存在不同资源文件，拒绝覆盖: {item.get('kind')}:{item.get('id')}"
            )
    unexpected = set(entries) - set(by_id)
    if unexpected:
        reasons.append("预检出现未声明策略: " + ", ".join(sorted(unexpected)))

    group = _existing_group(state)
    assignments = {}
    for sid in by_id:
        record = state.get("meta", {}).get(sid, {})
        if record.get("archived"):
            assignments[sid] = "保留归档"
        elif record.get("group"):
            assignments[sid] = "保留已有分组" if record["group"] != (group or {}).get("id") else "已在目标分组"
        else:
            assignments[sid] = "安装后归入目标分组"
    return {
        "safe": not reasons,
        "reasons": reasons,
        "revision": preview.get("revision"),
        "entries": [entries[sid] for sid in by_id if sid in entries],
        "group": group,
        "group_assignments": assignments,
        "pool_will_change": False,
    }


def preflight(base_url: str, cookie: str | None = None) -> dict:
    client = LocalTspClient(base_url, cookie)
    pack = build_pack()
    state = client.call(POOL_PATH)
    return _inspect(client, pack, state)


def install(base_url: str, cookie: str | None = None) -> dict:
    client = LocalTspClient(base_url, cookie)
    pack = build_pack()
    state = client.call(POOL_PATH)
    check = _inspect(client, pack, state)
    if not check["safe"]:
        raise RuntimeError("安装前预检失败: " + "; ".join(check["reasons"]))

    selected = json.dumps([f"strategy:{spec.id}" for spec in STRATEGIES])
    applied = client.call(
        f"{RESOURCE_PATH}/apply",
        payload={"selected": selected, "revision": check["revision"]},
        pack=pack,
    )

    state = client.call(POOL_PATH)
    group = _existing_group(state)
    if group is None:
        try:
            created = client.call(f"{POOL_PATH}/groups", payload={"name": GROUP_NAME})
            group = created.get("group")
            state = created
        except RuntimeError:
            # Another window may have created this name after the read.
            state = client.call(POOL_PATH)
            group = _existing_group(state)
            if group is None:
                raise
    if group is None:
        raise RuntimeError("无法读取或创建策略分组")

    assigned = []
    preserved = []
    for spec in STRATEGIES:
        record = state.get("meta", {}).get(spec.id, {})
        if record.get("archived"):
            preserved.append(spec.id)
            continue
        current_group = record.get("group")
        if current_group is None:
            state = client.call(
                f"{POOL_PATH}/strategies/{spec.id}/group",
                payload={"group": group["id"]},
            )
            assigned.append(spec.id)
        else:
            preserved.append(spec.id)

    return {
        "group": group,
        "resources": applied.get("imported", 0),
        "assigned": assigned,
        "preserved": preserved,
        "pool_changed": False,
        "auto_trading": False,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:3018")
    parser.add_argument("--cookie", help="Optional authenticated local TSP session cookie")
    parser.add_argument(
        "--install",
        action="store_true",
        help="Apply the inspected resources and assign ungrouped, unarchived strategies",
    )
    args = parser.parse_args()
    result = (
        install(args.base_url, args.cookie)
        if args.install
        else preflight(args.base_url, args.cookie)
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
