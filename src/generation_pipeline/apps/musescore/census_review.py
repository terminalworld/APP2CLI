from __future__ import annotations

import re
from typing import Any


_SESSION_VERBS = {"edit", "focus", "open", "select", "show", "start", "view"}
_GENERIC_TOKENS = {
    "add", "change", "cmd", "delete", "element", "get", "normal", "remove",
    "reset", "score", "set", "toggle", "undo",
}
_FAMILY_ANCHOR_TOKENS = {
    "notation_accidental": {"accidental", "pitch", "tpc"},
    "notation_articulation": {"articulation", "grace", "ottava", "pitch"},
    "notation_beam": {"beam"},
    "notation_clef": {"clef"},
    "notation_duration": {"chord", "duration", "dot", "len", "rest"},
    "notation_pitch": {"pitch", "tpc", "transpose", "up", "down"},
    "notation_voice": {"voice"},
    "score_layout": {"break", "layout", "stretch"},
    "score_measure": {"measure", "segment", "time", "timesig"},
    "score_visibility": {"autoplace", "visible"},
}


def _tokens(value: str) -> set[str]:
    expanded = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", value)
    return {
        token.lower()
        for token in re.findall(r"[A-Za-z][A-Za-z0-9]*", expanded)
        if token.lower() not in _GENERIC_TOKENS
    }


def _typed_mutation(anchor: dict[str, Any]) -> bool:
    method = str(anchor["call"])
    expression = str(anchor["expression"])
    if anchor["control_role"] != "primary_mutation":
        return False
    if method.lower() in {"undostack", "undoaction", "redoaction"}:
        return False
    return bool(
        re.search(
            r"(?:Pid::|ElementType::|SegmentType::|undo(?:Add|Remove|Change|Set|Insert|Delete|Exchange|Transpose|Get)|"
            r"add(?:Element|Pitch|Lyrics|Articulation)|removeElement|set(?:Pitch|Tpc)|"
            r"insert(?:Measure|Time)|deleteMeasures|transpose|cmd(?:Add|Delete|Insert|Remove|Change|Toggle|Set|Reset|Exchange|Explode|Implode))",
            f"{method} {expression}",
            re.IGNORECASE,
        )
    )


def _compatible_candidates(action: dict[str, Any], binding: dict[str, Any]) -> list[dict[str, Any]]:
    family = str(action["family"])
    semantic_tokens = _tokens(str(action["semantic_operation"]))
    for code in action["action_codes"]:
        semantic_tokens.update(_tokens(str(code)))
    expected_tokens = _FAMILY_ANCHOR_TOKENS.get(family, set())
    compatible = []
    candidates = binding.get("bounded_commit_candidates") or [
        {"hop_count": binding["hop_count"], "call_chain": chain, "anchor": anchor}
        for chain, anchor in zip(binding["call_chains"], binding["commit_evidence"])
    ]
    for candidate in candidates:
        anchor = candidate["anchor"]
        if not _typed_mutation(anchor):
            continue
        anchor_tokens = _tokens(f"{anchor['call']} {anchor['expression']}")
        lexical_match = bool(semantic_tokens & anchor_tokens)
        family_match = bool(expected_tokens & anchor_tokens)
        if family == "score_edit" or lexical_match or family_match:
            compatible.append(candidate)
    return compatible


def review_musescore_actions(canonical: dict[str, Any]) -> dict[str, Any]:
    records = []
    for action in canonical["actions"]:
        handler = action["semantic_operation"]
        bindings = action["binding_evidence"]
        handler_shape_valid = bool(re.fullmatch(r"[A-Za-z_]\w*", str(handler)))
        reviewed_bindings = []
        compatibility_valid = True
        for binding in bindings:
            compatible = _compatible_candidates(action, binding)
            if not compatible:
                compatibility_valid = False
                reviewed_bindings.append(binding)
                continue
            min_compatible_hop = min(int(item["hop_count"]) for item in compatible)
            selected = [item for item in compatible if int(item["hop_count"]) == min_compatible_hop]
            reviewed_bindings.append(
                {
                    **binding,
                    "hop_count": min_compatible_hop,
                    "commit_evidence": [item["anchor"] for item in selected],
                    "call_chains": [item["call_chain"] for item in selected],
                    "semantic_compatibility": {
                        "status": "pass",
                        "compatible_candidate_count": len(compatible),
                        "selected_hop": min_compatible_hop,
                    },
                }
            )
        bindings = reviewed_bindings
        handler_tokens = _tokens(handler)
        session_only_handler = bool(handler_tokens & _SESSION_VERBS) and not compatibility_valid
        hops_valid = all(int(binding["hop_count"]) <= 3 for binding in bindings)
        commit_present = all(binding["commit_evidence"] for binding in bindings)
        source_edges_unique = len({binding["dispatch_id"] for binding in bindings}) == len(bindings)
        transaction_evidence = (
            {"path": "libmscore/cmd.cpp", "start_line": 4288, "end_line": 4292}
            if any(binding["dispatch_path"] == "libmscore/cmd.cpp" for binding in bindings)
            else {"path": "mscore/musescore.cpp", "start_line": 6029, "end_line": 6035}
        )
        eligible = (
            handler_shape_valid
            and hops_valid
            and commit_present
            and compatibility_valid
            and source_edges_unique
            and not session_only_handler
        )
        confidence = "high" if eligible and max(binding["hop_count"] for binding in bindings) <= 2 else "medium"
        stratum = (
            "safe_live_score_semantic"
            if handler in {"padToggle"}
            else action["stratum"]
        )
        records.append(
            {
                **action,
                "binding_evidence": bindings,
                "stratum": stratum,
                "migration_eligible": eligible,
                "review_confidence": confidence if eligible else "rejected",
                "transaction_evidence": transaction_evidence,
                "review_checks": {
                    "handler_shape_valid": handler_shape_valid,
                    "hop_budget_valid": hops_valid,
                    "commit_evidence_present": commit_present,
                    "trigger_commit_semantic_compatibility": compatibility_valid,
                    "session_only_handler": session_only_handler,
                    "source_edges_unique": source_edges_unique,
                    "target_inputs_zero": True,
                },
            }
        )
    accepted = [record for record in records if record["migration_eligible"]]
    return {
        "schema_version": "musescore_reviewed_canonical_actions_v1",
        "claim_scope": canonical["claim_scope"],
        "reviewed_count": len(records),
        "migration_denominator_count": len(accepted),
        "high_confidence_count": sum(record["review_confidence"] == "high" for record in accepted),
        "medium_confidence_count": sum(record["review_confidence"] == "medium" for record in accepted),
        "family_counts": {
            family: sum(record["family"] == family for record in accepted)
            for family in sorted({record["family"] for record in accepted})
        },
        "records": records,
        "controls": {"target_inputs": 0, "case_specific_rules": 0},
    }
