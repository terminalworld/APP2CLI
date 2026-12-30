from __future__ import annotations

import ast
from collections.abc import Iterable, Mapping
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
from typing import Any

from generation_pipeline.upstream_analysis import (
    _extract_actions,
    _extract_assertions,
    _extract_fixtures,
    _extract_helper_calls,
    _method_map,
    _reachable_helpers,
)
from generation_pipeline.upstream_inventory import _operation_family
from generation_pipeline.runtime import select_test_method, source_evidence_catalog


SCHEMA_VERSION = 1
_SAFE_ID = re.compile(r"[^a-z0-9]+")


def sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def sha256_json(value: Any) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return sha256_bytes(encoded)


def source_id(relative_path: Path, class_name: str, method_name: str) -> str:
    raw = "_".join((str(relative_path.with_suffix("")), class_name, method_name))
    return _SAFE_ID.sub("_", raw.lower()).strip("_")


def _test_methods(tree: ast.Module) -> list[tuple[ast.ClassDef, ast.FunctionDef]]:
    return [
        (class_node, method)
        for class_node in tree.body
        if isinstance(class_node, ast.ClassDef)
        for method in class_node.body
        if isinstance(method, ast.FunctionDef) and method.name.startswith("test_")
    ]


def _literal_seed_assets(methods: Iterable[ast.FunctionDef]) -> list[str]:
    values: set[str] = set()
    for method in methods:
        for node in ast.walk(method):
            if not isinstance(node, ast.Call):
                continue
            name = ""
            if isinstance(node.func, ast.Name):
                name = node.func.id
            elif isinstance(node.func, ast.Attribute):
                name = node.func.attr
            if name != "get_url_for_data_file" or not node.args:
                continue
            try:
                value = ast.literal_eval(node.args[0])
            except (ValueError, TypeError, SyntaxError):
                continue
            if isinstance(value, str) and value:
                values.add(value)
    return sorted(values)


def _record_method(
    *,
    source_root: Path,
    source_path: Path,
    source: str,
    tree: ast.Module,
    class_node: ast.ClassDef,
    method: ast.FunctionDef,
) -> tuple[dict[str, Any], dict[str, Any]]:
    relative_path = source_path.relative_to(source_root)
    methods = _method_map(class_node)
    helpers = _reachable_helpers(method, methods)
    analyzed = [method, *helpers]
    method_source = ast.get_source_segment(source, method) or ast.unparse(method)
    symbol = f"{class_node.name}.{method.name}"
    stable_id = source_id(relative_path, class_node.name, method.name)
    selected = select_test_method(source_path, symbol)
    actions = _extract_actions(analyzed, source)
    assertions = _extract_assertions(analyzed, source)
    fixtures = _extract_fixtures(method, source)
    helper_calls = _extract_helper_calls(method, helpers, source)
    source_hash = sha256_bytes(source.encode("utf-8"))
    method_hash = sha256_bytes(method_source.encode("utf-8"))
    catalog = source_evidence_catalog(selected)
    inventory_record = {
        "source_id": stable_id,
        "relative_path": str(relative_path),
        "class_name": class_node.name,
        "method_name": method.name,
        "test_symbol": symbol,
        "source_start_line": method.lineno,
        "source_end_line": method.end_lineno,
        "source_sha256": source_hash,
        "source_method_sha256": method_hash,
        "operation_family_hint": _operation_family(
            "\n".join(item["numbered_source"] for item in catalog)
        ),
        "action_count": len(actions),
        "assertion_count": len(assertions),
        "helper_count": len(helpers),
        "literal_seed_asset_count": len(_literal_seed_assets(analyzed)),
    }
    raw_record = {
        "schema_version": SCHEMA_VERSION,
        "source_id": stable_id,
        "status": "parsed",
        "failure_reason": "",
        "source": {
            **inventory_record,
            "absolute_path": str(source_path.resolve()),
            "source_method": method_source,
        },
        "actions": actions,
        "assertions": assertions,
        "fixtures": fixtures,
        "helper_calls": helper_calls,
        "literal_seed_assets": _literal_seed_assets(analyzed),
        "source_evidence_catalog": catalog,
        "ast_contract": {
            "semantics_inferred": False,
            "gui_executed": False,
            "llm_called": False,
        },
    }
    return inventory_record, raw_record


