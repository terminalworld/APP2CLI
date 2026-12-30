from __future__ import annotations

import ast
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import subprocess
from typing import Any, Iterable, Mapping


SCHEMA_VERSION = 1
APP_ID = "freecad"

_SAFE_ID = re.compile(r"[^a-z0-9]+")
_GUI_SOURCE_MARKERS = (
    "FreeCADGui",
    "FreeCAD.Gui",
    "App.Gui",
    "from FreeCAD import Gui",
    "PySide",
    "QtTest",
    "QTest",
    "getMainWindow",
)

_FULL_APP_ACTIONS: Mapping[str, str] = {
    "runCommand": "command_dispatch",
    "activateWorkbench": "workbench_activation",
    "mouseClick": "qtest_event",
    "mouseDClick": "qtest_event",
    "mouseMove": "qtest_event",
    "keyClick": "qtest_event",
    "keyClicks": "qtest_event",
    "keyPress": "qtest_event",
    "keyRelease": "qtest_event",
    "click": "widget_activation",
    "animateClick": "widget_activation",
    "trigger": "widget_activation",
    "sendMsgToActiveView": "view_command",
}

_COMPONENT_ACTIONS: Mapping[str, str] = {
    "setText": "widget_state",
    "setValue": "widget_state",
    "setChecked": "widget_state",
    "setCurrentIndex": "widget_state",
    "setCurrentText": "widget_state",
    "setPlainText": "widget_state",
    "selectAll": "widget_selection",
    "showDialog": "component_dialog_control",
    "closeDialog": "component_dialog_control",
    "accept": "component_dialog_control",
    "reject": "component_dialog_control",
}

_GUI_API_ACTIONS: Mapping[str, str] = {
    "addSelection": "selection_mutation",
    "clearSelection": "selection_mutation",
    "removeSelection": "selection_mutation",
    "setEdit": "edit_mode",
    "resetEdit": "edit_mode",
    "activateView": "view_activation",
    "setActiveObject": "view_activation",
    "setNavigationType": "view_configuration",
    "addWorkbench": "workbench_registry",
    "removeWorkbench": "workbench_registry",
    "addCommand": "command_registry",
    "removeCommand": "command_registry",
    "addDocumentObserver": "gui_observer_registry",
    "removeDocumentObserver": "gui_observer_registry",
    "SendMsgToActiveView": "view_command",
    "sendMsgToActiveView": "view_command",
    "showDialog": "dialog_control",
    "closeDialog": "dialog_control",
    "accept": "dialog_control",
    "reject": "dialog_control",
}

_ASSET_SUFFIXES = {
    ".fcstd",
    ".step",
    ".stp",
    ".iges",
    ".igs",
    ".stl",
    ".obj",
    ".brep",
    ".dxf",
    ".svg",
}


def _sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _sha256_json(value: Any) -> str:
    payload = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return _sha256_bytes(payload)


def _json_text(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_json_text(value), encoding="utf-8")


def _source_id(relative_path: Path, class_name: str, method_name: str) -> str:
    raw = "_".join((str(relative_path.with_suffix("")), class_name, method_name))
    readable = _SAFE_ID.sub("_", raw.lower()).strip("_")
    suffix = _sha256_bytes(raw.encode("utf-8"))[:12]
    return f"freecad_{readable}_{suffix}"


def _python_module(relative_path: Path) -> str:
    parts = relative_path.with_suffix("").parts
    if len(parts) >= 4 and parts[:2] == ("src", "Mod"):
        module_parts = parts[3:]
    else:
        module_parts = parts
    if not module_parts:
        raise ValueError(f"cannot derive Python module from {relative_path}")
    return ".".join(module_parts)


def _call_name(call: ast.Call) -> str:
    if isinstance(call.func, ast.Attribute):
        return call.func.attr
    if isinstance(call.func, ast.Name):
        return call.func.id
    return ""


def _qualified_call(call: ast.Call) -> str:
    try:
        return ast.unparse(call.func)
    except (AttributeError, ValueError):
        return _call_name(call)


def _is_gui_qualified(qualified: str) -> bool:
    normalized = qualified.replace(" ", "")
    return (
        "FreeCADGui" in normalized
        or normalized.startswith("Gui.")
        or ".Gui." in normalized
        or normalized.startswith("FreeCAD.Gui.")
        or normalized.startswith("App.Gui.")
    )


def _source_segment(source: str, node: ast.AST) -> str:
    return ast.get_source_segment(source, node) or ast.unparse(node)


