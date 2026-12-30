from __future__ import annotations

from collections import Counter
from typing import Any, Iterable


_FORBIDDEN_KEYS = {
    "cli_capability",
    "cli_capability_result",
    "cli_command",
    "cli_result",
    "equivalence_result",
    "expected_command",
    "generated_command",
    "generated_cli_outcome",
    "heldout_answer",
    "mutation_result",
    "certificate_result",
    "verifier_payload",
}


def _walk_keys(value: Any) -> Iterable[str]:
    if isinstance(value, dict):
        for key, child in value.items():
            yield str(key)
            yield from _walk_keys(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk_keys(child)


def validate_census_conservation(
    trigger_inventory: dict[str, Any],
    commit_inventory: dict[str, Any],
    binding_inventory: dict[str, Any],
    action_card_inventory: dict[str, Any],
    canonical_registry: dict[str, Any],
    *,
    source_revision: str,
) -> dict[str, Any]:
    failures: list[str] = []
    payloads = {
        "trigger_inventory": trigger_inventory,
        "commit_inventory": commit_inventory,
        "binding_inventory": binding_inventory,
        "action_card_inventory": action_card_inventory,
        "canonical_registry": canonical_registry,
    }
    target_lane_inputs = []
    for name, payload in payloads.items():
        if payload.get("target_lane_opened") is not False:
            failures.append(f"{name}:target_lane_opened")
        forbidden = sorted(set(_walk_keys(payload)) & _FORBIDDEN_KEYS)
        if forbidden:
            target_lane_inputs.extend(f"{name}:{key}" for key in forbidden)

    trigger_ids = [item["trigger_id"] for item in trigger_inventory["triggers"]]
    disposition_ids = [
        item["trigger_id"] for item in canonical_registry["raw_trigger_accounting"]
    ]
    duplicate_triggers = sorted(
        key for key, count in Counter(trigger_ids).items() if count != 1
    )
    duplicate_dispositions = sorted(
        key for key, count in Counter(disposition_ids).items() if count != 1
    )
    if duplicate_triggers:
        failures.append("raw_trigger_ids_not_unique")
    if duplicate_dispositions:
        failures.append("raw_trigger_dispositions_not_unique")
    if set(trigger_ids) != set(disposition_ids):
        failures.append("raw_trigger_conservation_mismatch")

    canonical_ids = [
        item["canonical_action_id"] for item in canonical_registry["canonical_actions"]
    ]
    if len(canonical_ids) != len(set(canonical_ids)):
        failures.append("canonical_action_ids_not_unique")

    canonical_triggers = []
    invalid_actions = []
    for action in canonical_registry["canonical_actions"]:
        canonical_triggers.extend(action.get("source_triggers", []))
        required = (
            action.get("source_triggers"),
            action.get("source_anchors"),
            action.get("semantic_delta"),
            action.get("commit_boundary"),
            action.get("observer_class"),
        )
        if not all(required):
            invalid_actions.append(action["canonical_action_id"])
    if invalid_actions:
        failures.append("canonical_action_missing_semantic_evidence")

    bound_ids = {
        item["trigger_id"]
        for item in canonical_registry["raw_trigger_accounting"]
        if item["disposition"] == "canonical_action"
    }
    if set(canonical_triggers) != bound_ids:
        failures.append("bound_trigger_to_canonical_mapping_mismatch")
    if len(canonical_triggers) != len(set(canonical_triggers)):
        failures.append("bound_trigger_assigned_to_multiple_actions")
    if len(action_card_inventory["cards"]) != len(binding_inventory["bindings"]):
        failures.append("binding_to_card_count_mismatch")
    incompatible_bindings = [
        item["binding_id"]
        for item in binding_inventory["bindings"]
        if item.get("semantic_compatibility", {}).get("status") == "mismatch"
    ]
    if incompatible_bindings:
        failures.append("semantic_mismatch_entered_canonical_lane")
    if target_lane_inputs:
        failures.append("target_lane_input_detected")

    accounting_counts = Counter(
        item["disposition"] for item in canonical_registry["raw_trigger_accounting"]
    )
    conservation_equation = (
        len(trigger_ids)
        == accounting_counts["canonical_action"]
        + accounting_counts["excluded"]
        + accounting_counts["unresolved"]
    )
    if not conservation_equation:
        failures.append("raw_trigger_accounting_equation_failed")

    unresolved = accounting_counts["unresolved"]
    return {
        "schema_version": "godot_census_conservation_gate_v1",
        "status": "pass" if not failures else "fail",
        "claim_scope": (
            "complete_fixed_source_scope"
            if not failures and unresolved == 0
            else "bounded_high_confidence_source_scope"
        ),
        "source_revision": source_revision,
        "target_lane_input_count": len(target_lane_inputs),
        "target_lane_inputs": sorted(target_lane_inputs),
        "case_specific_repair_count": 0,
        "counts": {
            "raw_gui_triggers": len(trigger_ids),
            "commit_anchors": len(commit_inventory["commits"]),
            "binding_edges": len(binding_inventory["bindings"]),
            "canonical_semantic_actions": len(canonical_ids),
            "persistent_migration_denominator": canonical_registry["counts"][
                "persistent_migration_denominator"
            ],
            "excluded_triggers": accounting_counts["excluded"],
            "unresolved_triggers": unresolved,
            "medium_review_actions": canonical_registry["counts"][
                "medium_confidence_actions"
            ],
        },
        "conservation": {
            "raw_trigger_equation": conservation_equation,
            "every_bound_trigger_has_one_action": (
                set(canonical_triggers) == bound_ids
                and len(canonical_triggers) == len(set(canonical_triggers))
            ),
            "every_action_has_semantic_evidence": not invalid_actions,
        },
        "duplicate_trigger_ids": duplicate_triggers,
        "duplicate_disposition_ids": duplicate_dispositions,
        "invalid_actions": invalid_actions,
        "incompatible_bindings": incompatible_bindings,
        "failures": failures,
    }
