"""Install the source pack through the existing local TSP management APIs."""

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

POSITION_PATH = "/api/backtest/position-policies"
POSITION_POLICY = {
    "id": "up_claude_neighbor_trial",
    "label": f"{GROUP_NAME} · 试仓预算",
    "description": "候选等权，按每票权益10%的目标压缩新增买入预算，同时保留30%组合现金。回测仍须设置最大仓位70%。",
    "params": [],
    "code": """from app.backtest.position_sizing import PositionSizingResult


def compute(ctx):
    n = len(ctx.selected)
    equity = ctx.portfolio.equity
    cash = ctx.portfolio.cash
    available = max(cash - equity * 0.30, 0.0)
    # The current policy API requires a positive scale; at the cash floor
    # the resulting theoretical budget is smaller than a tradeable lot.
    budget = min(available, equity * n * 0.10)
    scale = min(1.0, max(1e-12, budget / max(cash, 1e-8)))
    return PositionSizingResult(weights=[1.0] * n, budget_scale=scale)
""",
}


def render_strategy(spec: Strategy) -> str:
    is_minute = spec.daily_bars > 0
    meta = {
        "id": spec.id,
        "name": spec.name,
        "description": spec.description,
        "tags": [GROUP_NAME],
        "asset_types": ["stock"],
        "timeframes": ["1m" if is_minute else "1d"],
        "limit": 100,
    }
    if is_minute:
        meta["daily_history_bars"] = spec.daily_bars
        meta["exact_minute_date"] = True
    if spec.market_cap is not None:
        meta["basic_filter"] = {"market_cap_min": spec.market_cap}
    if spec.theme_option:
        meta["params"] = [
            {
                "id": "require_theme_confirmation",
                "label": "必须有同日题材确认",
                "type": "bool",
                "default": False,
            }
        ]
    base = f"META = {pformat(meta, sort_dicts=False, width=100)}\n"
    if is_minute:
        base = (
            f"from {spec.dependency} import {spec.factory}\n\n"
            + base
            + "EXECUTION_BACKEND = 'minute_filter'\n"
            + f"filter_minute_history = {spec.factory}\n"
        )
    else:
        args = repr(spec.variant) if spec.variant else ""
        base = (
            f"from {spec.dependency} import {spec.factory}\n\n"
            + base
            + "EXECUTION_BACKEND = 'matrix_native'\n"
            + f"MATRIX_STRATEGY = {spec.factory}({args})\n"
            + f"ENTRY_SIGNALS = {list(spec.entry)!r}\nEXIT_SIGNALS = {list(spec.exit)!r}\n"
        )
    if spec.stop is not None:
        base += f"STOP_LOSS = {spec.stop!r}\n"
    if spec.hold is not None:
        base += f"MAX_HOLD_DAYS = {spec.hold!r}\n"
    return base


def build_pack() -> bytes:
    buffer = io.BytesIO()
    root = Path(__file__).parent
    with ZipFile(buffer, "w", ZIP_DEFLATED) as archive:
        for name in sorted({spec.dependency for spec in STRATEGIES}):
            archive.writestr(
                f"strategies/custom/{name}.py", (root / f"{name}.py").read_text(encoding="utf-8")
            )
        for spec in STRATEGIES:
            archive.writestr(f"strategies/custom/{spec.id}.py", render_strategy(spec))
    return buffer.getvalue()


def _multipart(pack: bytes, fields: dict) -> tuple[bytes, str]:
    boundary = uuid4().hex
    parts = [
        f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
        for name, value in fields.items()
    ]
    parts.extend(
        [
            f'--{boundary}\r\nContent-Disposition: form-data; name="files"; filename="claude-neighbor.zip"\r\n'
            "Content-Type: application/zip\r\n\r\n".encode(),
            pack,
            f"\r\n--{boundary}--\r\n".encode(),
        ]
    )
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def install(base_url: str, cookie: str | None = None) -> dict:
    opener = build_opener(ProxyHandler({}))

    def call(
        path: str,
        *,
        payload: dict | None = None,
        pack: bytes | None = None,
        method: str | None = None,
    ):
        headers = {"Cookie": cookie} if cookie else {}
        body = None
        if pack is not None:
            body, headers["Content-Type"] = _multipart(pack, payload or {})
        elif payload is not None:
            body = json.dumps(payload).encode()
            headers["Content-Type"] = "application/json"
        request = Request(base_url.rstrip("/") + path, data=body, headers=headers, method=method)
        try:
            with opener.open(request, timeout=90) as response:
                return json.load(response)
        except HTTPError as exc:
            raise RuntimeError(f"{path}: {exc.code} {exc.read().decode('utf-8')}") from exc

    pack = build_pack()
    resource_path = "/api/definitions/resources"
    preview = call(f"{resource_path}/inspect", pack=pack)
    ids = [spec.id for spec in STRATEGIES]
    applied = call(
        f"{resource_path}/apply",
        payload={
            "selected": json.dumps([f"strategy:{sid}" for sid in ids]),
            "revision": preview["revision"],
        },
        pack=pack,
    )

    pool_path = "/api/strategy-pool"
    state = call(pool_path)
    group = next((group for group in state["groups"] if group["name"] == GROUP_NAME), None)
    if group is None:
        state = call(f"{pool_path}/groups", payload={"name": GROUP_NAME})
        group = state["group"]
    for sid in ids:
        if state["meta"].get(sid, {}).get("group") != group["id"]:
            state = call(f"{pool_path}/strategies/{sid}/group", payload={"group": group["id"]})
    if any(sid not in state["pool"] and not state["meta"][sid]["archived"] for sid in ids):
        pool = list(
            dict.fromkeys(
                [*state["pool"], *(sid for sid in ids if not state["meta"][sid]["archived"])]
            )
        )
        call(
            f"{pool_path}/entries",
            method="PUT",
            payload={"pool": pool, "expected_revision": state["revision"]},
        )
    policy_id = POSITION_POLICY["id"]
    if not any(policy["id"] == policy_id for policy in call(POSITION_PATH)["policies"]):
        call(POSITION_PATH, payload=POSITION_POLICY)
    return {
        "group": group,
        "strategies": len(ids),
        "resources": applied["imported"],
        "position_policy": policy_id,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:3018")
    parser.add_argument(
        "--output", type=Path, help="Build an importable ZIP without changing the running panel"
    )
    args = parser.parse_args()
    if args.output:
        args.output.write_bytes(build_pack())
        print(args.output)
    else:
        print(json.dumps(install(args.base_url), ensure_ascii=False))


if __name__ == "__main__":
    main()
