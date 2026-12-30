from __future__ import annotations

import ast
from copy import deepcopy
import hashlib
from pathlib import Path
import textwrap
from typing import Any

from generation_pipeline.contracts import ContractError, require_list, require_mapping, require_string_list
from generation_pipeline.gui_observer_contract import materialize_checkpoint_observer_channel
from generation_pipeline.obligations import build_temporal_evidence, source_precedes
from generation_pipeline.semantic_intents import validate_semantic_intents


OBSERVATION_PLAN_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["schema_version", "task_id", "plans"],
    "properties": {
        "schema_version": {"type": "integer", "const": 1},
        "task_id": {"type": "string"},
        "plans": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "intent_id",
                    "status",
                    "failure_reason",
                    "prerequisite_action_ids",
                    "transition_action_ids",
                    "pre_anchor_action_id",
                    "post_anchor_checkpoint_id",
                    "checkpoint_ids",
                    "rationale",
                ],
                "properties": {
                    "intent_id": {"type": "string"},
                    "status": {
                        "type": "string",
                        "enum": ["planned", "observation_plan_unsupported"],
                    },
                    "failure_reason": {"type": "string"},
                    "prerequisite_action_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                    "transition_action_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                    "pre_anchor_action_id": {"type": "string"},
                    "post_anchor_checkpoint_id": {"type": "string"},
                    "checkpoint_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                    "rationale": {"type": "string"},
                },
            },
        },
    },
}


def _source_path(task_spec: dict[str, Any]) -> Path:
    raw = task_spec["source_test"].split("#", 1)[0]
    path = Path(raw).expanduser().resolve()
    if not path.is_file():
        raise ContractError(f"observation source test is missing: {path}")
    return path


def _checkpoint_statements(checkpoint: dict[str, Any]) -> list[ast.stmt]:
    try:
        evidence = checkpoint.get("source_evidence", {})
        source = evidence.get("snippet", checkpoint["source_assertion"])
        return ast.parse(textwrap.dedent(source)).body
    except (SyntaxError, TypeError, KeyError):
        return []


def _is_assertion_statement(statement: ast.stmt) -> bool:
    if isinstance(statement, ast.Assert):
        return True
    if not isinstance(statement, ast.Expr) or not isinstance(statement.value, ast.Call):
        return False
    function = statement.value.func
    return isinstance(function, ast.Attribute) and function.attr.startswith("assert")


def _post_anchor_timing(checkpoint: dict[str, Any]) -> tuple[str, int | None]:
    statements = _checkpoint_statements(checkpoint)
    if len(statements) <= 1:
        return "before_line", None
    final = statements[-1]
    if _is_assertion_statement(final):
        return "before_assertion", int(final.lineno)
    return "after_range", None


def validate_evidence_resolution(
    evidence_resolution: dict[str, Any], task_spec: dict[str, Any]
) -> dict[tuple[str, str], dict[str, Any]]:
    value = require_mapping(evidence_resolution, "evidence_resolution")
    if set(value) != {
        "schema_version",
        "mode",
        "selected_test_symbol",
        "records",
    }:
        raise ContractError("evidence_resolution keys mismatch")
    if value.get("schema_version") != 1 or value.get("mode") != (
        "python_resolved_source_locations"
    ):
        raise ContractError("unsupported evidence resolution")
    selected = task_spec["source_test"].split("#", 1)[1]
    if value.get("selected_test_symbol") != selected:
        raise ContractError("evidence resolution changed selected test symbol")
    source_lines = _source_path(task_spec).read_text(encoding="utf-8").splitlines()
    expected = [
        *(('action', item['action_id']) for item in task_spec["actions"]),
        *(('checkpoint', item['checkpoint_id']) for item in task_spec["checkpoints"]),
    ]
    records = require_list(value.get("records"), "evidence_resolution.records")
    actual = [(item.get("target_type"), item.get("target_id")) for item in records]
    if actual != expected:
        raise ContractError(
            "evidence resolution must cover every action and checkpoint in order"
        )
    indexed: dict[tuple[str, str], dict[str, Any]] = {}
    for index, raw_record in enumerate(records):
        record = require_mapping(raw_record, f"evidence_resolution.records[{index}]")
        required_keys = {
            "target_type",
            "target_id",
            "symbol",
            "start_line",
            "end_line",
            "snippet_sha256",
        }
        optional_keys = {"execution_order", "execution_path"}
        actual_keys = set(record)
        if (
            not required_keys <= actual_keys
            or actual_keys - required_keys - optional_keys
        ):
            raise ContractError("evidence resolution record keys mismatch")
        has_order = "execution_order" in record
        has_path = "execution_path" in record
        if has_order != has_path:
            raise ContractError(
                "evidence resolution execution order/path must appear together"
            )
        if has_order:
            execution_order = record["execution_order"]
            execution_path = record["execution_path"]
            if (
                isinstance(execution_order, bool)
                or not isinstance(execution_order, int)
                or execution_order < 0
                or not isinstance(execution_path, list)
                or not execution_path
                or not all(
                    isinstance(item, str) and item for item in execution_path
                )
            ):
                raise ContractError(
                    "evidence resolution contains invalid execution provenance"
                )
        start = record.get("start_line")
        end = record.get("end_line")
        if (
            isinstance(start, bool)
            or isinstance(end, bool)
            or not isinstance(start, int)
            or not isinstance(end, int)
            or start < 1
            or start > end
            or end > len(source_lines)
        ):
            raise ContractError("evidence resolution contains an invalid line range")
        snippet = "\n".join(source_lines[start - 1 : end])
        digest = hashlib.sha256(snippet.encode("utf-8")).hexdigest()
        if digest != record.get("snippet_sha256"):
            raise ContractError(
                f"source evidence hash mismatch for {record.get('target_id')}"
            )
        indexed[(record["target_type"], record["target_id"])] = deepcopy(record)
    return indexed


