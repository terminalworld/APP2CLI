from __future__ import annotations

from collections import defaultdict
from typing import Any

from generation_pipeline.apps.shotcut.source_model import stable_id


def canonicalize_shotcut_actions(
    triggers: dict[str, Any], bindings: dict[str, Any]
) -> dict[str, Any]:
    bindings_by_trigger: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for binding in bindings["records"]:
        bindings_by_trigger[binding["trigger_id"]].append(binding)
    actions = []
    dispositions = []
    for trigger in triggers["records"]:
        candidates = bindings_by_trigger.get(trigger["trigger_id"], [])
        if trigger["trigger_kind"] == "dynamic_qaction_profile" and len(candidates) == 1:
            binding = candidates[0]
            compatible = [
                candidate
                for candidate in binding["bounded_commit_candidates"]
                if candidate["anchor"]["token"] == "MLT.setProfile"
            ]
            if compatible:
                selected_hop = min(candidate["hop_count"] for candidate in compatible)
                selected = [candidate for candidate in compatible if candidate["hop_count"] == selected_hop]
                action = {
                    "action_id": stable_id("shotcut.action", "project_video_mode", trigger["profile_name"]),
                    "family": "project_video_mode",
                    "semantic_operation": "project.set_video_profile",
                    "typed_input": {"profile_name": trigger["profile_name"]},
                    "display_label": trigger["label"],
                    "trigger_evidence": [trigger],
                    "binding_evidence": [
                        {
                            **binding,
                            "hop_count": selected_hop,
                            "commit_evidence": [candidate["anchor"] for candidate in selected],
                            "call_chains": [candidate["call_chain"] for candidate in selected],
                        }
                    ],
                    "observer_class": "official_mlt_profile_projection_after_fresh_reopen",
                    "stratum": "project_profile_persistent",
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
        if trigger["trigger_kind"] == "qml_input_handler":
            reason = "qml_trigger_lacks_unique_typed_controller_commit_binding"
        elif trigger["trigger_kind"] == "qt_ui_qaction" and not candidates:
            reason = "qaction_lacks_unique_primary_commit_within_hop_budget"
        else:
            reason = "bound_action_not_yet_proven_observer_compatible"
        dispositions.append(
            {
                "trigger_id": trigger["trigger_id"],
                "disposition": "unresolved",
                "action_id": None,
                "reason": reason,
            }
        )
    actions.sort(key=lambda action: (action["source_order"], action["action_id"]))
    return {
        "schema_version": "shotcut_canonical_actions_v1",
        "claim_scope": "bounded_high_confidence_source_only_census",
        "canonical_action_count": len(actions),
        "migration_denominator_count": len(actions),
        "family_counts": {"project_video_mode": len(actions)} if actions else {},
        "actions": actions,
        "trigger_dispositions": dispositions,
        "controls": {"target_inputs": 0, "expected_values": 0, "case_specific_rules": 0},
    }
