from __future__ import annotations

from collections import defaultdict
import re
from typing import Any

from generation_pipeline.apps.obs_studio.source_model import stable_id


_LITERAL_RE = re.compile(r'"([^"\\]*(?:\\.[^"\\]*)*)"')
_IDENTIFIER_RE = re.compile(r"^[A-Za-z_]\w*(?:->|\.|::)?[A-Za-z_\w]*$")
_SUPPORT_CALLS = {
    "SaveProject", "SaveProjectNow", "SaveProjectDeferred", "saveAll",
    "obs_save_sources", "config_save", "config_save_safe",
}
_SAFE_LIVE_DOMAINS = {"source", "frontend"}


def _split_arguments(expression: str) -> list[str]:
    opening = expression.find("(")
    closing = expression.rfind(")")
    if opening < 0 or closing <= opening:
        return []
    body = expression[opening + 1 : closing]
    result: list[str] = []
    start = 0
    depth = 0
    in_string = False
    escaped = False
    for index, char in enumerate(body):
        if escaped:
            escaped = False
        elif char == "\\" and in_string:
            escaped = True
        elif char == '"':
            in_string = not in_string
        elif not in_string and char in "([{<":
            depth += 1
        elif not in_string and char in ")]}>":
            depth = max(0, depth - 1)
        elif not in_string and char == "," and depth == 0:
            result.append(body[start:index].strip())
            start = index + 1
    tail = body[start:].strip()
    if tail:
        result.append(tail)
    return result


def _source_inputs(anchor: dict[str, Any]) -> list[dict[str, Any]]:
    inputs = []
    for index, argument in enumerate(_split_arguments(anchor["expression"])):
        if not argument or argument in {"true", "false", "nullptr", "NULL"}:
            continue
        literal = _LITERAL_RE.fullmatch(argument)
        if literal:
            inputs.append(
                {
                    "position": index,
                    "source_expression": argument,
                    "kind": "source_literal",
                    "value": literal.group(1),
                }
            )
        elif _IDENTIFIER_RE.fullmatch(argument):
            inputs.append(
                {
                    "position": index,
                    "source_expression": argument,
                    "kind": "source_symbol",
                    "name": re.split(r"->|\.|::", argument)[-1],
                    "type": "source_review_required",
                }
            )
    return inputs


def _semantic_signature(anchor: dict[str, Any]) -> tuple[Any, ...]:
    config_literals: tuple[str, ...] = ()
    if anchor["target_domain"] == "profile_config":
        config_literals = tuple(_LITERAL_RE.findall(anchor["expression"])[:2])
    return (
        anchor["target_domain"],
        anchor["mutation_verb"],
        anchor["call"],
        tuple(sorted(anchor.get("qualifiers", {}).items())),
        config_literals,
        anchor["persistence_class"],
        anchor["observer_class"],
    )


def _action_name(anchor: dict[str, Any]) -> str:
    qualifier = next(iter(sorted(anchor.get("qualifiers", {}).values())), "")
    parts = ["obs", anchor["target_domain"], anchor["mutation_verb"], qualifier]
    return ".".join(re.sub(r"[^a-z0-9]+", "_", part.lower()).strip("_") for part in parts if part)


