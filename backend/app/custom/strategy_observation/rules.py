"""Condition observers compiled from a caller-verified strategy method.

The route must verify the complete installed source against its supported
SHA-256 before passing it here. This module parses and compiles only the
``VolumePriceStrategy.compute_signals`` method; it never executes module-level
source or imports the installed strategy file.
"""

from __future__ import annotations

import ast
import copy
from collections.abc import Callable
from dataclasses import dataclass
from typing import NamedTuple

import numpy as np


class ProbeResult(NamedTuple):
    eligible: np.ndarray
    actual: np.ndarray
    threshold: np.ndarray
    condition: str
    unit: str
    comparison: str


@dataclass(frozen=True)
class _ProbeSpec:
    condition: str
    unit: str
    matcher: Callable[[ast.Compare], bool]
    metric: str = "price"


def _name(node: ast.AST, identifier: str) -> bool:
    return isinstance(node, ast.Name) and node.id == identifier


def _simple_compare(node: ast.Compare, left: str, right: str, op_type: type[ast.cmpop]) -> bool:
    return (
        len(node.ops) == 1
        and len(node.comparators) == 1
        and isinstance(node.ops[0], op_type)
        and _name(node.left, left)
        and _name(node.comparators[0], right)
    )


def _ratio_compare(node: ast.Compare, numerator: str, denominator: str) -> bool:
    if not (
        len(node.ops) == 1
        and len(node.comparators) == 1
        and isinstance(node.ops[0], ast.GtE)
        and _name(node.left, numerator)
    ):
        return False
    rhs = node.comparators[0]
    return (
        isinstance(rhs, ast.BinOp)
        and isinstance(rhs.op, ast.Mult)
        and _name(rhs.left, denominator)
        and isinstance(rhs.right, ast.Constant)
        and isinstance(rhs.right.value, (int, float))
        and float(rhs.right.value) == 0.45
    )


def _gap_break_compare(node: ast.Compare) -> bool:
    if not (
        len(node.ops) == 1
        and len(node.comparators) == 1
        and isinstance(node.ops[0], ast.Gt)
        and _name(node.left, "close")
    ):
        return False
    rhs = node.comparators[0]
    if not (
        isinstance(rhs, ast.Call)
        and _name(rhs.func, "shift")
        and rhs.args
        and _name(rhs.args[0], "high")
    ):
        return False
    return any(
        keyword.arg == "valid_mask" and _name(keyword.value, "valid") for keyword in rhs.keywords
    )


_SPECS: dict[str, _ProbeSpec] = {
    "long_leg": _ProbeSpec(
        "当日下影线占振幅比例",
        "percent",
        lambda node: _ratio_compare(node, "lower_shadow", "span"),
        "ratio",
    ),
    "upper_reclaim": _ProbeSpec(
        "前一日上影线占振幅比例",
        "percent",
        lambda node: _ratio_compare(node, "prior_upper_shadow", "prior_span"),
        "ratio",
    ),
    "bull_engulf": _ProbeSpec(
        "收盘价回到前一日开盘价（前复权）",
        "price",
        lambda node: _simple_compare(node, "close", "prior_open", ast.GtE),
    ),
    "n_reclaim": _ProbeSpec(
        "收盘价突破选定回调区间高点（前复权）",
        "price",
        lambda node: _simple_compare(node, "close", "pullback_high", ast.Gt),
    ),
    "gap_retest": _ProbeSpec(
        "收盘价突破昨日最高价（前复权）",
        "price",
        _gap_break_compare,
    ),
}


class _ReplaceGate(ast.NodeTransformer):
    def __init__(self, gate: ast.Compare):
        self.location = (gate.lineno, gate.col_offset, gate.end_lineno, gate.end_col_offset)

    def visit_Compare(self, node: ast.Compare):
        if (node.lineno, node.col_offset, node.end_lineno, node.end_col_offset) == self.location:
            return ast.copy_location(ast.Constant(value=True), node)
        return self.generic_visit(node)