def _method_map(class_node: ast.ClassDef) -> dict[str, ast.FunctionDef]:
    return {
        node.name: node
        for node in class_node.body
        if isinstance(node, ast.FunctionDef)
    }


def _reachable_helpers(
    selected: ast.FunctionDef, methods: Mapping[str, ast.FunctionDef]
) -> list[ast.FunctionDef]:
    result: list[ast.FunctionDef] = []
    visited = {selected.name}
    queue = [selected]
    while queue:
        method = queue.pop(0)
        for node in ast.walk(method):
            if not isinstance(node, ast.Call):
                continue
            function = node.func
            if not (
                isinstance(function, ast.Attribute)
                and isinstance(function.value, ast.Name)
                and function.value.id == "self"
            ):
                continue
            helper_name = function.attr
            if helper_name in methods and helper_name not in visited:
                visited.add(helper_name)
                helper = methods[helper_name]
                result.append(helper)
                queue.append(helper)
    return result


def _test_methods(
    tree: ast.Module,
) -> tuple[list[tuple[ast.ClassDef, ast.FunctionDef]], list[dict[str, Any]]]:
    visible_classes: dict[str, ast.ClassDef] = {}
    shadowed: list[dict[str, Any]] = []
    for node in tree.body:
        if not isinstance(node, ast.ClassDef):
            continue
        previous = visible_classes.get(node.name)
        if previous is not None:
            for method in previous.body:
                if isinstance(method, ast.FunctionDef) and method.name.startswith("test"):
                    shadowed.append(
                        {
                            "class_name": previous.name,
                            "method_name": method.name,
                            "line": method.lineno,
                            "reason": "shadowed_class_definition",
                        }
                    )
        visible_classes[node.name] = node

    result: list[tuple[ast.ClassDef, ast.FunctionDef]] = []
    for class_node in sorted(visible_classes.values(), key=lambda item: item.lineno):
        visible_methods: dict[str, ast.FunctionDef] = {}
        for method in class_node.body:
            if not isinstance(method, ast.FunctionDef) or not method.name.startswith("test"):
                continue
            previous = visible_methods.get(method.name)
            if previous is not None:
                shadowed.append(
                    {
                        "class_name": class_node.name,
                        "method_name": previous.name,
                        "line": previous.lineno,
                        "reason": "shadowed_method_definition",
                    }
                )
            visible_methods[method.name] = method
        result.extend(
            (class_node, method)
            for method in sorted(visible_methods.values(), key=lambda item: item.lineno)
        )
    return result, shadowed


def _file_has_gui_markers(source: str) -> bool:
    return any(marker in source for marker in _GUI_SOURCE_MARKERS)


def _extract_actions(
    methods: Iterable[ast.FunctionDef], source: str
) -> list[dict[str, Any]]:
    rows: list[tuple[int, int, int, str, ast.Call, str, str]] = []
    for method_index, method in enumerate(methods):
        for node in ast.walk(method):
            if not isinstance(node, ast.Call):
                continue
            name = _call_name(node)
            qualified = _qualified_call(node)
            if name in _FULL_APP_ACTIONS:
                tier = "full_app"
                family = _FULL_APP_ACTIONS[name]
            elif name in _GUI_API_ACTIONS and _is_gui_qualified(qualified):
                tier = "full_app"
                family = _GUI_API_ACTIONS[name]
            elif name in _COMPONENT_ACTIONS:
                tier = "component"
                family = _COMPONENT_ACTIONS[name]
            else:
                continue
            rows.append(
                (
                    method_index,
                    node.lineno,
                    node.col_offset,
                    method.name,
                    node,
                    tier,
                    family,
                )
            )
    rows.sort(key=lambda row: row[:3])
    result = []
    for index, (_, _, _, origin, node, tier, family) in enumerate(rows, start=1):
        literal_arguments = []
        for position, argument in enumerate(node.args):
            try:
                value = ast.literal_eval(argument)
            except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
                continue
            if isinstance(value, (str, int, float, bool)) or value is None:
                literal_arguments.append({"position": position, "value": value})
        result.append(
            {
                "action_id": f"act_{index:03d}",
                "origin_method": origin,
                "line": node.lineno,
                "call": _call_name(node),
                "qualified_call": qualified,
                "expression": _source_segment(source, node),
                "tier": tier,
                "family": family,
                "literal_arguments": literal_arguments,
            }
        )
    return result


