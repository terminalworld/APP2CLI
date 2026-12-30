from __future__ import annotations

from collections import defaultdict
import re
from typing import Any

from generation_pipeline.apps.musescore.source_model import stable_id


_EXCLUDED_PREFIXES = (
    "help", "file-", "print", "play", "rewind", "seek", "loop", "repeat",
    "view", "toggle-palette", "palette-search", "zoom", "fotomode", "show-",
    "online", "synth", "midi", "audio", "debug", "fullscreen",
)


def _normalized_expression(expression: str) -> str:
    value = re.sub(r"(?<![A-Za-z_])-?\d+(?:\.\d+)?", "<value>", expression)
    value = re.sub(r"\s+", "", value)
    return value


def _family(action_code: str, handler: str) -> str:
    text = f"{action_code} {handler}".lower()
    if "pitch" in text or handler == "cmdAddPitch":
        return "notation_pitch"
    if "duration" in text or "padtoggle" in text:
        return "notation_duration"
    if "artic" in text or "grace" in text or "ottava" in text:
        return "notation_articulation"
    if "accidental" in text or action_code in {"sharp", "flat", "nat", "sharp2", "flat2"}:
        return "notation_accidental"
    if "beam" in text:
        return "notation_beam"
    if "clef" in text:
        return "notation_clef"
    if "voice" in text:
        return "notation_voice"
    if "measure" in text or "time" in text:
        return "score_measure"
    if "layout" in text or "break" in text or "stretch" in text:
        return "score_layout"
    if "visible" in text or "autoplace" in text:
        return "score_visibility"
    return "score_edit"


def canonicalize_musescore_actions(
    trigger_inventory: dict[str, Any],
    binding_inventory: dict[str, Any],
) -> dict[str, Any]:
    triggers = {record["action_code"]: record for record in trigger_inventory["records"]}
    bindings_by_code = defaultdict(list)
    for binding in binding_inventory["records"]:
        for action_code in binding["action_codes"]:
            bindings_by_code[action_code].append(binding)
    high_confidence = []
    ambiguous = []
    for action_code, bindings in bindings_by_code.items():
        if action_code not in triggers:
            continue
        unique = {binding["binding_id"]: binding for binding in bindings}
        if len(unique) != 1:
            ambiguous.append(
                {
                    "action_code": action_code,
                    "reason": "multiple_semantic_bindings",
                    "binding_ids": sorted(unique),
                }
            )
            continue
        binding = next(iter(unique.values()))
        if action_code.lower().startswith(_EXCLUDED_PREFIXES):
            continue
        family = _family(action_code, binding["handler_method"])
        signature = (
            family,
            binding["handler_method"],
            _normalized_expression(binding["handler_expression"]),
        )
        high_confidence.append((signature, action_code, binding))
    grouped = defaultdict(list)
    for signature, action_code, binding in high_confidence:
        grouped[signature].append((action_code, binding))
    actions = []
    accepted_codes = set()
    for signature, members in grouped.items():
        family, handler_method, normalized = signature
        members.sort(key=lambda item: triggers[item[0]]["source_order"])
        action_codes = [item[0] for item in members]
        accepted_codes.update(action_codes)
        bindings = {item[1]["binding_id"]: item[1] for item in members}
        action_id = stable_id("musescore.action", family, handler_method, normalized)
        actions.append(
            {
                "action_id": action_id,
                "family": family,
                "semantic_operation": handler_method,
                "normalized_signature": normalized,
                "action_codes": action_codes,
                "input_variants": [item[1]["handler_expression"] for item in members],
                "trigger_evidence": [triggers[code] for code in action_codes],
                "binding_evidence": list(bindings.values()),
                "observer_class": "score_model_structural_projection",
                "stratum": "score_persistent",
                "migration_eligible": True,
                "source_order": min(triggers[code]["source_order"] for code in action_codes),
            }
        )
    actions.sort(key=lambda item: (item["source_order"], item["action_id"]))
    ambiguous_codes = {record["action_code"] for record in ambiguous}
    dispositions = []
    for action_code, trigger in triggers.items():
        if action_code in accepted_codes:
            disposition = "canonical_action"
            reason = None
        elif action_code in ambiguous_codes:
            disposition = "unresolved"
            reason = "multiple_semantic_bindings"
        elif action_code.lower().startswith(_EXCLUDED_PREFIXES):
            disposition = "explicit_exclusion"
            reason = "network_device_file_transport_or_ui_session"
        elif action_code in bindings_by_code:
            disposition = "explicit_exclusion"
            reason = "bound_but_not_primary_safe_persistent"
        else:
            disposition = "unresolved"
            reason = "no_high_confidence_dispatch_commit_binding"
        dispositions.append(
            {
                "trigger_id": trigger["trigger_id"],
                "action_code": action_code,
                "disposition": disposition,
                "reason": reason,
            }
        )
    return {
        "schema_version": "musescore_canonical_actions_v1",
        "claim_scope": "bounded_high_confidence_source_census",
        "canonical_action_count": len(actions),
        "migration_denominator_count": len(actions),
        "family_counts": {
            family: sum(action["family"] == family for action in actions)
            for family in sorted({action["family"] for action in actions})
        },
        "actions": actions,
        "trigger_dispositions": dispositions,
        "ambiguous": ambiguous,
        "controls": {"target_inputs": 0, "case_specific_rules": 0},
    }