def _entry_targets(statement: ast.stmt) -> bool:
    if isinstance(statement, ast.Assign):
        return any(_name(target, "entry") for target in statement.targets)
    if isinstance(statement, ast.AugAssign):
        return _name(statement.target, "entry")
    return False


def _find_method(source: str) -> tuple[ast.ClassDef, ast.FunctionDef]:
    tree = ast.parse(source)
    classes = [
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "VolumePriceStrategy"
    ]
    if len(classes) != 1:
        raise ValueError("expected one VolumePriceStrategy class")
    methods = [
        node
        for node in classes[0].body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name == "compute_signals"
    ]
    if len(methods) != 1 or not isinstance(methods[0], ast.FunctionDef):
        raise ValueError("expected one synchronous compute_signals method")
    return classes[0], methods[0]


def _instrument(method: ast.FunctionDef, spec: _ProbeSpec) -> tuple[ast.FunctionDef, str]:
    matches: list[tuple[ast.stmt, ast.Compare]] = []
    for statement in ast.walk(method):
        if not isinstance(statement, ast.stmt) or not _entry_targets(statement):
            continue
        expression = statement.value
        for node in ast.walk(expression):
            if isinstance(node, ast.Compare) and spec.matcher(node):
                matches.append((statement, node))
    if len(matches) != 1:
        raise ValueError(f"expected exactly one supported gate; found {len(matches)}")

    statement, gate = matches[0]
    if len(gate.ops) != 1 or len(gate.comparators) != 1:
        raise ValueError("chained comparisons are not supported")
    actual = copy.deepcopy(gate.left)
    threshold = copy.deepcopy(gate.comparators[0])
    comparison = "gte" if isinstance(gate.ops[0], ast.GtE) else "gt"
    if spec.metric == "ratio":
        product = gate.comparators[0]
        if not isinstance(product, ast.BinOp):
            raise ValueError("ratio threshold has an unexpected shape")
        actual = ast.BinOp(
            left=ast.BinOp(left=actual, op=ast.Div(), right=copy.deepcopy(product.left)),
            op=ast.Mult(),
            right=ast.Constant(value=100.0),
        )
        threshold = ast.BinOp(
            left=copy.deepcopy(product.right),
            op=ast.Mult(),
            right=ast.Constant(value=100.0),
        )
    statement = copy.deepcopy(statement)
    statement.value = _ReplaceGate(gate).visit(statement.value)
    capture = ast.Call(
        func=ast.Name(id="__observer_capture__", ctx=ast.Load()),
        args=[statement.value, actual, threshold],
        keywords=[],
    )
    ast.copy_location(capture, statement.value)
    statement.value = capture
    method = copy.deepcopy(method)
    method.body = _replace_statement(method.body, matches[0][0], statement)
    return method, comparison


def _replace_statement(
    body: list[ast.stmt], original: ast.stmt, replacement: ast.stmt
) -> list[ast.stmt]:
    location = (original.lineno, original.col_offset, original.end_lineno, original.end_col_offset)
    result: list[ast.stmt] = []
    for node in body:
        if (node.lineno, node.col_offset, node.end_lineno, node.end_col_offset) == location:
            result.append(replacement)
            continue
        node = copy.deepcopy(node)
        for field, value in ast.iter_fields(node):
            if (
                isinstance(value, list)
                and value
                and all(isinstance(item, ast.stmt) for item in value)
            ):
                setattr(node, field, _replace_statement(value, original, replacement))
        result.append(node)
    return result


