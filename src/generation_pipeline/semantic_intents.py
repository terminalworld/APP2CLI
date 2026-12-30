from __future__ import annotations

from copy import deepcopy
import re
from typing import Any

from generation_pipeline.contracts import ContractError, require_list, require_mapping, require_string_list
from generation_pipeline.obligations import validate_obligation_analysis
from generation_pipeline.task_spec import parse_named_values


_SAFE_ID = re.compile(r"^[a-z][a-z0-9_]*$")
_CAPABILITY = re.compile(r"^[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+$")


SEMANTIC_INTENT_SCHEMA_V1: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "schema_version",
        "task_id",
        "status",
        "failure_reason",
        "intents",
        "gui_specific_obligation_ids",
    ],
    "properties": {
        "schema_version": {"type": "integer", "const": 1},
        "task_id": {"type": "string"},
        "status": {
            "type": "string",
            "enum": ["derived", "derivation_failed"],
        },
        "failure_reason": {"type": "string"},
        "intents": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "intent_id",
                    "operation",
                    "capability",
                    "obligation_ids",
                    "source_action_ids",
                    "checkpoint_ids",
                    "argument_bindings",
                    "rationale",
                ],
                "properties": {
                    "intent_id": {
                        "type": "string",
                        "pattern": "^[a-z][a-z0-9_]*$",
                    },
                    "operation": {
                        "type": "string",
                        "pattern": "^[a-z][a-z0-9_]*$",
                    },
                    "capability": {
                        "type": "string",
                        "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)+$",
                    },
                    "obligation_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                    "source_action_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                    "checkpoint_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                    "argument_bindings": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": [
                                "parameter_name",
                                "source_action_id",
                                "source_argument_name",
                            ],
                            "properties": {
                                "parameter_name": {
                                    "type": "string",
                                    "pattern": "^[a-z][a-z0-9_]*$",
                                },
                                "source_action_id": {"type": "string"},
                                "source_argument_name": {"type": "string"},
                            },
                        },
                    },
                    "rationale": {"type": "string"},
                },
            },
        },
        "gui_specific_obligation_ids": {
            "type": "array",
            "items": {"type": "string"},
        },
    },
}


SEMANTIC_INTENT_SCHEMA_V2: dict[str, Any] = deepcopy(SEMANTIC_INTENT_SCHEMA_V1)
SEMANTIC_INTENT_SCHEMA_V2["properties"]["schema_version"]["const"] = 2
SEMANTIC_INTENT_SCHEMA_V2["required"].insert(
    -1, "semantic_before_action_obligation_ids"
)
SEMANTIC_INTENT_SCHEMA_V2["properties"][
    "semantic_before_action_obligation_ids"
] = {
    "type": "array",
    "items": {"type": "string"},
}

SEMANTIC_INTENT_SCHEMA = SEMANTIC_INTENT_SCHEMA_V1


def _required_action_ids(
    obligation_ids: list[str],
    obligations_by_id: dict[str, dict[str, Any]],
    source_action_ids: list[str],
) -> list[str]:
    required = {
        action_id
        for obligation_id in obligation_ids
        for action_id in obligations_by_id[obligation_id]["action_ids"]
    }
    return [action_id for action_id in source_action_ids if action_id in required]


