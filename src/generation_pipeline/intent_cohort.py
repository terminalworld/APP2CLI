from __future__ import annotations

from copy import deepcopy
from typing import Any, Iterable, Mapping


def expand_intent_cohort(
    *,
    source_cohort: Mapping[str, Any],
    semantic_records: Iterable[Mapping[str, Any]],
    capability_membership: Iterable[Mapping[str, Any]],
) -> dict[str, Any]:
    semantic_by_source = {
        str(record["source_id"]): record for record in semantic_records
    }
    membership_by_member = {
        str(record["member_id"]): record for record in capability_membership
    }
    units: list[dict[str, Any]] = []
    for source in source_cohort.get("cases", []):
        source_id = str(source["source_id"])
        semantic_record = semantic_by_source.get(source_id)
        if not isinstance(semantic_record, Mapping):
            raise ValueError(f"missing semantic record for fixed source: {source_id}")
        if semantic_record.get("status") != "derived":
            raise ValueError(
                f"fixed source has no derived semantic record: {source_id}"
            )
        actual = {
            str(intent["intent_id"]): intent
            for intent in semantic_record["semantic_intents"]["intents"]
        }
        fixed = {
            str(item["intent_id"]): str(item["capability_id"])
            for item in source.get("semantic_intents", [])
        }
        if set(actual) != set(fixed):
            raise ValueError(
                f"fixed semantic intent identity drift for {source_id}: "
                f"{sorted(actual)} != {sorted(fixed)}"
            )
        for intent_id in sorted(actual):
            member_id = f"{source_id}:{intent_id}"
            membership = membership_by_member.get(member_id)
            if not isinstance(membership, Mapping):
                raise ValueError(f"missing capability membership: {member_id}")
            if membership.get("capability_id") != fixed[intent_id]:
                raise ValueError(f"capability membership drift: {member_id}")
            units.append(
                {
                    "unit_id": member_id,
                    "source_id": source_id,
                    "source_selection_order": source["selection_order"],
                    "intent_id": intent_id,
                    "capability_id": fixed[intent_id],
                    "source_method_sha256": source["source_method_sha256"],
                    "test_symbol": source["test_symbol"],
                    "intent": deepcopy(actual[intent_id]),
                }
            )
    units.sort(
        key=lambda item: (
            item["source_selection_order"],
            item["capability_id"],
            item["intent_id"],
        )
    )
    return {
        "schema_version": 1,
        "selection_unit": "semantic_intent",
        "source_cohort": source_cohort.get("selection_unit"),
        "source_tests": len(source_cohort.get("cases", [])),
        "cases": units,
        "metrics": {
            "source_tests": len(source_cohort.get("cases", [])),
            "semantic_intents": len(units),
            "gui_runs_requested": len(source_cohort.get("cases", [])),
            "downstream_units": len(units),
        },
    }
