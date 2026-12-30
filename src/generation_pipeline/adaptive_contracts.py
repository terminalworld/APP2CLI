from __future__ import annotations

import copy
import json
import re
from typing import Any

from generation_pipeline.contracts import ContractError, require_list, require_mapping, require_string_list
from generation_pipeline.task_spec import parse_named_values
from generation_pipeline.runtime import (
    PipelineRuntimeError,
    default_operation_registry,
)


CAPABILITY_DECISION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["schema_version", "task_id", "actions"],
    "properties": {
        "schema_version": {"type": "integer", "const": 1},
        "task_id": {"type": "string"},
        "actions": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "action_id",
                    "capability",
                    "status",
                    "existing_argv",
                    "rationale",
                ],
                "properties": {
                    "action_id": {"type": "string"},
                    "capability": {"type": "string"},
                    "status": {"type": "string", "enum": ["existing", "missing"]},
                    "existing_argv": {
                        "anyOf": [
                            {"type": "null"},
                            {"type": "array", "items": {"type": "string"}},
                        ]
                    },
                    "rationale": {"type": "string"},
                },
            },
        },
    },
}


COMMAND_EXTENSION_SPEC_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "schema_version",
        "task_id",
        "extension_id",
        "operations",
        "genericity",
    ],
    "properties": {
        "schema_version": {"type": "integer", "const": 1},
        "task_id": {"type": "string"},
        "extension_id": {
            "type": "string",
            "pattern": "^[a-z][a-z0-9_]*$",
        },
        "operations": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "capability",
                    "operation_type",
                    "command_name",
                    "argument_names",
                    "coordinate_base",
                    "rationale",
                ],
                "properties": {
                    "capability": {"type": "string"},
                    "operation_type": {"type": "string"},
                    "command_name": {"type": "string"},
                    "argument_names": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                    "coordinate_base": {"type": "integer"},
                    "rationale": {"type": "string"},
                },
            },
        },
        "genericity": {
            "type": "object",
            "additionalProperties": False,
            "required": ["task_specific_literals_embedded", "evidence"],
            "properties": {
                "task_specific_literals_embedded": {"type": "boolean"},
                "evidence": {"type": "string"},
            },
        },
    },
}


GENERIC_COMMAND_PARAMETER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["name", "value_type", "choices"],
    "properties": {
        "name": {"type": "string", "pattern": "^[a-z][a-z0-9_]*$"},
        "value_type": {
            "type": "string",
            "enum": ["string", "integer", "number", "boolean", "string_list"],
        },
        "choices": {
            "type": "array",
            "items": {
                "anyOf": [
                    {"type": "string"},
                    {"type": "integer"},
                    {"type": "number"},
                    {"type": "boolean"},
                ]
            },
        },
    },
}


GENERIC_COMMAND_SELECTOR_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "collection_path",
        "filters",
        "index_argument",
        "coordinate_base",
    ],
    "properties": {
        "collection_path": {
            "type": "array",
            "items": {"type": "string"},
        },
        "filters": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["field_path", "allowed_values"],
                "properties": {
                    "field_path": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                    "allowed_values": {
                        "type": "array",
                        "items": {
                            "anyOf": [
                                {"type": "string"},
                                {"type": "integer"},
                                {"type": "number"},
                                {"type": "boolean"},
                            ]
                        },
                    },
                },
            },
        },
        "index_argument": {"type": "string"},
        "coordinate_base": {"type": "integer"},
    },
}


GENERIC_COMMAND_OPERATION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "capability",
        "status",
        "command_name",
        "parameters",
        "selector",
        "mutations",
        "rationale",
    ],
    "properties": {
        "capability": {"type": "string"},
        "status": {
            "type": "string",
            "enum": ["generated", "unrepresentable"],
        },
        "command_name": {
            "anyOf": [
                {"type": "null"},
                {"type": "string", "pattern": "^[a-z][a-z0-9-]*$"},
            ]
        },
        "parameters": {
            "type": "array",
            "items": GENERIC_COMMAND_PARAMETER_SCHEMA,
        },
        "selector": {
            "anyOf": [{"type": "null"}, GENERIC_COMMAND_SELECTOR_SCHEMA]
        },
        "mutations": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["field_path", "value_argument"],
                "properties": {
                    "field_path": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                    "value_argument": {"type": "string"},
                },
            },
        },
        "rationale": {"type": "string"},
    },
}


