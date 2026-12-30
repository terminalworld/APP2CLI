from __future__ import annotations

import ast
from copy import deepcopy
import json
from pathlib import Path
import re
from typing import Any, Iterable


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCHEMA_PATH = (
    PROJECT_ROOT
    / "writer_harness/task_spec_schema_v3.json"
)

_IDENTIFIER = re.compile(r"^[a-z][a-z0-9_]*$")
_CAPABILITY = re.compile(r"^[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+$")
_OBSERVER = re.compile(r"^[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)*$")
_VALUE_TYPES = {"string", "integer", "number", "boolean", "null", "json"}
_COMPARISONS = {
    "equals",
    "not_equals",
    "contains",
    "not_contains",
    "matches",
    "exists",
    "not_exists",
    "greater_than",
    "greater_or_equal",
    "less_than",
    "less_or_equal",
}


class TaskSpecV3Error(ValueError):
    pass


def _typed_literal(node: ast.AST) -> dict[str, str] | None:
    try:
        value = ast.literal_eval(node)
    except (ValueError, TypeError):
        return None
    if isinstance(value, bool):
        return {"value_type": "boolean", "value": str(value).lower()}
    if isinstance(value, int):
        return {"value_type": "integer", "value": str(value)}
    if isinstance(value, str):
        return {"value_type": "string", "value": value}
    if value is None:
        return {"value_type": "null", "value": "null"}
    return None


def _calc_cell_string_oracle(source_assertion: str) -> dict[str, Any] | None:
    try:
        tree = ast.parse(source_assertion)
    except SyntaxError:
        return None
    calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)]
    assertion = next(
        (
            node
            for node in calls
            if isinstance(node.func, ast.Attribute)
            and node.func.attr == "assertEqual"
            and len(node.args) == 2
        ),
        None,
    )
    if assertion is None:
        return None
    for actual_index, expected_index in ((1, 0), (0, 1)):
        actual = assertion.args[actual_index]
        expected = _typed_literal(assertion.args[expected_index])
        if expected is None or not (
            isinstance(actual, ast.Call)
            and isinstance(actual.func, ast.Attribute)
            and actual.func.attr == "getString"
            and isinstance(actual.func.value, ast.Call)
        ):
            continue
        cell_call = actual.func.value
        if not (
            isinstance(cell_call.func, ast.Name)
            and cell_call.func.id == "get_cell_by_position"
            and len(cell_call.args) == 4
        ):
            continue
        coordinates = []
        for node in cell_call.args[1:]:
            value = _typed_literal(node)
            if value is None or value["value_type"] != "integer":
                break
            coordinates.append(value["value"])
        if len(coordinates) != 3:
            continue
        sheet, column, row = coordinates
        return {
            "kind": "spreadsheet_cell_string_equal",
            "observer": "spreadsheet_cell",
            "arguments": [
                {"name": "sheet", "value_type": "integer", "value": sheet},
                {"name": "column", "value_type": "integer", "value": column},
                {"name": "row", "value_type": "integer", "value": row},
            ],
            "projection": "string",
            "comparison": "equals",
            "expected": expected,
        }
    return None