def validate_observation_plan(
    plan: dict[str, Any],
    *,
    task_spec: dict[str, Any],
    obligation_analysis: dict[str, Any],
    semantic_intents: dict[str, Any],
    evidence_resolution: dict[str, Any],
) -> None:
    locations = validate_evidence_resolution(evidence_resolution, task_spec)
    temporal_evidence = build_temporal_evidence(task_spec, evidence_resolution)
    validate_semantic_intents(
        semantic_intents,
        task_spec,
        obligation_analysis,
        temporal_evidence=temporal_evidence,
    )
    plan = require_mapping(plan, "observation_plan")
    if set(plan) != {"schema_version", "task_id", "plans"}:
        raise ContractError("observation_plan keys mismatch")
    if plan.get("schema_version") != 1:
        raise ContractError("observation_plan.schema_version must equal 1")
    if plan.get("task_id") != task_spec["task_id"]:
        raise ContractError("observation_plan changed task_id")
    raw_plans = require_list(plan.get("plans"), "observation_plan.plans")
    intents = semantic_intents["intents"]
    if [item.get("intent_id") for item in raw_plans] != [
        item["intent_id"] for item in intents
    ]:
        raise ContractError("observation plans must preserve every intent in order")

    for index, (raw_item, intent) in enumerate(zip(raw_plans, intents, strict=True)):
        item = require_mapping(raw_item, f"observation_plan.plans[{index}]")
        expected_keys = {
            "intent_id",
            "status",
            "failure_reason",
            "prerequisite_action_ids",
            "transition_action_ids",
            "pre_anchor_action_id",
            "post_anchor_checkpoint_id",
            "checkpoint_ids",
            "rationale",
        }
        if set(item) != expected_keys:
            raise ContractError(f"observation plan {index} keys mismatch")
        checkpoint_ids = require_string_list(
            item.get("checkpoint_ids"), f"observation plan {index}.checkpoint_ids"
        )
        if checkpoint_ids != intent["checkpoint_ids"]:
            raise ContractError("observation plan changed checkpoint coverage or order")
        prerequisites = require_string_list(
            item.get("prerequisite_action_ids"),
            f"observation plan {index}.prerequisite_action_ids",
        )
        transitions = require_string_list(
            item.get("transition_action_ids"),
            f"observation plan {index}.transition_action_ids",
        )
        status = item.get("status")
        reason = item.get("failure_reason")
        if not isinstance(reason, str):
            raise ContractError("observation plan failure_reason must be a string")
        rationale = item.get("rationale")
        if not isinstance(rationale, str) or not rationale.strip():
            raise ContractError("observation plan requires a rationale")
        if status == "observation_plan_unsupported":
            if (
                not reason.strip()
                or prerequisites
                or transitions
                or item.get("pre_anchor_action_id")
                or item.get("post_anchor_checkpoint_id")
            ):
                raise ContractError(
                    "unsupported observation plan requires only a reason and checkpoints"
                )
            continue
        if status != "planned" or reason:
            raise ContractError("planned observation plan has invalid status or reason")
        if not transitions:
            raise ContractError("planned observation requires transition actions")
        combined = [
            action_id
            for action_id in intent["source_action_ids"]
            if action_id in set(prerequisites) | set(transitions)
        ]
        if (
            len(set(prerequisites + transitions)) != len(prerequisites + transitions)
            or combined != intent["source_action_ids"]
            or set(prerequisites) & set(transitions)
        ):
            raise ContractError(
                "observation action roles must partition all source actions"
            )
        if item.get("pre_anchor_action_id") != transitions[0]:
            raise ContractError("pre anchor must be the first transition action")
        post_checkpoint = item.get("post_anchor_checkpoint_id")
        if post_checkpoint not in checkpoint_ids:
            raise ContractError("post anchor must reference an intent checkpoint")
        pre = locations[("action", transitions[0])]
        post = locations[("checkpoint", post_checkpoint)]
        last_transition = locations[("action", transitions[-1])]
        transition_order = source_precedes(last_transition, post)
        if transition_order is False:
            raise ContractError("post anchor occurs before transition completion")
        pre_order = source_precedes(pre, post)
        if pre_order is False:
            raise ContractError("pre anchor must occur before post anchor")