def _validate_semantic_intents_v1(
    artifact: dict[str, Any],
    task_spec: dict[str, Any],
    obligation_analysis: dict[str, Any],
) -> None:
    validate_obligation_analysis(obligation_analysis, task_spec)
    if obligation_analysis["status"] != "classified":
        raise ContractError("semantic intents require classified obligations")
    artifact = require_mapping(artifact, "semantic_intents")
    required_keys = {
        "schema_version",
        "task_id",
        "status",
        "failure_reason",
        "intents",
        "gui_specific_obligation_ids",
    }
    if set(artifact) != required_keys:
        raise ContractError("semantic_intents keys mismatch")
    if artifact.get("schema_version") != 1:
        raise ContractError("semantic_intents.schema_version must equal 1")
    if artifact.get("task_id") != task_spec["task_id"]:
        raise ContractError("semantic_intents changed task_id")
    status = artifact.get("status")
    if status not in {"derived", "derivation_failed"}:
        raise ContractError("semantic_intents.status is invalid")
    failure_reason = artifact.get("failure_reason")
    if not isinstance(failure_reason, str):
        raise ContractError("semantic_intents.failure_reason must be a string")
    intents = require_list(artifact.get("intents"), "semantic_intents.intents")

    obligations = obligation_analysis["obligations"]
    semantic_records = [
        item for item in obligations if item["kind"] == "semantic_obligation"
    ]
    gui_ids = [
        item["obligation_id"]
        for item in obligations
        if item["kind"] == "gui_specific_obligation"
    ]
    actual_gui_ids = require_string_list(
        artifact.get("gui_specific_obligation_ids"),
        "semantic_intents.gui_specific_obligation_ids",
    )
    if actual_gui_ids != gui_ids:
        raise ContractError(
            "semantic_intents must preserve every GUI-specific obligation in order"
        )

    if status == "derivation_failed":
        if not failure_reason.strip() or intents:
            raise ContractError(
                "derivation_failed requires a reason and empty intents"
            )
        return
    if failure_reason:
        raise ContractError("derived semantic intents cannot have a failure reason")
    if bool(semantic_records) != bool(intents):
        raise ContractError(
            "derived semantic intents must exist exactly when semantic obligations exist"
        )

    obligations_by_id = {item["obligation_id"]: item for item in semantic_records}
    expected_obligation_ids = list(obligations_by_id)
    checkpoints_by_obligation = {
        item["obligation_id"]: item["checkpoint_id"] for item in semantic_records
    }
    source_actions = {item["action_id"]: item for item in task_spec["actions"]}
    source_action_ids = list(source_actions)
    seen_intent_ids: set[str] = set()
    flattened_obligation_ids: list[str] = []

    for index, raw_intent in enumerate(intents):
        intent = require_mapping(raw_intent, f"semantic_intents.intents[{index}]")
        expected_keys = {
            "intent_id",
            "operation",
            "capability",
            "obligation_ids",
            "source_action_ids",
            "checkpoint_ids",
            "argument_bindings",
            "rationale",
        }
        if set(intent) != expected_keys:
            raise ContractError(f"semantic intent {index} keys mismatch")
        intent_id = intent.get("intent_id")
        if (
            not isinstance(intent_id, str)
            or _SAFE_ID.fullmatch(intent_id) is None
            or intent_id in seen_intent_ids
        ):
            raise ContractError(f"semantic intent {index} has an invalid or duplicate id")
        seen_intent_ids.add(intent_id)
        operation = intent.get("operation")
        if not isinstance(operation, str) or _SAFE_ID.fullmatch(operation) is None:
            raise ContractError(f"semantic intent {intent_id} has invalid operation")
        capability = intent.get("capability")
        if not isinstance(capability, str) or _CAPABILITY.fullmatch(capability) is None:
            raise ContractError(f"semantic intent {intent_id} has invalid capability")
        obligation_ids = require_string_list(
            intent.get("obligation_ids"),
            f"semantic intent {intent_id}.obligation_ids",
        )
        if not obligation_ids or len(obligation_ids) != len(set(obligation_ids)):
            raise ContractError(
                f"semantic intent {intent_id} requires unique obligations"
            )
        if any(item not in obligations_by_id for item in obligation_ids):
            raise ContractError(
                f"semantic intent {intent_id} references a non-semantic obligation"
            )
        flattened_obligation_ids.extend(obligation_ids)
        checkpoint_ids = require_string_list(
            intent.get("checkpoint_ids"),
            f"semantic intent {intent_id}.checkpoint_ids",
        )
        expected_checkpoints = [
            checkpoints_by_obligation[item] for item in obligation_ids
        ]
        if checkpoint_ids != expected_checkpoints:
            raise ContractError(
                f"semantic intent {intent_id} changed checkpoint coverage or order"
            )
        linked_actions = require_string_list(
            intent.get("source_action_ids"),
            f"semantic intent {intent_id}.source_action_ids",
        )
        expected_actions = _required_action_ids(
            obligation_ids, obligations_by_id, source_action_ids
        )
        if linked_actions != expected_actions:
            raise ContractError(
                f"semantic intent {intent_id} must retain its complete source actions"
            )

        bindings = require_list(
            intent.get("argument_bindings"),
            f"semantic intent {intent_id}.argument_bindings",
        )
        parameter_names: set[str] = set()
        bound_sources: set[tuple[str, str]] = set()
        for binding_index, raw_binding in enumerate(bindings):
            binding = require_mapping(
                raw_binding,
                f"semantic intent {intent_id}.argument_bindings[{binding_index}]",
            )
            if set(binding) != {
                "parameter_name",
                "source_action_id",
                "source_argument_name",
            }:
                raise ContractError(
                    f"semantic intent {intent_id} argument binding keys mismatch"
                )
            parameter_name = binding.get("parameter_name")
            if (
                not isinstance(parameter_name, str)
                or _SAFE_ID.fullmatch(parameter_name) is None
                or parameter_name in parameter_names
            ):
                raise ContractError(
                    f"semantic intent {intent_id} has invalid parameter binding"
                )
            parameter_names.add(parameter_name)
            action_id = binding.get("source_action_id")
            argument_name = binding.get("source_argument_name")
            if action_id not in linked_actions:
                raise ContractError(
                    f"semantic intent {intent_id} binds an unrelated source action"
                )
            if not isinstance(argument_name, str):
                raise ContractError(
                    f"semantic intent {intent_id} has invalid source argument name"
                )
            arguments = parse_named_values(source_actions[action_id]["arguments"])
            if argument_name not in arguments:
                raise ContractError(
                    f"semantic intent {intent_id} binds an unknown source argument"
                )
            source_binding = (action_id, argument_name)
            if source_binding in bound_sources:
                raise ContractError(
                    f"semantic intent {intent_id} duplicates a source argument binding"
                )
            bound_sources.add(source_binding)
        rationale = intent.get("rationale")
        if not isinstance(rationale, str) or not rationale.strip():
            raise ContractError(f"semantic intent {intent_id} requires a rationale")

    if flattened_obligation_ids != expected_obligation_ids:
        raise ContractError(
            "semantic intents must cover every semantic obligation exactly once in order"
        )