def normalize_source_grounded_oracles(
    spec: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    normalized = deepcopy(spec)
    changes = []
    for index, checkpoint in enumerate(normalized.get("checkpoints", [])):
        replacement = _calc_cell_string_oracle(
            str(checkpoint.get("source_assertion", ""))
        )
        if replacement is None or checkpoint.get("oracle") == replacement:
            continue
        changes.append(
            {
                "field": f"checkpoints[{index}].oracle",
                "checkpoint_id": checkpoint.get("checkpoint_id"),
                "raw": deepcopy(checkpoint.get("oracle")),
                "normalized": deepcopy(replacement),
                "rule": "libreoffice_calc_get_cell_by_position_getString",
            }
        )
        checkpoint["oracle"] = replacement
    return normalized, {
        "schema_version": 1,
        "policy": "source_ast_public_helper_oracle_normalization",
        "changed": bool(changes),
        "changes": changes,
    }


def _require_object(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise TaskSpecV3Error(f"{label} must be an object")
    return value


def _require_exact_keys(
    value: dict[str, Any], required: Iterable[str], label: str
) -> None:
    required_set = set(required)
    actual = set(value)
    if actual != required_set:
        missing = sorted(required_set - actual)
        extra = sorted(actual - required_set)
        raise TaskSpecV3Error(
            f"{label} keys mismatch; missing={missing}, extra={extra}"
        )


def _require_string(value: Any, label: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str) or (not allow_empty and not value):
        raise TaskSpecV3Error(f"{label} must be a non-empty string")
    return value


def parse_typed_value(value: dict[str, Any], label: str = "value") -> Any:
    typed = _require_object(value, label)
    _require_exact_keys(typed, ("value_type", "value"), label)
    value_type = _require_string(typed["value_type"], f"{label}.value_type")
    raw = typed["value"]
    if value_type not in _VALUE_TYPES:
        raise TaskSpecV3Error(f"{label}.value_type is unsupported: {value_type}")
    if not isinstance(raw, str):
        raise TaskSpecV3Error(f"{label}.value must be a string")

    if value_type == "string":
        return raw
    if value_type == "integer":
        if re.fullmatch(r"-?(?:0|[1-9][0-9]*)", raw) is None:
            raise TaskSpecV3Error(f"{label} is not a canonical integer")
        return int(raw)
    if value_type == "number":
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise TaskSpecV3Error(f"{label} is not a JSON number") from exc
        if isinstance(parsed, bool) or not isinstance(parsed, (int, float)):
            raise TaskSpecV3Error(f"{label} is not a JSON number")
        return parsed
    if value_type == "boolean":
        if raw not in {"true", "false"}:
            raise TaskSpecV3Error(f"{label} boolean must be true or false")
        return raw == "true"
    if value_type == "null":
        if raw != "null":
            raise TaskSpecV3Error(f"{label} null must use literal null")
        return None

    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise TaskSpecV3Error(f"{label} contains invalid JSON") from exc


def encode_typed_value(value: Any) -> dict[str, str]:
    if value is None:
        return {"value_type": "null", "value": "null"}
    if isinstance(value, bool):
        return {"value_type": "boolean", "value": str(value).lower()}
    if isinstance(value, int):
        return {"value_type": "integer", "value": str(value)}
    if isinstance(value, float):
        return {
            "value_type": "number",
            "value": json.dumps(value, allow_nan=False),
        }
    if isinstance(value, str):
        return {"value_type": "string", "value": value}
    return {
        "value_type": "json",
        "value": json.dumps(value, sort_keys=True, separators=(",", ":")),
    }


def named_value(name: str, value: Any) -> dict[str, str]:
    encoded = encode_typed_value(value)
    return {"name": name, **encoded}


def parse_named_values(
    values: list[dict[str, Any]], label: str = "arguments"
) -> dict[str, Any]:
    if not isinstance(values, list):
        raise TaskSpecV3Error(f"{label} must be an array")
    parsed: dict[str, Any] = {}
    for index, item in enumerate(values):
        argument = _require_object(item, f"{label}[{index}]")
        _require_exact_keys(
            argument, ("name", "value_type", "value"), f"{label}[{index}]"
        )
        name = _require_string(argument["name"], f"{label}[{index}].name")
        if _IDENTIFIER.fullmatch(name) is None:
            raise TaskSpecV3Error(f"{label}[{index}].name is not snake_case")
        if name in parsed:
            raise TaskSpecV3Error(f"{label} contains duplicate name: {name}")
        parsed[name] = parse_typed_value(
            {"value_type": argument["value_type"], "value": argument["value"]},
            f"{label}[{index}]",
        )
    return parsed


def canonical_named_values(values: list[dict[str, Any]]) -> tuple[tuple[str, str], ...]:
    parsed = parse_named_values(values)
    return tuple(
        (name, json.dumps(value, sort_keys=True, separators=(",", ":")))
        for name, value in sorted(parsed.items())
    )


def provider_schema_with_source_locations(
    canonical_schema: dict[str, Any],
) -> dict[str, Any]:
    schema = deepcopy(canonical_schema)
    version = (
        schema.get("properties", {}).get("schema_version", {}).get("const")
    )
    if version != 3:
        return schema
    definitions = schema.get("$defs")
    if not isinstance(definitions, dict) or "source_evidence" not in definitions:
        raise TaskSpecV3Error("V3 schema is missing $defs.source_evidence")
    definitions["source_evidence"] = {
        "type": "object",
        "additionalProperties": False,
        "required": ["symbol", "start_line", "end_line"],
        "properties": {
            "symbol": {"type": "string", "minLength": 1},
            "start_line": {"type": "integer", "minimum": 1},
            "end_line": {"type": "integer", "minimum": 1},
        },
    }
    return schema


def _validate_evidence(value: Any, label: str) -> None:
    evidence = _require_object(value, label)
    _require_exact_keys(evidence, ("symbol", "snippet"), label)
    _require_string(evidence["symbol"], f"{label}.symbol")
    _require_string(evidence["snippet"], f"{label}.snippet")


def _validate_string_array(value: Any, label: str) -> None:
    if not isinstance(value, list):
        raise TaskSpecV3Error(f"{label} must be an array")
    for index, item in enumerate(value):
        _require_string(item, f"{label}[{index}]")


def validate_task_spec(spec: dict[str, Any]) -> None:
    document = _require_object(spec, "task_spec")
    top_keys = (
        "schema_version",
        "task_id",
        "app",
        "source_test",
        "seed_assets",
        "setup",
        "actions",
        "checkpoints",
        "teardown",
        "unresolved",
    )
    _require_exact_keys(document, top_keys, "task_spec")
    if document["schema_version"] != 3:
        raise TaskSpecV3Error("task_spec.schema_version must equal 3")
    task_id = _require_string(document["task_id"], "task_spec.task_id")
    app = _require_string(document["app"], "task_spec.app")
    if re.fullmatch(r"^[a-z0-9_]+$", task_id) is None:
        raise TaskSpecV3Error("task_spec.task_id is invalid")
    if re.fullmatch(r"^[a-z0-9_]+$", app) is None:
        raise TaskSpecV3Error("task_spec.app is invalid")
    _require_string(document["source_test"], "task_spec.source_test")
    for field in ("seed_assets", "setup", "teardown", "unresolved"):
        _validate_string_array(document[field], f"task_spec.{field}")

    actions = document["actions"]
    if not isinstance(actions, list) or not actions:
        raise TaskSpecV3Error("task_spec.actions must be a non-empty array")
    action_ids: set[str] = set()
    for index, raw_action in enumerate(actions):
        label = f"task_spec.actions[{index}]"
        action = _require_object(raw_action, label)
        _require_exact_keys(
            action,
            (
                "action_id",
                "capability",
                "operation_type",
                "arguments",
                "source_evidence",
            ),
            label,
        )
        action_id = _require_string(action["action_id"], f"{label}.action_id")
        capability = _require_string(action["capability"], f"{label}.capability")
        operation = _require_string(
            action["operation_type"], f"{label}.operation_type"
        )
        if _IDENTIFIER.fullmatch(action_id) is None:
            raise TaskSpecV3Error(f"{label}.action_id is not snake_case")
        if action_id in action_ids:
            raise TaskSpecV3Error(f"duplicate action_id: {action_id}")
        action_ids.add(action_id)
        if _CAPABILITY.fullmatch(capability) is None:
            raise TaskSpecV3Error(f"{label}.capability is invalid")
        if _IDENTIFIER.fullmatch(operation) is None:
            raise TaskSpecV3Error(f"{label}.operation_type is not snake_case")
        parse_named_values(action["arguments"], f"{label}.arguments")
        _validate_evidence(action["source_evidence"], f"{label}.source_evidence")

    checkpoints = document["checkpoints"]
    if not isinstance(checkpoints, list) or not checkpoints:
        raise TaskSpecV3Error("task_spec.checkpoints must be a non-empty array")
    checkpoint_ids: set[str] = set()
    for index, raw_checkpoint in enumerate(checkpoints):
        label = f"task_spec.checkpoints[{index}]"
        checkpoint = _require_object(raw_checkpoint, label)
        _require_exact_keys(
            checkpoint,
            (
                "checkpoint_id",
                "description",
                "source_assertion",
                "source_evidence",
                "oracle",
            ),
            label,
        )
        checkpoint_id = _require_string(
            checkpoint["checkpoint_id"], f"{label}.checkpoint_id"
        )
        if _IDENTIFIER.fullmatch(checkpoint_id) is None:
            raise TaskSpecV3Error(f"{label}.checkpoint_id is not snake_case")
        if checkpoint_id in checkpoint_ids:
            raise TaskSpecV3Error(f"duplicate checkpoint_id: {checkpoint_id}")
        checkpoint_ids.add(checkpoint_id)
        _require_string(checkpoint["description"], f"{label}.description")
        _require_string(
            checkpoint["source_assertion"], f"{label}.source_assertion"
        )
        _validate_evidence(
            checkpoint["source_evidence"], f"{label}.source_evidence"
        )

        oracle_label = f"{label}.oracle"
        oracle = _require_object(checkpoint["oracle"], oracle_label)
        _require_exact_keys(
            oracle,
            (
                "kind",
                "observer",
                "arguments",
                "projection",
                "comparison",
                "expected",
            ),
            oracle_label,
        )
        kind = _require_string(oracle["kind"], f"{oracle_label}.kind")
        observer = _require_string(
            oracle["observer"], f"{oracle_label}.observer"
        )
        if _IDENTIFIER.fullmatch(kind) is None:
            raise TaskSpecV3Error(f"{oracle_label}.kind is not snake_case")
        if _OBSERVER.fullmatch(observer) is None:
            raise TaskSpecV3Error(f"{oracle_label}.observer is invalid")
        parse_named_values(oracle["arguments"], f"{oracle_label}.arguments")
        _require_string(
            oracle["projection"],
            f"{oracle_label}.projection",
            allow_empty=True,
        )
        if oracle["comparison"] not in _COMPARISONS:
            raise TaskSpecV3Error(
                f"{oracle_label}.comparison is unsupported"
            )
        parse_typed_value(oracle["expected"], f"{oracle_label}.expected")


def _legacy_evidence(item: dict[str, Any], fallback_symbol: str) -> dict[str, str]:
    if "source_evidence" in item:
        return deepcopy(item["source_evidence"])
    snippet = (
        item.get("source_assertion")
        or item.get("expression")
        or item.get("description")
        or fallback_symbol
    )
    return {"symbol": fallback_symbol, "snippet": str(snippet)}


def upgrade_legacy_task_spec(spec: dict[str, Any]) -> dict[str, Any]:
    if spec.get("schema_version") == 3:
        upgraded = deepcopy(spec)
        validate_task_spec(upgraded)
        return upgraded

    actions = []
    for action in spec.get("actions", []):
        actions.append(
            {
                "action_id": action["action_id"],
                "capability": action["capability"],
                "operation_type": action["operation_type"],
                "arguments": [
                    named_value(name, value)
                    for name, value in action.get("arguments", {}).items()
                ],
                "source_evidence": _legacy_evidence(
                    action, action["action_id"]
                ),
            }
        )

    checkpoints = []
    for checkpoint in spec.get("checkpoints", []):
        legacy_oracle = checkpoint.get("oracle", {})
        if legacy_oracle.get("kind") != "table_cells_equal":
            raise TaskSpecV3Error(
                "legacy upgrade currently requires table_cells_equal"
            )
        checkpoints.append(
            {
                "checkpoint_id": checkpoint["checkpoint_id"],
                "description": checkpoint["description"],
                "source_assertion": str(
                    checkpoint.get("source_assertion")
                    or checkpoint.get("expression")
                    or checkpoint["description"]
                ),
                "source_evidence": _legacy_evidence(
                    checkpoint, checkpoint["checkpoint_id"]
                ),
                "oracle": {
                    "kind": "table_cells_equal",
                    "observer": "parse_tables",
                    "arguments": [
                        named_value("table", legacy_oracle["table"])
                    ],
                    "projection": "cells",
                    "comparison": "equals",
                    "expected": encode_typed_value(legacy_oracle["cells"]),
                },
            }
        )

    seed_assets = list(spec.get("seed_assets", []))
    if not seed_assets and spec.get("seed"):
        seed_assets = [spec["seed"]]
    upgraded = {
        "schema_version": 3,
        "task_id": spec["task_id"],
        "app": spec["app"],
        "source_test": str(
            spec.get("source_test") or spec.get("source_task") or "legacy"
        ),
        "seed_assets": seed_assets,
        "setup": list(spec.get("setup", [])),
        "actions": actions,
        "checkpoints": checkpoints,
        "teardown": list(spec.get("teardown", [])),
        "unresolved": list(spec.get("unresolved", [])),
    }
    validate_task_spec(upgraded)
    return upgraded
