from __future__ import annotations

import re
from typing import Any


_VERB_ALIASES = {
    "add": "create",
    "append": "append",
    "attach": "attach",
    "change": "change",
    "clear": "clear",
    "close": "close",
    "create": "create",
    "delete": "delete",
    "detach": "detach",
    "duplicate": "duplicate",
    "edit": "edit",
    "import": "import",
    "instantiate": "instantiate",
    "make": "make",
    "move": "move",
    "paste": "paste",
    "remove": "delete",
    "rename": "rename",
    "reparent": "reparent",
    "reset": "reset",
    "save": "save",
    "set": "set",
    "toggle": "toggle",
    "update": "update",
}


def _slug(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", value.lower()).strip("_")
    return slug or "operation"


def _public_label(binding: dict[str, Any]) -> str:
    trigger = binding["trigger"]
    commit = binding["commit"]
    return (
        commit.get("semantic_label")
        or trigger.get("public_label")
        or trigger.get("action_id")
        or commit["function"].rsplit("::", 1)[-1]
    )


def _trigger_semantic_label(binding: dict[str, Any]) -> str | None:
    trigger = binding["trigger"]
    return trigger.get("public_label") or trigger.get("action_id")


def _mutation_verb(label: str) -> str:
    words = re.findall(r"[a-z]+", label.lower().replace("_", " "))
    for word in words:
        if word in _VERB_ALIASES:
            return _VERB_ALIASES[word]
    return "execute"


def _split_parameters(parameters: str) -> list[str]:
    if not parameters.strip():
        return []
    result: list[str] = []
    current: list[str] = []
    depth = 0
    for char in parameters:
        if char in "<([{":
            depth += 1
        elif char in ">)]}":
            depth = max(0, depth - 1)
        if char == "," and depth == 0:
            result.append("".join(current).strip())
            current = []
        else:
            current.append(char)
    if current:
        result.append("".join(current).strip())
    return result


def _typed_inputs(parameters: str) -> list[dict[str, str]]:
    inputs = []
    for position, raw in enumerate(_split_parameters(parameters)):
        declaration = raw.split("=", 1)[0].strip()
        if not declaration or declaration == "void":
            continue
        match = re.search(r"(?P<name>[A-Za-z_]\w*)\s*$", declaration)
        if not match:
            continue
        name = match.group("name")
        type_name = declaration[: match.start()].strip()
        if "InputEvent" in type_name or name in {"p_event", "event"}:
            continue
        inputs.append(
            {
                "name": name,
                "source_type": type_name or "unknown",
                "position": str(position),
            }
        )
    return inputs


def generate_action_cards(binding_inventory: dict[str, Any]) -> dict[str, Any]:
    if binding_inventory.get("target_lane_opened") is not False:
        raise ValueError("action cards require a source-only binding inventory")
    cards = []
    for binding in binding_inventory["bindings"]:
        commit = binding["commit"]
        commit_variants = binding.get("commit_variants", [commit])
        label = _public_label(binding)
        trigger_label = _trigger_semantic_label(binding)
        strong_trigger_label = (
            trigger_label
            if trigger_label and _mutation_verb(trigger_label) != "execute"
            else None
        )
        variant_semantic_label = (
            strong_trigger_label
            if len(commit_variants) > 1
            and strong_trigger_label
            else None
        )
        semantic_source = (
            variant_semantic_label
            or commit.get("semantic_label")
            or strong_trigger_label
            or commit["function"].rsplit("::", 1)[-1]
        )
        if variant_semantic_label or (not commit.get("semantic_label") and strong_trigger_label):
            label = semantic_source
        verb = _mutation_verb(semantic_source)
        family = str(commit["family"])
        inputs = _typed_inputs(str(commit.get("function_parameters") or ""))
        normalized_operation = _slug(semantic_source)
        semantic_delta_schema = f"{family}:{verb}:{normalized_operation}"
        canonical_key = {
            "target_domain": family,
            "mutation_verb": verb,
            "typed_input_schema": [item["source_type"] for item in inputs],
            "semantic_delta_schema": semantic_delta_schema,
            "commit_boundary": commit["kind"],
            "observer_class": commit["observer_class"],
        }
        cards.append(
            {
                "card_id": f"card:{binding['binding_id']}",
                "candidate_name": f"{family}.{verb}.{normalized_operation}",
                "public_label": label,
                "controlled_nl": f"Perform '{label}' in the {family} editor domain.",
                "inputs": inputs,
                "semantic_delta": semantic_delta_schema,
                "commit_boundary": commit["kind"],
                "observer_class": commit["observer_class"],
                "persistence_class": commit["persistence_class"],
                "family": family,
                "source_triggers": [binding["trigger_id"]],
                "source_anchors": [binding["trigger"]["anchor"]]
                + [anchor for variant in commit_variants for anchor in (variant["anchor"], variant["boundary"])],
                "commit_variants": [variant["commit_id"] for variant in commit_variants],
                "hop_count": binding["hop_count"],
                "confidence": binding["confidence"],
                "canonical_key": canonical_key,
                "generator_mode": "deterministic_source_packet_only",
            }
        )
    cards.sort(key=lambda item: item["card_id"])
    return {
        "schema_version": "godot_action_card_inventory_v1",
        "target_lane_opened": False,
        "forbidden_input_count": 0,
        "counts": {
            "action_cards": len(cards),
            "high_confidence": sum(item["confidence"] == "high" for item in cards),
            "medium_confidence": sum(item["confidence"] == "medium" for item in cards),
        },
        "cards": cards,
    }