def _validate_semantic_intent_records(
    *,
    intents: list[Any],
    task_spec: dict[str, Any],
    semantic_records: list[dict[str, Any]],
) -> None:
    obligations_by_id = {item["obligation_id"]: item for item in semantic_records}
    expected_obligation_ids = list(obligations_by_id)
    checkpoints_by_obligation = {
        item["obligation_id"]: item["checkpoint_id"] for item in semantic_records
    }
    source_actions = {item["action_id"]: item for item in task_spec["actions"]}
    source_action_ids = list(source_actions)
    seen_intent_ids: set[str] = set()
    flattened_obligation_ids: list[str] = []
    for index, raw_intent in enumerate(intents):
        intent = require_mapping(raw_intent, f"semantic_intents.intents[{index}]")
        expected_keys = {
            "intent_id",
            "operation",
            "capability",
            "obligation_ids",
            "source_action_ids",
            "checkpoint_ids",
            "argument_bindings",
            "rationale",
        }
        if set(intent) != expected_keys:
            raise ContractError(f"semantic intent {index} keys mismatch")
        intent_id = intent.get("intent_id")
        if (
            not isinstance(intent_id, str)
            or _SAFE_ID.fullmatch(intent_id) is None
            or intent_id in seen_intent_ids
        ):
            raise ContractError(f"semantic intent {index} has an invalid or duplicate id")
        seen_intent_ids.add(intent_id)
        operation = intent.get("operation")
        if not isinstance(operation, str) or _SAFE_ID.fullmatch(operation) is None:
            raise ContractError(f"semantic intent {intent_id} has invalid operation")
        capability = intent.get("capability")
        if not isinstance(capability, str) or _CAPABILITY.fullmatch(capability) is None:
            raise ContractError(f"semantic intent {intent_id} has invalid capability")
        obligation_ids = require_string_list(
            intent.get("obligation_ids"),
            f"semantic intent {intent_id}.obligation_ids",
        )
        if not obligation_ids or len(obligation_ids) != len(set(obligation_ids)):
            raise ContractError(
                f"semantic intent {intent_id} requires unique obligations"
            )
        if any(item not in obligations_by_id for item in obligation_ids):
            raise ContractError(
                f"semantic intent {intent_id} references a non-after-action obligation"
            )
        flattened_obligation_ids.extend(obligation_ids)
        checkpoint_ids = require_string_list(
            intent.get("checkpoint_ids"),
            f"semantic intent {intent_id}.checkpoint_ids",
        )
        expected_checkpoints = [
            checkpoints_by_obligation[item] for item in obligation_ids
        ]
        if checkpoint_ids != expected_checkpoints:
            raise ContractError(
                f"semantic intent {intent_id} changed checkpoint coverage or order"
            )
        linked_actions = require_string_list(
            intent.get("source_action_ids"),
            f"semantic intent {intent_id}.source_action_ids",
        )
        expected_actions = _required_action_ids(
            obligation_ids, obligations_by_id, source_action_ids
        )
        if linked_actions != expected_actions:
            raise ContractError(
                f"semantic intent {intent_id} must retain its complete source actions"
            )
        bindings = require_list(
            intent.get("argument_bindings"),
            f"semantic intent {intent_id}.argument_bindings",
        )
        parameter_names: set[str] = set()
        bound_sources: set[tuple[str, str]] = set()
        for binding_index, raw_binding in enumerate(bindings):
            binding = require_mapping(
                raw_binding,
                f"semantic intent {intent_id}.argument_bindings[{binding_index}]",
            )
            if set(binding) != {
                "parameter_name",
                "source_action_id",
                "source_argument_name",
            }:
                raise ContractError(
                    f"semantic intent {intent_id} argument binding keys mismatch"
                )
            parameter_name = binding.get("parameter_name")
            if (
                not isinstance(parameter_name, str)
                or _SAFE_ID.fullmatch(parameter_name) is None
                or parameter_name in parameter_names
            ):
                raise ContractError(
                    f"semantic intent {intent_id} has invalid parameter binding"
                )
            parameter_names.add(parameter_name)
            action_id = binding.get("source_action_id")
            argument_name = binding.get("source_argument_name")
            if action_id not in linked_actions:
                raise ContractError(
                    f"semantic intent {intent_id} binds an unrelated source action"
                )
            if not isinstance(argument_name, str):
                raise ContractError(
                    f"semantic intent {intent_id} has invalid source argument name"
                )
            arguments = parse_named_values(source_actions[action_id]["arguments"])
            if argument_name not in arguments:
                raise ContractError(
                    f"semantic intent {intent_id} binds an unknown source argument"
                )
            source_binding = (action_id, argument_name)
            if source_binding in bound_sources:
                raise ContractError(
                    f"semantic intent {intent_id} duplicates a source argument binding"
                )
            bound_sources.add(source_binding)
        rationale = intent.get("rationale")
        if not isinstance(rationale, str) or not rationale.strip():
            raise ContractError(f"semantic intent {intent_id} requires a rationale")
    if flattened_obligation_ids != expected_obligation_ids:
        raise ContractError(
            "semantic intents must cover every semantic after-action obligation exactly once in order"
        )