COMMAND_EXTENSION_SPEC_SCHEMA_V2: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "schema_version",
        "task_id",
        "extension_id",
        "backend",
        "operations",
        "genericity",
    ],
    "properties": {
        "schema_version": {"type": "integer", "const": 2},
        "task_id": {"type": "string"},
        "extension_id": {
            "type": "string",
            "pattern": "^[a-z][a-z0-9_]*$",
        },
        "backend": {
            "type": "string",
            "const": "cli_anything_document_patch_v1",
        },
        "operations": {
            "type": "array",
            "items": GENERIC_COMMAND_OPERATION_SCHEMA,
        },
        "genericity": {
            "type": "object",
            "additionalProperties": False,
            "required": ["task_specific_literals_embedded", "evidence"],
            "properties": {
                "task_specific_literals_embedded": {"type": "boolean"},
                "evidence": {"type": "string"},
            },
        },
    },
}


ADAPTIVE_CLI_TEST_SPEC_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["schema_version", "task_id", "actions", "checkpoints"],
    "properties": {
        "schema_version": {"type": "integer", "const": 1},
        "task_id": {"type": "string"},
        "actions": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["action_id", "extension_argv"],
                "properties": {
                    "action_id": {"type": "string"},
                    "extension_argv": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                },
            },
        },
        "checkpoints": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["checkpoint_id", "expected"],
                "properties": {
                    "checkpoint_id": {"type": "string"},
                    "expected": {"type": "boolean", "const": True},
                },
            },
        },
    },
}


ADAPTIVE_CLI_TEST_SPEC_SCHEMA_V2: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["schema_version", "task_id", "actions", "checkpoints"],
    "properties": {
        "schema_version": {"type": "integer", "const": 2},
        "task_id": {"type": "string"},
        "actions": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["action_id", "runner", "argv"],
                "properties": {
                    "action_id": {"type": "string"},
                    "runner": {
                        "type": "string",
                        "enum": ["baseline_cli", "generated_extension"],
                    },
                    "argv": {"type": "array", "items": {"type": "string"}},
                },
            },
        },
        "checkpoints": ADAPTIVE_CLI_TEST_SPEC_SCHEMA["properties"]["checkpoints"],
    },
}


ALLOWED_OPERATIONS = default_operation_registry().safe_mappings()


def _exact_action_records(
    records: list[dict[str, Any]], task_spec: dict[str, Any], label: str
) -> None:
    expected = [action["action_id"] for action in task_spec["actions"]]
    actual = [record.get("action_id") for record in records]
    if actual != expected:
        raise ContractError(
            f"{label} must exactly preserve source action order: "
            f"expected {expected}, got {actual}"
        )


def validate_capability_decision(
    decision: dict[str, Any],
    task_spec: dict[str, Any],
    cli_catalog: dict[str, Any],
) -> None:
    decision = require_mapping(decision, "capability_decision")
    if decision.get("schema_version") != 1:
        raise ContractError("capability_decision.schema_version must equal 1")
    if decision.get("task_id") != task_spec["task_id"]:
        raise ContractError("capability_decision changed task_id")
    records = require_list(decision.get("actions"), "capability_decision.actions")
    _exact_action_records(records, task_spec, "capability_decision.actions")
    expected_actions = {item["action_id"]: item for item in task_spec["actions"]}
    known_commands = set(cli_catalog["groups"]["writer"]["commands"])
    for record in records:
        action = expected_actions[record["action_id"]]
        if record.get("capability") != action["capability"]:
            raise ContractError(
                f"{record['action_id']}: capability changed from task spec"
            )
        status = record.get("status")
        if status not in {"existing", "missing"}:
            raise ContractError(f"{record['action_id']}: invalid capability status")
        argv = record.get("existing_argv")
        if status == "missing":
            if argv is not None:
                raise ContractError(
                    f"{record['action_id']}: missing capability cannot provide argv"
                )
        else:
            argv = require_string_list(
                argv, f"capability_decision.{record['action_id']}.existing_argv"
            )
            if len(argv) < 4 or argv[:3] != ["--project", "{project}", "writer"]:
                raise ContractError(
                    f"{record['action_id']}: existing argv has an unsafe prefix"
                )
            if argv[3] not in known_commands:
                raise ContractError(
                    f"{record['action_id']}: unknown existing Writer command"
                )
        if not isinstance(record.get("rationale"), str) or not record["rationale"]:
            raise ContractError(f"{record['action_id']}: rationale is required")


