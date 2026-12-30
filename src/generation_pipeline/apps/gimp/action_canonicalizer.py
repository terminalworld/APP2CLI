from __future__ import annotations

from collections import defaultdict
from typing import Any

from generation_pipeline.apps.gimp.source_model import stable_id


SEMANTIC_FAMILY_REGISTRY = {
    "image_flip_cmd_callback": {
        "family": "image_transform_orthogonal",
        "semantic_operation": "image.transform.flip",
        "commit": "gimp_image_flip",
        "enum_prefix": "GIMP_ORIENTATION_",
    },
    "image_rotate_cmd_callback": {
        "family": "image_transform_orthogonal",
        "semantic_operation": "image.transform.rotate",
        "commit": "gimp_image_rotate",
        "enum_prefix": "GIMP_ROTATE_",
    },
}


def canonicalize_gimp_actions(triggers: dict[str, Any], bindings: dict[str, Any]) -> dict[str, Any]:
    by_trigger: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for binding in bindings["records"]:
        by_trigger[binding["trigger_id"]].append(binding)
    actions = []
    dispositions = []
    for trigger in triggers["records"]:
        spec = SEMANTIC_FAMILY_REGISTRY.get(str(trigger.get("callback")))
        candidates = by_trigger.get(trigger["trigger_id"], [])
        if spec and len(candidates) == 1 and trigger.get("typed_enum", "").startswith(spec["enum_prefix"]):
            binding = candidates[0]
            compatible = [
                record
                for record in binding["bounded_commit_candidates"]
                if record["anchor"]["call"] == spec["commit"]
            ]
            if compatible and trigger["menu_references"]:
                hop = min(record["hop_count"] for record in compatible)
                selected = [record for record in compatible if record["hop_count"] == hop]
                action = {
                    "action_id": stable_id("gimp.action", spec["semantic_operation"], trigger["typed_enum"]),
                    "family": spec["family"],
                    "semantic_operation": spec["semantic_operation"],
                    "typed_input": {"transform_enum": trigger["typed_enum"]},
                    "display_label": trigger["display_label"],
                    "trigger_evidence": [trigger],
                    "binding_evidence": [
                        {
                            **binding,
                            "hop_count": hop,
                            "commit_evidence": [record["anchor"] for record in selected],
                            "call_chains": [record["call_chain"] for record in selected],
                        }
                    ],
                    "observer_class": "exported_rgba_pixel_grid_and_image_geometry_projection",
                    "stratum": "image_pixel_persistent",
                    "source_order": trigger["source_order"],
                    "migration_eligible": True,
                }
                actions.append(action)
                dispositions.append(
                    {
                        "trigger_id": trigger["trigger_id"],
                        "disposition": "canonical_action",
                        "action_id": action["action_id"],
                        "reason": None,
                    }
                )
                continue
        if not trigger.get("callback"):
            reason = "action_callback_not_resolved"
        elif not trigger["menu_references"]:
            reason = "not_bound_to_fixed_gui_menu"
        elif len(candidates) != 1:
            reason = "no_unique_callback_to_commit_binding"
        else:
            reason = "typed_observer_compatibility_not_yet_proven"
        dispositions.append(
            {"trigger_id": trigger["trigger_id"], "disposition": "unresolved", "action_id": None, "reason": reason}
        )
    actions.sort(key=lambda record: (record["source_order"], record["action_id"]))
    return {
        "schema_version": "gimp_canonical_actions_v1",
        "claim_scope": "bounded_high_confidence_source_only_census",
        "canonical_action_count": len(actions),
        "migration_denominator_count": len(actions),
        "family_counts": {family: sum(record["family"] == family for record in actions) for family in sorted({record["family"] for record in actions})},
        "actions": actions,
        "trigger_dispositions": dispositions,
        "controls": {"target_inputs": 0, "expected_values": 0, "case_specific_rules": 0},
    }
