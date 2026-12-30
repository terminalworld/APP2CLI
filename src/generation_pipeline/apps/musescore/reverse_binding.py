from __future__ import annotations

from collections import defaultdict, deque
from pathlib import Path
from typing import Any

from generation_pipeline.apps.musescore.source_model import extract_functions, function_calls, stable_id


_SUPPORT_METHODS = {
    "isValid", "isNull", "isEmpty", "size", "count", "state", "editMode",
    "fotoMode", "changeState", "setVisible", "setChecked", "setFocus", "update",
    "startCmd", "endCmd", "qDebug", "tr", "reportProgress",
}


def _primary_calls(dispatch: dict[str, Any]) -> list[dict[str, Any]]:
    result = []
    for call in dispatch["calls"]:
        method = str(call["method"])
        token = str(call["token"])
        if method in _SUPPORT_METHODS or token.startswith(("QObject::", "q", "std::")):
            continue
        if token.startswith(("cv->", "cs->")):
            result.append(call)
    unique = {}
    for call in result:
        unique[(call["method"], call["expression"])] = call
    return list(unique.values())


def bind_musescore_actions(
    source_root: str | Path,
    dispatch_inventory: dict[str, Any],
    commit_inventory: dict[str, Any],
    *,
    max_hops: int = 3,
) -> dict[str, Any]:
    functions = extract_functions(source_root)
    by_method = defaultdict(list)
    calls_by_symbol = {}
    for function in functions:
        by_method[function.method].append(function)
        calls_by_symbol[function.symbol] = function_calls(function)
    anchors_by_symbol = defaultdict(list)
    for anchor in commit_inventory["records"]:
        anchors_by_symbol[anchor["function"]].append(anchor)
    records = []
    unresolved = []
    for dispatch in dispatch_inventory["records"]:
        primaries = _primary_calls(dispatch)
        if not primaries:
            unresolved.append(
                {
                    "action_codes": dispatch["action_codes"],
                    "dispatch_id": dispatch["dispatch_id"],
                    "reason": "no_semantic_handler_call",
                }
            )
            continue
        for primary in primaries:
            handler_method = str(primary["method"])
            starts = by_method.get(handler_method, [])
            if len(starts) != 1:
                unresolved.append(
                    {
                        "action_codes": dispatch["action_codes"],
                        "dispatch_id": dispatch["dispatch_id"],
                        "handler_method": handler_method,
                        "reason": "handler_definition_not_unique",
                        "definition_count": len(starts),
                    }
                )
                continue
            queue = deque([(starts[0], 0, [starts[0].symbol])])
            visited = set()
            found = []
            while queue:
                function, hops, chain = queue.popleft()
                if function.symbol in visited:
                    continue
                visited.add(function.symbol)
                for anchor in anchors_by_symbol.get(function.symbol, []):
                    found.append({"hops": hops, "chain": chain, "anchor": anchor})
                if hops >= max_hops:
                    continue
                for call in calls_by_symbol.get(function.symbol, []):
                    definitions = by_method.get(str(call["method"]), [])
                    if len(definitions) == 1:
                        queue.append((definitions[0], hops + 1, chain + [definitions[0].symbol]))
            primary_found = [item for item in found if item["anchor"]["control_role"] == "primary_mutation"]
            if not primary_found:
                unresolved.append(
                    {
                        "action_codes": dispatch["action_codes"],
                        "dispatch_id": dispatch["dispatch_id"],
                        "handler_method": handler_method,
                        "reason": "no_primary_commit_within_hop_budget",
                    }
                )
                continue
            min_hops = min(item["hops"] for item in primary_found)
            selected = [item for item in primary_found if item["hops"] == min_hops]
            records.append(
                {
                    "binding_id": stable_id(
                        "musescore.binding",
                        dispatch["dispatch_id"],
                        handler_method,
                        primary["expression"],
                    ),
                    "action_codes": dispatch["action_codes"],
                    "dispatch_id": dispatch["dispatch_id"],
                    "dispatch_path": dispatch["path"],
                    "dispatch_start_line": dispatch["start_line"],
                    "handler_method": handler_method,
                    "handler_expression": primary["expression"],
                    "handler_definition": starts[0].public(),
                    "hop_count": min_hops,
                    "commit_evidence": [item["anchor"] for item in selected],
                    "call_chains": [item["chain"] for item in selected],
                    "bounded_commit_candidates": [
                        {
                            "hop_count": item["hops"],
                            "call_chain": item["chain"],
                            "anchor": item["anchor"],
                        }
                        for item in sorted(
                            primary_found,
                            key=lambda candidate: (
                                candidate["hops"],
                                candidate["anchor"]["path"],
                                candidate["anchor"]["line"],
                                candidate["anchor"]["anchor_id"],
                            ),
                        )
                    ],
                }
            )
    return {
        "schema_version": "musescore_reverse_bindings_v1",
        "max_hops": max_hops,
        "binding_count": len(records),
        "bound_action_code_count": len({code for record in records for code in record["action_codes"]}),
        "hop_histogram": {
            str(hop): sum(record["hop_count"] == hop for record in records)
            for hop in range(max_hops + 1)
        },
        "records": records,
        "unresolved": unresolved,
        "controls": {"target_inputs": 0, "case_specific_rules": 0},
    }
