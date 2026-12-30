from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re
import subprocess
from typing import Any, Mapping

from generation_pipeline.app_connectors import ConnectorError, SAME_APP_BACKEND
from generation_pipeline.contracts import ContractError, require_list, require_mapping, require_string_list
from generation_pipeline.task_spec import parse_typed_value


IMPLEMENTATION_KIND = "libreoffice_uno_property_v1"
GENERIC_CAPABILITY = "libreoffice.uno.property.apply"
GENERIC_COMMAND = "libreoffice-uno-property-apply"
GENERIC_OBSERVER = "libreoffice.uno.property"

_SAFE_COMMAND = re.compile(r"^[a-z][a-z0-9-]*$")
_UNO_READONLY = 16
_COMPARISONS = {"equals", "less_than", "greater_than"}


def _canonical_sha256(value: object) -> str:
    payload = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _nested_keys(value: object) -> set[str]:
    if isinstance(value, Mapping):
        return set(value) | set().union(*(_nested_keys(item) for item in value.values()))
    if isinstance(value, list):
        return set().union(*(_nested_keys(item) for item in value))
    return set()


_PARAMETER_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["name", "value_type", "choices"],
    "properties": {
        "name": {"type": "string"},
        "value_type": {
            "type": "string",
            "enum": ["string", "integer", "number", "boolean", "null", "json"],
        },
        "choices": {"type": "array", "items": {"type": "string"}},
    },
}

_TARGET_STEP_SCHEMA = {
    "anyOf": [
        {
            "type": "object",
            "additionalProperties": False,
            "required": ["operation", "name"],
            "properties": {
                "operation": {"type": "string", "const": "property"},
                "name": {"type": "string"},
            },
        },
        {
            "type": "object",
            "additionalProperties": False,
            "required": ["operation", "name"],
            "properties": {
                "operation": {"type": "string", "const": "get_by_name"},
                "name": {"type": "string"},
            },
        },
        {
            "type": "object",
            "additionalProperties": False,
            "required": ["operation", "argument"],
            "properties": {
                "operation": {"type": "string", "const": "get_by_argument"},
                "argument": {"type": "string"},
            },
        },
    ]
}

_VALUE_SCHEMA = {
    "anyOf": [
        {
            "type": "object",
            "additionalProperties": False,
            "required": ["property"],
            "properties": {"property": {"type": "string"}},
        },
        {
            "type": "object",
            "additionalProperties": False,
            "required": ["literal"],
            "properties": {
                "literal": {
                    "anyOf": [
                        {"type": "string"},
                        {"type": "integer"},
                        {"type": "number"},
                        {"type": "boolean"},
                        {"type": "null"},
                    ]
                },
            },
        },
    ]
}

_ATOM_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["left", "comparison", "right"],
    "properties": {
        "left": _VALUE_SCHEMA,
        "comparison": {"type": "string", "enum": sorted(_COMPARISONS)},
        "right": _VALUE_SCHEMA,
    },
}

_PREDICATE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["any"],
    "properties": {
        "any": {
            "type": "array",
            "minItems": 1,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["all"],
                "properties": {
                    "all": {"type": "array", "minItems": 1, "items": _ATOM_SCHEMA}
                },
            },
        }
    },
}

_SWAP_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["operation", "properties"],
    "properties": {
        "operation": {"type": "string", "const": "swap_properties"},
        "properties": {
            "type": "array",
            "minItems": 2,
            "maxItems": 2,
            "items": {"type": "string"},
        },
    },
}

