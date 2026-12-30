from __future__ import annotations

from collections import defaultdict
from typing import Any

from generation_pipeline.apps.obs_studio.source_model import stable_id


def build_obs_source_primitive_registry(
    actions: list[dict[str, Any]], triggers: dict[str, dict[str, Any]]
) -> dict[str, Any]:
    groups: dict[tuple[Any, ...], list[dict[str, Any]]] = defaultdict(list)
    for action in actions:
        trigger_kinds = tuple(
            sorted({triggers[trigger_id]["kind"] for trigger_id in action["trigger_ids"]})
        )
        signals = tuple(
            sorted(
                {
                    str(triggers[trigger_id].get("signal") or "")
                    for trigger_id in action["trigger_ids"]
                }
            )
        )
        key = (
            action["family"],
            action["semantic_delta_schema"]["call"],
            tuple(sorted(action["semantic_delta_schema"].get("qualifiers", {}).items())),
            action["observer_class"],
            trigger_kinds,
            signals,
        )
        groups[key].append(action)
    records = []
    for key, members in sorted(groups.items(), key=lambda item: str(item[0])):
        family, call, qualifiers, observer, trigger_kinds, signals = key
        records.append(
            {
                "primitive_id": stable_id("obs_primitive", *key),
                "family": family,
                "semantic_call": call,
                "qualifiers": dict(qualifiers),
                "observer_class": observer,
                "trigger_kinds": list(trigger_kinds),
                "signals": list(signals),
                "member_action_ids": sorted(member["action_id"] for member in members),
                "member_count": len(members),
                "evidence_status": "source_reviewed",
                "target_capability_status": "not_opened",
                "repair_rounds_used": 0,
                "repair_round_budget": 2,
            }
        )
    return {
        "schema_version": "obs_source_primitive_registry_v1",
        "primitive_count": len(records),
        "records": records,
        "controls": {
            "target_inputs": 0,
            "dynamic_results": 0,
            "case_specific_rules": 0,
        },
    }
