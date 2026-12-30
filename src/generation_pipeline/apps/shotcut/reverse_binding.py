from __future__ import annotations

from collections import defaultdict, deque
from pathlib import Path
from typing import Any

from generation_pipeline.apps.shotcut.source_model import extract_functions, function_calls, stable_id


def bind_shotcut_actions(
    source_root: str | Path,
    triggers: dict[str, Any],
    commits: dict[str, Any],
    *,
    max_hops: int = 3,
) -> dict[str, Any]:
    functions = extract_functions(source_root)
    by_method: dict[str, list[Any]] = defaultdict(list)
    calls_by_symbol: dict[str, list[dict[str, object]]] = {}
    for function in functions:
        by_method[function.method].append(function)
        calls_by_symbol[function.symbol] = function_calls(function)
    anchors_by_symbol: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for anchor in commits["records"]:
        anchors_by_symbol[anchor["function"]].append(anchor)
    records = []
    unresolved = []
    for trigger in triggers["records"]:
        kind = trigger["trigger_kind"]
        if kind == "dynamic_qaction_profile":
            handler_method = "onProfileTriggered"
        elif kind == "qt_ui_qaction":
            handler_method = f"on_{trigger['object_name']}_triggered"
        else:
            unresolved.append({"trigger_id": trigger["trigger_id"], "reason": "qml_requires_typed_controller_binding"})
            continue
        starts = by_method.get(handler_method, [])
        if trigger.get("handler_class"):
            starts = [function for function in starts if function.class_name == trigger["handler_class"]]
        if len(starts) != 1:
            unresolved.append(
                {
                    "trigger_id": trigger["trigger_id"],
                    "handler_method": handler_method,
                    "reason": "handler_definition_not_unique",
                    "definition_count": len(starts),
                }
            )
            continue
        queue = deque([(starts[0], 0, [starts[0].symbol])])
        visited: set[str] = set()
        found = []
        while queue:
            function, hops, chain = queue.popleft()
            if function.symbol in visited:
                continue
            visited.add(function.symbol)
            for anchor in anchors_by_symbol.get(function.symbol, []):
                if anchor["control_role"] == "primary_mutation":
                    found.append({"hop_count": hops, "call_chain": chain, "anchor": anchor})
            if hops >= max_hops:
                continue
            for call in calls_by_symbol.get(function.symbol, []):
                definitions = by_method.get(str(call["method"]), [])
                if str(call["token"]) == str(call["method"]) and function.class_name:
                    same_class = [
                        definition
                        for definition in definitions
                        if definition.class_name == function.class_name
                    ]
                    if same_class:
                        definitions = same_class
                if len(definitions) == 1:
                    queue.append((definitions[0], hops + 1, chain + [definitions[0].symbol]))
        if not found:
            unresolved.append(
                {
                    "trigger_id": trigger["trigger_id"],
                    "handler_method": handler_method,
                    "reason": "no_primary_commit_within_hop_budget",
                }
            )
            continue
        min_hops = min(record["hop_count"] for record in found)
        selected = [record for record in found if record["hop_count"] == min_hops]
        records.append(
            {
                "binding_id": stable_id("shotcut.binding", trigger["trigger_id"], handler_method),
                "trigger_id": trigger["trigger_id"],
                "handler_method": handler_method,
                "handler_definition": starts[0].public(),
                "hop_count": min_hops,
                "commit_evidence": [record["anchor"] for record in selected],
                "call_chains": [record["call_chain"] for record in selected],
                "bounded_commit_candidates": sorted(
                    found,
                    key=lambda record: (record["hop_count"], record["anchor"]["path"], record["anchor"]["line"]),
                ),
            }
        )
    return {
        "schema_version": "shotcut_reverse_bindings_v1",
        "max_hops": max_hops,
        "binding_count": len(records),
        "bound_trigger_count": len({record["trigger_id"] for record in records}),
        "hop_histogram": {
            str(hop): sum(record["hop_count"] == hop for record in records)
            for hop in range(max_hops + 1)
        },
        "records": records,
        "unresolved": unresolved,
        "controls": {"target_inputs": 0, "case_specific_rules": 0},
    }