def canonicalize_obs_actions(
    trigger_inventory: dict[str, Any],
    anchor_inventory: dict[str, Any],
    reverse_bindings: dict[str, Any],
) -> dict[str, Any]:
    triggers = {record["trigger_id"]: record for record in trigger_inventory["records"]}
    anchors = {record["anchor_id"]: record for record in anchor_inventory["records"]}
    by_trigger: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for binding in reverse_bindings["bindings"]:
        by_trigger[binding["trigger_id"]].append(binding)
    callback_unresolved_ids = {
        record["trigger_id"] for record in reverse_bindings["unresolved_triggers"]
    }

    actions = []
    trigger_dispositions: dict[str, dict[str, Any]] = {}
    anchor_membership: dict[str, list[str]] = defaultdict(list)
    exclusions = []
    unresolved = []

    for trigger_id, trigger in sorted(triggers.items()):
        bindings = by_trigger.get(trigger_id, [])
        if not bindings:
            if trigger["kind"] == "qt_ui_control":
                reason = "raw_component_control_without_dispatch_edge"
                disposition = "exclusion"
            elif (
                trigger["kind"] == "qt_action_registration"
                and not trigger.get("callback_symbol")
                and not trigger.get("callback_candidates")
            ):
                reason = "option_or_dialog_registration_without_callback"
                disposition = "exclusion"
            elif trigger_id not in callback_unresolved_ids:
                reason = "no_semantic_commit_in_bounded_callgraph"
                disposition = "exclusion"
            else:
                reason = "callback_unresolved"
                disposition = "unresolved"
            target = exclusions if disposition == "exclusion" else unresolved
            target.append(
                {
                    "entity_type": "trigger",
                    "entity_id": trigger_id,
                    "reason": reason,
                    "path": trigger["path"],
                    "line": trigger.get("line"),
                }
            )
            trigger_dispositions[trigger_id] = {"kind": disposition, "reason": reason}
            continue
        bound_anchors = [anchors[binding["anchor_id"]] for binding in bindings]
        non_setup = [anchor for anchor in bound_anchors if not anchor["setup_function"]]
        if not non_setup:
            reason = "setup_or_initialization_only"
            exclusions.append(
                {"entity_type": "trigger", "entity_id": trigger_id, "reason": reason}
            )
            trigger_dispositions[trigger_id] = {"kind": "exclusion", "reason": reason}
            continue
        primary = [
            anchor
            for anchor in non_setup
            if anchor["call"] not in _SUPPORT_CALLS
            and anchor.get("control_role") not in {"undo", "redo"}
        ]
        support = [
            anchor
            for anchor in non_setup
            if anchor["call"] in _SUPPORT_CALLS
            or anchor.get("control_role") in {"undo", "redo"}
        ]
        if not primary:
            reason = "persistence_support_without_unique_semantic_mutation"
            unresolved.append(
                {
                    "entity_type": "trigger",
                    "entity_id": trigger_id,
                    "reason": reason,
                    "anchor_ids": sorted({anchor["anchor_id"] for anchor in support}),
                }
            )
            trigger_dispositions[trigger_id] = {"kind": "unresolved", "reason": reason}
            continue
        groups: dict[tuple[Any, ...], list[dict[str, Any]]] = defaultdict(list)
        for anchor in primary:
            groups[_semantic_signature(anchor)].append(anchor)
        if len(groups) != 1:
            reason = "multiple_incompatible_semantic_commits_require_split"
            unresolved.append(
                {
                    "entity_type": "trigger",
                    "entity_id": trigger_id,
                    "reason": reason,
                    "semantic_group_count": len(groups),
                    "anchor_ids": sorted({anchor["anchor_id"] for anchor in primary}),
                }
            )
            trigger_dispositions[trigger_id] = {"kind": "unresolved", "reason": reason}
            continue
        semantic_anchors = next(iter(groups.values()))
        representative = semantic_anchors[0]
        related_bindings = [
            binding
            for binding in bindings
            if binding["anchor_id"] in {anchor["anchor_id"] for anchor in semantic_anchors + support}
        ]
        confidence = (
            "high" if related_bindings and all(binding["confidence"] == "high" for binding in related_bindings) else "medium"
        )
        persistence = representative["persistence_class"]
        if persistence in {"scene_collection_persistent", "profile_config_persistent"}:
            eligibility = "persistent_migration_candidate"
            migration_eligible = True
        elif persistence == "live_frontend_semantic" and representative["target_domain"] in _SAFE_LIVE_DOMAINS:
            eligibility = "safe_live_migration_candidate"
            migration_eligible = True
        elif persistence == "external_or_local_output":
            eligibility = "side_effect_scope_review_required"
            migration_eligible = False
        else:
            eligibility = "non_primary_scope"
            migration_eligible = False
        semantic_key = _semantic_signature(representative)
        input_schema_key = tuple(
            sorted(
                (
                    item.get("position"),
                    item.get("kind"),
                    item.get("name"),
                )
                for anchor in semantic_anchors
                for item in _source_inputs(anchor)
            )
        )
        action_id = f"{_action_name(representative)}.{stable_id('a', semantic_key, input_schema_key)[2:12]}"
        source_inputs = []
        for anchor in semantic_anchors:
            source_inputs.extend(_source_inputs(anchor))
        unique_inputs = {
            (item["position"], item["source_expression"], item["kind"]): item
            for item in source_inputs
        }
        action = {
            "action_id": action_id,
            "family": representative["target_domain"],
            "public_label": trigger.get("public_label"),
            "public_labels": [trigger["public_label"]] if trigger.get("public_label") else [],
            "controlled_nl": trigger.get("public_label")
            or f"Perform {representative['mutation_verb']} on OBS {representative['target_domain']}",
            "target_domain": representative["target_domain"],
            "mutation_verb": representative["mutation_verb"],
            "semantic_delta_schema": {
                "call": representative["call"],
                "qualifiers": representative.get("qualifiers", {}),
            },
            "persistence_class": persistence,
            "observer_class": representative["observer_class"],
            "migration_eligible": migration_eligible,
            "eligibility": eligibility,
            "confidence": confidence,
            "review_required": confidence == "medium" or not trigger.get("public_label"),
            "typed_inputs": sorted(unique_inputs.values(), key=lambda item: (item["position"], item["source_expression"])),
            "trigger_ids": [trigger_id],
            "primary_anchor_ids": sorted({anchor["anchor_id"] for anchor in semantic_anchors}),
            "support_anchor_ids": sorted({anchor["anchor_id"] for anchor in support}),
            "source_bindings": related_bindings,
            "decomposition_status": "atomic_provisional",
        }
        actions.append(action)
        trigger_dispositions[trigger_id] = {"kind": "canonical_action", "action_id": action_id}
        for anchor in semantic_anchors + support:
            anchor_membership[anchor["anchor_id"]].append(action_id)

    for anchor_id, anchor in sorted(anchors.items()):
        if anchor_id in anchor_membership:
            continue
        reason = (
            "setup_or_initialization_anchor"
            if anchor["setup_function"]
            else "no_accepted_atomic_trigger_binding"
        )
        target = exclusions if anchor["setup_function"] else unresolved
        target.append(
            {
                "entity_type": "anchor",
                "entity_id": anchor_id,
                "reason": reason,
                "path": anchor["path"],
                "line": anchor["line"],
            }
        )

    merged: dict[str, dict[str, Any]] = {}
    for action in actions:
        existing = merged.get(action["action_id"])
        if existing is None:
            merged[action["action_id"]] = action
            continue
        existing["trigger_ids"] = sorted(
            set(existing["trigger_ids"]) | set(action["trigger_ids"])
        )
        existing["primary_anchor_ids"] = sorted(
            set(existing["primary_anchor_ids"]) | set(action["primary_anchor_ids"])
        )
        existing["support_anchor_ids"] = sorted(
            set(existing["support_anchor_ids"]) | set(action["support_anchor_ids"])
        )
        existing["source_bindings"].extend(action["source_bindings"])
        existing["public_labels"] = sorted(
            set(existing["public_labels"]) | set(action["public_labels"])
        )
        existing["public_label"] = (
            existing["public_labels"][0]
            if len(existing["public_labels"]) == 1
            else None
        )
        if action["confidence"] == "medium":
            existing["confidence"] = "medium"
            existing["review_required"] = True
        input_key = lambda item: (
            item["position"], item["source_expression"], item["kind"]
        )
        existing["typed_inputs"] = sorted(
            {input_key(item): item for item in existing["typed_inputs"] + action["typed_inputs"]}.values(),
            key=lambda item: (item["position"], item["source_expression"]),
        )
    actions = sorted(merged.values(), key=lambda item: item["action_id"])
    trigger_by_id = triggers
    for action in actions:
        if len(action["trigger_ids"]) <= 1:
            continue
        variants = sorted(
            {
                str(
                    trigger_by_id[trigger_id].get("callback_method")
                    or trigger_by_id[trigger_id].get("sender")
                    or trigger_id
                )
                for trigger_id in action["trigger_ids"]
            }
        )
        if len(variants) <= 1:
            continue
        action["typed_inputs"].append(
            {
                "name": "trigger_variant",
                "kind": "source_trigger_variant",
                "type": "enum",
                "enum_values": variants,
            }
        )
    anchor_membership = {
        anchor_id: sorted(set(action_ids))
        for anchor_id, action_ids in anchor_membership.items()
    }
    return {
        "schema_version": "obs_canonical_action_registry_v1",
        "actions": actions,
        "action_count": len(actions),
        "persistent_denominator_count": sum(
            action["migration_eligible"] for action in actions
        ),
        "trigger_dispositions": trigger_dispositions,
        "anchor_membership": dict(anchor_membership),
        "exclusions": exclusions,
        "unresolved": unresolved,
        "controls": {
            "target_inputs": 0,
            "dynamic_results": 0,
            "case_specific_rules": 0,
            "coverage_results": 0,
        },
    }