def _validate_semantic_intents_v2(
    artifact: dict[str, Any],
    task_spec: dict[str, Any],
    obligation_analysis: dict[str, Any],
    temporal_evidence: dict[str, Any] | None,
) -> None:
    validate_obligation_analysis(
        obligation_analysis,
        task_spec,
        temporal_evidence=temporal_evidence,
    )
    if obligation_analysis["status"] != "classified":
        raise ContractError("semantic intents require classified obligations")
    artifact = require_mapping(artifact, "semantic_intents")
    required_keys = {
        "schema_version",
        "task_id",
        "status",
        "failure_reason",
        "intents",
        "semantic_before_action_obligation_ids",
        "gui_specific_obligation_ids",
    }
    if set(artifact) != required_keys:
        raise ContractError("semantic_intents keys mismatch")
    if artifact.get("schema_version") != 2:
        raise ContractError("semantic_intents.schema_version must equal 2")
    if artifact.get("task_id") != task_spec["task_id"]:
        raise ContractError("semantic_intents changed task_id")
    status = artifact.get("status")
    if status not in {"derived", "derivation_failed"}:
        raise ContractError("semantic_intents.status is invalid")
    failure_reason = artifact.get("failure_reason")
    if not isinstance(failure_reason, str):
        raise ContractError("semantic_intents.failure_reason must be a string")
    intents = require_list(artifact.get("intents"), "semantic_intents.intents")
    obligations = obligation_analysis["obligations"]
    semantic_before = [
        item
        for item in obligations
        if item["kind"] == "semantic_obligation"
        and item["temporal_role"] == "before_action"
    ]
    semantic_after = [
        item
        for item in obligations
        if item["kind"] == "semantic_obligation"
        and item["temporal_role"] == "after_action"
    ]
    expected_before_ids = [item["obligation_id"] for item in semantic_before]
    actual_before_ids = require_string_list(
        artifact.get("semantic_before_action_obligation_ids"),
        "semantic_intents.semantic_before_action_obligation_ids",
    )
    if actual_before_ids != expected_before_ids:
        raise ContractError(
            "semantic_intents must preserve every semantic before-action obligation in order"
        )
    expected_gui_ids = [
        item["obligation_id"]
        for item in obligations
        if item["kind"] == "gui_specific_obligation"
    ]
    actual_gui_ids = require_string_list(
        artifact.get("gui_specific_obligation_ids"),
        "semantic_intents.gui_specific_obligation_ids",
    )
    if actual_gui_ids != expected_gui_ids:
        raise ContractError(
            "semantic_intents must preserve every GUI-specific obligation in order"
        )
    if status == "derivation_failed":
        if not failure_reason.strip() or intents:
            raise ContractError(
                "derivation_failed requires a reason and empty intents"
            )
        return
    if failure_reason:
        raise ContractError("derived semantic intents cannot have a failure reason")
    if bool(semantic_after) != bool(intents):
        raise ContractError(
            "state-changing intents must exist exactly when semantic after-action obligations exist"
        )
    _validate_semantic_intent_records(
        intents=intents,
        task_spec=task_spec,
        semantic_records=semantic_after,
    )


