from __future__ import annotations

from copy import deepcopy
import re
from typing import Any, Mapping

from generation_pipeline.contracts import ContractError, require_list, require_mapping, require_string_list
from generation_pipeline.gui_observer_contract import observer_channel_requires_transient_ui
from generation_pipeline.task_spec import validate_task_spec


OBLIGATION_ANALYSIS_SCHEMA_V1: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "schema_version",
        "task_id",
        "status",
        "failure_reason",
        "obligations",
        "setup_action_ids",
    ],
    "properties": {
        "schema_version": {"type": "integer", "const": 1},
        "task_id": {"type": "string"},
        "status": {
            "type": "string",
            "enum": ["classified", "classification_failed"],
        },
        "failure_reason": {"type": "string"},
        "obligations": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "obligation_id",
                    "checkpoint_id",
                    "action_ids",
                    "kind",
                    "rationale",
                ],
                "properties": {
                    "obligation_id": {
                        "type": "string",
                        "pattern": "^[a-z][a-z0-9_]*$",
                    },
                    "checkpoint_id": {"type": "string"},
                    "action_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                    "kind": {
                        "type": "string",
                        "enum": [
                            "semantic_obligation",
                            "gui_specific_obligation",
                        ],
                    },
                    "rationale": {"type": "string"},
                },
            },
        },
        "setup_action_ids": {
            "type": "array",
            "items": {"type": "string"},
        },
    },
}


OBLIGATION_ANALYSIS_SCHEMA_V2: dict[str, Any] = deepcopy(
    OBLIGATION_ANALYSIS_SCHEMA_V1
)
OBLIGATION_ANALYSIS_SCHEMA_V2["properties"]["schema_version"]["const"] = 2
_V2_OBLIGATION_ITEM = OBLIGATION_ANALYSIS_SCHEMA_V2["properties"][
    "obligations"
]["items"]
_V2_OBLIGATION_ITEM["required"].insert(4, "temporal_role")
_V2_OBLIGATION_ITEM["properties"]["temporal_role"] = {
    "type": "string",
    "enum": ["before_action", "after_action"],
}

OBLIGATION_ANALYSIS_SCHEMA = OBLIGATION_ANALYSIS_SCHEMA_V1


_SAFE_ID = re.compile(r"^[a-z][a-z0-9_]*$")
_GUI_MARKERS = (
    "get_state_as_dict",
    "control",
    "dialog",
    "window",
    "widget",
    "button",
    "toolbar",
    "listbox",
    "combobox",
    "checkbox",
    "tabcontrol",
    "selectentrytext",
    "selected_option",
    "selected_text",
)
_OBLIGATION_KINDS = {
    "semantic_obligation",
    "gui_specific_obligation",
}
V2_CLASSIFICATION_POLICY = "model_primary_static_audit"
TEMPORAL_VALIDATION_POLICY = "semantic_strict_gui_specific_advisory"


def expected_obligation_kind(checkpoint: dict[str, Any]) -> str:
    oracle = checkpoint.get("oracle", {})
    source_evidence = checkpoint.get("source_evidence", {})
    observable = " ".join(
        str(value).lower()
        for value in (
            oracle.get("observer", ""),
            oracle.get("kind", ""),
            oracle.get("projection", ""),
            checkpoint.get("description", ""),
            checkpoint.get("source_assertion", ""),
            source_evidence.get("snippet", ""),
        )
    )
    if any(marker in observable for marker in _GUI_MARKERS):
        return "gui_specific_obligation"
    return "semantic_obligation"


def build_obligation_classification_audit(
    analysis: dict[str, Any], task_spec: dict[str, Any]
) -> dict[str, Any]:
    checkpoints = {
        checkpoint["checkpoint_id"]: checkpoint
        for checkpoint in task_spec["checkpoints"]
    }
    disagreements = []
    for record in analysis.get("obligations", []):
        checkpoint = checkpoints[record["checkpoint_id"]]
        static_kind = expected_obligation_kind(checkpoint)
        if record["kind"] == static_kind:
            continue
        disagreements.append(
            {
                "obligation_id": record["obligation_id"],
                "checkpoint_id": record["checkpoint_id"],
                "observer": checkpoint["oracle"]["observer"],
                "model_kind": record["kind"],
                "static_rule_kind": static_kind,
            }
        )
    return {
        "schema_version": 1,
        "policy": V2_CLASSIFICATION_POLICY,
        "blocking": False,
        "warning_count": len(disagreements),
        "disagreements": disagreements,
    }


