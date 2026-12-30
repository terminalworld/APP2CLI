from __future__ import annotations

import ast
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
import hashlib
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class SourceMethod:
    relative_path: str
    test_symbol: str
    source_sha256: str
    source_method_sha256: str


class AmbiguousSourceMethodError(ValueError):
    pass


def _sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def index_source_methods(source_root: Path) -> dict[str, tuple[SourceMethod, ...]]:
    source_root = source_root.resolve()
    indexed: dict[str, list[SourceMethod]] = defaultdict(list)
    for source_path in sorted(source_root.rglob("*.py")):
        raw = source_path.read_bytes()
        source = raw.decode("utf-8")
        tree = ast.parse(source, filename=str(source_path))
        relative_path = source_path.relative_to(source_root).as_posix()
        source_sha256 = _sha256(raw)
        for class_node in tree.body:
            if not isinstance(class_node, ast.ClassDef):
                continue
            for method in class_node.body:
                if not isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                if not method.name.startswith("test_"):
                    continue
                symbol = f"{class_node.name}.{method.name}"
                method_source = (
                    ast.get_source_segment(source, method) or ast.unparse(method)
                )
                indexed[symbol].append(
                    SourceMethod(
                        relative_path=relative_path,
                        test_symbol=symbol,
                        source_sha256=source_sha256,
                        source_method_sha256=_sha256(
                            method_source.encode("utf-8")
                        ),
                    )
                )
    return {
        symbol: tuple(sorted(methods, key=lambda item: item.relative_path))
        for symbol, methods in indexed.items()
    }


def resolve_fixed_case(
    case: Mapping[str, Any],
    index: Mapping[str, tuple[SourceMethod, ...]],
) -> dict[str, Any]:
    symbol = str(case["test_symbol"])
    fixed_path = str(case["relative_path"])
    candidates = tuple(index.get(symbol, ()))
    exact = [item for item in candidates if item.relative_path == fixed_path]
    if len(exact) == 1:
        selected = exact[0]
        resolution = "exact_path"
    elif len(exact) > 1:
        raise AmbiguousSourceMethodError(
            f"multiple exact-path definitions for {symbol}: {fixed_path}"
        )
    elif len(candidates) == 1:
        selected = candidates[0]
        resolution = "unique_symbol_rebind"
    elif not candidates:
        return {
            **dict(case),
            "version_resolution": "version_not_applicable",
            "fixed_relative_path": fixed_path,
            "fixed_source_sha256": case.get("source_sha256"),
            "fixed_source_method_sha256": case.get("source_method_sha256"),
        }
    else:
        paths = ", ".join(item.relative_path for item in candidates)
        raise AmbiguousSourceMethodError(
            f"ambiguous current definitions for {symbol}: {paths}"
        )

    rebound = {
        **dict(case),
        "relative_path": selected.relative_path,
        "source_sha256": selected.source_sha256,
        "source_method_sha256": selected.source_method_sha256,
        "version_resolution": resolution,
        "fixed_relative_path": fixed_path,
        "fixed_source_sha256": case.get("source_sha256"),
        "fixed_source_method_sha256": case.get("source_method_sha256"),
    }
    return rebound


def rebind_cases(
    cases: Iterable[Mapping[str, Any]],
    index: Mapping[str, tuple[SourceMethod, ...]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    applicable: list[dict[str, Any]] = []
    not_applicable: list[dict[str, Any]] = []
    for case in cases:
        resolved = resolve_fixed_case(case, index)
        if resolved["version_resolution"] == "version_not_applicable":
            not_applicable.append(resolved)
        else:
            applicable.append(resolved)
    return applicable, not_applicable


def executable_cohort(
    cases: Iterable[Mapping[str, Any]],
    *,
    source_root: Path,
    selection_policy: str,
) -> dict[str, Any]:
    ordered = [
        {**dict(case), "selection_order": order, "canary": order <= 5}
        for order, case in enumerate(cases, start=1)
    ]
    ids = [str(case["source_id"]) for case in ordered]
    if len(ids) != len(set(ids)):
        raise ValueError("version-aligned cohort contains duplicate source_id")
    return {
        "schema_version": 2,
        "selection_policy": selection_policy,
        "expected_count": len(ordered),
        "source_root": str(source_root.resolve()),
        "cases": ordered,
    }
