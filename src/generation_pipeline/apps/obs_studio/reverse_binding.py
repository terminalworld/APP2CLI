from __future__ import annotations

from collections import defaultdict, deque
from pathlib import Path
from typing import Any

from generation_pipeline.apps.obs_studio.source_model import extract_functions, function_calls, stable_id


def _resolve_function(
    *,
    token: str,
    method: str,
    by_symbol: dict[str, Any],
    by_method: dict[str, list[Any]],
    caller: Any | None = None,
) -> Any | None:
    normalized = token.replace("->", "::").replace(".", "::")
    exact = by_symbol.get(normalized)
    if exact is not None:
        return exact
    if caller is not None and caller.class_name:
        same_class = by_symbol.get(f"{caller.class_name}::{method}")
        if same_class is not None:
            return same_class
    candidates = by_method.get(method, [])
    return candidates[0] if len(candidates) == 1 else None


def bind_obs_triggers_to_commits(
    source_root: str | Path,
    trigger_inventory: dict[str, Any],
    anchor_inventory: dict[str, Any],
    *,
    max_hops: int = 3,
) -> dict[str, Any]:
    functions, _ = extract_functions(source_root)
    by_symbol = {function.symbol: function for function in functions}
    by_method: dict[str, list[Any]] = defaultdict(list)
    for function in functions:
        by_method[function.method].append(function)

    callers_by_callee: dict[str, list[dict[str, Any]]] = defaultdict(list)
    resolved_edge_count = 0
    unresolved_call_count = 0
    for caller in functions:
        for call in function_calls(caller):
            if call.get("callable_reference") or call.get("inside_lambda"):
                continue
            callee = _resolve_function(
                token=str(call["token"]),
                method=str(call["method"]),
                by_symbol=by_symbol,
                by_method=by_method,
                caller=caller,
            )
            if callee is None:
                unresolved_call_count += 1
                continue
            resolved_edge_count += 1
            callers_by_callee[callee.symbol].append(
                {
                    "caller": caller.symbol,
                    "callee": callee.symbol,
                    "path": caller.path,
                    "line": call["line"],
                    "expression": call["expression"],
                }
            )

    triggers_by_callback: dict[str, list[dict[str, Any]]] = defaultdict(list)
    inline_triggers_by_path: dict[str, list[dict[str, Any]]] = defaultdict(list)
    unresolved_triggers = []
    for trigger in trigger_inventory["records"]:
        callback = trigger.get("callback_symbol")
        method = trigger.get("callback_method")
        resolved_functions = []
        if callback:
            function = by_symbol.get(str(callback))
            if function is not None:
                resolved_functions.append(function)
        if not resolved_functions and method:
            candidates = by_method.get(str(method), [])
            if len(candidates) == 1:
                resolved_functions.append(candidates[0])
        for candidate in trigger.get("callback_candidates", []):
            function = _resolve_function(
                token=str(candidate["token"]),
                method=str(candidate["method"]),
                by_symbol=by_symbol,
                by_method=by_method,
            )
            if function is not None and function not in resolved_functions:
                resolved_functions.append(function)
        if trigger.get("line") is not None and trigger.get("end_line") is not None:
            inline_triggers_by_path[str(trigger["path"])].append(trigger)
        if not resolved_functions:
            unresolved_triggers.append(
                {
                    "trigger_id": trigger["trigger_id"],
                    "reason": "callback_unresolved_or_absent",
                    "path": trigger["path"],
                    "line": trigger.get("line"),
                }
            )
            continue
        for function in resolved_functions:
            triggers_by_callback[function.symbol].append(trigger)

    bindings = []
    unresolved_anchors = []
    ambiguous_binding_count = 0
    for anchor in anchor_inventory["records"]:
        anchor_function = str(anchor["function"])
        if anchor_function not in by_symbol:
            unresolved_anchors.append(
                {"anchor_id": anchor["anchor_id"], "reason": "anchor_function_missing"}
            )
            continue
        queue = deque([(anchor_function, 0, [anchor_function], [])])
        best_paths: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        for trigger in inline_triggers_by_path.get(str(anchor["path"]), []):
            if int(trigger["line"]) <= int(anchor["line"]) <= int(trigger["end_line"]):
                best_paths[(trigger["trigger_id"], anchor["anchor_id"])].append(
                    {
                        "trigger": trigger,
                        "hop_count": 0,
                        "function_path": [anchor_function],
                        "edges": [],
                    }
                )
        seen_depth: dict[str, int] = {anchor_function: 0}
        while queue:
            current, depth, function_path, edge_path = queue.popleft()
            for trigger in triggers_by_callback.get(current, []):
                best_paths[(trigger["trigger_id"], anchor["anchor_id"])].append(
                    {
                        "trigger": trigger,
                        "hop_count": depth,
                        "function_path": list(reversed(function_path)),
                        "edges": list(reversed(edge_path)),
                    }
                )
            if depth >= max_hops:
                continue
            for edge in callers_by_callee.get(current, []):
                caller = str(edge["caller"])
                if caller in function_path:
                    continue
                next_depth = depth + 1
                prior = seen_depth.get(caller)
                if prior is not None and prior < next_depth:
                    continue
                seen_depth[caller] = next_depth
                queue.append(
                    (
                        caller,
                        next_depth,
                        function_path + [caller],
                        edge_path + [edge],
                    )
                )
        accepted_for_anchor = 0
        for (trigger_id, anchor_id), candidates in sorted(best_paths.items()):
            minimum = min(candidate["hop_count"] for candidate in candidates)
            shortest = [candidate for candidate in candidates if candidate["hop_count"] == minimum]
            unique_paths = {
                tuple(candidate["function_path"]): candidate for candidate in shortest
            }
            if len(unique_paths) != 1:
                ambiguous_binding_count += 1
                continue
            candidate = next(iter(unique_paths.values()))
            trigger = candidate["trigger"]
            bindings.append(
                {
                    "binding_id": stable_id("obs_binding", trigger_id, anchor_id),
                    "trigger_id": trigger_id,
                    "anchor_id": anchor_id,
                    "hop_count": candidate["hop_count"],
                    "confidence": "high" if candidate["hop_count"] <= 1 else "medium",
                    "public_label": trigger.get("public_label"),
                    "trigger_kind": trigger["kind"],
                    "trigger_path": trigger["path"],
                    "trigger_line": trigger.get("line"),
                    "callback_symbol": candidate["function_path"][0],
                    "commit_function": anchor_function,
                    "function_path": candidate["function_path"],
                    "edges": candidate["edges"],
                    "source_edge_unique": True,
                }
            )
            accepted_for_anchor += 1
        if accepted_for_anchor == 0:
            unresolved_anchors.append(
                {
                    "anchor_id": anchor["anchor_id"],
                    "function": anchor_function,
                    "path": anchor["path"],
                    "line": anchor["line"],
                    "reason": f"no_unique_trigger_within_{max_hops}_hops",
                }
            )

    bindings.sort(key=lambda item: (item["anchor_id"], item["trigger_id"]))
    return {
        "schema_version": "obs_reverse_binding_v1",
        "max_hops": max_hops,
        "function_count": len(functions),
        "resolved_call_edge_count": resolved_edge_count,
        "unresolved_call_count": unresolved_call_count,
        "binding_count": len(bindings),
        "bound_anchor_count": len({item["anchor_id"] for item in bindings}),
        "bound_trigger_count": len({item["trigger_id"] for item in bindings}),
        "ambiguous_binding_count": ambiguous_binding_count,
        "bindings": bindings,
        "unresolved_anchors": unresolved_anchors,
        "unresolved_triggers": unresolved_triggers,
        "controls": {
            "target_inputs": 0,
            "dynamic_results": 0,
            "case_specific_rules": 0,
        },
    }
