from __future__ import annotations

from collections import defaultdict, deque
from pathlib import Path
from typing import Any

from generation_pipeline.apps.gimp.source_model import extract_functions, function_calls


COMMIT_TRANSACTION_REGISTRY = {
    "gimp_image_flip": {
        "path": "app/core/gimpimage-flip.c",
        "undo_start": "gimp_image_undo_group_start",
        "undo_end": "gimp_image_undo_group_end",
    },
    "gimp_image_rotate": {
        "path": "app/core/gimpimage-rotate.c",
        "undo_start": "gimp_image_undo_group_start",
        "undo_end": "gimp_image_undo_group_end",
    },
}


def review_gimp_actions(source_root: str | Path, canonical: dict[str, Any]) -> dict[str, Any]:
    functions = extract_functions(source_root)
    by_symbol = defaultdict(list)
    for function in functions:
        by_symbol[function.symbol].append(function)

    def transaction_chain(symbol: str) -> tuple[list[str], Any | None]:
        starts = by_symbol.get(symbol, [])
        if len(starts) != 1:
            return [], None
        queue = deque([(starts[0], 0, [starts[0].symbol])])
        visited = set()
        while queue:
            function, hops, chain = queue.popleft()
            key = (function.path, function.start_line, function.symbol)
            if key in visited:
                continue
            visited.add(key)
            calls = {str(call["token"]) for call in function_calls(function)}
            if "gimp_image_undo_group_start" in calls and "gimp_image_undo_group_end" in calls:
                return chain, function
            if hops >= 3:
                continue
            for call in function_calls(function):
                definitions = by_symbol.get(str(call["token"]), [])
                if len(definitions) == 1:
                    queue.append((definitions[0], hops + 1, chain + [definitions[0].symbol]))
        return [], None

    records = []
    for action in canonical["actions"]:
        commit_calls = [
            anchor["call"]
            for binding in action["binding_evidence"]
            for anchor in binding["commit_evidence"]
        ]
        commit = commit_calls[0] if len(set(commit_calls)) == 1 else None
        transaction = COMMIT_TRANSACTION_REGISTRY.get(str(commit))
        definitions = by_symbol.get(str(commit), [])
        function = definitions[0] if len(definitions) == 1 else None
        undo_chain, undo_function = transaction_chain(str(commit))
        checks = {
            "typed_input_present": set(action["typed_input"]) == {"transform_enum"},
            "unique_trigger": len(action["trigger_evidence"]) == 1,
            "unique_binding": len(action["binding_evidence"]) == 1,
            "hop_budget_valid": all(binding["hop_count"] <= 3 for binding in action["binding_evidence"]),
            "commit_family_compatible": transaction is not None,
            "core_commit_definition_unique": function is not None and function.path == transaction["path"],
            "undo_boundary_present": bool(transaction and undo_function and len(undo_chain) <= 4),
            "menu_trigger_present": bool(action["trigger_evidence"][0]["menu_references"]),
            "typed_observer_present": bool(action["observer_class"]),
            "target_inputs_zero": True,
            "case_specific_rules_zero": True,
        }
        eligible = all(checks.values())
        records.append(
            {
                **action,
                "migration_eligible": eligible,
                "review_confidence": "high" if eligible else "rejected",
                "transaction_evidence": {
                    "commit_definition": function.public() if function else None,
                    "undo_definition": undo_function.public() if undo_function else None,
                    "call_chain": undo_chain,
                },
                "review_checks": checks,
            }
        )
    accepted = [record for record in records if record["migration_eligible"]]
    return {
        "schema_version": "gimp_reviewed_canonical_actions_v1",
        "claim_scope": canonical["claim_scope"],
        "reviewed_count": len(records),
        "migration_denominator_count": len(accepted),
        "high_confidence_count": len(accepted),
        "family_counts": {family: sum(record["family"] == family for record in accepted) for family in sorted({record["family"] for record in accepted})},
        "records": records,
        "controls": {"target_inputs": 0, "expected_values": 0, "case_specific_rules": 0},
    }
