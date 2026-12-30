from __future__ import annotations

from copy import deepcopy
from typing import Any

from generation_pipeline.contracts import ContractError, require_list, require_mapping, require_string_list
from generation_pipeline.generated_implementation import materialize_command_arguments
from generation_pipeline.semantic_intents import validate_semantic_intents


SEMANTIC_CLI_TEST_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["schema_version", "task_id", "actions", "checkpoints"],
    "properties": {
        "schema_version": {"type": "integer", "const": 3},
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
                        "enum": [
                            "generated_implementation",
                            "verified_prior_command",
                            "same_app_connector",
                        ],
                    },
                    "argv": {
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


def build_approved_semantic_cli_test(
    *,
    task_spec: dict[str, Any],
    intent: dict[str, Any],
    approved_action: dict[str, Any],
    action_equivalence: dict[str, Any],
) -> dict[str, Any]:
    result = {
        "schema_version": 3,
        "task_id": task_spec["task_id"],
        "actions": (
            []
            if action_equivalence.get("transition_kind") == "identity"
            else [deepcopy(approved_action)]
        ),
        "checkpoints": [
            {"checkpoint_id": checkpoint_id, "expected": True}
            for checkpoint_id in intent["checkpoint_ids"]
        ],
    }
    validate_semantic_cli_test(
        result,
        task_spec=task_spec,
        intent=intent,
        implementation_spec=None,
        action_equivalence=action_equivalence,
        approved_action=approved_action,
    )
    return result


def validate_semantic_cli_test(
    cli_test: dict[str, Any],
    *,
    task_spec: dict[str, Any],
    intent: dict[str, Any],
    implementation_spec: dict[str, Any] | None,
    action_equivalence: dict[str, Any],
    approved_action: dict[str, Any] | None = None,
) -> None:
    if (
        action_equivalence.get("intent_id") != intent["intent_id"]
        or action_equivalence.get("equivalent") is not True
    ):
        raise ContractError(
            "semantic CLI test requires passed intent action equivalence"
        )
    cli_test = require_mapping(cli_test, "semantic_cli_test")
    if set(cli_test) != {"schema_version", "task_id", "actions", "checkpoints"}:
        raise ContractError("semantic_cli_test keys mismatch")
    if cli_test.get("schema_version") != 3:
        raise ContractError("semantic_cli_test.schema_version must equal 3")
    if cli_test.get("task_id") != task_spec["task_id"]:
        raise ContractError("semantic_cli_test changed task_id")
    actions = require_list(cli_test.get("actions"), "semantic_cli_test.actions")
    identity = action_equivalence.get("transition_kind") == "identity"
    if identity:
        if actions:
            raise ContractError("identity semantic CLI test must execute no action")
    elif len(actions) != 1:
        raise ContractError("semantic_cli_test requires exactly one approved intent")
    if identity:
        action = None
    else:
        if implementation_spec is None and approved_action is None:
            raise ContractError(
                "non-identity CLI test requires an implementation or approved action"
            )
        action = require_mapping(actions[0], "semantic_cli_test.actions[0]")
    if action is not None and set(action) != {"action_id", "runner", "argv"}:
        raise ContractError("semantic_cli_test action keys mismatch")
    if action is not None:
        argv = require_string_list(action.get("argv"), "semantic_cli_test.action.argv")
        if approved_action is not None:
            expected_action = require_mapping(
                approved_action, "approved_action"
            )
            if set(expected_action) != {"action_id", "runner", "argv"}:
                raise ContractError("approved_action keys mismatch")
            expected_argv = require_string_list(
                expected_action.get("argv"), "approved_action.argv"
            )
            if (
                action.get("action_id") != expected_action.get("action_id")
                or action.get("runner") != expected_action.get("runner")
                or argv != expected_argv
            ):
                raise ContractError("semantic_cli_test changed approved action")
        else:
            if (
                action.get("action_id") != intent["intent_id"]
                or action.get("runner") != "generated_implementation"
            ):
                raise ContractError(
                    "semantic_cli_test changed approved intent runner"
                )
            expected_argv = materialize_command_arguments(
                implementation_spec, intent
            )
            if argv != expected_argv:
                raise ContractError("semantic_cli_test changed approved intent argv")
        if action.get("action_id") != intent["intent_id"]:
            raise ContractError("semantic_cli_test changed approved intent argv")

    checkpoints = require_list(
        cli_test.get("checkpoints"), "semantic_cli_test.checkpoints"
    )
    expected_ids = list(intent["checkpoint_ids"])
    actual_ids = [item.get("checkpoint_id") for item in checkpoints]
    if actual_ids != expected_ids:
        raise ContractError(
            "semantic_cli_test changed checkpoint order or coverage"
        )
    if any(
        set(item) != {"checkpoint_id", "expected"}
        or item.get("expected") is not True
        for item in checkpoints
    ):
        raise ContractError("semantic_cli_test weakened a checkpoint")


def build_partial_semantic_cli_suite(
    *,
    task_spec: dict[str, Any],
    obligation_analysis: dict[str, Any],
    semantic_intents: dict[str, Any],
    accepted_cli_tests: dict[str, dict[str, Any]],
    temporal_evidence: dict[str, Any] | None = None,
) -> dict[str, Any]:
    validate_semantic_intents(
        semantic_intents,
        task_spec,
        obligation_analysis,
        temporal_evidence=temporal_evidence,
    )
    intents = semantic_intents["intents"]
    known_intents = {item["intent_id"]: item for item in intents}
    unknown = set(accepted_cli_tests) - set(known_intents)
    if unknown:
        raise ContractError(
            "partial CLI suite references unknown intents: " + ", ".join(sorted(unknown))
        )
    tests = []
    migrated_obligations: list[str] = []
    migrated_checkpoints: list[str] = []
    for intent in intents:
        intent_id = intent["intent_id"]
        if intent_id not in accepted_cli_tests:
            continue
        cli_test = require_mapping(
            accepted_cli_tests[intent_id], f"accepted_cli_tests.{intent_id}"
        )
        checkpoint_ids = [
            item.get("checkpoint_id")
            for item in require_list(
                cli_test.get("checkpoints"), f"accepted_cli_tests.{intent_id}.checkpoints"
            )
        ]
        if checkpoint_ids != intent["checkpoint_ids"]:
            raise ContractError(
                f"partial CLI suite changed checkpoint coverage for {intent_id}"
            )
        migrated_obligations.extend(intent["obligation_ids"])
        migrated_checkpoints.extend(intent["checkpoint_ids"])
        tests.append(
            {
                "intent_id": intent_id,
                "semantic_obligation_ids": list(intent["obligation_ids"]),
                "checkpoint_ids": list(intent["checkpoint_ids"]),
                "cli_test": cli_test,
            }
        )

    all_semantic = [
        item["obligation_id"]
        for item in obligation_analysis["obligations"]
        if item["kind"] == "semantic_obligation"
        and (
            obligation_analysis["schema_version"] == 1
            or item["temporal_role"] == "after_action"
        )
    ]
    migrated_set = set(migrated_obligations)
    missing = [item for item in all_semantic if item not in migrated_set]
    before_action_ids = (
        list(semantic_intents["semantic_before_action_obligation_ids"])
        if semantic_intents["schema_version"] == 2
        else []
    )
    if not all_semantic and before_action_ids:
        status = "observation_only"
    elif tests and not missing:
        status = "semantic_coverage_complete"
    elif tests:
        status = "semantic_coverage_partial"
    else:
        status = "not_migrated"
    result = {
        "schema_version": (
            2 if semantic_intents["schema_version"] == 2 else 1
        ),
        "task_id": task_spec["task_id"],
        "status": status,
        "semantic_obligation_ids": all_semantic,
        "migrated_semantic_obligation_ids": migrated_obligations,
        "unmigrated_semantic_obligation_ids": missing,
        "gui_specific_obligation_ids": list(
            semantic_intents["gui_specific_obligation_ids"]
        ),
        "migrated_checkpoint_ids": migrated_checkpoints,
        "tests": tests,
    }
    if semantic_intents["schema_version"] == 2:
        obligations_by_id = {
            item["obligation_id"]: item
            for item in obligation_analysis["obligations"]
        }
        checkpoints_by_id = {
            item["checkpoint_id"]: item for item in task_spec["checkpoints"]
        }
        result.update(
            {
                "semantic_before_action_obligation_ids": before_action_ids,
                "semantic_after_action_obligation_ids": all_semantic,
                "before_action_checkpoints": [
                    {
                        "obligation_id": obligation_id,
                        "checkpoint": checkpoints_by_id[
                            obligations_by_id[obligation_id]["checkpoint_id"]
                        ],
                    }
                    for obligation_id in before_action_ids
                ],
                "execution_contract": {
                    "before_action_assertion_failure": "source_test_failed",
                    "execution_context_assumption_failure": "environment_invalid",
                    "before_action_generates_state_changing_command": False,
                },
            }
        )
    return result


def classify_temporal_test_outcome(
    *,
    execution_context_valid: bool,
    before_action_assertions_passed: bool,
    after_action_assertions_passed: bool | None,
) -> str:
    if not execution_context_valid:
        return "environment_invalid"
    if not before_action_assertions_passed:
        return "source_test_failed_before_action"
    if after_action_assertions_passed is False:
        return "source_test_failed_after_action"
    if after_action_assertions_passed is None:
        return "observation_only_passed"
    return "passed"