def validate_semantic_intents(
    artifact: dict[str, Any],
    task_spec: dict[str, Any],
    obligation_analysis: dict[str, Any],
    *,
    temporal_evidence: dict[str, Any] | None = None,
) -> None:
    version = artifact.get("schema_version") if isinstance(artifact, dict) else None
    if version == 1:
        _validate_semantic_intents_v1(artifact, task_spec, obligation_analysis)
        return
    if version == 2:
        _validate_semantic_intents_v2(
            artifact, task_spec, obligation_analysis, temporal_evidence
        )
        return
    raise ContractError("semantic_intents.schema_version must equal 1 or 2")


def normalize_semantic_intents_for_obligations(
    artifact: dict[str, Any],
    task_spec: dict[str, Any],
    obligation_analysis: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    normalized = deepcopy(require_mapping(artifact, "semantic_intents"))
    obligations = obligation_analysis.get("obligations", [])
    semantic_after = [
        item
        for item in obligations
        if item.get("kind") == "semantic_obligation"
        and (
            obligation_analysis.get("schema_version") == 1
            or item.get("temporal_role") == "after_action"
        )
    ]
    semantic_after_ids = {item["obligation_id"] for item in semantic_after}
    obligations_by_id = {item["obligation_id"]: item for item in semantic_after}
    checkpoint_by_obligation = {
        item["obligation_id"]: item["checkpoint_id"] for item in semantic_after
    }
    source_action_ids = [item["action_id"] for item in task_spec["actions"]]
    changes = []
    retained_intents = []
    for intent in normalized.get("intents", []):
        raw_obligation_ids = list(intent.get("obligation_ids", []))
        retained_ids = [
            item for item in raw_obligation_ids if item in semantic_after_ids
        ]
        if not retained_ids:
            changes.append(
                {
                    "intent_id": intent.get("intent_id"),
                    "change": "removed_empty_intent",
                    "removed_obligation_ids": raw_obligation_ids,
                }
            )
            continue
        raw_actions = list(intent.get("source_action_ids", []))
        retained_actions = _required_action_ids(
            retained_ids, obligations_by_id, source_action_ids
        )
        intent["obligation_ids"] = retained_ids
        intent["checkpoint_ids"] = [
            checkpoint_by_obligation[item] for item in retained_ids
        ]
        intent["source_action_ids"] = retained_actions
        intent["argument_bindings"] = [
            item
            for item in intent.get("argument_bindings", [])
            if item.get("source_action_id") in retained_actions
        ]
        if retained_ids != raw_obligation_ids or retained_actions != raw_actions:
            changes.append(
                {
                    "intent_id": intent.get("intent_id"),
                    "change": "realigned_to_semantic_obligations",
                    "raw_obligation_ids": raw_obligation_ids,
                    "normalized_obligation_ids": retained_ids,
                    "raw_source_action_ids": raw_actions,
                    "normalized_source_action_ids": retained_actions,
                }
            )
        retained_intents.append(intent)
    normalized["intents"] = retained_intents
    normalized["gui_specific_obligation_ids"] = [
        item["obligation_id"]
        for item in obligations
        if item.get("kind") == "gui_specific_obligation"
    ]
    if normalized.get("schema_version") == 2:
        normalized["semantic_before_action_obligation_ids"] = [
            item["obligation_id"]
            for item in obligations
            if item.get("kind") == "semantic_obligation"
            and item.get("temporal_role") == "before_action"
        ]
    return normalized, {
        "schema_version": 1,
        "policy": "retain_model_grouping_for_remaining_semantic_obligations",
        "changed": bool(changes),
        "changes": changes,
    }


def materialize_semantic_intents(
    artifact: dict[str, Any],
    task_spec: dict[str, Any],
    obligation_analysis: dict[str, Any],
    *,
    temporal_evidence: dict[str, Any] | None = None,
) -> dict[str, Any]:
    validate_semantic_intents(
        artifact,
        task_spec,
        obligation_analysis,
        temporal_evidence=temporal_evidence,
    )
    materialized = deepcopy(artifact)
    if artifact["status"] == "derivation_failed":
        return materialized
    actions = {item["action_id"]: item for item in task_spec["actions"]}
    obligations = {
        item["obligation_id"]: item for item in obligation_analysis["obligations"]
    }
    checkpoints = {
        item["checkpoint_id"]: item for item in task_spec["checkpoints"]
    }
    for intent in materialized["intents"]:
        bound_arguments = []
        for binding in intent["argument_bindings"]:
            source_action = actions[binding["source_action_id"]]
            typed = next(
                item
                for item in source_action["arguments"]
                if item["name"] == binding["source_argument_name"]
            )
            bound_arguments.append(
                {
                    "name": binding["parameter_name"],
                    "value_type": typed["value_type"],
                    "value": typed["value"],
                    "source_action_id": binding["source_action_id"],
                    "source_argument_name": binding["source_argument_name"],
                }
            )
        intent["bound_arguments"] = bound_arguments
        intent["source_actions"] = [
            deepcopy(actions[action_id])
            for action_id in intent["source_action_ids"]
        ]
        intent["source_obligations"] = [
            deepcopy(obligations[obligation_id])
            for obligation_id in intent["obligation_ids"]
        ]
        intent["source_checkpoints"] = [
            deepcopy(checkpoints[checkpoint_id])
            for checkpoint_id in intent["checkpoint_ids"]
        ]
    semantic_before = [
        item
        for item in obligation_analysis["obligations"]
        if item["kind"] == "semantic_obligation"
        and (
            obligation_analysis["schema_version"] == 2
            and item["temporal_role"] == "before_action"
        )
    ]
    semantic_after = [
        item
        for item in obligation_analysis["obligations"]
        if item["kind"] == "semantic_obligation"
        and (
            obligation_analysis["schema_version"] == 1
            or item["temporal_role"] == "after_action"
        )
    ]
    materialized["metrics"] = {
        "semantic_obligations": len(semantic_before) + len(semantic_after),
        "gui_specific_obligations": len(
            materialized["gui_specific_obligation_ids"]
        ),
        "semantic_intents": len(materialized["intents"]),
        "source_actions": len(
            {
                action_id
                for intent in artifact["intents"]
                for action_id in intent["source_action_ids"]
            }
        ),
    }
    if artifact["schema_version"] == 2:
        materialized["mode"] = (
            "mixed"
            if semantic_before and semantic_after
            else "observation_only"
            if semantic_before
            else "state_changing"
            if semantic_after
            else "no_semantic_obligation"
        )
        materialized["semantic_before_action_obligations"] = [
            deepcopy(item) for item in semantic_before
        ]
        materialized["semantic_before_action_checkpoints"] = [
            deepcopy(checkpoints[item["checkpoint_id"]])
            for item in semantic_before
        ]
        materialized["metrics"].update(
            {
                "semantic_before_action_obligations": len(semantic_before),
                "semantic_after_action_obligations": len(semantic_after),
            }
        )
    return materialized
