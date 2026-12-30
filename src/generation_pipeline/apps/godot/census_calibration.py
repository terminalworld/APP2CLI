from __future__ import annotations

from collections import defaultdict
from typing import Any


_PRIMARY_TRIGGER_ROLES = {"registration", "dispatch", "dispatch_handler", "dispatch_handler_commit"}
_FALLBACK_TRIGGER_ROLES = {"binding"}


def _trigger_locations(trigger: dict[str, Any]) -> set[tuple[str, int]]:
    anchors = [trigger.get("anchor", {})]
    anchors.extend(trigger.get("registrations", []))
    anchors.extend(trigger.get("dispatches", []))
    anchors.extend(trigger.get("bindings", []))
    return {
        (str(anchor["path"]), int(anchor["line"]))
        for anchor in anchors
        if anchor.get("path") and anchor.get("line")
    }


def calibrate_existing_action_definitions(
    trigger_inventory: dict[str, Any],
    canonical_registry: dict[str, Any],
    calibration_slice_inventory: dict[str, Any],
) -> dict[str, Any]:
    trigger_locations = {
        trigger["trigger_id"]: _trigger_locations(trigger)
        for trigger in trigger_inventory["triggers"]
    }
    action_for_trigger = {
        item["trigger_id"]: item.get("canonical_action_id")
        for item in canonical_registry["raw_trigger_accounting"]
        if item["disposition"] == "canonical_action"
    }
    accounting_for_trigger = {
        item["trigger_id"]: item
        for item in canonical_registry["raw_trigger_accounting"]
    }
    action_semantic_anchors: dict[str, list[dict[str, Any]]] = {
        action["canonical_action_id"]: action["source_anchors"]
        for action in canonical_registry["canonical_actions"]
    }
    records = []
    for expected in calibration_slice_inventory["records"]:
        primary_locations = {
            (str(segment["path"]), int(segment.get("start", segment.get("anchor"))))
            for segment in expected["segments"]
            if segment["role"] in _PRIMARY_TRIGGER_ROLES
            and segment.get("start", segment.get("anchor")) is not None
        }
        fallback_locations = {
            (str(segment["path"]), int(segment.get("start", segment.get("anchor"))))
            for segment in expected["segments"]
            if segment["role"] in _FALLBACK_TRIGGER_ROLES
            and segment.get("start", segment.get("anchor")) is not None
        }
        primary_matches = sorted(
            trigger_id
            for trigger_id, observed in trigger_locations.items()
            if primary_locations & observed
        )
        matched_triggers = primary_matches or sorted(
            trigger_id
            for trigger_id, observed in trigger_locations.items()
            if fallback_locations & observed
        )
        locations = primary_locations or fallback_locations
        canonical_ids = sorted(
            {
                action_for_trigger[trigger_id]
                for trigger_id in matched_triggers
                if trigger_id in action_for_trigger
            }
        )
        semantic_segments = [
            segment
            for segment in expected["segments"]
            if segment["role"] in {"commit", "handler_commit"}
        ]
        async_terminal_fallback = bool(matched_triggers) and all(
            accounting_for_trigger.get(trigger_id, {}).get("disposition") == "unresolved"
            and accounting_for_trigger.get(trigger_id, {}).get("reason")
            == "commit_unresolved_within_hop_budget"
            and accounting_for_trigger.get(trigger_id, {}).get("candidate_commit_count", 0)
            == 0
            for trigger_id in matched_triggers
        )
        if (
            not canonical_ids
            and semantic_segments
            and (not matched_triggers or async_terminal_fallback)
        ):
            semantic_matches = []
            for canonical_id, anchors in action_semantic_anchors.items():
                matched = False
                for segment in semantic_segments:
                    for anchor in anchors:
                        if anchor.get("path") != segment.get("path"):
                            continue
                        if segment.get("kind") == "function":
                            matched = anchor.get("function_start_line") == segment.get("anchor")
                        else:
                            start = segment.get("start")
                            end = segment.get("end", start)
                            line = anchor.get("line")
                            matched = (
                                start is not None
                                and end is not None
                                and line is not None
                                and int(start) <= int(line) <= int(end)
                            )
                        if matched:
                            break
                    if matched:
                        break
                if matched:
                    semantic_matches.append(canonical_id)
            canonical_ids = sorted(semantic_matches)
        records.append(
            {
                "existing_action_id": expected["action_id"],
                "source_locations": [
                    {"path": path, "line": line} for path, line in sorted(locations)
                ],
                "matched_trigger_ids": matched_triggers,
                "canonical_action_ids": canonical_ids,
                "status": (
                    "recovered"
                    if len(canonical_ids) == 1
                    else "missing"
                    if not canonical_ids
                    else "false_split"
                ),
            }
        )

    expected_by_canonical: dict[str, list[str]] = defaultdict(list)
    for record in records:
        for canonical_id in record["canonical_action_ids"]:
            expected_by_canonical[canonical_id].append(record["existing_action_id"])
    false_merges = {
        canonical_id: sorted(expected_ids)
        for canonical_id, expected_ids in expected_by_canonical.items()
        if len(expected_ids) > 1
    }
    recovered = sum(record["status"] == "recovered" for record in records)
    missing = sum(record["status"] == "missing" for record in records)
    false_splits = sum(record["status"] == "false_split" for record in records)
    status = (
        "pass"
        if recovered == len(records) and not false_merges and false_splits == 0
        else "needs_general_refinement"
    )
    return {
        "schema_version": "godot_source_only_calibration_v1",
        "status": status,
        "target_lane_opened": False,
        "forbidden_input_count": 0,
        "calibration_source": "fixed_action_code_slice_definitions_only",
        "counts": {
            "existing_action_definitions": len(records),
            "recovered": recovered,
            "missing": missing,
            "false_splits": false_splits,
            "false_merges": len(false_merges),
        },
        "false_merges": false_merges,
        "records": records,
    }