def _validate_obligation_analysis_v1(
    analysis: dict[str, Any],
    task_spec: dict[str, Any],
    *,
    static_kind_disagreement_is_blocking: bool = True,
) -> None:
    validate_task_spec(task_spec)
    analysis = require_mapping(analysis, "obligation_analysis")
    expected_keys = {
        "schema_version",
        "task_id",
        "status",
        "failure_reason",
        "obligations",
        "setup_action_ids",
    }
    if set(analysis) != expected_keys:
        raise ContractError("obligation_analysis keys mismatch")
    if analysis.get("schema_version") != 1:
        raise ContractError("obligation_analysis.schema_version must equal 1")
    if analysis.get("task_id") != task_spec["task_id"]:
        raise ContractError("obligation_analysis changed task_id")
    status = analysis.get("status")
    if status not in {"classified", "classification_failed"}:
        raise ContractError("obligation_analysis.status is invalid")
    failure_reason = analysis.get("failure_reason")
    if not isinstance(failure_reason, str):
        raise ContractError("obligation_analysis.failure_reason must be a string")
    obligations = require_list(
        analysis.get("obligations"), "obligation_analysis.obligations"
    )
    setup_action_ids = require_string_list(
        analysis.get("setup_action_ids"),
        "obligation_analysis.setup_action_ids",
    )
    if status == "classification_failed":
        if not failure_reason.strip() or obligations or setup_action_ids:
            raise ContractError(
                "classification_failed requires a reason and empty classifications"
            )
        return
    if failure_reason:
        raise ContractError("classified obligation analysis cannot have a failure")

    source_actions = task_spec["actions"]
    source_checkpoints = task_spec["checkpoints"]
    action_ids = [action["action_id"] for action in source_actions]
    checkpoint_ids = [item["checkpoint_id"] for item in source_checkpoints]
    if [record.get("checkpoint_id") for record in obligations] != checkpoint_ids:
        raise ContractError(
            "obligations must cover every source checkpoint exactly once in order"
        )
    if len(obligations) != len(source_checkpoints):
        raise ContractError("obligation count must equal checkpoint count")
    obligation_ids: set[str] = set()
    action_index = {action_id: index for index, action_id in enumerate(action_ids)}
    referenced_actions: set[str] = set()
    checkpoints = {
        checkpoint["checkpoint_id"]: checkpoint
        for checkpoint in source_checkpoints
    }
    for index, record_value in enumerate(obligations):
        record = require_mapping(
            record_value, f"obligation_analysis.obligations[{index}]"
        )
        if set(record) != {
            "obligation_id",
            "checkpoint_id",
            "action_ids",
            "kind",
            "rationale",
        }:
            raise ContractError(f"obligation {index} keys mismatch")
        obligation_id = record.get("obligation_id")
        if (
            not isinstance(obligation_id, str)
            or _SAFE_ID.fullmatch(obligation_id) is None
            or obligation_id in obligation_ids
        ):
            raise ContractError(f"obligation {index} has an invalid or duplicate id")
        obligation_ids.add(obligation_id)
        linked = require_string_list(
            record.get("action_ids"), f"obligation {obligation_id}.action_ids"
        )
        if not linked or len(linked) != len(set(linked)):
            raise ContractError(
                f"obligation {obligation_id} requires unique linked actions"
            )
        if any(action_id not in action_index for action_id in linked):
            raise ContractError(f"obligation {obligation_id} references unknown action")
        if [action_index[action_id] for action_id in linked] != sorted(
            action_index[action_id] for action_id in linked
        ):
            raise ContractError(
                f"obligation {obligation_id} changed source action order"
            )
        referenced_actions.update(linked)
        kind = record.get("kind")
        if kind not in _OBLIGATION_KINDS:
            raise ContractError(
                f"obligation {obligation_id} has an invalid kind"
            )
        checkpoint = checkpoints[record["checkpoint_id"]]
        expected_kind = expected_obligation_kind(checkpoint)
        if static_kind_disagreement_is_blocking and kind != expected_kind:
            raise ContractError(
                f"obligation {obligation_id} must be {expected_kind} for observer "
                f"{checkpoint['oracle']['observer']!r}"
            )
        if not isinstance(record.get("rationale"), str) or not record["rationale"].strip():
            raise ContractError(f"obligation {obligation_id} requires a rationale")

    if len(set(setup_action_ids)) != len(setup_action_ids):
        raise ContractError("setup_action_ids contains duplicates")
    if any(action_id not in action_index for action_id in setup_action_ids):
        raise ContractError("setup_action_ids references an unknown action")
    if set(setup_action_ids) & referenced_actions:
        raise ContractError("setup-only actions cannot also be linked to checkpoints")
    if referenced_actions | set(setup_action_ids) != set(action_ids):
        raise ContractError("every source action must be linked or declared setup-only")