def _extract_assertions(
    methods: Iterable[ast.FunctionDef], source: str
) -> list[dict[str, Any]]:
    rows: list[tuple[int, int, int, str, ast.AST, str]] = []
    for method_index, method in enumerate(methods):
        for node in ast.walk(method):
            if isinstance(node, ast.Call) and _call_name(node).startswith("assert"):
                rows.append(
                    (
                        method_index,
                        node.lineno,
                        node.col_offset,
                        method.name,
                        node,
                        _call_name(node),
                    )
                )
            elif isinstance(node, ast.Assert):
                rows.append(
                    (
                        method_index,
                        node.lineno,
                        node.col_offset,
                        method.name,
                        node,
                        "assert_statement",
                    )
                )
    rows.sort(key=lambda row: row[:3])
    return [
        {
            "assertion_id": f"assert_{index:03d}",
            "origin_method": origin,
            "line": node.lineno,
            "operator": operator,
            "expression": _source_segment(source, node),
        }
        for index, (_, _, _, origin, node, operator) in enumerate(rows, start=1)
    ]


def _literal_assets(methods: Iterable[ast.FunctionDef]) -> list[str]:
    result: set[str] = set()
    for method in methods:
        for node in ast.walk(method):
            if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
                continue
            candidate = node.value.strip()
            if Path(candidate).suffix.lower() in _ASSET_SUFFIXES:
                result.add(candidate)
    return sorted(result)


def _operation_family(actions: Iterable[Mapping[str, Any]]) -> str:
    prefixes: list[str] = []
    for action in actions:
        for argument in action.get("literal_arguments", []):
            value = argument.get("value")
            if not isinstance(value, str) or "_" not in value:
                continue
            prefixes.append(value.split("_", 1)[0].lower())
    if prefixes and len(set(prefixes)) == 1:
        return prefixes[0]
    families = sorted({str(action.get("family", "")) for action in actions if action.get("family")})
    return families[0] if len(families) == 1 else "mixed_or_unresolved"


def _classification(actions: list[dict[str, Any]], assertion_count: int) -> str:
    full_app = any(action["tier"] == "full_app" for action in actions)
    component = any(action["tier"] == "component" for action in actions)
    if full_app and assertion_count:
        return "full_app_gui_action_candidate"
    if full_app:
        return "gui_action_without_assertion"
    if component and assertion_count:
        return "component_gui_action_candidate"
    if component:
        return "component_action_without_assertion"
    return "gui_reference_without_action"


@dataclass(frozen=True)
class InventoryBuild:
    inventory: dict[str, Any]
    eligible_records: list[dict[str, Any]]
    exclusions: list[dict[str, Any]]


