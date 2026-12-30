from __future__ import annotations

from copy import deepcopy
import re
from typing import Any

from generation_pipeline.adaptive_contracts import task_target_literals
from generation_pipeline.semantic_intents import (
    materialize_semantic_intents,
    validate_semantic_intents,
)
from generation_pipeline.task_spec import parse_typed_value


_UNO_COMMAND = re.compile(r"\.uno:[A-Za-z][A-Za-z0-9_]*")
_GUI_OPERATION_MARKERS = (
    "dialog",
    "select_option",
    "select_tab",
    "click",
    "cancel",
    "window",
)
_APPLICATION_OPERATION_MARKERS = (
    "script",
    "program",
    "translate",
    "wait_until",
    "resolve",
)


def implementation_forbidden_literals(task_spec: dict[str, Any]) -> list[str]:
    literals = list(task_target_literals(task_spec))
    for checkpoint in task_spec.get("checkpoints", []):
        expected = checkpoint.get("oracle", {}).get("expected")
        if not isinstance(expected, dict):
            continue
        value = parse_typed_value(expected, "checkpoint.oracle.expected")
        if isinstance(value, str) and value and value not in literals:
            literals.append(value)
    return literals


def _source_interface_hints(actions: list[dict[str, Any]]) -> dict[str, Any]:
    uno_commands: list[str] = []
    gui_action_ids: list[str] = []
    application_action_ids: list[str] = []
    for action in actions:
        snippet = action["source_evidence"]["snippet"]
        for command in _UNO_COMMAND.findall(snippet):
            if command not in uno_commands:
                uno_commands.append(command)
        operation = action["operation_type"].lower()
        capability = action["capability"].lower()
        if any(
            marker in operation or marker in capability
            for marker in _GUI_OPERATION_MARKERS
        ):
            gui_action_ids.append(action["action_id"])
        if any(
            marker in operation or marker in capability
            for marker in _APPLICATION_OPERATION_MARKERS
        ):
            application_action_ids.append(action["action_id"])
    return {
        "uno_commands": uno_commands,
        "transient_gui_action_ids": gui_action_ids,
        "application_interface_action_ids": application_action_ids,
    }


def build_command_synthesis_context(
    *,
    task_spec: dict[str, Any],
    obligation_analysis: dict[str, Any],
    semantic_intents: dict[str, Any],
    cli_catalog: dict[str, Any],
    gui_observations: dict[str, Any] | None,
    temporal_evidence: dict[str, Any] | None = None,
) -> dict[str, Any]:
    validate_semantic_intents(
        semantic_intents,
        task_spec,
        obligation_analysis,
        temporal_evidence=temporal_evidence,
    )
    if semantic_intents["status"] != "derived":
        return {
            "schema_version": 1,
            "task_id": task_spec["task_id"],
            "status": "not_built_intent_derivation_failed",
            "intents": [],
            "available_interfaces": {},
            "cli_catalog": deepcopy(cli_catalog),
            "target_specific_literals": implementation_forbidden_literals(task_spec),
            "metrics": {
                "semantic_intents": 0,
                "complete_live_action_evidence": 0,
                "missing_live_action_evidence": 0,
            },
        }
    materialized = materialize_semantic_intents(
        semantic_intents,
        task_spec,
        obligation_analysis,
        temporal_evidence=temporal_evidence,
    )

    observation_records: dict[str, dict[str, Any]] = {}
    if gui_observations is not None:
        if gui_observations.get("task_id") != task_spec["task_id"]:
            raise ValueError("GUI observations changed task_id")
        for record in gui_observations.get("actions", []):
            action_id = record.get("action_id")
            if not isinstance(action_id, str) or action_id in observation_records:
                raise ValueError("GUI observations contain invalid action IDs")
            observation_records[action_id] = record

    action_by_id = {action["action_id"]: action for action in task_spec["actions"]}
    checkpoint_by_id = {
        item["checkpoint_id"]: item for item in task_spec["checkpoints"]
    }
    contexts = []
    complete = 0
    missing_count = 0
    for intent in materialized["intents"]:
        actions = [
            deepcopy(action_by_id[action_id])
            for action_id in intent["source_action_ids"]
        ]
        checkpoints = [
            deepcopy(checkpoint_by_id[checkpoint_id])
            for checkpoint_id in intent["checkpoint_ids"]
        ]
        live_records = []
        missing_action_ids = []
        for action_id in intent["source_action_ids"]:
            record = observation_records.get(action_id)
            if (
                record is None
                or record.get("provenance") != "live_gui"
                or record.get("success") is not True
            ):
                missing_action_ids.append(action_id)
            else:
                live_records.append(deepcopy(record))
        evidence_complete = not missing_action_ids
        complete += evidence_complete
        missing_count += bool(missing_action_ids)
        source_hints = _source_interface_hints(actions)
        evidence_ids = [
            *(f"source_action:{item['action_id']}" for item in actions),
            *(f"checkpoint:{item['checkpoint_id']}" for item in checkpoints),
            *(f"live_gui_action:{item['action_id']}" for item in live_records),
            "cli_catalog:writer",
        ]
        contexts.append(
            {
                "intent_id": intent["intent_id"],
                "capability": intent["capability"],
                "operation": intent["operation"],
                "bound_arguments": deepcopy(intent.get("bound_arguments", [])),
                "source_actions": actions,
                "source_checkpoints": checkpoints,
                "gui_evidence": {
                    "complete": evidence_complete,
                    "records": live_records,
                    "missing_action_ids": missing_action_ids,
                },
                "interface_hints": source_hints,
                "available_interfaces": {
                    "project_transform_python_v1": {
                        "available": True,
                        "input": "cli_anything_writer_project_json",
                        "entrypoint": "apply(project, arguments)",
                        "side_effect_scope": "in_memory_project_only",
                        "project_model_schema": {
                            "root": {
                                "type": "writer",
                                "content": "ordered array of document elements",
                            },
                            "paragraph_or_heading": {
                                "location": "project['content'][i]",
                                "fields": {
                                    "type": ["paragraph", "heading"],
                                    "text": "string",
                                    "style": {
                                        "alignment": [
                                            "left",
                                            "center",
                                            "right",
                                            "justify",
                                        ]
                                    },
                                },
                                "additional_fields_allowed": False,
                            },
                            "table": {
                                "location": "project['content'][i]",
                                "fields": {
                                    "type": "table",
                                    "rows": "integer",
                                    "cols": "integer",
                                    "data": "two-dimensional array",
                                },
                                "additional_fields_allowed": False,
                            },
                        },
                    },
                    "application_api_python_v1": {
                        "available": False,
                        "reason": "no qualified application API host is installed",
                    },
                },
                "evidence_ids": evidence_ids,
            }
        )
    return {
        "schema_version": 1,
        "task_id": task_spec["task_id"],
        "status": "built",
        "intents": contexts,
        "available_interfaces": {
            "project_transform_python_v1": True,
            "application_api_python_v1": False,
        },
        "cli_catalog": deepcopy(cli_catalog),
        "target_specific_literals": implementation_forbidden_literals(task_spec),
        "metrics": {
            "semantic_intents": len(contexts),
            "complete_live_action_evidence": complete,
            "missing_live_action_evidence": missing_count,
        },
    }