def missing_capabilities(
    decision: dict[str, Any], task_spec: dict[str, Any]
) -> list[str]:
    ordered = []
    for record in decision["actions"]:
        if record["status"] != "missing":
            continue
        capability = record["capability"]
        if capability not in ordered:
            ordered.append(capability)
    return ordered


_SAFE_NAME = re.compile(r"^[a-z][a-z0-9_]*$")
_SAFE_COMMAND = re.compile(r"^[a-z][a-z0-9-]*$")


def _json_value_type(value: Any) -> str:
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return "string_list"
    raise ContractError(f"unsupported command argument value: {value!r}")


def _action_arguments(action: dict[str, Any]) -> dict[str, Any]:
    arguments = action.get("arguments", [])
    if isinstance(arguments, list):
        return parse_named_values(arguments)
    if isinstance(arguments, dict):
        return dict(arguments)
    raise ContractError(f"{action.get('action_id')}: invalid action arguments")


def _safe_path(value: Any, label: str, *, maximum: int = 4) -> list[str]:
    path = require_string_list(value, label)
    if not path or len(path) > maximum:
        raise ContractError(f"{label} must contain 1..{maximum} segments")
    if any(not _SAFE_NAME.fullmatch(segment) for segment in path):
        raise ContractError(f"{label} contains an unsafe segment")
    return path


def _validate_choice_type(value: Any, value_type: str, label: str) -> None:
    if value_type == "number" and (
        isinstance(value, bool) or not isinstance(value, (int, float))
    ):
        raise ContractError(f"{label} must be numeric")
    if value_type == "integer" and (
        isinstance(value, bool) or not isinstance(value, int)
    ):
        raise ContractError(f"{label} must be an integer")
    if value_type == "string" and not isinstance(value, str):
        raise ContractError(f"{label} must be a string")
    if value_type == "boolean" and not isinstance(value, bool):
        raise ContractError(f"{label} must be a boolean")
    if value_type == "string_list":
        raise ContractError(f"{label}: string_list parameters cannot declare choices")