def validate_v1_model_primary_classification(
    analysis: dict[str, Any], task_spec: dict[str, Any]
) -> None:
    if not isinstance(analysis, dict) or analysis.get("schema_version") != 1:
        raise ContractError(
            "V1 model-primary classification repair requires schema_version 1"
        )
    _validate_obligation_analysis_v1(
        analysis,
        task_spec,
        static_kind_disagreement_is_blocking=False,
    )


def _deduplicate_in_order(values: list[str]) -> tuple[list[str], list[str]]:
    seen: set[str] = set()
    normalized = []
    removed = []
    for value in values:
        if value in seen:
            removed.append(value)
            continue
        seen.add(value)
        normalized.append(value)
    return normalized, removed


def normalize_obligation_analysis(
    analysis: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    raw = deepcopy(require_mapping(analysis, "obligation_analysis"))
    normalized = deepcopy(raw)
    records = require_list(
        normalized.get("obligations"), "obligation_analysis.obligations"
    )
    changes = []
    for index, value in enumerate(records):
        record = require_mapping(
            value, f"obligation_analysis.obligations[{index}]"
        )
        action_ids = require_string_list(
            record.get("action_ids"),
            f"obligation_analysis.obligations[{index}].action_ids",
        )
        deduplicated, removed = _deduplicate_in_order(action_ids)
        record["action_ids"] = deduplicated
        if removed:
            changes.append(
                {
                    "field": f"obligations[{index}].action_ids",
                    "raw": action_ids,
                    "normalized": deduplicated,
                    "removed_exact_duplicates": removed,
                }
            )
    setup_ids = require_string_list(
        normalized.get("setup_action_ids"),
        "obligation_analysis.setup_action_ids",
    )
    deduplicated_setup, removed_setup = _deduplicate_in_order(setup_ids)
    normalized["setup_action_ids"] = deduplicated_setup
    if removed_setup:
        changes.append(
            {
                "field": "setup_action_ids",
                "raw": setup_ids,
                "normalized": deduplicated_setup,
                "removed_exact_duplicates": removed_setup,
            }
        )
    return normalized, {
        "schema_version": 1,
        "policy": "remove_exact_duplicates_preserving_first_occurrence",
        "changed": bool(changes),
        "changes": changes,
    }


def normalize_transient_ui_obligations(
    analysis: dict[str, Any], task_spec: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    validate_task_spec(task_spec)
    normalized = deepcopy(require_mapping(analysis, "obligation_analysis"))
    checkpoints = {
        item["checkpoint_id"]: item for item in task_spec["checkpoints"]
    }
    changes = []
    for index, record in enumerate(normalized.get("obligations", [])):
        checkpoint = checkpoints.get(record.get("checkpoint_id"))
        if checkpoint is None:
            continue
        observer = checkpoint["oracle"]["observer"]
        projection = checkpoint["oracle"]["projection"]
        if (
            observer_channel_requires_transient_ui(observer, projection)
            and record.get("kind") == "semantic_obligation"
        ):
            record["kind"] = "gui_specific_obligation"
            changes.append(
                {
                    "field": f"obligations[{index}].kind",
                    "obligation_id": record.get("obligation_id"),
                    "checkpoint_id": record.get("checkpoint_id"),
                    "observer": observer,
                    "projection": projection,
                    "raw": "semantic_obligation",
                    "normalized": "gui_specific_obligation",
                    "rule": "observer_requires_transient_ui",
                }
            )
    return normalized, {
        "schema_version": 1,
        "policy": "transient_ui_observers_are_gui_specific",
        "changed": bool(changes),
        "changes": changes,
    }


def build_temporal_evidence(
    task_spec: dict[str, Any], evidence_audit: dict[str, Any]
) -> dict[str, Any]:
    validate_task_spec(task_spec)
    audit = require_mapping(evidence_audit, "evidence_audit")
    records = require_list(audit.get("records"), "evidence_audit.records")
    by_key: dict[tuple[str, str], dict[str, Any]] = {}
    for index, value in enumerate(records):
        record = require_mapping(value, f"evidence_audit.records[{index}]")
        target_type = record.get("target_type")
        target_id = record.get("target_id")
        if target_type not in {"action", "checkpoint"} or not isinstance(
            target_id, str
        ):
            continue
        key = (target_type, target_id)
        if key in by_key:
            raise ContractError(
                f"temporal evidence contains duplicate target: {target_type}:{target_id}"
            )
        start_line = record.get("start_line")
        end_line = record.get("end_line")
        symbol = record.get("symbol")
        if (
            not isinstance(start_line, int)
            or not isinstance(end_line, int)
            or start_line < 1
            or end_line < start_line
            or not isinstance(symbol, str)
            or not symbol
        ):
            raise ContractError(
                f"temporal evidence has an invalid source anchor: {target_type}:{target_id}"
            )
        anchored = {
            "target_type": target_type,
            "target_id": target_id,
            "symbol": symbol,
            "start_line": start_line,
            "end_line": end_line,
        }
        execution_order = record.get("execution_order")
        execution_path = record.get("execution_path")
        if (
            isinstance(execution_order, int)
            and not isinstance(execution_order, bool)
            and execution_order >= 0
        ):
            anchored["execution_order"] = execution_order
            if isinstance(execution_path, list) and all(
                isinstance(item, str) and item for item in execution_path
            ):
                anchored["execution_path"] = list(execution_path)
        by_key[key] = anchored

    ordered = []
    for target_type, items, id_key in (
        ("action", task_spec["actions"], "action_id"),
        ("checkpoint", task_spec["checkpoints"], "checkpoint_id"),
    ):
        for item in items:
            key = (target_type, item[id_key])
            if key not in by_key:
                raise ContractError(
                    f"temporal evidence is missing {target_type}:{item[id_key]}"
                )
            ordered.append(deepcopy(by_key[key]))
    return {
        "schema_version": 1,
        "mode": "trusted_python_source_anchors",
        "records": ordered,
    }


def source_precedes(
    action_location: Mapping[str, Any], checkpoint_location: Mapping[str, Any]
) -> bool | None:
    same_symbol = action_location.get("symbol") == checkpoint_location.get("symbol")
    action_line = action_location.get("start_line")
    action_end = action_location.get("end_line")
    checkpoint_line = checkpoint_location.get("start_line")
    checkpoint_end = checkpoint_location.get("end_line")
    if same_symbol and (
        not isinstance(action_line, int)
        or not isinstance(action_end, int)
        or not isinstance(checkpoint_line, int)
        or not isinstance(checkpoint_end, int)
    ):
        return None
    if same_symbol and action_end < checkpoint_line:
        return True
    action_order = action_location.get("execution_order")
    checkpoint_order = checkpoint_location.get("execution_order")
    if (
        isinstance(action_order, int)
        and not isinstance(action_order, bool)
        and isinstance(checkpoint_order, int)
        and not isinstance(checkpoint_order, bool)
        and (
            not same_symbol
            or (
                action_line <= checkpoint_end
                and checkpoint_line <= action_end
            )
        )
    ):
        return action_order < checkpoint_order
    if not same_symbol:
        return None
    return action_line < checkpoint_line


def build_gui_specific_temporal_audit(
    analysis: dict[str, Any],
    task_spec: dict[str, Any],
    temporal_evidence: dict[str, Any],
) -> dict[str, Any]:
    locations = {
        (record.get("target_type"), record.get("target_id")): record
        for record in temporal_evidence["records"]
    }
    action_ids = [action["action_id"] for action in task_spec["actions"]]
    setup_ids = set(analysis["setup_action_ids"])
    warnings = []
    for record in analysis["obligations"]:
        if record["kind"] != "gui_specific_obligation":
            continue
        checkpoint_id = record["checkpoint_id"]
        checkpoint_location = locations[("checkpoint", checkpoint_id)]
        if record["temporal_role"] == "before_action":
            preceding = []
            for action_id in action_ids:
                if action_id in setup_ids:
                    continue
                action_location = locations[("action", action_id)]
                if source_precedes(action_location, checkpoint_location) is True:
                    preceding.append(action_id)
            if preceding:
                warnings.append(
                    {
                        "code": "before_action_follows_non_setup_actions",
                        "obligation_id": record["obligation_id"],
                        "checkpoint_id": checkpoint_id,
                        "preceding_non_setup_action_ids": preceding,
                    }
                )
        else:
            non_preceding = []
            incomparable = []
            for action_id in record["action_ids"]:
                action_location = locations[("action", action_id)]
                order = source_precedes(action_location, checkpoint_location)
                if order is None:
                    incomparable.append(action_id)
                elif order is False:
                    non_preceding.append(action_id)
            if incomparable or non_preceding:
                warnings.append(
                    {
                        "code": "after_action_source_order_disagreement",
                        "obligation_id": record["obligation_id"],
                        "checkpoint_id": checkpoint_id,
                        "incomparable_action_ids": incomparable,
                        "non_preceding_action_ids": non_preceding,
                    }
                )
    return {
        "schema_version": 1,
        "policy": TEMPORAL_VALIDATION_POLICY,
        "semantic_source_order_blocking": True,
        "gui_specific_source_order_blocking": False,
        "warning_count": len(warnings),
        "warnings": warnings,
    }


def _validate_obligation_analysis_v2(
    analysis: dict[str, Any],
    task_spec: dict[str, Any],
    temporal_evidence: dict[str, Any] | None,
) -> None:
    validate_task_spec(task_spec)
    analysis = require_mapping(analysis, "obligation_analysis")
    expected_keys = {
        "schema_version",
        "task_id",
        "status",
        "failure_reason",
        "obligations",
        "setup_action_ids",
    }
    if set(analysis) != expected_keys:
        raise ContractError("obligation_analysis keys mismatch")
    if analysis.get("schema_version") != 2:
        raise ContractError("obligation_analysis.schema_version must equal 2")
    if analysis.get("task_id") != task_spec["task_id"]:
        raise ContractError("obligation_analysis changed task_id")
    status = analysis.get("status")
    if status not in {"classified", "classification_failed"}:
        raise ContractError("obligation_analysis.status is invalid")
    failure_reason = analysis.get("failure_reason")
    if not isinstance(failure_reason, str):
        raise ContractError("obligation_analysis.failure_reason must be a string")
    obligations = require_list(
        analysis.get("obligations"), "obligation_analysis.obligations"
    )
    setup_action_ids = require_string_list(
        analysis.get("setup_action_ids"),
        "obligation_analysis.setup_action_ids",
    )
    if status == "classification_failed":
        if not failure_reason.strip() or obligations or setup_action_ids:
            raise ContractError(
                "classification_failed requires a reason and empty classifications"
            )
        return
    if failure_reason:
        raise ContractError("classified obligation analysis cannot have a failure")
    if temporal_evidence is None:
        raise ContractError("V2 obligation analysis requires trusted temporal evidence")

    evidence = require_mapping(temporal_evidence, "temporal_evidence")
    if evidence.get("schema_version") != 1:
        raise ContractError("temporal_evidence.schema_version must equal 1")
    evidence_records = require_list(
        evidence.get("records"), "temporal_evidence.records"
    )
    locations = {
        (item.get("target_type"), item.get("target_id")): item
        for item in evidence_records
        if isinstance(item, dict)
    }
    source_actions = task_spec["actions"]
    source_checkpoints = task_spec["checkpoints"]
    action_ids = [action["action_id"] for action in source_actions]
    checkpoint_ids = [item["checkpoint_id"] for item in source_checkpoints]
    if [record.get("checkpoint_id") for record in obligations] != checkpoint_ids:
        raise ContractError(
            "obligations must cover every source checkpoint exactly once in order"
        )
    if len(obligations) != len(source_checkpoints):
        raise ContractError("obligation count must equal checkpoint count")

    action_index = {action_id: index for index, action_id in enumerate(action_ids)}
    checkpoints = {item["checkpoint_id"]: item for item in source_checkpoints}
    obligation_ids: set[str] = set()
    referenced_actions: set[str] = set()
    setup_set = set(setup_action_ids)
    if len(setup_set) != len(setup_action_ids):
        raise ContractError(
            "setup_action_ids still contains duplicates after normalization"
        )
    if any(action_id not in action_index for action_id in setup_action_ids):
        raise ContractError("setup_action_ids references an unknown action")

    for index, value in enumerate(obligations):
        record = require_mapping(value, f"obligation_analysis.obligations[{index}]")
        if set(record) != {
            "obligation_id",
            "checkpoint_id",
            "action_ids",
            "kind",
            "temporal_role",
            "rationale",
        }:
            raise ContractError(f"obligation {index} keys mismatch")
        obligation_id = record.get("obligation_id")
        if (
            not isinstance(obligation_id, str)
            or _SAFE_ID.fullmatch(obligation_id) is None
            or obligation_id in obligation_ids
        ):
            raise ContractError(f"obligation {index} has an invalid or duplicate id")
        obligation_ids.add(obligation_id)
        kind = record.get("kind")
        if kind not in _OBLIGATION_KINDS:
            raise ContractError(
                f"obligation {obligation_id} has an invalid kind"
            )
        linked = require_string_list(
            record.get("action_ids"), f"obligation {obligation_id}.action_ids"
        )
        if len(linked) != len(set(linked)):
            raise ContractError(
                f"obligation {obligation_id} still contains duplicate action IDs after normalization"
            )
        if any(action_id not in action_index for action_id in linked):
            raise ContractError(f"obligation {obligation_id} references unknown action")
        if [action_index[action_id] for action_id in linked] != sorted(
            action_index[action_id] for action_id in linked
        ):
            raise ContractError(
                f"obligation {obligation_id} changed source action order"
            )
        temporal_role = record.get("temporal_role")
        if temporal_role not in {"before_action", "after_action"}:
            raise ContractError(
                f"obligation {obligation_id} has an invalid temporal_role"
            )
        if temporal_role == "before_action" and linked:
            raise ContractError(
                f"before_action obligation {obligation_id} must not claim a causing action"
            )
        if temporal_role == "after_action" and not linked:
            raise ContractError(
                f"after_action obligation {obligation_id} requires at least one linked action"
            )

        checkpoint_id = record.get("checkpoint_id")
        checkpoint = checkpoints.get(checkpoint_id)
        if checkpoint is None:
            raise ContractError(f"obligation {obligation_id} references unknown checkpoint")
        checkpoint_location = locations.get(("checkpoint", checkpoint_id))
        if not isinstance(checkpoint_location, dict):
            raise ContractError(
                f"temporal evidence is missing checkpoint:{checkpoint_id}"
            )
        checkpoint_line = checkpoint_location.get("start_line")
        if not isinstance(checkpoint_line, int):
            raise ContractError(
                f"temporal evidence has no checkpoint line for {checkpoint_id}"
            )
        if kind == "semantic_obligation" and temporal_role == "after_action":
            for action_id in linked:
                action_location = locations.get(("action", action_id))
                if not isinstance(action_location, dict):
                    raise ContractError(
                        f"temporal evidence is missing action:{action_id}"
                    )
                order = source_precedes(action_location, checkpoint_location)
                if order is None:
                    raise ContractError(
                        f"cannot compare source order for action {action_id} and checkpoint {checkpoint_id}"
                    )
                if order is False:
                    raise ContractError(
                        f"after_action obligation {obligation_id} links an action that does not precede its checkpoint"
                    )
        elif kind == "semantic_obligation":
            for action_id in action_ids:
                if action_id in setup_set:
                    continue
                action_location = locations.get(("action", action_id))
                if isinstance(action_location, dict) and source_precedes(
                    action_location, checkpoint_location
                ) is True:
                    raise ContractError(
                        f"before_action obligation {obligation_id} follows non-setup action {action_id}"
                    )

        if not isinstance(record.get("rationale"), str) or not record["rationale"].strip():
            raise ContractError(f"obligation {obligation_id} requires a rationale")
        referenced_actions.update(linked)

    if setup_set & referenced_actions:
        raise ContractError("setup-only actions cannot also be linked to checkpoints")
    if referenced_actions | setup_set != set(action_ids):
        raise ContractError("every source action must be linked or declared setup-only")


def validate_obligation_analysis(
    analysis: dict[str, Any],
    task_spec: dict[str, Any],
    *,
    temporal_evidence: dict[str, Any] | None = None,
) -> None:
    version = analysis.get("schema_version") if isinstance(analysis, dict) else None
    if version == 1:
        _validate_obligation_analysis_v1(analysis, task_spec)
        return
    if version == 2:
        _validate_obligation_analysis_v2(analysis, task_spec, temporal_evidence)
        return
    raise ContractError("obligation_analysis.schema_version must equal 1 or 2")


def materialize_obligation_analysis(
    analysis: dict[str, Any],
    task_spec: dict[str, Any],
    *,
    temporal_evidence: dict[str, Any] | None = None,
    normalization_audit: dict[str, Any] | None = None,
) -> dict[str, Any]:
    validate_obligation_analysis(
        analysis, task_spec, temporal_evidence=temporal_evidence
    )
    if analysis["status"] == "classification_failed":
        return deepcopy(analysis)
    actions = {action["action_id"]: action for action in task_spec["actions"]}
    checkpoints = {
        item["checkpoint_id"]: item for item in task_spec["checkpoints"]
    }
    materialized = deepcopy(analysis)
    for record in materialized["obligations"]:
        record["source_actions"] = [
            deepcopy(actions[action_id]) for action_id in record["action_ids"]
        ]
        record["source_checkpoint"] = deepcopy(
            checkpoints[record["checkpoint_id"]]
        )
    semantic = sum(
        record["kind"] == "semantic_obligation"
        for record in analysis["obligations"]
    )
    gui_specific = len(analysis["obligations"]) - semantic
    if semantic and gui_specific:
        case_classification = "partially_migratable"
    elif semantic:
        case_classification = "fully_migratable"
    else:
        case_classification = "gui_only"
    materialized["case_classification"] = case_classification
    materialized["metrics"] = {
        "obligations": len(analysis["obligations"]),
        "semantic_obligations": semantic,
        "gui_specific_obligations": gui_specific,
        "setup_only_actions": len(analysis["setup_action_ids"]),
    }
    if analysis["schema_version"] == 2:
        classification_audit = build_obligation_classification_audit(
            analysis, task_spec
        )
        temporal_audit = build_gui_specific_temporal_audit(
            analysis, task_spec, temporal_evidence
        )
        materialized["metrics"].update(
            {
                "before_action_obligations": sum(
                    record["temporal_role"] == "before_action"
                    for record in analysis["obligations"]
                ),
                "after_action_obligations": sum(
                    record["temporal_role"] == "after_action"
                    for record in analysis["obligations"]
                ),
                "classification_warnings": classification_audit[
                    "warning_count"
                ],
                "gui_specific_temporal_warnings": temporal_audit[
                    "warning_count"
                ],
            }
        )
        materialized["classification_audit"] = classification_audit
        materialized["temporal_audit"] = temporal_audit
        materialized["normalization_audit"] = deepcopy(
            normalization_audit
            or {
                "schema_version": 1,
                "policy": "remove_exact_duplicates_preserving_first_occurrence",
                "changed": False,
                "changes": [],
            }
        )
    return materialized


def semantic_task_spec(
    task_spec: dict[str, Any], analysis: dict[str, Any]
) -> dict[str, Any] | None:
    validate_obligation_analysis(analysis, task_spec)
    if analysis["status"] != "classified":
        return None
    semantic = [
        record
        for record in analysis["obligations"]
        if record["kind"] == "semantic_obligation"
        and (
            analysis["schema_version"] == 1
            or record["temporal_role"] == "after_action"
        )
    ]
    if not semantic:
        return None
    kept_action_ids = {
        action_id for record in semantic for action_id in record["action_ids"]
    }
    kept_checkpoint_ids = {record["checkpoint_id"] for record in semantic}
    sliced = deepcopy(task_spec)
    sliced["actions"] = [
        action
        for action in sliced["actions"]
        if action["action_id"] in kept_action_ids
    ]
    sliced["checkpoints"] = [
        checkpoint
        for checkpoint in sliced["checkpoints"]
        if checkpoint["checkpoint_id"] in kept_checkpoint_ids
    ]
    validate_task_spec(sliced)
    return sliced
