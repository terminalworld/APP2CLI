from __future__ import annotations

import ast
import hashlib
import json
from pathlib import Path
from typing import Any

from generation_pipeline.analysis import call_name, source_segment
from generation_pipeline.contracts import ContractError


ACTION_CALLS = {
    "executeAction",
    "executeCommand",
    "executeCommandWithParameters",
    "execute_blocking_action",
    "execute_dialog_through_action",
    "execute_dialog_through_command",
    "select_by_text",
    "select_pos",
    "setPropertyValue",
    "setString",
    "type_text",
}

FIXTURE_CALLS = {
    "create_doc_in_start_center",
    "load_empty_file",
    "load_file",
}


def _literal(node: ast.AST) -> tuple[bool, Any]:
    try:
        return True, ast.literal_eval(node)
    except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
        return False, None


def _qualified_call_name(call: ast.Call) -> str:
    return ast.unparse(call.func)


def _find_class_and_method(
    tree: ast.Module, class_name: str, method_name: str
) -> tuple[ast.ClassDef, ast.FunctionDef]:
    classes = [
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == class_name
    ]
    if len(classes) != 1:
        raise ContractError(
            f"Expected one class {class_name!r}, found {len(classes)}"
        )
    methods = [
        node
        for node in classes[0].body
        if isinstance(node, ast.FunctionDef) and node.name == method_name
    ]
    if len(methods) != 1:
        raise ContractError(
            f"Expected one method {class_name}.{method_name}, found "
            f"{len(methods)}"
        )
    return classes[0], methods[0]


def _method_map(class_node: ast.ClassDef) -> dict[str, ast.FunctionDef]:
    return {
        node.name: node
        for node in class_node.body
        if isinstance(node, ast.FunctionDef)
    }


