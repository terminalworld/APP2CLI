from __future__ import annotations

from collections import Counter
from typing import Any


def audit_obs_census(
    trigger_inventory: dict[str, Any],
    anchor_inventory: dict[str, Any],
    reverse_bindings: dict[str, Any],
    canonical: dict[str, Any],
) -> dict[str, Any]:
    errors: list[str] = []
    trigger_ids = [record["trigger_id"] for record in trigger_inventory["records"]]
    anchor_ids = [record["anchor_id"] for record in anchor_inventory["records"]]
    actions = canonical["actions"]
    action_ids = [action["action_id"] for action in actions]
    if len(trigger_ids) != len(set(trigger_ids)):
        errors.append("duplicate trigger IDs")
    if len(anchor_ids) != len(set(anchor_ids)):
        errors.append("duplicate anchor IDs")
    if len(action_ids) != len(set(action_ids)):
        errors.append("duplicate canonical action IDs")
    disposition_ids = set(canonical["trigger_dispositions"])
    if disposition_ids != set(trigger_ids):
        errors.append("trigger disposition conservation failed")
    anchor_disposed: Counter[str] = Counter()
    for anchor_id in canonical["anchor_membership"]:
        anchor_disposed[anchor_id] += 1
    for record in canonical["exclusions"] + canonical["unresolved"]:
        if record["entity_type"] == "anchor":
            anchor_disposed[record["entity_id"]] += 1
    missing_anchors = set(anchor_ids) - set(anchor_disposed)
    duplicate_anchor_dispositions = {
        anchor_id: count for anchor_id, count in anchor_disposed.items() if count != 1
    }
    if missing_anchors:
        errors.append(f"anchors without disposition: {len(missing_anchors)}")
    if duplicate_anchor_dispositions:
        errors.append(
            f"anchors with duplicate disposition: {len(duplicate_anchor_dispositions)}"
        )
    anchor_by_id = {
        record["anchor_id"]: record for record in anchor_inventory["records"]
    }
    for action in actions:
        if not action["trigger_ids"]:
            errors.append(f"action without trigger: {action['action_id']}")
        if not action["primary_anchor_ids"]:
            errors.append(f"action without primary anchor: {action['action_id']}")
        if not action["observer_class"]:
            errors.append(f"action without observer class: {action['action_id']}")
        signatures = {
            (
                anchor_by_id[anchor_id]["target_domain"],
                anchor_by_id[anchor_id]["mutation_verb"],
                anchor_by_id[anchor_id]["call"],
                tuple(sorted(anchor_by_id[anchor_id].get("qualifiers", {}).items())),
                anchor_by_id[anchor_id]["persistence_class"],
                anchor_by_id[anchor_id]["observer_class"],
            )
            for anchor_id in action["primary_anchor_ids"]
        }
        if len(signatures) != 1:
            errors.append(f"semantic compatibility failure: {action['action_id']}")
        if any(
            anchor_by_id[anchor_id].get("control_role") in {"undo", "redo"}
            for anchor_id in action["primary_anchor_ids"]
        ):
            errors.append(f"undo/redo anchor promoted to primary: {action['action_id']}")
        if any(
            not binding.get("source_edge_unique")
            or int(binding["hop_count"]) > int(reverse_bindings["max_hops"])
            for binding in action["source_bindings"]
        ):
            errors.append(f"invalid source binding: {action['action_id']}")
    controls = [
        trigger_inventory["controls"],
        anchor_inventory["controls"],
        reverse_bindings["controls"],
        canonical["controls"],
    ]
    leakage_zero = all(
        int(control.get("target_inputs", 0)) == 0
        and int(control.get("dynamic_results", 0)) == 0
        and int(control.get("case_specific_rules", 0)) == 0
        for control in controls
    )
    if not leakage_zero:
        errors.append("source-only control violation")
    trigger_disposition_counts = Counter(
        item["kind"] for item in canonical["trigger_dispositions"].values()
    )
    result = {
        "schema_version": "obs_census_conservation_gate_v1",
        "status": "pass" if not errors else "fail",
        "checks": {
            "trigger_ids_unique": len(trigger_ids) == len(set(trigger_ids)),
            "anchor_ids_unique": len(anchor_ids) == len(set(anchor_ids)),
            "action_ids_unique": len(action_ids) == len(set(action_ids)),
            "trigger_conservation_exact": disposition_ids == set(trigger_ids),
            "anchor_conservation_exact": not missing_anchors
            and not duplicate_anchor_dispositions,
            "accepted_actions_have_trigger_commit_observer": not any(
                "without" in error for error in errors
            ),
            "semantic_compatibility_exact": not any(
                "semantic compatibility" in error for error in errors
            ),
            "undo_redo_not_primary": not any(
                "undo/redo" in error for error in errors
            ),
            "bounded_unique_source_edges": not any(
                "invalid source binding" in error for error in errors
            ),
            "source_only_controls_zero": leakage_zero,
        },
        "counts": {
            "raw_triggers": len(trigger_ids),
            "commit_anchors": len(anchor_ids),
            "reverse_bindings": reverse_bindings["binding_count"],
            "bound_triggers": reverse_bindings["bound_trigger_count"],
            "bound_anchors": reverse_bindings["bound_anchor_count"],
            "canonical_actions": len(actions),
            "persistent_migration_denominator": canonical[
                "persistent_denominator_count"
            ],
            "trigger_dispositions": dict(trigger_disposition_counts),
            "unresolved_records": len(canonical["unresolved"]),
            "exclusion_records": len(canonical["exclusions"]),
        },
        "claim_scope": (
            "bounded_high_confidence_source_census"
            if canonical["unresolved"]
            else "complete_fixed_source_census"
        ),
        "errors": errors,
        "controls": {
            "target_inputs": 0,
            "dynamic_results": 0,
            "case_specific_rules": 0,
        },
    }
    return result