def _validate_generic_operation(
    operation: dict[str, Any],
    actions: list[dict[str, Any]],
) -> None:
    capability = operation["capability"]
    status = operation.get("status")
    rationale = operation.get("rationale")
    if not isinstance(rationale, str) or not rationale.strip():
        raise ContractError(f"{capability}: rationale is required")
    if status == "unrepresentable":
        if (
            operation.get("command_name") is not None
            or operation.get("parameters") != []
            or operation.get("selector") is not None
            or operation.get("mutations") != []
        ):
            raise ContractError(
                f"{capability}: unrepresentable operation must not define a command"
            )
        return
    if status != "generated":
        raise ContractError(f"{capability}: invalid generation status")
    command_name = operation.get("command_name")
    if not isinstance(command_name, str) or not _SAFE_COMMAND.fullmatch(command_name):
        raise ContractError(f"{capability}: unsafe command name")

    action_contracts = [_action_arguments(action) for action in actions]
    argument_names = list(action_contracts[0])
    if any(list(contract) != argument_names for contract in action_contracts[1:]):
        raise ContractError(
            f"{capability}: repeated actions use incompatible argument order"
        )
    parameters = require_list(
        operation.get("parameters"), f"{capability}.parameters"
    )
    parameter_names = [parameter.get("name") for parameter in parameters]
    if parameter_names != argument_names or len(parameter_names) != len(
        set(parameter_names)
    ):
        raise ContractError(
            f"{capability}: parameters must exactly preserve action arguments "
            f"{argument_names}"
        )
    parameter_types: dict[str, str] = {}
    for parameter in parameters:
        name = parameter["name"]
        if not _SAFE_NAME.fullmatch(name):
            raise ContractError(f"{capability}: unsafe parameter name {name!r}")
        value_type = parameter.get("value_type")
        expected_types = {_json_value_type(contract[name]) for contract in action_contracts}
        if expected_types != {value_type}:
            raise ContractError(
                f"{capability}.{name}: expected value type "
                f"{sorted(expected_types)}, got {value_type!r}"
            )
        parameter_types[name] = value_type
        choices = require_list(
            parameter.get("choices"), f"{capability}.{name}.choices"
        )
        for index, choice in enumerate(choices):
            _validate_choice_type(
                choice, value_type, f"{capability}.{name}.choices[{index}]"
            )
        if choices and any(contract[name] not in choices for contract in action_contracts):
            raise ContractError(
                f"{capability}.{name}: choices exclude a source action value"
            )

    selector = require_mapping(operation.get("selector"), f"{capability}.selector")
    collection = _safe_path(
        selector.get("collection_path"), f"{capability}.selector.collection_path"
    )
    if collection != ["content"]:
        raise ContractError(
            f"{capability}: document-patch-v1 only permits collection_path ['content']"
        )
    filters = require_list(selector.get("filters"), f"{capability}.selector.filters")
    if not filters:
        raise ContractError(f"{capability}: selector requires at least one filter")
    for index, item_filter in enumerate(filters):
        item_filter = require_mapping(
            item_filter, f"{capability}.selector.filters[{index}]"
        )
        _safe_path(
            item_filter.get("field_path"),
            f"{capability}.selector.filters[{index}].field_path",
        )
        allowed = require_list(
            item_filter.get("allowed_values"),
            f"{capability}.selector.filters[{index}].allowed_values",
        )
        if not allowed:
            raise ContractError(f"{capability}: selector filter cannot be empty")
        if any(isinstance(value, (dict, list)) or value is None for value in allowed):
            raise ContractError(f"{capability}: selector values must be scalars")
    index_argument = selector.get("index_argument")
    if parameter_types.get(index_argument) != "integer":
        raise ContractError(
            f"{capability}: selector index_argument must name an integer parameter"
        )
    coordinate_base = selector.get("coordinate_base")
    if coordinate_base not in {0, 1}:
        raise ContractError(f"{capability}: coordinate_base must be 0 or 1")
    if any(contract[index_argument] < coordinate_base for contract in action_contracts):
        raise ContractError(f"{capability}: source index is below coordinate_base")

    mutations = require_list(
        operation.get("mutations"), f"{capability}.mutations"
    )
    if not mutations:
        raise ContractError(f"{capability}: generated operation requires a mutation")
    used_arguments = {index_argument}
    field_paths: set[tuple[str, ...]] = set()
    for index, mutation in enumerate(mutations):
        mutation = require_mapping(mutation, f"{capability}.mutations[{index}]")
        path = _safe_path(
            mutation.get("field_path"),
            f"{capability}.mutations[{index}].field_path",
        )
        if path[0] == "type":
            raise ContractError(f"{capability}: mutation cannot replace entity type")
        if tuple(path) in field_paths:
            raise ContractError(f"{capability}: duplicate mutation field path")
        field_paths.add(tuple(path))
        value_argument = mutation.get("value_argument")
        if value_argument not in parameter_types:
            raise ContractError(
                f"{capability}: mutation references unknown argument {value_argument!r}"
            )
        used_arguments.add(value_argument)
    if used_arguments != set(parameter_names):
        raise ContractError(
            f"{capability}: every parameter must affect selection or mutation; "
            f"unused={sorted(set(parameter_names) - used_arguments)}"
        )