def build_freecad_source_inventory(source_root: Path) -> InventoryBuild:
    source_root = source_root.resolve()
    records: list[dict[str, Any]] = []
    failures: list[dict[str, str]] = []
    shadowed_definitions: list[dict[str, Any]] = []
    gui_python_files = 0
    all_python_files = 0
    for source_path in sorted(source_root.rglob("*.py")):
        all_python_files += 1
        try:
            source_bytes = source_path.read_bytes()
            source = source_bytes.decode("utf-8")
        except UnicodeDecodeError as exc:
            failures.append(
                {
                    "relative_path": source_path.relative_to(source_root).as_posix(),
                    "failure_reason": f"source_decode_failed: {exc}",
                }
            )
            continue
        if not _file_has_gui_markers(source):
            continue
        try:
            tree = ast.parse(source, filename=str(source_path))
        except SyntaxError as exc:
            failures.append(
                {
                    "relative_path": source_path.relative_to(source_root).as_posix(),
                    "failure_reason": f"source_parse_failed: {exc}",
                }
            )
            continue
        test_methods, file_shadowed = _test_methods(tree)
        if not test_methods:
            continue
        gui_python_files += 1
        file_hash = _sha256_bytes(source_bytes)
        relative_path = source_path.relative_to(source_root)
        shadowed_definitions.extend(
            {"relative_path": relative_path.as_posix(), **item}
            for item in file_shadowed
        )
        for class_node, method in test_methods:
            methods = _method_map(class_node)
            helpers = _reachable_helpers(method, methods)
            analyzed = [method, *helpers]
            actions = _extract_actions(analyzed, source)
            assertions = _extract_assertions(analyzed, source)
            method_source = _source_segment(source, method)
            classification = _classification(actions, len(assertions))
            python_module = _python_module(relative_path)
            record = {
                "source_id": _source_id(relative_path, class_node.name, method.name),
                "relative_path": relative_path.as_posix(),
                "module": python_module,
                "class_name": class_node.name,
                "method_name": method.name,
                "test_symbol": f"{class_node.name}.{method.name}",
                "runner_selector_candidate": (
                    f"{python_module}.{class_node.name}.{method.name}"
                ),
                "source_start_line": method.lineno,
                "source_end_line": method.end_lineno,
                "source_sha256": file_hash,
                "source_method_sha256": _sha256_bytes(method_source.encode("utf-8")),
                "class_bases": [ast.unparse(base) for base in class_node.bases],
                "reachable_helpers": [helper.name for helper in helpers],
                "actions": actions,
                "assertions": assertions,
                "literal_seed_assets": _literal_assets(analyzed),
                "action_count": len(actions),
                "full_app_action_count": sum(
                    action["tier"] == "full_app" for action in actions
                ),
                "component_action_count": sum(
                    action["tier"] == "component" for action in actions
                ),
                "assertion_count": len(assertions),
                "classification": classification,
                "operation_family_hint": _operation_family(actions),
            }
            records.append(record)

    records.sort(key=lambda item: item["source_id"])
    ids = [record["source_id"] for record in records]
    if len(ids) != len(set(ids)):
        raise ValueError("FreeCAD source inventory generated duplicate source IDs")
    eligible = [
        record
        for record in records
        if record["classification"] == "full_app_gui_action_candidate"
    ]
    exclusions = [
        {
            "source_id": record["source_id"],
            "relative_path": record["relative_path"],
            "class_name": record["class_name"],
            "method_name": record["method_name"],
            "reason": record["classification"],
        }
        for record in records
        if record["classification"] != "full_app_gui_action_candidate"
    ]
    metrics = {
        "all_python_files": all_python_files,
        "gui_test_files": gui_python_files,
        "pre_filter_test_methods": len(records),
        "full_app_gui_action_candidates": len(eligible),
        "component_gui_action_candidates": sum(
            record["classification"] == "component_gui_action_candidate"
            for record in records
        ),
        "gui_action_without_assertion": sum(
            record["classification"] == "gui_action_without_assertion"
            for record in records
        ),
        "gui_reference_without_action": sum(
            record["classification"] == "gui_reference_without_action"
            for record in records
        ),
        "parse_or_decode_failures": len(failures),
        "shadowed_test_definitions": len(shadowed_definitions),
    }
    inventory = {
        "schema_version": SCHEMA_VERSION,
        "app": APP_ID,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "source_root": ".",
        "selection_policy": (
            "all class-level test* methods in Python files with FreeCAD GUI/Qt "
            "markers; full-app membership requires a vocabulary-defined GUI "
            "action and at least one source assertion; no runtime, LLM, expected "
            "value, external CLI, or migration outcome is consulted"
        ),
        "records": records,
        "file_failures": failures,
        "shadowed_definitions": shadowed_definitions,
        "metrics": metrics,
    }
    inventory["inventory_sha256"] = _sha256_json(
        {
            "records": records,
            "file_failures": failures,
            "shadowed_definitions": shadowed_definitions,
        }
    )
    return InventoryBuild(inventory, eligible, exclusions)


