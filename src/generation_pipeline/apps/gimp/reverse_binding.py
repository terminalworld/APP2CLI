from __future__ import annotations

from collections import defaultdict, deque
from pathlib import Path
from typing import Any

from generation_pipeline.apps.gimp.source_model import extract_functions, function_calls, stable_id


def bind_gimp_actions(
    source_root: str | Path,
    triggers: dict[str, Any],
    commits: dict[str, Any],
    *,
    max_hops: int = 3,
) -> dict[str, Any]:
    functions = extract_functions(source_root)
    by_symbol: dict[str, list[Any]] = defaultdict(list)
    calls_by_symbol = {}
    for function in functions:
        by_symbol[function.symbol].append(function)
        calls_by_symbol[(function.path, function.start_line, function.symbol)] = function_calls(function)
    anchors_by_function: dict[tuple[str, int, str], list[dict[str, Any]]] = defaultdict(list)
    for anchor in commits["records"]:
        anchors_by_function[(anchor["path"], anchor["function_start_line"], anchor["function"])].append(anchor)
    records = []
    unresolved = []
    for trigger in triggers["records"]:
        callback = trigger.get("callback")
        starts = by_symbol.get(str(callback), []) if callback else []
        if len(starts) != 1:
            unresolved.append(
                {
                    "trigger_id": trigger["trigger_id"],
                    "callback": callback,
                    "reason": "callback_definition_not_unique",
                    "definition_count": len(starts),
                }
            )
            continue
        queue = deque([(starts[0], 0, [starts[0].symbol])])
        visited = set()
        found = []
        while queue:
            function, hops, chain = queue.popleft()
            key = (function.path, function.start_line, function.symbol)
            if key in visited:
                continue
            visited.add(key)
            for anchor in anchors_by_function.get(key, []):
                if anchor["control_role"] == "primary_mutation":
                    found.append({"hop_count": hops, "call_chain": chain, "anchor": anchor})
            if hops >= max_hops:
                continue
            for call in calls_by_symbol.get(key, []):
                definitions = by_symbol.get(str(call["token"]), [])
                if len(definitions) == 1:
                    queue.append((definitions[0], hops + 1, chain + [definitions[0].symbol]))
        if not found:
            unresolved.append(
                {"trigger_id": trigger["trigger_id"], "callback": callback, "reason": "no_primary_commit_within_hop_budget"}
            )
            continue
        min_hops = min(record["hop_count"] for record in found)
        selected = [record for record in found if record["hop_count"] == min_hops]
        records.append(
            {
                "binding_id": stable_id("gimp.binding", trigger["trigger_id"], callback),
                "trigger_id": trigger["trigger_id"],
                "callback": callback,
                "handler_definition": starts[0].public(),
                "hop_count": min_hops,
                "commit_evidence": [record["anchor"] for record in selected],
                "call_chains": [record["call_chain"] for record in selected],
                "bounded_commit_candidates": sorted(found, key=lambda record: (record["hop_count"], record["anchor"]["path"], record["anchor"]["line"])),
            }
        )
    return {
        "schema_version": "gimp_reverse_bindings_v1",
        "max_hops": max_hops,
        "binding_count": len(records),
        "bound_trigger_count": len({record["trigger_id"] for record in records}),
        "hop_histogram": {str(hop): sum(record["hop_count"] == hop for record in records) for hop in range(max_hops + 1)},
        "records": records,
        "unresolved": unresolved,
        "controls": {"target_inputs": 0, "case_specific_rules": 0},
    }