def materialize_observation_plan(
    plan: dict[str, Any],
    *,
    task_spec: dict[str, Any],
    obligation_analysis: dict[str, Any],
    semantic_intents: dict[str, Any],
    evidence_resolution: dict[str, Any],
) -> dict[str, Any]:
    validate_observation_plan(
        plan,
        task_spec=task_spec,
        obligation_analysis=obligation_analysis,
        semantic_intents=semantic_intents,
        evidence_resolution=evidence_resolution,
    )
    locations = validate_evidence_resolution(evidence_resolution, task_spec)
    checkpoints = {
        item["checkpoint_id"]: item for item in task_spec["checkpoints"]
    }
    materialized = deepcopy(plan)
    materialized["source_path"] = str(_source_path(task_spec))
    materialized["selected_test_symbol"] = evidence_resolution[
        "selected_test_symbol"
    ]
    materialized["source_sha256"] = hashlib.sha256(
        _source_path(task_spec).read_bytes()
    ).hexdigest()
    for item in materialized["plans"]:
        item["observer_channels"] = [
            materialize_checkpoint_observer_channel(
                checkpoint_id,
                checkpoints[checkpoint_id]["oracle"],
            )
            for checkpoint_id in item["checkpoint_ids"]
        ]
        if item["status"] != "planned":
            item["pre_anchor"] = None
            item["post_anchor"] = None
            continue
        pre = deepcopy(locations[("action", item["pre_anchor_action_id"])])
        post = deepcopy(
            locations[("checkpoint", item["post_anchor_checkpoint_id"])]
        )
        pre["event"] = "before_line"
        event, relative_line = _post_anchor_timing(
            checkpoints[item["post_anchor_checkpoint_id"]]
        )
        post["event"] = event
        if relative_line is not None:
            post["capture_line"] = post["start_line"] + relative_line - 1
        item["pre_anchor"] = pre
        item["post_anchor"] = post
    return materialized


def realign_observation_plan_to_semantic_intents(
    plan: dict[str, Any], semantic_intents: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    normalized = deepcopy(require_mapping(plan, "observation_plan"))
    existing = {
        str(item.get("intent_id", "")): item
        for item in normalized.get("plans", [])
        if isinstance(item, dict)
    }
    changes = []
    retained = []
    for intent in semantic_intents.get("intents", []):
        intent_id = str(intent["intent_id"])
        item = existing.get(intent_id)
        if item is None:
            raise ContractError(
                f"observation plan lacks retained intent: {intent_id}"
            )
        planned_actions = [
            action_id
            for action_id in intent["source_action_ids"]
            if action_id
            in set(item.get("prerequisite_action_ids", []))
            | set(item.get("transition_action_ids", []))
        ]
        if planned_actions != intent["source_action_ids"]:
            raise ContractError(
                f"observation plan action boundary changed for {intent_id}"
            )
        raw_checkpoints = list(item.get("checkpoint_ids", []))
        item["checkpoint_ids"] = list(intent["checkpoint_ids"])
        if item.get("post_anchor_checkpoint_id") not in item["checkpoint_ids"]:
            item["post_anchor_checkpoint_id"] = item["checkpoint_ids"][-1]
        if raw_checkpoints != item["checkpoint_ids"]:
            changes.append(
                {
                    "intent_id": intent_id,
                    "raw_checkpoint_ids": raw_checkpoints,
                    "normalized_checkpoint_ids": list(item["checkpoint_ids"]),
                }
            )
        retained.append(item)
    removed = sorted(set(existing) - {item["intent_id"] for item in retained})
    for intent_id in removed:
        changes.append(
            {"intent_id": intent_id, "change": "removed_nonsemantic_intent"}
        )
    normalized["plans"] = retained
    return normalized, {
        "schema_version": 1,
        "policy": "preserve_action_boundaries_and_drop_nonsemantic_checkpoints",
        "changed": bool(changes),
        "changes": changes,
    }
