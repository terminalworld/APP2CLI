from __future__ import annotations

import ast
import hashlib
import json
from pathlib import Path
from typing import Any

from generation_pipeline.runtime import select_test_method, source_evidence_catalog


def _read_json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"expected JSON object: {path}")
    return value


def _sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _method_hash(source: str, class_name: str, method_name: str) -> str:
    tree = ast.parse(source)
    matches = [
        method
        for class_node in tree.body
        if isinstance(class_node, ast.ClassDef) and class_node.name == class_name
        for method in class_node.body
        if isinstance(method, ast.FunctionDef) and method.name == method_name
    ]
    if len(matches) != 1:
        raise ValueError(
            f"expected one runtime-visible method {class_name}.{method_name}, "
            f"found {len(matches)}"
        )
    method_source = ast.get_source_segment(source, matches[0]) or ast.unparse(matches[0])
    return _sha256(method_source.encode("utf-8"))


def build_freecad_static_records(
    *, source_root: Path, capsule_root: Path
) -> list[dict[str, Any]]:
    source_root = source_root.resolve()
    capsule_root = capsule_root.resolve()
    inventory = _read_json(capsule_root / "SOURCE_INVENTORY.json")
    case_index = _read_json(capsule_root / "CASE_INDEX.json")
    if inventory.get("app") != "freecad" or case_index.get("app") != "freecad":
        raise ValueError("FreeCAD capsule app identity mismatch")
    inventory_by_id = {
        str(record["source_id"]): record
        for record in inventory.get("records", [])
        if record.get("classification") == "full_app_gui_action_candidate"
    }
    case_ids = [str(row["case_id"]) for row in case_index.get("cases", [])]
    if case_ids != sorted(inventory_by_id):
        raise ValueError("FreeCAD CASE_INDEX and strict inventory membership/order drift")

    records: list[dict[str, Any]] = []
    for source_id in case_ids:
        fixed = inventory_by_id[source_id]
        source_path = source_root / str(fixed["relative_path"])
        raw = source_path.read_bytes()
        if _sha256(raw) != fixed["source_sha256"]:
            raise ValueError(f"{source_id}: source file hash drift")
        source = raw.decode("utf-8")
        if _method_hash(
            source,
            str(fixed["class_name"]),
            str(fixed["method_name"]),
        ) != fixed["source_method_sha256"]:
            raise ValueError(f"{source_id}: source method hash drift")
        selected = select_test_method(source_path, str(fixed["test_symbol"]))
        catalog = source_evidence_catalog(selected)
        catalog_ranges = [
            (
                str(item["symbol"]),
                int(item["start_line"]),
                int(item["end_line"]),
            )
            for item in catalog
        ]
        evidence_rows = [*fixed["actions"], *fixed["assertions"]]
        for evidence in evidence_rows:
            symbol = f"{fixed['class_name']}.{evidence['origin_method']}"
            line = int(evidence["line"])
            if not any(
                candidate_symbol == symbol and start <= line <= end
                for candidate_symbol, start, end in catalog_ranges
            ):
                raise ValueError(
                    f"{source_id}: evidence line not present in selected source catalog: "
                    f"{symbol}:{line}"
                )
        records.append(
            {
                "schema_version": 1,
                "source_id": source_id,
                "status": "parsed",
                "failure_reason": "",
                "source": {
                    "source_id": source_id,
                    "absolute_path": str(source_path),
                    "relative_path": fixed["relative_path"],
                    "class_name": fixed["class_name"],
                    "method_name": fixed["method_name"],
                    "test_symbol": fixed["test_symbol"],
                    "source_sha256": fixed["source_sha256"],
                    "source_method_sha256": fixed["source_method_sha256"],
                },
                "actions": fixed["actions"],
                "assertions": fixed["assertions"],
                "fixtures": [
                    {
                        "kind": "literal_seed_asset",
                        "literal": literal,
                        "uses_external_data": True,
                    }
                    for literal in fixed["literal_seed_assets"]
                ],
                "helper_calls": [
                    {"callee": name}
                    for name in fixed["reachable_helpers"]
                ],
                "literal_seed_assets": fixed["literal_seed_assets"],
                "source_evidence_catalog": catalog,
                "ast_contract": {
                    "semantics_inferred": False,
                    "gui_executed": False,
                    "llm_called": False,
                    "expected_values_allowed_for_command_generation": False,
                    "external_cli_inputs": 0,
                },
            }
        )
    return records


__all__ = ["build_freecad_static_records"]