def validate_command_extension_spec_v2(
    extension: dict[str, Any],
    decision: dict[str, Any],
    task_spec: dict[str, Any],
) -> None:
    report = validate_command_extension_operations_v2(
        extension, decision, task_spec
    )
    invalid = [record for record in report["operations"] if not record["passed"]]
    if invalid:
        raise ContractError(invalid[0]["error"])


def validate_command_extension_operations_v2(
    extension: dict[str, Any],
    decision: dict[str, Any],
    task_spec: dict[str, Any],
) -> dict[str, Any]:
    extension = require_mapping(extension, "command_extension")
    if extension.get("schema_version") != 2:
        raise ContractError("command_extension.schema_version must equal 2")
    if extension.get("task_id") != task_spec["task_id"]:
        raise ContractError("command_extension changed task_id")
    extension_id = extension.get("extension_id")
    if not isinstance(extension_id, str) or not _SAFE_NAME.fullmatch(extension_id):
        raise ContractError("command_extension.extension_id must be a safe identifier")
    if extension.get("backend") != "cli_anything_document_patch_v1":
        raise ContractError("command_extension selected an unsupported backend")

    operations = require_list(extension.get("operations"), "command_extension.operations")
    expected_capabilities = missing_capabilities(decision, task_spec)
    actual_capabilities = [operation.get("capability") for operation in operations]
    if actual_capabilities != expected_capabilities:
        raise ContractError(
            "command_extension must exactly cover unique missing capabilities "
            f"in order: expected {expected_capabilities}, got {actual_capabilities}"
        )
    genericity = require_mapping(
        extension.get("genericity"), "command_extension.genericity"
    )
    if genericity.get("task_specific_literals_embedded") is not False:
        raise ContractError("generated command admits task-specific literals")

    records = []
    literals = task_target_literals(task_spec)
    for operation in operations:
        capability = operation.get("capability")
        try:
            actions = [
                action
                for action in task_spec["actions"]
                if action["capability"] == capability
            ]
            _validate_generic_operation(operation, actions)

            if operation.get("status") == "unrepresentable":
                records.append(
                    {"capability": capability, "passed": True, "error": None}
                )
                continue

            semantic_copy = copy.deepcopy(operation)
            semantic_copy["rationale"] = ""
            for parameter in semantic_copy["parameters"]:
                parameter["choices"] = []
            serialized = json.dumps(
                semantic_copy, ensure_ascii=False
            ).lower()
            for literal in literals:
                if literal and str(literal).lower() in serialized:
                    raise ContractError(
                        "generated command spec contains target-specific "
                        f"literal {literal!r}"
                    )
        except (ContractError, KeyError, TypeError, ValueError) as error:
            records.append(
                {
                    "capability": capability,
                    "passed": False,
                    "error": str(error),
                }
            )
        else:
            records.append(
                {"capability": capability, "passed": True, "error": None}
            )
    return {
        "schema_version": 1,
        "task_id": task_spec["task_id"],
        "operations": records,
        "metrics": {
            "operations": len(records),
            "passed": sum(record["passed"] for record in records),
            "failed": sum(not record["passed"] for record in records),
        },
        "passed": all(record["passed"] for record in records),
    }


def generated_operation_for_action(
    action: dict[str, Any], extension: dict[str, Any]
) -> dict[str, Any]:
    matches = [
        operation
        for operation in extension.get("operations", [])
        if operation.get("capability") == action.get("capability")
    ]
    if len(matches) != 1 or matches[0].get("status") != "generated":
        raise ContractError(
            f"{action.get('action_id')}: no validated generated command is available"
        )
    return matches[0]


def render_generated_extension_argv(
    action: dict[str, Any], extension: dict[str, Any]
) -> list[str]:
    operation = generated_operation_for_action(action, extension)
    arguments = _action_arguments(action)
    argv = [operation["command_name"]]
    for parameter in operation["parameters"]:
        name = parameter["name"]
        value = arguments[name]
        argv.append("--" + name.replace("_", "-"))
        if parameter["value_type"] == "string_list":
            argv.extend(str(item) for item in value)
        elif parameter["value_type"] == "boolean":
            argv.append("true" if value else "false")
        else:
            argv.append(str(value))
    return argv