def build_outcome_blind_command_synthesis_context(
    *,
    task_spec: dict[str, Any],
    obligation_analysis: dict[str, Any],
    semantic_intents: dict[str, Any],
    prior_baseline: dict[str, Any] | None = None,
    temporal_evidence: dict[str, Any] | None = None,
) -> dict[str, Any]:
    validate_semantic_intents(
        semantic_intents,
        task_spec,
        obligation_analysis,
        temporal_evidence=temporal_evidence,
    )
    if semantic_intents["status"] != "derived":
        return {
            "schema_version": 1,
            "task_id": task_spec["task_id"],
            "status": "not_built_intent_derivation_failed",
            "generation_evidence_policy": "outcome_blind_external_knowledge_v1",
            "intents": [],
            "metrics": {"semantic_intents": 0},
        }

    materialized = materialize_semantic_intents(
        semantic_intents,
        task_spec,
        obligation_analysis,
        temporal_evidence=temporal_evidence,
    )
    action_by_id = {action["action_id"]: action for action in task_spec["actions"]}
    baseline = deepcopy(prior_baseline) if prior_baseline is not None else None
    baseline_commands = baseline.get("commands", []) if baseline else []
    official_evidence_ids = [
        f"official_command:{record['command_id']}"
        for record in baseline_commands
        if isinstance(record, dict) and isinstance(record.get("command_id"), str)
    ]
    interface = {
        "available": True,
        "input": "cli_anything_writer_project_json",
        "entrypoint": "apply(project, arguments)",
        "side_effect_scope": "in_memory_project_only",
        "project_model_schema": {
            "root": {
                "type": "writer",
                "content": "ordered array of document elements",
            },
            "paragraph_or_heading": {
                "location": "project['content'][i]",
                "fields": {
                    "type": ["paragraph", "heading"],
                    "text": "string",
                    "style": {
                        "alignment": ["left", "center", "right", "justify"]
                    },
                },
                "additional_fields_allowed": False,
            },
            "table": {
                "location": "project['content'][i]",
                "fields": {
                    "type": "table",
                    "rows": "integer",
                    "cols": "integer",
                    "data": "two-dimensional array",
                },
                "additional_fields_allowed": False,
            },
        },
    }
    contexts = []
    for intent in materialized["intents"]:
        actions = [
            deepcopy(action_by_id[action_id])
            for action_id in intent["source_action_ids"]
        ]
        evidence_ids = [
            *(f"source_action:{item['action_id']}" for item in actions),
            "interface:project_transform_python_v1",
            *official_evidence_ids,
        ]
        contexts.append(
            {
                "intent_id": intent["intent_id"],
                "capability": intent["capability"],
                "operation": intent["operation"],
                "bound_arguments": deepcopy(intent.get("bound_arguments", [])),
                "source_actions": actions,
                "interface_hints": _source_interface_hints(actions),
                "available_interfaces": {
                    "project_transform_python_v1": deepcopy(interface),
                    "application_api_python_v1": {
                        "available": False,
                        "reason": "no qualified application API host is installed",
                    },
                },
                "official_prior_baseline": deepcopy(baseline),
                "generation_evidence_policy": (
                    "outcome_blind_external_knowledge_v1"
                ),
                "evidence_ids": evidence_ids,
            }
        )
    return {
        "schema_version": 1,
        "task_id": task_spec["task_id"],
        "status": "built",
        "generation_evidence_policy": "outcome_blind_external_knowledge_v1",
        "intents": contexts,
        "metrics": {"semantic_intents": len(contexts)},
        "controls": {
            "gui_evidence_used": False,
            "checkpoint_expected_values_used": False,
            "official_knowledge_selected_before_dynamic_execution": True,
        },
    }