def selection_new_action_queue(
    canonical_registry: dict[str, Any],
    calibration: dict[str, Any],
    *,
    trial_size: int = 5,
) -> dict[str, Any]:
    if trial_size <= 0:
        raise ValueError("trial_size must be positive")
    existing_ids = {
        canonical_id
        for record in calibration["records"]
        for canonical_id in record["canonical_action_ids"]
    }
    eligible = [
        action
        for action in canonical_registry["canonical_actions"]
        if action["migration_eligible"]
    ]
    new_actions = [
        action for action in eligible if action["canonical_action_id"] not in existing_ids
    ]
    by_family: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for action in new_actions:
        by_family[action["family"]].append(action)
    for actions in by_family.values():
        actions.sort(
            key=lambda item: (
                item["review_required"],
                item["max_hop_count"],
                len(item["inputs"]),
                item["canonical_action_id"],
            )
        )

    candidate_families = [
        (family, actions)
        for family, actions in by_family.items()
        if len(actions) >= trial_size
    ]
    candidate_families.sort(key=lambda pair: (-len(pair[1]), pair[0]))
    if not candidate_families:
        return {
            "schema_version": "godot_source_only_action_queue_v1",
            "status": "blocked_no_five_action_family",
            "target_lane_opened": False,
            "forbidden_input_count": 0,
            "trial_size": trial_size,
            "existing_canonical_action_ids": sorted(existing_ids),
            "new_action_queue": [
                action["canonical_action_id"]
                for action in sorted(new_actions, key=lambda item: (item["family"], item["canonical_action_id"]))
            ],
            "family_counts": {family: len(actions) for family, actions in sorted(by_family.items())},
            "trial_family": None,
            "trial_action_ids": [],
        }

    trial_family, family_actions = candidate_families[0]
    trials = family_actions[:trial_size]
    ordered_queue = sorted(
        new_actions,
        key=lambda item: (
            item["family"] != trial_family,
            item["family"],
            item["review_required"],
            item["max_hop_count"],
            item["canonical_action_id"],
        ),
    )
    return {
        "schema_version": "godot_source_only_action_queue_v1",
        "status": "fixed",
        "target_lane_opened": False,
        "forbidden_input_count": 0,
        "selection_policy": (
            "largest source-derived family with at least five new persistent actions; "
            "source complexity then canonical ID; no target feasibility inputs"
        ),
        "trial_size": trial_size,
        "existing_canonical_action_ids": sorted(existing_ids),
        "persistent_denominator_action_ids": sorted(
            action["canonical_action_id"] for action in eligible
        ),
        "new_action_queue": [action["canonical_action_id"] for action in ordered_queue],
        "family_counts": {family: len(actions) for family, actions in sorted(by_family.items())},
        "trial_family": trial_family,
        "trial_action_ids": [action["canonical_action_id"] for action in trials],
    }
