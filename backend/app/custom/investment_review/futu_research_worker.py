"""Bounded subprocess entry point for the optional Futu SDK."""
from __future__ import annotations

import contextlib
import io
import json
import sys
from typing import Any

from .futu_research import _query_with_opend, normalize_symbol


def _read_request() -> tuple[str, int]:
    payload: Any = json.load(sys.stdin)
    if not isinstance(payload, dict) or set(payload) != {"symbol", "port"}:
        raise ValueError("invalid worker request")
    symbol = payload["symbol"]
    port = payload["port"]
    if not isinstance(symbol, str) or not isinstance(port, int) or isinstance(port, bool):
        raise ValueError("invalid worker request")
    if not 1 <= port <= 65535:
        raise ValueError("invalid worker port")
    normalized_symbol, _, _ = normalize_symbol(symbol)
    return normalized_symbol, port


def main() -> int:
    try:
        symbol, port = _read_request()
    except (ValueError, json.JSONDecodeError):
        return 2
    # Keep SDK diagnostics away from the JSON response channel.
    with contextlib.redirect_stdout(io.StringIO()):
        result = _query_with_opend(symbol, port)
    sys.stdout.write(json.dumps(result, ensure_ascii=True, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