UNO_PROPERTY_PLAN_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "schema_version",
        "task_id",
        "intent_id",
        "status",
        "failure_reason",
        "command_name",
        "parameters",
        "implementation_kind",
        "target",
        "operations",
        "observer",
        "evidence_ids",
        "genericity",
    ],
    "properties": {
        "schema_version": {"type": "integer", "const": 1},
        "task_id": {"type": "string"},
        "intent_id": {"type": "string"},
        "status": {"type": "string", "enum": ["generated", "unsupported"]},
        "failure_reason": {"type": "string"},
        "command_name": {
            "type": "string",
            "pattern": "^[a-z][a-z0-9-]*$",
        },
        "parameters": {"type": "array", "items": _PARAMETER_SCHEMA},
        "implementation_kind": {"type": "string", "const": IMPLEMENTATION_KIND},
        "target": {
            "anyOf": [
                {"type": "null"},
                {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["root", "steps"],
                    "properties": {
                        "root": {"type": "string", "const": "active_document"},
                        "steps": {
                            "type": "array",
                            "minItems": 1,
                            "items": _TARGET_STEP_SCHEMA,
                        },
                    },
                },
            ]
        },
        "operations": {
            "type": "array",
            "items": {
                "anyOf": [
                    {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["operation", "property", "value"],
                        "properties": {
                            "operation": {
                                "type": "string",
                                "const": "set_property",
                            },
                            "property": {"type": "string"},
                            "value": {
                                "type": "object",
                                "additionalProperties": False,
                                "required": ["argument", "map"],
                                "properties": {
                                    "argument": {"type": "string"},
                                    "map": {
                                        "type": "array",
                                        "minItems": 2,
                                        "items": {
                                            "type": "object",
                                            "additionalProperties": False,
                                            "required": ["choice", "value"],
                                            "properties": {
                                                "choice": {"type": "string"},
                                                "value": {
                                                    "anyOf": [
                                                        {"type": "string"},
                                                        {"type": "integer"},
                                                        {"type": "number"},
                                                        {"type": "boolean"},
                                                        {"type": "null"},
                                                    ]
                                                },
                                            },
                                        },
                                    },
                                },
                            },
                        },
                    },
                    {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["operation", "predicate", "then", "else"],
                        "properties": {
                            "operation": {
                                "type": "string",
                                "const": "condition",
                            },
                            "predicate": _PREDICATE_SCHEMA,
                            "then": {"type": "array", "minItems": 1, "items": _SWAP_SCHEMA},
                            "else": {"type": "array", "items": _SWAP_SCHEMA},
                        },
                    },
                ]
            },
        },
        "observer": {
            "anyOf": [
                {"type": "null"},
                {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["operation", "property", "projection"],
                    "properties": {
                        "operation": {
                            "type": "string",
                            "const": "get_property",
                        },
                        "property": {"type": "string"},
                        "projection": {"type": "string"},
                    },
                },
            ]
        },
        "evidence_ids": {"type": "array", "items": {"type": "string"}},
        "genericity": {
            "type": "object",
            "additionalProperties": False,
            "required": ["hardcoded_task_literals", "parameterized_behavior", "evidence"],
            "properties": {
                "hardcoded_task_literals": {"type": "boolean", "const": False},
                "parameterized_behavior": {"type": "boolean"},
                "evidence": {"type": "string"},
            },
        },
    },
}


def _git(repo: Path, *arguments: str) -> str:
    completed = subprocess.run(
        ["git", "-C", str(repo), *arguments],
        text=True,
        capture_output=True,
        check=True,
    )
    return completed.stdout


def _source_excerpt(repo: Path, revision: str, path: str, line: int, radius: int = 18) -> dict[str, Any]:
    lines = _git(repo, "show", f"{revision}:{path}").splitlines()
    start = max(1, line - radius)
    end = min(len(lines), line + radius)
    return {
        "path": path,
        "start_line": start,
        "end_line": end,
        "text": "\n".join(lines[start - 1 : end]),
    }


def _idl_properties(text: str) -> list[dict[str, str]]:
    pattern = re.compile(
        r"\[(?P<attributes>[^\]]*\bproperty\b[^\]]*)\]\s+"
        r"(?P<type>[A-Za-z0-9_:]+)\s+(?P<name>[A-Za-z_][A-Za-z0-9_]*)\s*;"
    )
    return [
        {
            "name": match.group("name"),
            "type": match.group("type"),
            "attributes": match.group("attributes").strip(),
        }
        for match in pattern.finditer(text)
    ]