def _git_value(source_root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(source_root), *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def build_freecad_case_capsules(source_root: Path, output_root: Path) -> dict[str, Any]:
    source_root = source_root.resolve()
    output_root = output_root.resolve()
    if output_root.exists():
        raise FileExistsError(f"refusing to overwrite capsule root: {output_root}")
    build = build_freecad_source_inventory(source_root)
    if build.inventory["file_failures"]:
        raise ValueError("FreeCAD source inventory contains parse/decode failures")
    output_root.mkdir(parents=True)
    case_rows = []
    for record in build.eligible_records:
        case_id = record["source_id"]
        case_dir = output_root / "cases" / case_id
        manifest = {
            "schema_version": SCHEMA_VERSION,
            "case_id": case_id,
            "app": APP_ID,
            "source": {
                key: record[key]
                for key in (
                    "relative_path",
                    "module",
                    "class_name",
                    "method_name",
                    "test_symbol",
                    "runner_selector_candidate",
                    "source_start_line",
                    "source_end_line",
                    "source_sha256",
                    "source_method_sha256",
                )
            },
            "static_qualification": {
                "classification": record["classification"],
                "operation_family_hint": record["operation_family_hint"],
                "dynamic_runner_verified": False,
            },
        }
        context = {
            "schema_version": SCHEMA_VERSION,
            "case_id": case_id,
            "app": APP_ID,
            "class_bases": record["class_bases"],
            "reachable_helpers": record["reachable_helpers"],
            "source_action_evidence": record["actions"],
            "source_assertion_evidence": record["assertions"],
            "seed_asset_literals": record["literal_seed_assets"],
            "leakage_contract": {
                "command_generation_allowed": ["source_action_evidence"],
                "oracle_only": ["source_assertion_evidence"],
                "forbidden": [
                    "gui_post_state",
                    "migration_status",
                    "certificate_result",
                    "external_cli_implementation",
                    "benchmark_verifier",
                ],
            },
        }
        manifest_path = case_dir / "MANIFEST.json"
        context_path = case_dir / "CONTEXT.json"
        _write_json(manifest_path, manifest)
        _write_json(context_path, context)
        case_rows.append(
            {
                "case_id": case_id,
                "manifest": f"cases/{case_id}/MANIFEST.json",
                "manifest_sha256": _sha256_bytes(manifest_path.read_bytes()),
                "context": f"cases/{case_id}/CONTEXT.json",
                "context_sha256": _sha256_bytes(context_path.read_bytes()),
                "runner_selector_candidate": record["runner_selector_candidate"],
            }
        )
    case_index = {
        "schema_version": SCHEMA_VERSION,
        "app": APP_ID,
        "case_count": len(case_rows),
        "cases": case_rows,
        "case_index_sha256": _sha256_json(case_rows),
    }
    identity = {
        "schema_version": SCHEMA_VERSION,
        "app": APP_ID,
        "corpus": "Official FreeCAD GUI tests",
        "freecad_version": _git_value(source_root, "describe", "--tags", "--exact-match"),
        "source_revision": _git_value(source_root, "rev-parse", "HEAD"),
        "inventory_sha256": build.inventory["inventory_sha256"],
    }
    summary = {
        "schema_version": SCHEMA_VERSION,
        "status": "pass",
        "app": APP_ID,
        "case_count": len(case_rows),
        "test_file_count": len(
            {record["relative_path"] for record in build.eligible_records}
        ),
        "excluded_methods": len(build.exclusions),
        "inventory_sha256": build.inventory["inventory_sha256"],
        "case_index_sha256": case_index["case_index_sha256"],
        "copied_source_files": 0,
        "controls": {
            "gui_runs": 0,
            "cli_runs": 0,
            "llm_calls": 0,
            "dynamic_outcomes_read": 0,
            "external_cli_inputs": 0,
            "case_specific_rules": 0,
        },
    }
    _write_json(output_root / "CORPUS_IDENTITY.json", identity)
    _write_json(output_root / "SOURCE_INVENTORY.json", build.inventory)
    _write_json(output_root / "CASE_INDEX.json", case_index)
    _write_json(output_root / "EXCLUSIONS.json", build.exclusions)
    _write_json(output_root / "GENERATION_SUMMARY.json", summary)
    return summary


def validate_freecad_case_capsules(capsule_root: Path) -> dict[str, Any]:
    capsule_root = capsule_root.resolve()
    errors: list[str] = []
    required = (
        "CORPUS_IDENTITY.json",
        "SOURCE_INVENTORY.json",
        "CASE_INDEX.json",
        "EXCLUSIONS.json",
        "GENERATION_SUMMARY.json",
    )
    for name in required:
        if not (capsule_root / name).is_file():
            errors.append(f"missing {name}")
    if errors:
        return {"status": "fail", "case_count": 0, "errors": errors}
    identity = json.loads((capsule_root / "CORPUS_IDENTITY.json").read_text())
    inventory = json.loads((capsule_root / "SOURCE_INVENTORY.json").read_text())
    index = json.loads((capsule_root / "CASE_INDEX.json").read_text())
    summary = json.loads((capsule_root / "GENERATION_SUMMARY.json").read_text())
    rows = index.get("cases", [])
    if index.get("case_count") != len(rows):
        errors.append("CASE_INDEX case_count mismatch")
    if _sha256_json(rows) != index.get("case_index_sha256"):
        errors.append("CASE_INDEX hash mismatch")
    if summary.get("case_count") != len(rows):
        errors.append("GENERATION_SUMMARY case_count mismatch")
    if identity.get("inventory_sha256") != inventory.get("inventory_sha256"):
        errors.append("identity/inventory hash mismatch")
    for row in rows:
        for key in ("manifest", "context"):
            path = capsule_root / row[key]
            if not path.is_file():
                errors.append(f"missing case artifact: {row[key]}")
                continue
            if _sha256_bytes(path.read_bytes()) != row[f"{key}_sha256"]:
                errors.append(f"case artifact hash mismatch: {row[key]}")
    return {"status": "pass" if not errors else "fail", "case_count": len(rows), "errors": errors}


__all__ = [
    "APP_ID",
    "InventoryBuild",
    "build_freecad_case_capsules",
    "build_freecad_source_inventory",
    "validate_freecad_case_capsules",
]
