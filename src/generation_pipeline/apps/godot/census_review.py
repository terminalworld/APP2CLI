from __future__ import annotations

from collections import Counter
from copy import deepcopy
from typing import Any


_DECISIONS = {"accept", "reject", "unresolved"}
_FORBIDDEN_DECISION_KEYS = {
    "cli_command", "cli_result", "expected_command", "mutation_result",
    "verifier_payload", "equivalence_result", "certificate_result",
}


def _walk_keys(value: Any):
    if isinstance(value, dict):
        for key, child in value.items():
            yield str(key)
            yield from _walk_keys(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk_keys(child)


def build_medium_review_packets(
    canonical_registry: dict[str, Any], binding_inventory: dict[str, Any]
) -> dict[str, Any]:
    bindings_by_trigger = {
        binding["trigger_id"]: binding for binding in binding_inventory["bindings"]
    }
    packets = []
    for action in canonical_registry["canonical_actions"]:
        if not action["review_required"]:
            continue
        evidence = []
        for trigger_id in action["source_triggers"]:
            binding = bindings_by_trigger[trigger_id]
            evidence.append(
                {
                    "trigger_id": trigger_id,
                    "hop_count": binding["hop_count"],
                    "trigger_anchor": binding["trigger"]["anchor"],
                    "commit_variants": [
                        {
                            "commit_id": commit["commit_id"],
                            "semantic_label": commit.get("semantic_label"),
                            "anchor": commit["anchor"],
                            "boundary": commit["boundary"],
                        }
                        for commit in binding.get("commit_variants", [binding["commit"]])
                    ],
                    "source_edges": binding["source_edges"],
                }
            )
        packets.append(
            {
                "canonical_action_id": action["canonical_action_id"],
                "family": action["family"],
                "public_labels": action["public_labels"],
                "canonical_key": action["canonical_key"],
                "observer_class": action["observer_class"],
                "persistence_class": action["persistence_class"],
                "evidence": evidence,
                "allowed_decisions": sorted(_DECISIONS),
                "review_question": (
                    "Do these unique <=3-hop source paths represent one operation-level "
                    "semantic action with the stated commit and observer?"
                ),
            }
        )
    packets.sort(key=lambda item: item["canonical_action_id"])
    return {
        "schema_version": "godot_medium_action_review_packets_v1",
        "status": "pending" if packets else "not_required",
        "target_lane_opened": False,
        "forbidden_input_count": 0,
        "counts": {"pending_medium_actions": len(packets)},
        "packets": packets,
    }


def validate_review_decisions(
    review_packets: dict[str, Any], decisions: dict[str, Any]
) -> dict[str, Any]:
    if decisions.get("target_lane_opened") is not False:
        raise ValueError("review decisions must declare target_lane_opened=false")
    forbidden = _FORBIDDEN_DECISION_KEYS & set(_walk_keys(decisions))
    if forbidden:
        raise ValueError(f"review decisions contain target-lane keys: {sorted(forbidden)}")
    if decisions.get("forbidden_input_count") != 0:
        raise ValueError("review decisions must declare forbidden_input_count=0")
    expected = {item["canonical_action_id"] for item in review_packets["packets"]}
    records = decisions.get("decisions")
    if not isinstance(records, list):
        raise ValueError("review decisions must contain a decisions list")
    observed = [record.get("canonical_action_id") for record in records]
    if len(observed) != len(set(observed)) or set(observed) != expected:
        raise ValueError("review decision accounting is not exact")
    for record in records:
        if record.get("decision") not in _DECISIONS:
            raise ValueError("unknown medium-review decision")
        if not isinstance(record.get("rationale"), str) or not record["rationale"].strip():
            raise ValueError("each medium-review decision requires a rationale")
    return {
        "schema_version": "godot_medium_action_review_gate_v1",
        "status": "pass",
        "target_lane_opened": False,
        "forbidden_input_count": 0,
        "counts": {
            decision: sum(record["decision"] == decision for record in records)
            for decision in sorted(_DECISIONS)
        },
    }


def apply_review_decisions(
    canonical_registry: dict[str, Any], decisions: dict[str, Any]
) -> dict[str, Any]:
    by_id = {
        record["canonical_action_id"]: record for record in decisions["decisions"]
    }
    result = deepcopy(canonical_registry)
    retained = []
    rejected_triggers: dict[str, str] = {}
    for action in result["canonical_actions"]:
        decision = by_id.get(action["canonical_action_id"])
        if decision is None:
            retained.append(action)
            continue
        if decision["decision"] == "accept":
            action["confidence"] = "reviewed_medium"
            action["review_required"] = False
            action["review_rationale"] = decision["rationale"]
            retained.append(action)
        else:
            for trigger_id in action["source_triggers"]:
                rejected_triggers[trigger_id] = f"medium_review_{decision['decision']}"
    result["canonical_actions"] = retained
    for record in result["raw_trigger_accounting"]:
        if record["trigger_id"] in rejected_triggers:
            trigger_id = record["trigger_id"]
            record.clear()
            record.update(
                {
                    "trigger_id": trigger_id,
                    "disposition": "unresolved",
                    "reason": rejected_triggers[trigger_id],
                }
            )
    accounting = Counter(item["disposition"] for item in result["raw_trigger_accounting"])
    families = Counter(action["family"] for action in retained)
    result["counts"].update(
        {
            "canonical_actions": len(retained),
            "persistent_migration_denominator": sum(
                action["migration_eligible"] for action in retained
            ),
            "high_confidence_persistent_denominator": sum(
                action["migration_eligible"] and not action["review_required"]
                for action in retained
            ),
            "high_confidence_actions": sum(
                action["confidence"] == "high" for action in retained
            ),
            "medium_confidence_actions": 0,
            "excluded_triggers": accounting["excluded"],
            "unresolved_triggers": accounting["unresolved"],
            "family_counts": dict(sorted(families.items())),
        }
    )
    result["review_status"] = "applied"
    return result