def build_style_property_knowledge_bundle(
    *,
    semantic_unit: Mapping[str, Any],
    source_repo: Path,
    prior_baseline: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    intent = require_mapping(semantic_unit.get("intent"), "semantic_unit.intent")
    checkpoints = require_list(intent.get("source_checkpoints"), "intent.source_checkpoints")
    if len(checkpoints) != 1:
        raise ContractError("UNO property knowledge requires exactly one checkpoint")
    oracle = require_mapping(checkpoints[0].get("oracle"), "source checkpoint oracle")
    if oracle.get("observer") != "inspect_document_style_properties":
        raise ContractError("checkpoint is not a document style property observation")
    projection = oracle.get("projection")
    if not isinstance(projection, str) or not projection:
        raise ContractError("style property checkpoint has no projection")
    oracle_arguments = {
        item["name"]: parse_typed_value(
            {"value_type": item["value_type"], "value": item.get("value")}
        )
        for item in require_list(oracle.get("arguments"), "oracle.arguments")
    }
    if not all(isinstance(oracle_arguments.get(name), str) for name in ("style_family", "style_name")):
        raise ContractError("style property observation lacks style family or style name")

    revision = _git(source_repo, "rev-parse", "HEAD").strip()
    idl_matches = _git(
        source_repo,
        "grep",
        "-n",
        projection,
        revision,
        "--",
        "offapi/**/*.idl",
    ).splitlines()
    if not idl_matches:
        raise ContractError(f"UNO IDL does not declare property {projection}")
    first = idl_matches[0]
    idl_location = re.match(r"^[^:]+:(?P<path>[^:]+):(?P<line>\d+):", first)
    if idl_location is None:
        raise ContractError("UNO IDL grep result has an invalid location")
    idl_path = idl_location.group("path")
    idl_text = _git(source_repo, "show", f"{revision}:{idl_path}")
    idl_properties = _idl_properties(idl_text)
    declared = {item["name"] for item in idl_properties}
    if projection not in declared:
        raise ContractError(f"UNO IDL parser did not recover property {projection}")

    implementation_matches = _git(
        source_repo,
        "grep",
        "-n",
        projection,
        revision,
        "--",
        "sw/source",
    ).splitlines()
    references: list[dict[str, Any]] = []
    for raw in implementation_matches[:20]:
        match = re.match(r"^[^:]+:(?P<path>[^:]+):(?P<line>\d+):", raw)
        if match is None:
            continue
        references.append(
            _source_excerpt(
                source_repo,
                revision,
                match.group("path"),
                int(match.group("line")),
            )
        )

    bound_names = {item["name"] for item in intent.get("bound_arguments", [])}
    style_step = (
        {"operation": "get_by_argument", "argument": "page_style"}
        if "page_style" in bound_names
        else {"operation": "get_by_name", "name": oracle_arguments["style_name"]}
    )
    target_template = {
        "root": "active_document",
        "steps": [
            {"operation": "property", "name": "StyleFamilies"},
            {"operation": "get_by_name", "name": oracle_arguments["style_family"]},
            style_step,
        ],
    }
    reflection_target = deepcopy(target_template)
    reflection_target["steps"][-1] = {
        "operation": "get_by_name",
        "name": oracle_arguments["style_name"],
    }
    evidence_ids = [
        *(f"source_action:{item['action_id']}" for item in intent.get("source_actions", [])),
        f"uno_idl:{idl_path}:{projection}",
        *(
            f"libreoffice_source:{item['path']}:{item['start_line']}-{item['end_line']}"
            for item in references
        ),
    ]
    referenced_properties = {
        name
        for item in references
        for name in re.findall(
            r"(?:get|set)PropertyValue\s*\(\s*u?\"([A-Za-z_][A-Za-z0-9_]*)\"",
            item["text"],
        )
        if name in declared
    }
    return {
        "schema_version": 1,
        "source_revision": revision,
        "intent_contract": {
            "task_id": semantic_unit["narrow_task_spec"]["task_id"],
            "intent_id": intent["intent_id"],
            "capability": intent["capability"],
            "operation": intent["operation"],
            "bound_arguments": deepcopy(intent.get("bound_arguments", [])),
            "source_actions": deepcopy(intent.get("source_actions", [])),
            "observer": oracle["observer"],
            "projection": projection,
            "observer_arguments": deepcopy(oracle.get("arguments", [])),
        },
        "target_template": target_template,
        "reflection_target": reflection_target,
        "idl": {
            "path": idl_path,
            "properties": idl_properties,
        },
        "implementation_references": references,
        "prior_baseline": deepcopy(dict(prior_baseline or {})),
        "allowed_symbols": {
            "target_properties": ["StyleFamilies"],
            "target_names": sorted(
                {oracle_arguments["style_family"], oracle_arguments["style_name"]}
            ),
            "uno_properties": sorted(declared),
            "bound_arguments": sorted(bound_names),
        },
        "reflection_properties": sorted(
            {projection, *referenced_properties}
        ),
        "evidence_ids": evidence_ids,
    }


def _property_value(target: Any, name: str) -> Any:
    missing = object()
    value = getattr(target, name, missing)
    if value is not missing:
        return value
    getter = getattr(target, "getPropertyValue", None)
    if callable(getter):
        return getter(name)
    raise ConnectorError(f"UNO target does not expose property or member: {name}")


def _set_property_value(target: Any, name: str, value: Any) -> None:
    setter = getattr(target, "setPropertyValue", None)
    if callable(setter):
        setter(name, value)
        return
    setattr(target, name, value)


def _binding_key(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "null"
    if isinstance(value, (list, dict)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    return str(value)


def resolve_uno_target(root: Any, target: Mapping[str, Any], bindings: Mapping[str, Any]) -> Any:
    if target.get("root") != "active_document":
        raise ConnectorError("UNO property plan root must be active_document")
    current = root
    for raw_step in target.get("steps", []):
        step = require_mapping(raw_step, "UNO target step")
        operation = step.get("operation")
        if operation == "property" and set(step) == {"operation", "name"}:
            current = _property_value(current, str(step["name"]))
        elif operation == "get_by_name" and set(step) == {"operation", "name"}:
            current = current.getByName(str(step["name"]))
        elif operation == "get_by_argument" and set(step) == {"operation", "argument"}:
            argument = str(step["argument"])
            if argument not in bindings:
                raise ConnectorError(f"UNO target argument is unbound: {argument}")
            current = current.getByName(str(bindings[argument]))
        else:
            raise ConnectorError(f"unsupported UNO target step: {dict(step)!r}")
    return current


def _operand(target: Any, value: Mapping[str, Any]) -> Any:
    if set(value) == {"property"}:
        return _property_value(target, str(value["property"]))
    if set(value) == {"literal"}:
        return value["literal"]
    raise ConnectorError("UNO condition operand is invalid")


def _atom_passes(target: Any, atom: Mapping[str, Any]) -> bool:
    left = _operand(target, require_mapping(atom.get("left"), "predicate.left"))
    right = _operand(target, require_mapping(atom.get("right"), "predicate.right"))
    comparison = atom.get("comparison")
    if comparison == "equals":
        return left == right
    if comparison == "less_than":
        return left < right
    if comparison == "greater_than":
        return left > right
    raise ConnectorError(f"unsupported UNO predicate comparison: {comparison}")


def _predicate_passes(target: Any, predicate: Mapping[str, Any]) -> bool:
    groups = require_list(predicate.get("any"), "predicate.any")
    return any(
        all(_atom_passes(target, atom) for atom in group.get("all", []))
        for group in groups
    )


def _execute_operation(target: Any, operation: Mapping[str, Any], bindings: Mapping[str, Any]) -> dict[str, Any]:
    kind = operation.get("operation")
    if kind == "set_property":
        name = str(operation["property"])
        value_spec = require_mapping(operation.get("value"), "set_property.value")
        argument = str(value_spec["argument"])
        if argument not in bindings:
            raise ConnectorError(f"UNO set_property argument is unbound: {argument}")
        mapping_records = require_list(
            value_spec.get("map"), "set_property.value.map"
        )
        mapping = {
            str(item["choice"]): item["value"]
            for item in mapping_records
            if isinstance(item, Mapping)
            and set(item) == {"choice", "value"}
        }
        if len(mapping) != len(mapping_records):
            raise ConnectorError("UNO property map records are invalid or duplicated")
        key = _binding_key(bindings[argument])
        if key not in mapping:
            raise ConnectorError(f"UNO property map has no value for {key!r}")
        before = _property_value(target, name)
        _set_property_value(target, name, mapping[key])
        return {"operation": kind, "property": name, "before": before, "after": _property_value(target, name)}
    if kind == "condition":
        passed = _predicate_passes(
            target, require_mapping(operation.get("predicate"), "condition.predicate")
        )
        branch = operation.get("then" if passed else "else", [])
        effects = [_execute_operation(target, item, bindings) for item in branch]
        return {"operation": kind, "predicate_passed": passed, "effects": effects}
    if kind == "swap_properties":
        names = require_string_list(operation.get("properties"), "swap_properties.properties")
        if len(names) != 2 or names[0] == names[1]:
            raise ConnectorError("swap_properties requires two distinct properties")
        first = _property_value(target, names[0])
        second = _property_value(target, names[1])
        _set_property_value(target, names[0], second)
        _set_property_value(target, names[1], first)
        return {
            "operation": kind,
            "properties": names,
            "before": {names[0]: first, names[1]: second},
            "after": {names[0]: _property_value(target, names[0]), names[1]: _property_value(target, names[1])},
        }
    raise ConnectorError(f"unsupported UNO plan operation: {kind}")


def execute_uno_property_plan(document: Any, plan: Mapping[str, Any], bindings: Mapping[str, Any]) -> dict[str, Any]:
    target = resolve_uno_target(document, require_mapping(plan.get("target"), "plan.target"), bindings)
    effects = [_execute_operation(target, item, bindings) for item in plan.get("operations", [])]
    return {"effects": effects, **observe_uno_property_plan(document, plan, bindings)}


def observe_uno_property_plan(document: Any, plan: Mapping[str, Any], bindings: Mapping[str, Any]) -> dict[str, Any]:
    target = resolve_uno_target(document, require_mapping(plan.get("target"), "plan.target"), bindings)
    observer = require_mapping(plan.get("observer"), "plan.observer")
    property_name = str(observer["property"])
    return {
        "projection": str(observer["projection"]),
        "property": property_name,
        "value": _property_value(target, property_name),
    }


def reflect_uno_properties(document: Any, target_plan: Mapping[str, Any], properties: list[str]) -> dict[str, Any]:
    target = resolve_uno_target(document, target_plan, {})
    info = target.getPropertySetInfo()
    supported_services = []
    service_info = getattr(target, "getSupportedServiceNames", None)
    if callable(service_info):
        supported_services = [str(item) for item in service_info()]
    records = []
    for name in properties:
        present = bool(info.hasPropertyByName(name))
        record: dict[str, Any] = {"name": name, "present": present}
        if present:
            metadata = info.getPropertyByName(name)
            attributes = int(metadata.Attributes)
            uno_type = getattr(metadata.Type, "typeName", str(metadata.Type))
            value = _property_value(target, name)
            record.update(
                {
                    "uno_type": str(uno_type),
                    "attributes": attributes,
                    "read_only": bool(attributes & _UNO_READONLY),
                    "value": value if isinstance(value, (str, int, float, bool, type(None))) else str(value),
                }
            )
        records.append(record)
    return {
        "schema_version": 1,
        "target": deepcopy(dict(target_plan)),
        "supported_services": sorted(supported_services),
        "properties": records,
    }


def _declared_parameters(spec: Mapping[str, Any], intent: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    parameters = require_list(spec.get("parameters"), "UNO plan parameters")
    bound = require_list(intent.get("bound_arguments"), "intent.bound_arguments")
    expected_names = [item["name"] for item in bound]
    actual_names = [item.get("name") for item in parameters]
    if actual_names != expected_names or len(actual_names) != len(set(actual_names)):
        raise ContractError("UNO plan parameters must preserve intent bindings")
    result = {}
    for parameter, source in zip(parameters, bound, strict=True):
        parameter = require_mapping(parameter, "UNO plan parameter")
        if set(parameter) != {"name", "value_type", "choices"}:
            raise ContractError("UNO plan parameter keys mismatch")
        if parameter["value_type"] != source["value_type"]:
            raise ContractError(f"UNO plan parameter {parameter['name']} changed value_type")
        choices = require_string_list(parameter["choices"], "UNO plan parameter choices")
        source_value = parse_typed_value(
            {"value_type": source["value_type"], "value": source.get("value")}
        )
        parsed = [parse_typed_value({"value_type": parameter["value_type"], "value": item}) for item in choices]
        if parsed and source_value not in parsed:
            raise ContractError(f"UNO plan parameter {parameter['name']} excludes source value")
        result[parameter["name"]] = {**parameter, "parsed_choices": parsed}
    return result


def _reflection_by_name(reflection: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    return {
        item["name"]: item
        for item in require_list(reflection.get("properties"), "reflection.properties")
        if isinstance(item, Mapping) and isinstance(item.get("name"), str)
    }


def _operation_properties(operation: Mapping[str, Any]) -> set[str]:
    result: set[str] = set()
    if operation.get("operation") == "set_property":
        result.add(str(operation.get("property")))
    elif operation.get("operation") == "condition":
        for group in operation.get("predicate", {}).get("any", []):
            for atom in group.get("all", []):
                for side in ("left", "right"):
                    value = atom.get(side, {})
                    if isinstance(value, Mapping) and "property" in value:
                        result.add(str(value["property"]))
        for branch in ("then", "else"):
            for nested in operation.get(branch, []):
                result.update(_operation_properties(nested))
    elif operation.get("operation") == "swap_properties":
        result.update(str(item) for item in operation.get("properties", []))
    return result


def validate_uno_property_plan(
    spec: Mapping[str, Any],
    *,
    task_spec: Mapping[str, Any],
    intent: Mapping[str, Any],
    knowledge: Mapping[str, Any],
    reflection: Mapping[str, Any],
) -> None:
    spec = require_mapping(spec, "UNO property plan")
    required = set(UNO_PROPERTY_PLAN_SCHEMA["required"])
    if set(spec) != required:
        raise ContractError("UNO property plan keys mismatch")
    if spec.get("schema_version") != 1 or spec.get("implementation_kind") != IMPLEMENTATION_KIND:
        raise ContractError("UNO property plan identity is invalid")
    if spec.get("task_id") != task_spec["task_id"] or spec.get("intent_id") != intent["intent_id"]:
        raise ContractError("UNO property plan changed task or intent identity")
    status = spec.get("status")
    if status not in {"generated", "unsupported"}:
        raise ContractError("UNO property plan status is invalid")
    if status == "unsupported":
        command_name = spec.get("command_name")
        if (
            not str(spec.get("failure_reason", "")).strip()
            or not isinstance(command_name, str)
            or (command_name and _SAFE_COMMAND.fullmatch(command_name) is None)
            or spec.get("parameters") != []
            or spec.get("target") is not None
            or spec.get("operations") != []
            or spec.get("observer") is not None
        ):
            raise ContractError("unsupported UNO plan must not contain executable content")
        return
    if spec.get("failure_reason") != "":
        raise ContractError("generated UNO property plan cannot have a failure reason")
    command = spec.get("command_name")
    if not isinstance(command, str) or _SAFE_COMMAND.fullmatch(command) is None:
        raise ContractError("UNO property plan command name is unsafe")
    parameters = _declared_parameters(spec, intent)
    evidence_ids = require_string_list(spec.get("evidence_ids"), "UNO plan evidence_ids")
    allowed_evidence = set(knowledge.get("evidence_ids", [])) | {"runtime_reflection"}
    if len(evidence_ids) != len(set(evidence_ids)) or not set(evidence_ids).issubset(allowed_evidence):
        raise ContractError("UNO property plan cites unknown evidence")
    if "runtime_reflection" not in evidence_ids:
        raise ContractError("UNO property plan omitted runtime reflection evidence")

    allowed = require_mapping(knowledge.get("allowed_symbols"), "knowledge.allowed_symbols")
    target = require_mapping(spec.get("target"), "UNO plan target")
    if target.get("root") != "active_document" or not isinstance(target.get("steps"), list):
        raise ContractError("UNO property plan target is invalid")
    for step in target["steps"]:
        step = require_mapping(step, "UNO target step")
        if step.get("operation") == "property":
            if set(step) != {"operation", "name"} or step["name"] not in allowed["target_properties"]:
                raise ContractError("UNO target property is not grounded")
        elif step.get("operation") == "get_by_name":
            if set(step) != {"operation", "name"} or step["name"] not in allowed["target_names"]:
                raise ContractError("UNO target name is not grounded")
        elif step.get("operation") == "get_by_argument":
            if set(step) != {"operation", "argument"} or step["argument"] not in parameters:
                raise ContractError("UNO target argument is not grounded")
        else:
            raise ContractError("UNO target uses an unsupported primitive")

    reflected = _reflection_by_name(reflection)
    operations = require_list(spec.get("operations"), "UNO plan operations")
    if not operations:
        raise ContractError("generated UNO plan has no operations")
    touched: set[str] = set()
    set_properties: set[str] = set()
    parameterized = False
    for operation in operations:
        operation = require_mapping(operation, "UNO plan operation")
        kind = operation.get("operation")
        if kind == "set_property":
            if set(operation) != {"operation", "property", "value"}:
                raise ContractError("set_property keys mismatch")
            name = str(operation["property"])
            value = require_mapping(operation["value"], "set_property.value")
            if set(value) != {"argument", "map"} or value["argument"] not in parameters:
                raise ContractError("set_property value binding is invalid")
            mapping_records = require_list(
                value["map"], "set_property.value.map"
            )
            if not all(
                isinstance(item, Mapping)
                and set(item) == {"choice", "value"}
                and isinstance(item["choice"], str)
                for item in mapping_records
            ):
                raise ContractError("set_property map records are invalid")
            mapping = {item["choice"]: item["value"] for item in mapping_records}
            if len(mapping) != len(mapping_records):
                raise ContractError("set_property map choices must be unique")
            choices = set(parameters[value["argument"]]["choices"])
            if set(mapping) != choices or len(
                set(json.dumps(item, sort_keys=True) for item in mapping.values())
            ) < 2:
                raise ContractError("set_property map must cover and distinguish all choices")
            parameterized = True
            set_properties.add(name)
        elif kind == "condition":
            if set(operation) != {"operation", "predicate", "then", "else"}:
                raise ContractError("condition keys mismatch")
            predicate = require_mapping(operation["predicate"], "condition.predicate")
            if set(predicate) != {"any"} or not predicate["any"]:
                raise ContractError("condition predicate must contain any groups")
            for group in predicate["any"]:
                if set(group) != {"all"} or not group["all"]:
                    raise ContractError("condition group must contain all atoms")
                for atom in group["all"]:
                    if set(atom) != {"left", "comparison", "right"} or atom["comparison"] not in _COMPARISONS:
                        raise ContractError("condition atom is invalid")
                    for side in ("left", "right"):
                        operand = require_mapping(atom[side], f"condition.{side}")
                        if set(operand) not in ({"property"}, {"literal"}):
                            raise ContractError("condition operand is invalid")
            for branch in ("then", "else"):
                for nested in operation[branch]:
                    if set(nested) != {"operation", "properties"} or nested.get("operation") != "swap_properties":
                        raise ContractError("condition branch may contain only swap_properties")
                    names = require_string_list(nested["properties"], "swap properties")
                    if len(names) != 2 or names[0] == names[1]:
                        raise ContractError("swap_properties requires two distinct names")
        else:
            raise ContractError("UNO plan uses an unsupported operation primitive")
        touched.update(_operation_properties(operation))

    if not set_properties:
        raise ContractError("UNO plan must set at least one property")
    for name in touched:
        metadata = reflected.get(name)
        if metadata is None or metadata.get("present") is not True:
            raise ContractError(f"UNO plan property is absent at runtime: {name}")
        if name in set_properties or any(name in nested.get("properties", []) for operation in operations if operation.get("operation") == "condition" for branch in ("then", "else") for nested in operation.get(branch, [])):
            if metadata.get("read_only") is True:
                raise ContractError(f"UNO plan property is read-only: {name}")

    observer = require_mapping(spec.get("observer"), "UNO plan observer")
    if set(observer) != {"operation", "property", "projection"} or observer.get("operation") != "get_property":
        raise ContractError("UNO plan observer is invalid")
    expected_projection = knowledge["intent_contract"]["projection"]
    if observer["projection"] != expected_projection or observer["property"] != expected_projection:
        raise ContractError("UNO plan observer changed the source semantic projection")
    if observer["property"] not in set_properties:
        raise ContractError("UNO plan observer does not read a mutated semantic property")
    genericity = require_mapping(spec.get("genericity"), "UNO plan genericity")
    if set(genericity) != {"hardcoded_task_literals", "parameterized_behavior", "evidence"} or genericity.get("hardcoded_task_literals") is not False or genericity.get("parameterized_behavior") is not parameterized or not isinstance(genericity.get("evidence"), str):
        raise ContractError("UNO property plan genericity contract is invalid")


def materialized_bindings(intent: Mapping[str, Any]) -> dict[str, Any]:
    return {
        item["name"]: parse_typed_value(
            {"value_type": item["value_type"], "value": item.get("value")}
        )
        for item in intent.get("bound_arguments", [])
    }


def build_uno_property_request(spec: Mapping[str, Any], intent: Mapping[str, Any]) -> dict[str, Any]:
    observer = require_mapping(spec.get("observer"), "UNO plan observer")
    plan = {
        "schema_version": 1,
        "target": deepcopy(spec["target"]),
        "operations": deepcopy(spec["operations"]),
        "observer": deepcopy(observer),
    }
    bindings = materialized_bindings(intent)
    return {
        "schema_version": 1,
        "backend": SAME_APP_BACKEND,
        "intent_id": intent.get("intent_id"),
        "capability": GENERIC_CAPABILITY,
        "semantic_capability": intent.get("capability"),
        "command": spec["command_name"],
        "arguments": {"plan": plan, "bindings": bindings},
        "observer": GENERIC_OBSERVER,
        "observer_arguments": {"plan": plan, "bindings": bindings},
        "semantic_projection_map": {observer["projection"]: "value"},
        "verify_persistence": True,
    }


def build_verified_uno_property_capability(
    *,
    plan: Mapping[str, Any],
    task_spec: Mapping[str, Any],
    intent: Mapping[str, Any],
    knowledge: Mapping[str, Any],
    reflection: Mapping[str, Any],
    capability_contract_sha256: str,
    certificate_verification: Mapping[str, Any],
    certificate_summary: Mapping[str, Any],
    obligation_certificate: Mapping[str, Any],
) -> dict[str, Any]:
    validate_uno_property_plan(
        plan,
        task_spec=task_spec,
        intent=intent,
        knowledge=knowledge,
        reflection=reflection,
    )
    if plan.get("status") != "generated":
        raise ContractError("only generated UNO plans can become verified capabilities")
    embedded_verification = obligation_certificate.get("verification")
    certified_request = require_mapping(
        require_mapping(
            obligation_certificate.get("command_evidence"),
            "obligation_certificate.command_evidence",
        ).get("request"),
        "obligation_certificate.command_evidence.request",
    )
    if (
        certificate_verification.get("passed") is not True
        or certificate_verification.get("rejections") != []
        or not isinstance(embedded_verification, Mapping)
        or embedded_verification.get("passed") is not True
        or certificate_summary.get("passed") is not True
        or certificate_summary.get("task_id") != task_spec.get("task_id")
        or certificate_summary.get("intent_id") != intent.get("intent_id")
        or obligation_certificate.get("task_id") != task_spec.get("task_id")
        or obligation_certificate.get("intent_id") != intent.get("intent_id")
        or certificate_summary.get("case_specific_repairs") != 0
        or certificate_summary.get("manual_generated_artifact_edits") != 0
        or certificate_summary.get("source_gui_test_unchanged") is not True
    ):
        raise ContractError("UNO capability source certificate is not independently valid")
    if certified_request != build_uno_property_request(plan, intent):
        raise ContractError("UNO capability plan is not the certificate-bound command")
    if not isinstance(capability_contract_sha256, str) or not re.fullmatch(
        r"[0-9a-f]{64}", capability_contract_sha256
    ):
        raise ContractError("UNO capability contract hash is invalid")
    template = {
        key: deepcopy(plan[key])
        for key in (
            "command_name",
            "parameters",
            "implementation_kind",
            "target",
            "operations",
            "observer",
            "genericity",
        )
    }
    forbidden = {
        "checkpoint_id",
        "expected",
        "source_assertion",
        "source_evidence",
        "task_id",
        "intent_id",
    }
    if forbidden & _nested_keys(template):
        raise ContractError("verified UNO capability template contains task answers")
    return {
        "schema_version": 1,
        "capability_contract_sha256": capability_contract_sha256,
        "implementation_kind": IMPLEMENTATION_KIND,
        "template": template,
        "source_provenance": {
            "source_task_id": task_spec["task_id"],
            "source_intent_id": intent["intent_id"],
            "source_plan_sha256": _canonical_sha256(plan),
            "source_knowledge_sha256": _canonical_sha256(knowledge),
            "source_reflection_sha256": _canonical_sha256(reflection),
            "certificate_id": certificate_verification.get("certificate_id"),
            "certificate_verification_sha256": _canonical_sha256(
                certificate_verification
            ),
            "obligation_certificate_sha256": _canonical_sha256(
                obligation_certificate
            ),
        },
        "reuse_policy": {
            "requires_exact_capability_contract": True,
            "requires_runtime_reflection_match": True,
            "requires_fresh_task_validation": True,
            "checkpoint_expected_values_in_template": False,
            "gui_post_state_in_template": False,
        },
    }


def materialize_verified_uno_property_plan(
    capability: Mapping[str, Any],
    *,
    task_spec: Mapping[str, Any],
    intent: Mapping[str, Any],
    knowledge: Mapping[str, Any],
    reflection: Mapping[str, Any],
    capability_contract_sha256: str,
) -> dict[str, Any]:
    required = {
        "schema_version",
        "capability_contract_sha256",
        "implementation_kind",
        "template",
        "source_provenance",
        "reuse_policy",
    }
    if set(capability) != required or capability.get("schema_version") != 1:
        raise ContractError("verified UNO capability keys mismatch")
    if (
        capability.get("implementation_kind") != IMPLEMENTATION_KIND
        or capability.get("capability_contract_sha256")
        != capability_contract_sha256
    ):
        raise ContractError("verified UNO capability contract does not match intent")
    policy = require_mapping(capability.get("reuse_policy"), "reuse_policy")
    if policy != {
        "requires_exact_capability_contract": True,
        "requires_runtime_reflection_match": True,
        "requires_fresh_task_validation": True,
        "checkpoint_expected_values_in_template": False,
        "gui_post_state_in_template": False,
    }:
        raise ContractError("verified UNO capability reuse policy is invalid")
    provenance = require_mapping(
        capability.get("source_provenance"), "source_provenance"
    )
    if provenance.get("source_reflection_sha256") != _canonical_sha256(reflection):
        raise ContractError("verified UNO capability runtime reflection changed")
    template = require_mapping(capability.get("template"), "capability.template")
    forbidden = {
        "checkpoint_id",
        "expected",
        "source_assertion",
        "source_evidence",
        "task_id",
        "intent_id",
    }
    if forbidden & _nested_keys(template):
        raise ContractError("verified UNO capability template contains target answers")
    plan = {
        "schema_version": 1,
        "task_id": task_spec["task_id"],
        "intent_id": intent["intent_id"],
        "status": "generated",
        "failure_reason": "",
        **deepcopy(dict(template)),
        "evidence_ids": ["runtime_reflection", *knowledge.get("evidence_ids", [])],
    }
    plan["evidence_ids"] = list(dict.fromkeys(plan["evidence_ids"]))
    validate_uno_property_plan(
        plan,
        task_spec=task_spec,
        intent=intent,
        knowledge=knowledge,
        reflection=reflection,
    )
    return plan


__all__ = [
    "GENERIC_CAPABILITY",
    "GENERIC_COMMAND",
    "GENERIC_OBSERVER",
    "IMPLEMENTATION_KIND",
    "UNO_PROPERTY_PLAN_SCHEMA",
    "build_style_property_knowledge_bundle",
    "build_verified_uno_property_capability",
    "build_uno_property_request",
    "execute_uno_property_plan",
    "materialized_bindings",
    "materialize_verified_uno_property_plan",
    "observe_uno_property_plan",
    "reflect_uno_properties",
    "resolve_uno_target",
    "validate_uno_property_plan",
]
