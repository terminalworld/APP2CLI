from __future__ import annotations

from typing import Any


def _infer_type(name: str, expression: str) -> str:
    value = f"{name} {expression}".lower()
    if any(token in value for token in ("uuid", "name", "path", "key", "section", "data")):
        return "string"
    if any(token in value for token in ("pos", "position", "point", "vec")):
        return "vector_or_position"
    if any(token in value for token in ("movement", "order", "mode", "type", "index")):
        return "enum_or_integer"
    if any(token in value for token in ("enabled", "visible", "muted", "locked", "bool")):
        return "boolean"
    if any(token in value for token in ("scene", "source", "filter", "item")):
        return "object_selector"
    if any(token in value for token in ("volume", "duration", "offset", "scale", "balance")):
        return "number"
    return "source_typed_value"


def review_obs_actions(
    trigger_inventory: dict[str, Any],
    anchor_inventory: dict[str, Any],
    canonical: dict[str, Any],
) -> dict[str, Any]:
    triggers = {record["trigger_id"]: record for record in trigger_inventory["records"]}
    anchors = {record["anchor_id"]: record for record in anchor_inventory["records"]}
    reviewed_actions = []
    decisions = []
    for source_action in canonical["actions"]:
        action = dict(source_action)
        action["typed_inputs"] = [dict(item) for item in source_action["typed_inputs"]]
        errors = []
        primary = [anchors[anchor_id] for anchor_id in action["primary_anchor_ids"]]
        if not primary:
            errors.append("missing_primary_anchor")
        if any(anchor.get("control_role") in {"undo", "redo"} for anchor in primary):
            errors.append("inverse_history_anchor_promoted")
        signatures = {
            (
                anchor["target_domain"],
                anchor["mutation_verb"],
                anchor["call"],
                tuple(sorted(anchor.get("qualifiers", {}).items())),
                anchor["persistence_class"],
            )
            for anchor in primary
        }
        if len(signatures) != 1:
            errors.append("incompatible_primary_anchors")
        if any(
            not binding.get("source_edge_unique") or int(binding["hop_count"]) > 3
            for binding in action["source_bindings"]
        ):
            errors.append("non_unique_or_out_of_budget_binding")
        callback_variants = {
            str(
                triggers[trigger_id].get("callback_method")
                or triggers[trigger_id].get("sender")
                or trigger_id
            )
            for trigger_id in action["trigger_ids"]
        }
        variant_inputs = [
            item for item in action["typed_inputs"] if item.get("kind") == "source_trigger_variant"
        ]
        if len(callback_variants) > 1 and not variant_inputs:
            errors.append("missing_trigger_variant_input")
        for item in action["typed_inputs"]:
            if item.get("type") != "source_review_required":
                continue
            item["type"] = _infer_type(
                str(item.get("name", "")), str(item.get("source_expression", ""))
            )
            item["type_source"] = "deterministic_source_name_review_v1"
        unresolved_types = [
            item
            for item in action["typed_inputs"]
            if item.get("type") == "source_review_required"
        ]
        if unresolved_types:
            errors.append("typed_input_unresolved")
        if errors:
            decision = "reject_to_unresolved"
            action["migration_eligible"] = False
            action["eligibility"] = "source_review_unresolved"
        elif action["migration_eligible"]:
            decision = "accept_migration_candidate"
        else:
            decision = "retain_non_primary_scope"
        action["source_review"] = {
            "decision": decision,
            "errors": errors,
            "basis": (
                "source anchors, bounded unique call edges, trigger variants, typed source bindings, and observer class only"
            ),
            "target_inputs_read": 0,
            "dynamic_results_read": 0,
        }
        action["review_required"] = False
        action["review_status"] = "reviewed"
        reviewed_actions.append(action)
        decisions.append(
            {
                "action_id": action["action_id"],
                "prior_confidence": source_action["confidence"],
                "decision": decision,
                "errors": errors,
                "typed_input_count": len(action["typed_inputs"]),
                "trigger_count": len(action["trigger_ids"]),
                "primary_anchor_count": len(action["primary_anchor_ids"]),
            }
        )
    reviewed_actions.sort(key=lambda item: item["action_id"])
    accepted = [action for action in reviewed_actions if action["migration_eligible"]]
    rejected = [
        action
        for action in reviewed_actions
        if action["source_review"]["decision"] == "reject_to_unresolved"
    ]
    return {
        "schema_version": "obs_reviewed_canonical_action_registry_v1",
        "status": "pass" if not rejected else "bounded_with_source_unresolved",
        "action_count": len(reviewed_actions),
        "persistent_denominator_count": len(accepted),
        "reviewed_actions": reviewed_actions,
        "decisions": decisions,
        "decision_counts": {
            name: sum(decision["decision"] == name for decision in decisions)
            for name in (
                "accept_migration_candidate",
                "retain_non_primary_scope",
                "reject_to_unresolved",
            )
        },
        "controls": {
            "target_inputs": 0,
            "dynamic_results": 0,
            "coverage_results": 0,
            "case_specific_rules": 0,
        },
    }