def build_source_census(source_root: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    source_root = source_root.resolve()
    inventory_records: list[dict[str, Any]] = []
    raw_records: list[dict[str, Any]] = []
    file_failures: list[dict[str, Any]] = []
    python_files = 0
    for source_path in sorted(source_root.rglob("*.py")):
        python_files += 1
        source = source_path.read_text(encoding="utf-8")
        try:
            tree = ast.parse(source, filename=str(source_path))
        except SyntaxError as exc:
            file_failures.append(
                {
                    "relative_path": str(source_path.relative_to(source_root)),
                    "status": "source_parse_failed",
                    "failure_reason": str(exc),
                }
            )
            continue
        for class_node, method in _test_methods(tree):
            inventory, raw = _record_method(
                source_root=source_root,
                source_path=source_path,
                source=source,
                tree=tree,
                class_node=class_node,
                method=method,
            )
            inventory_records.append(inventory)
            raw_records.append(raw)
    inventory_records.sort(key=lambda item: item["source_id"])
    raw_records.sort(key=lambda item: item["source_id"])
    ids = [item["source_id"] for item in inventory_records]
    if len(ids) != len(set(ids)):
        raise ValueError("Writer source census generated duplicate source IDs")
    generated_at = datetime.now(timezone.utc).isoformat()
    inventory = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": generated_at,
        "source_root": str(source_root),
        "selection_policy": (
            "all class-level test_* methods; deterministic path/class/method order; "
            "no GUI, LLM, or migration outcomes"
        ),
        "records": inventory_records,
        "file_failures": file_failures,
        "metrics": {
            "python_files": python_files,
            "test_methods": len(inventory_records),
            "source_parse_failed_files": len(file_failures),
            "methods_with_actions": sum(
                bool(item["action_count"]) for item in inventory_records
            ),
            "methods_with_assertions": sum(
                bool(item["assertion_count"]) for item in inventory_records
            ),
            "methods_with_literal_seed_assets": sum(
                bool(item["literal_seed_asset_count"]) for item in inventory_records
            ),
        },
    }
    inventory["inventory_sha256"] = sha256_json(
        {
            "records": inventory_records,
            "file_failures": file_failures,
        }
    )
    return inventory, raw_records


def _walk_mappings(value: Any) -> Iterable[Mapping[str, Any]]:
    if isinstance(value, Mapping):
        yield value
        for child in value.values():
            yield from _walk_mappings(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk_mappings(child)


def _identity_from_mapping(
    value: Mapping[str, Any],
) -> tuple[str, str, str] | None:
    relative_path = value.get("path")
    class_name = value.get("class_name")
    method_name = value.get("method_name")
    if all(isinstance(item, str) and item for item in (relative_path, class_name, method_name)):
        return str(relative_path), str(class_name), str(method_name)
    source_path = value.get("source_path")
    test_symbol = value.get("test_symbol")
    if isinstance(source_path, str) and isinstance(test_symbol, str):
        parts = test_symbol.split(".")
        if len(parts) == 2:
            return source_path, parts[0], parts[1]
    return None


def build_exclusion_registry(
    *,
    project_root: Path,
    inventory: Mapping[str, Any],
    source_documents: Iterable[Path],
) -> dict[str, Any]:
    inventory_by_triplet: dict[tuple[str, str, str], str] = {}
    inventory_by_suffix: dict[tuple[str, str, str], str] = {}
    for item in inventory["records"]:
        triplet = (
            item["relative_path"],
            item["class_name"],
            item["method_name"],
        )
        inventory_by_triplet[triplet] = item["source_id"]
        inventory_by_suffix[triplet] = item["source_id"]
    reasons: dict[str, list[str]] = {}
    documents = []
    for raw_path in source_documents:
        path = raw_path if raw_path.is_absolute() else project_root / raw_path
        if not path.is_file():
            continue
        document = json.loads(path.read_text(encoding="utf-8"))
        matched: set[str] = set()
        for mapping in _walk_mappings(document):
            identity = _identity_from_mapping(mapping)
            if identity is None:
                continue
            raw_source_path, class_name, method_name = identity
            normalized = raw_source_path.replace("\\", "/")
            candidates = [
                source_id_value
                for (relative_path, candidate_class, candidate_method), source_id_value
                in inventory_by_suffix.items()
                if candidate_class == class_name
                and candidate_method == method_name
                and (
                    normalized == relative_path
                    or normalized.endswith("/" + relative_path)
                )
            ]
            if len(candidates) == 1:
                matched.add(candidates[0])
        label = str(path.relative_to(project_root))
        for source_id_value in matched:
            reasons.setdefault(source_id_value, []).append(label)
        documents.append(
            {
                "path": label,
                "sha256": sha256_bytes(path.read_bytes()),
                "matched_source_ids": sorted(matched),
            }
        )
    records = [
        {
            "source_id": source_id_value,
            "excluded_from_clean_evaluation": True,
            "provenance_documents": sorted(paths),
        }
        for source_id_value, paths in sorted(reasons.items())
    ]
    return {
        "schema_version": SCHEMA_VERSION,
        "policy": (
            "exclude every source identity appearing in a development, diagnostic, "
            "held-out-development, semantic, or Phase-F cohort document"
        ),
        "records": records,
        "source_documents": documents,
        "metrics": {
            "excluded_source_methods": len(records),
            "source_documents": len(documents),
        },
    }


def jsonl_text(records: Iterable[Mapping[str, Any]]) -> str:
    return "".join(
        json.dumps(
            record,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n"
        for record in records
    )

