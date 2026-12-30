from __future__ import annotations

from collections import defaultdict
import json
from typing import Any


_MIGRATABLE_CLASSES = {"artifact_persistent", "project_config_persistent"}


def _key(card: dict[str, Any]) -> str:
    return json.dumps(card["canonical_key"], sort_keys=True, separators=(",", ":"))


def canonicalize_action_cards(
    action_card_inventory: dict[str, Any],
    binding_inventory: dict[str, Any],
) -> dict[str, Any]:
    if action_card_inventory.get("target_lane_opened") is not False:
        raise ValueError("canonicalization requires source-only action cards")
    if binding_inventory.get("target_lane_opened") is not False:
        raise ValueError("canonicalization requires source-only bindings")

    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for card in action_card_inventory["cards"]:
        grouped[_key(card)].append(card)

    provisional: list[dict[str, Any]] = []
    for canonical_key, cards in sorted(grouped.items()):
        cards.sort(key=lambda item: item["card_id"])
        first = cards[0]
        triggers = sorted(
            {
                trigger
                for card in cards
                for trigger in card["source_triggers"]
            }
        )
        anchors_by_identity = {}
        for card in cards:
            for anchor in card["source_anchors"]:
                identity = (
                    anchor.get("path"),
                    anchor.get("line"),
                    anchor.get("column"),
                    anchor.get("kind"),
                )
                anchors_by_identity[identity] = anchor
        provisional.append(
            {
                "base_name": first["candidate_name"],
                "public_labels": sorted({card["public_label"] for card in cards}),
                "controlled_nl": first["controlled_nl"],
                "inputs": first["inputs"],
                "semantic_delta": first["semantic_delta"],
                "commit_boundary": first["commit_boundary"],
                "observer_class": first["observer_class"],
                "persistence_class": first["persistence_class"],
                "family": first["family"],
                "source_triggers": triggers,
                "source_anchors": [
                    anchors_by_identity[key] for key in sorted(anchors_by_identity)
                ],
                "max_hop_count": max(card["hop_count"] for card in cards),
                "confidence": (
                    "medium" if any(card["confidence"] == "medium" for card in cards) else "high"
                ),
                "canonical_key": json.loads(canonical_key),
                "card_ids": [card["card_id"] for card in cards],
            }
        )

    name_counts: dict[str, int] = defaultdict(int)
    canonical_actions = []
    for action in sorted(provisional, key=lambda item: (_key({"canonical_key": item["canonical_key"]}), item["base_name"])):
        base = action.pop("base_name")
        name_counts[base] += 1
        suffix = "" if name_counts[base] == 1 else f"__{name_counts[base]}"
        action["canonical_action_id"] = f"{base}{suffix}"
        action["migration_eligible"] = action["persistence_class"] in _MIGRATABLE_CLASSES
        action["review_required"] = action["confidence"] == "medium"
        canonical_actions.append(action)
    canonical_actions.sort(key=lambda item: item["canonical_action_id"])

    action_for_trigger = {
        trigger: action["canonical_action_id"]
        for action in canonical_actions
        for trigger in action["source_triggers"]
    }
    accounting = []
    for disposition in binding_inventory["trigger_dispositions"]:
        trigger_id = disposition["trigger_id"]
        record = dict(disposition)
        if disposition["disposition"] == "bound":
            record["disposition"] = "canonical_action"
            record["canonical_action_id"] = action_for_trigger[trigger_id]
        accounting.append(record)
    accounting.sort(key=lambda item: item["trigger_id"])

    family_counts: dict[str, int] = defaultdict(int)
    for action in canonical_actions:
        family_counts[action["family"]] += 1
    return {
        "schema_version": "godot_canonical_action_registry_v1",
        "target_lane_opened": False,
        "forbidden_input_count": 0,
        "counts": {
            "canonical_actions": len(canonical_actions),
            "persistent_migration_denominator": sum(
                action["migration_eligible"] for action in canonical_actions
            ),
            "high_confidence_persistent_denominator": sum(
                action["migration_eligible"] and not action["review_required"]
                for action in canonical_actions
            ),
            "high_confidence_actions": sum(
                action["confidence"] == "high" for action in canonical_actions
            ),
            "medium_confidence_actions": sum(
                action["confidence"] == "medium" for action in canonical_actions
            ),
            "excluded_triggers": sum(item["disposition"] == "excluded" for item in accounting),
            "unresolved_triggers": sum(item["disposition"] == "unresolved" for item in accounting),
            "family_counts": dict(sorted(family_counts.items())),
        },
        "canonical_actions": canonical_actions,
        "raw_trigger_accounting": accounting,
    }