def _clean_annotations(method: ast.FunctionDef) -> ast.FunctionDef:
    method = copy.deepcopy(method)
    method.decorator_list = []
    method.returns = None
    method.type_comment = None
    method.args.defaults = []
    method.args.kw_defaults = []
    method.args.vararg = None
    method.args.kwarg = None
    method.args.posonlyargs = []
    for argument in (*method.args.args, *method.args.kwonlyargs):
        argument.annotation = None
        argument.type_comment = None
    if len(method.args.args) != 3 or [arg.arg for arg in method.args.args] != [
        "self",
        "market",
        "params",
    ]:
        raise ValueError("compute_signals has an unexpected signature")
    return method


def _compile_method(
    method: ast.FunctionDef, original_method: Callable, target_index: int, comparison: str
) -> tuple[Callable, list[tuple[np.ndarray, np.ndarray, np.ndarray]]]:
    captures: list[tuple[np.ndarray, np.ndarray, np.ndarray]] = []

    def capture(eligible, actual, threshold):
        shape = np.shape(eligible)
        eligible_row = np.broadcast_to(np.asarray(eligible, dtype=bool), shape)[target_index]
        actual_row = np.broadcast_to(np.asarray(actual), shape)[target_index]
        threshold_row = np.broadcast_to(np.asarray(threshold), shape)[target_index]
        missed = actual_row < threshold_row if comparison == "gte" else actual_row <= threshold_row
        captures.append((eligible_row.copy() & missed, actual_row.copy(), threshold_row.copy()))
        return eligible

    method = _clean_annotations(method)
    method.name = "__observer_compute_signals"
    module = ast.fix_missing_locations(ast.Module(body=[method], type_ignores=[]))
    namespace = dict(getattr(original_method, "__globals__", {}))
    namespace["__observer_capture__"] = capture
    code = compile(module, "<verified strategy compute_signals observer>", "exec")
    exec(code, namespace)
    return namespace["__observer_compute_signals"], captures


def _probe(
    slug: str, strategy, source: str, market, params: dict, target_index: int
) -> ProbeResult:
    """Run one verified method with its selected gate removed from entry."""
    spec = _SPECS[slug]
    _, parsed_method = _find_method(source)
    method, comparison = _instrument(parsed_method, spec)
    original_method = strategy.matrix_strategy.compute_signals
    compute, captures = _compile_method(method, original_method, target_index, comparison)
    # A candle with no range has no shadow ratio and is excluded by the masks.
    with np.errstate(divide="ignore", invalid="ignore"):
        signals = compute(strategy.matrix_strategy, market, params)
    eligible = np.asarray(signals.entry[target_index], dtype=bool).copy()

    # Preserve candidate-window context before the final ``entry &=`` clauses.
    # This lets looping rules choose the lowest threshold among windows whose
    # remaining predicates all pass for the same symbol and target date.
    actual = np.full(eligible.shape, np.nan, dtype=np.float64)
    threshold = np.full(eligible.shape, np.nan, dtype=np.float64)
    best = np.full(eligible.shape, np.inf, dtype=np.float64)
    for candidate_mask, actual_row, threshold_row in captures:
        candidate_mask = candidate_mask & eligible
        viable = candidate_mask & np.isfinite(actual_row) & np.isfinite(threshold_row)
        if slug in {"n_reclaim", "gap_retest"}:
            # A strict hit is the official condition. Do not let it become a
            # near-miss candidate when choosing among looping windows.
            viable &= actual_row <= threshold_row
        replace = viable & (threshold_row < best)
        actual[replace] = actual_row[replace]
        threshold[replace] = threshold_row[replace]
        best[replace] = threshold_row[replace]

    # Single-clause strategies and loop variants both use the best viable
    # candidate. Keep the eligible mask even where the official gate already
    # passes; the route excludes official hits and applies its own tolerance.
    return ProbeResult(
        eligible,
        actual,
        threshold,
        spec.condition,
        spec.unit,
        comparison,
    )


def _make_probe(slug: str):
    return lambda strategy, source, market, params, target_index: _probe(
        slug, strategy, source, market, params, target_index
    )


PROBES = {slug: _make_probe(slug) for slug in _SPECS}