def validate_command_extension_spec(
    extension: dict[str, Any],
    decision: dict[str, Any],
    task_spec: dict[str, Any],
) -> None:
    extension = require_mapping(extension, "command_extension")
    if extension.get("schema_version") == 2:
        validate_command_extension_spec_v2(extension, decision, task_spec)
        return
    if extension.get("schema_version") != 1:
        raise ContractError("command_extension.schema_version must equal 1")
    if extension.get("task_id") != task_spec["task_id"]:
        raise ContractError("command_extension changed task_id")
    extension_id = extension.get("extension_id")
    if not isinstance(extension_id, str) or not extension_id.replace("_", "").isalnum():
        raise ContractError("command_extension.extension_id must be a safe identifier")

    operations = require_list(
        extension.get("operations"), "command_extension.operations"
    )
    expected_capabilities = missing_capabilities(decision, task_spec)
    actual_capabilities = [operation.get("capability") for operation in operations]
    if actual_capabilities != expected_capabilities:
        raise ContractError(
            "command_extension must exactly cover unique missing capabilities "
            f"in order: expected {expected_capabilities}, got {actual_capabilities}"
        )
    for operation in operations:
        capability = operation["capability"]
        allowed = ALLOWED_OPERATIONS.get(capability)
        if allowed is None:
            raise ContractError(f"Unsupported generated capability: {capability}")
        for key in ("operation_type", "command_name", "argument_names"):
            if operation.get(key) != allowed[key]:
                raise ContractError(
                    f"{capability}: generated {key} does not match safe operation"
                )
        if operation.get("coordinate_base") != allowed["coordinate_base"]:
            raise ContractError(
                f"{capability}: coordinate base does not match safe adapter"
            )
        if not isinstance(operation.get("rationale"), str):
            raise ContractError(f"{capability}: rationale is required")

    genericity = require_mapping(
        extension.get("genericity"), "command_extension.genericity"
    )
    if genericity.get("task_specific_literals_embedded") is not False:
        raise ContractError("generated command admits task-specific literals")
    serialized = json.dumps(extension, ensure_ascii=False).lower()
    for literal in task_target_literals(task_spec):
        if str(literal).lower() in serialized:
            raise ContractError(
                f"generated command spec contains target-specific literal {literal!r}"
            )


def validate_action_observation_bundle(
    bundle: dict[str, Any],
    task_spec: dict[str, Any],
    *,
    require_live: bool,
) -> None:
    bundle = require_mapping(bundle, "action_observations")
    if bundle.get("schema_version") != 1:
        raise ContractError("action_observations.schema_version must equal 1")
    if bundle.get("task_id") != task_spec["task_id"]:
        raise ContractError("action_observations changed task_id")
    records = require_list(bundle.get("actions"), "action_observations.actions")
    _exact_action_records(records, task_spec, "action_observations.actions")
    for record in records:
        provenance = record.get("provenance")
        if require_live and provenance != "live_gui":
            raise ContractError(
                f"{record['action_id']}: live GUI provenance required, got {provenance!r}"
            )
        if provenance not in {"live_gui", "recorded_gui", "replay_fixture", "live_cli"}:
            raise ContractError(
                f"{record['action_id']}: unsupported observation provenance"
            )
        if record.get("success") is not True:
            raise ContractError(f"{record['action_id']}: action did not succeed")
        for field in ("seed_fingerprint", "pre_state", "post_state"):
            if field not in record:
                raise ContractError(f"{record['action_id']}: missing {field}")
        require_mapping(record["pre_state"], f"{record['action_id']}.pre_state")
        require_mapping(record["post_state"], f"{record['action_id']}.post_state")


def expected_extension_argv(
    action: dict[str, Any], extension: dict[str, Any] | None = None
) -> list[str]:
    if extension is not None and extension.get("schema_version") == 2:
        return render_generated_extension_argv(action, extension)
    try:
        return default_operation_registry().require_action(action).render_cli_argv(action)
    except PipelineRuntimeError as exc:
        raise ContractError(str(exc)) from exc


