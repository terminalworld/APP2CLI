from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import Any

from generation_pipeline.contracts import ContractError


def load_gui_observations(path: Path) -> dict[str, dict[str, Any]]:
    observations: dict[str, dict[str, Any]] = {}
    for line_number, line in enumerate(
        path.read_text(encoding="utf-8").splitlines(), start=1
    ):
        if not line.strip():
            continue
        record = json.loads(line)
        case_id = record.get("case_id")
        obligations = record.get("obligations")
        if not isinstance(case_id, str) or not isinstance(obligations, dict):
            raise ContractError(
                f"Invalid GUI observation at {path}:{line_number}"
            )
        if case_id in observations:
            raise ContractError(f"Duplicate GUI observation: {case_id}")
        observations[case_id] = obligations
    return observations


def call_name(call: ast.Call) -> str:
    function = call.func
    if isinstance(function, ast.Name):
        return function.id
    if isinstance(function, ast.Attribute):
        return function.attr
    return ""


def source_segment(source: str, node: ast.AST) -> str:
    return ast.get_source_segment(source, node) or ast.unparse(node)


def record_call(method: ast.FunctionDef) -> ast.Call:
    matches = [
        node
        for node in ast.walk(method)
        if isinstance(node, ast.Call) and call_name(node) == "record_observation"
    ]
    if len(matches) != 1:
        raise ContractError(
            f"{method.name} must contain exactly one record_observation call"
        )
    return matches[0]


def extract_case(
    *,
    class_name: str,
    method: ast.FunctionDef,
    source: str,
    observations: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    record = record_call(method)
    if len(record.args) != 2 or not isinstance(record.args[0], ast.Constant):
        raise ContractError(f"{method.name}: unsupported record_observation syntax")
    case_id = record.args[0].value
    if not isinstance(case_id, str) or case_id not in observations:
        raise ContractError(f"{method.name}: no recorded GUI observation for {case_id}")
    obligation_dict = record.args[1]
    if not isinstance(obligation_dict, ast.Dict):
        raise ContractError(f"{method.name}: obligations must be a dictionary")
    obligation_names = []
    expressions: dict[str, str] = {}
    for key, value in zip(obligation_dict.keys, obligation_dict.values):
        if not isinstance(key, ast.Constant) or not isinstance(key.value, str):
            raise ContractError(f"{method.name}: obligation names must be strings")
        obligation_names.append(key.value)
        expressions[key.value] = source_segment(source, value)
    expected = observations[case_id]
    if set(obligation_names) != set(expected):
        raise ContractError(
            f"{method.name}: source obligations {obligation_names} do not match "
            f"GUI observations {sorted(expected)}"
        )

    action_calls = []
    assertions = []
    for node in ast.walk(method):
        if not isinstance(node, ast.Call):
            continue
        name = call_name(node)
        if name in {"type_text", "executeCommand"}:
            action_calls.append((node.lineno, source_segment(source, node)))
        if name.startswith("assert"):
            assertions.append((node.lineno, source_segment(source, node)))
    action_calls.sort()
    assertions.sort()
    assertion_text = [text for _, text in assertions]
    obligations = [
        {
            "name": name,
            "expected": expected[name],
            "source_expression": expressions[name],
            "source_assertions": assertion_text,
            "value_provenance": "recorded_gui_observation",
        }
        for name in obligation_names
    ]
    return {
        "case_id": case_id,
        "source_test": f"{class_name}.{method.name}",
        "gui_actions": [text for _, text in action_calls],
        "source_assertions": assertion_text,
        "obligations": obligations,
    }


class StaticAnalysisAgent:
    def run(self, source_path: Path, observations_path: Path) -> dict[str, Any]:
        source = source_path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(source_path))
        observations = load_gui_observations(observations_path)
        cases = []
        for node in tree.body:
            if not isinstance(node, ast.ClassDef):
                continue
            for child in node.body:
                if isinstance(child, ast.FunctionDef) and child.name.startswith(
                    "test_"
                ):
                    cases.append(
                        extract_case(
                            class_name=node.name,
                            method=child,
                            source=source,
                            observations=observations,
                        )
                    )
        cases.sort(key=lambda case: case["source_test"])
        extracted_ids = {case["case_id"] for case in cases}
        if extracted_ids != set(observations):
            raise ContractError(
                f"Extracted cases {sorted(extracted_ids)} do not match recorded "
                f"cases {sorted(observations)}"
            )
        return {
            "schema_version": 1,
            "source_file": str(source_path),
            "observation_file": str(observations_path),
            "cases": cases,
            "metrics": {
                "cases": len(cases),
                "obligations": sum(len(case["obligations"]) for case in cases),
            },
        }