def _reachable_helpers(
    selected: ast.FunctionDef, methods: dict[str, ast.FunctionDef]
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


def _extract_fixtures(method: ast.FunctionDef, source: str) -> list[dict[str, Any]]:
    fixtures = []
    for node in ast.walk(method):
        if not isinstance(node, ast.Call) or call_name(node) not in FIXTURE_CALLS:
            continue
        fixtures.append(
            {
                "kind": call_name(node),
                "line": node.lineno,
                "expression": source_segment(source, node),
                "uses_external_data": any(
                    isinstance(child, ast.Call)
                    and call_name(child) == "get_url_for_data_file"
                    for child in ast.walk(node)
                ),
            }
        )
    fixtures.sort(key=lambda item: (item["line"], item["expression"]))
    return fixtures


def _extract_actions(
    methods: list[ast.FunctionDef], source: str
) -> list[dict[str, Any]]:
    rows: list[tuple[int, int, int, str, ast.Call]] = []
    for method_index, method in enumerate(methods):
        for node in ast.walk(method):
            if isinstance(node, ast.Call) and call_name(node) in ACTION_CALLS:
                rows.append(
                    (
                        method_index,
                        node.lineno,
                        node.col_offset,
                        method.name,
                        node,
                    )
                )
    rows.sort(key=lambda row: row[:3])
    return [
        {
            "action_id": f"act_{index:03d}",
            "origin_method": method_name,
            "line": node.lineno,
            "call": call_name(node),
            "qualified_call": _qualified_call_name(node),
            "expression": source_segment(source, node),
        }
        for index, (_, _, _, method_name, node) in enumerate(rows, start=1)
    ]


def _assertion_record(
    assertion_id: str,
    method_name: str,
    call: ast.Call,
    source: str,
) -> dict[str, Any]:
    operator = call_name(call)
    argument_expressions = [source_segment(source, arg) for arg in call.args]
    expected_known = False
    expected: Any = None
    expected_argument: int | None = None
    actual_expression: str | None = None

    if operator in {"assertTrue", "assertFalse"} and call.args:
        expected_known = True
        expected = operator == "assertTrue"
        actual_expression = argument_expressions[0]
    elif operator in {"assertEqual", "assertNotEqual"} and len(call.args) >= 2:
        candidates = []
        for index, argument in enumerate(call.args[:2]):
            known, value = _literal(argument)
            if known:
                candidates.append((index, value))
        if len(candidates) == 1:
            expected_argument, expected = candidates[0]
            expected_known = True
            actual_expression = argument_expressions[1 - expected_argument]

    return {
        "assertion_id": assertion_id,
        "origin_method": method_name,
        "line": call.lineno,
        "operator": operator,
        "expression": source_segment(source, call),
        "argument_expressions": argument_expressions,
        "expected_known": expected_known,
        "expected": expected,
        "expected_argument": expected_argument,
        "actual_expression": actual_expression,
    }


def _extract_assertions(
    methods: list[ast.FunctionDef], source: str
) -> list[dict[str, Any]]:
    rows: list[tuple[int, int, int, str, ast.Call]] = []
    for method_index, method in enumerate(methods):
        for node in ast.walk(method):
            if isinstance(node, ast.Call) and call_name(node).startswith("assert"):
                rows.append(
                    (
                        method_index,
                        node.lineno,
                        node.col_offset,
                        method.name,
                        node,
                    )
                )
    rows.sort(key=lambda row: row[:3])
    return [
        _assertion_record(
            f"assert_{index:03d}", method_name, node, source
        )
        for index, (_, _, _, method_name, node) in enumerate(rows, start=1)
    ]


def _extract_helper_calls(
    selected: ast.FunctionDef,
    helpers: list[ast.FunctionDef],
    source: str,
) -> list[dict[str, Any]]:
    helper_names = {helper.name for helper in helpers}
    calls = []
    for node in ast.walk(selected):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        if not (
            isinstance(node.func.value, ast.Name)
            and node.func.value.id == "self"
            and node.func.attr in helper_names
        ):
            continue
        calls.append(
            {
                "callee": node.func.attr,
                "line": node.lineno,
                "expression": source_segment(source, node),
                "argument_expressions": [
                    source_segment(source, arg) for arg in node.args
                ],
            }
        )
    calls.sort(key=lambda item: (item["line"], item["expression"]))
    return calls


class UpstreamStaticAnalysisAgent:
    def run(self, cohort_path: Path, project_root: Path) -> dict[str, Any]:
        cohort = json.loads(cohort_path.read_text(encoding="utf-8"))
        if cohort.get("schema_version") != 1:
            raise ContractError("cohort.schema_version must equal 1")
        source_root = project_root / cohort["source_root"]
        cases = []
        seen_case_ids: set[str] = set()
        for selection in cohort.get("cases", []):
            case_id = selection.get("case_id")
            if not isinstance(case_id, str) or not case_id:
                raise ContractError("Every cohort case needs a non-empty case_id")
            if case_id in seen_case_ids:
                raise ContractError(f"Duplicate cohort case_id: {case_id}")
            seen_case_ids.add(case_id)

            relative_path = Path(selection["path"])
            if relative_path.is_absolute() or ".." in relative_path.parts:
                raise ContractError(f"Unsafe cohort source path: {relative_path}")
            source_path = source_root / relative_path
            if not source_path.is_file():
                raise FileNotFoundError(f"Held-out source missing: {source_path}")
            source = source_path.read_text(encoding="utf-8")
            tree = ast.parse(source, filename=str(source_path))
            class_node, selected = _find_class_and_method(
                tree, selection["class_name"], selection["method_name"]
            )
            methods = _method_map(class_node)
            helpers = _reachable_helpers(selected, methods)
            analyzed_methods = [selected, *helpers]
            assertions = _extract_assertions(analyzed_methods, source)
            actions = _extract_actions(analyzed_methods, source)
            if not assertions:
                raise ContractError(f"{case_id}: selected test has no assertions")
            cases.append(
                {
                    "case_id": case_id,
                    "selection_role": selection["selection_role"],
                    "source": {
                        "relative_path": str(relative_path),
                        "sha256": hashlib.sha256(source.encode("utf-8")).hexdigest(),
                        "class_name": class_node.name,
                        "method_name": selected.name,
                        "source_test": f"{class_node.name}.{selected.name}",
                        "method_code": source_segment(source, selected),
                        "helper_code": {
                            helper.name: source_segment(source, helper)
                            for helper in helpers
                        },
                    },
                    "fixtures": _extract_fixtures(selected, source),
                    "helper_calls": _extract_helper_calls(
                        selected, helpers, source
                    ),
                    "actions": actions,
                    "assertions": assertions,
                }
            )

        if len(cases) != 5:
            raise ContractError(f"Held-out cohort must contain 5 cases, got {len(cases)}")
        return {
            "schema_version": 2,
            "mode": "source_only",
            "cohort_file": str(cohort_path),
            "source_root": str(source_root),
            "revisions": {
                "libreoffice": cohort["libreoffice_revision"],
                "cli_anything": cohort["cli_anything_revision"],
            },
            "cases": cases,
            "metrics": {
                "cases": len(cases),
                "actions": sum(len(case["actions"]) for case in cases),
                "assertions": sum(len(case["assertions"]) for case in cases),
                "assertions_with_static_expected": sum(
                    assertion["expected_known"]
                    for case in cases
                    for assertion in case["assertions"]
                ),
                "assertions_without_static_expected": sum(
                    not assertion["expected_known"]
                    for case in cases
                    for assertion in case["assertions"]
                ),
                "external_fixture_cases": sum(
                    any(fixture["uses_external_data"] for fixture in case["fixtures"])
                    for case in cases
                ),
            },
        }