def task_target_literals(task_spec: dict[str, Any]) -> list[str]:
    explicit = task_spec.get("target_specific_literals")
    if isinstance(explicit, list):
        return [str(item) for item in explicit]
    literals: list[str] = []
    for action in task_spec.get("actions", []):
        arguments = action.get("arguments", [])
        if isinstance(arguments, list):
            values = parse_named_values(arguments)
        elif isinstance(arguments, dict):
            values = arguments
        else:
            continue
        for name, value in values.items():
            if name in {"style_family", "target"}:
                continue
            if isinstance(value, str) and value and value not in literals:
                literals.append(value)
            elif isinstance(value, list):
                for item in value:
                    if isinstance(item, str) and item and item not in literals:
                        literals.append(item)
    return literals


def validate_adaptive_cli_test_spec(
    test_spec: dict[str, Any],
    task_spec: dict[str, Any],
    action_equivalence: dict[str, Any],
    capability_decision: dict[str, Any] | None = None,
    extension_spec: dict[str, Any] | None = None,
) -> None:
    if action_equivalence.get("passed") is not True:
        raise ContractError(
            "CLI test generation requires a passed live action-equivalence gate"
        )
    equivalent_ids = [
        case["action_id"]
        for case in action_equivalence.get("cases", [])
        if case.get("equivalent") is True
    ]
    expected_ids = [action["action_id"] for action in task_spec["actions"]]
    if equivalent_ids != expected_ids:
        raise ContractError(
            "action-equivalence report does not cover every source action"
        )

    test_spec = require_mapping(test_spec, "adaptive_cli_test_spec")
    expected_schema = 2 if capability_decision is not None else 1
    if test_spec.get("schema_version") != expected_schema:
        raise ContractError(
            f"adaptive_cli_test_spec.schema_version must equal {expected_schema}"
        )
    if test_spec.get("task_id") != task_spec["task_id"]:
        raise ContractError("adaptive_cli_test_spec changed task_id")
    actions = require_list(test_spec.get("actions"), "adaptive_cli_test_spec.actions")
    _exact_action_records(actions, task_spec, "adaptive_cli_test_spec.actions")
    source_actions = {action["action_id"]: action for action in task_spec["actions"]}
    if capability_decision is None:
        expected_actions = {
            action_id: expected_extension_argv(action)
            for action_id, action in source_actions.items()
        }
        for action in actions:
            argv = require_string_list(
                action.get("extension_argv"),
                f"adaptive_cli_test_spec.{action['action_id']}.extension_argv",
            )
            if argv != expected_actions[action["action_id"]]:
                raise ContractError(
                    f"{action['action_id']}: CLI test action changed approved semantics"
                )
    else:
        decisions = {
            record["action_id"]: record
            for record in capability_decision["actions"]
        }
        for action in actions:
            action_id = action["action_id"]
            decision = decisions.get(action_id)
            if decision is None:
                raise ContractError(f"{action_id}: capability decision is missing")
            expected_runner = (
                "baseline_cli"
                if decision["status"] == "existing"
                else "generated_extension"
            )
            expected_argv = (
                decision["existing_argv"]
                if decision["status"] == "existing"
                else expected_extension_argv(
                    source_actions[action_id], extension_spec
                )
            )
            argv = require_string_list(
                action.get("argv"),
                f"adaptive_cli_test_spec.{action_id}.argv",
            )
            if action.get("runner") != expected_runner or argv != expected_argv:
                raise ContractError(
                    f"{action_id}: CLI test action changed approved runner/semantics"
                )

    checkpoints = require_list(
        test_spec.get("checkpoints"), "adaptive_cli_test_spec.checkpoints"
    )
    expected_checkpoints = [
        checkpoint["checkpoint_id"] for checkpoint in task_spec["checkpoints"]
    ]
    actual_checkpoints = [item.get("checkpoint_id") for item in checkpoints]
    if actual_checkpoints != expected_checkpoints:
        raise ContractError(
            "adaptive CLI test must exactly preserve checkpoint order and coverage"
        )
    if any(item.get("expected") is not True for item in checkpoints):
        raise ContractError("adaptive CLI test weakened an expected checkpoint")
