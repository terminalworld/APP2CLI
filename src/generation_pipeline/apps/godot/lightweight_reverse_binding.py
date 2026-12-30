from __future__ import annotations

from collections import defaultdict, deque
from pathlib import Path
import re
from typing import Any, Iterable

from generation_pipeline.apps.godot.source_model import (
    SourceFunction,
    control_scopes,
    extract_functions,
    function_calls,
    line_number,
)
from generation_pipeline.apps.godot.semantic_compatibility import evaluate_trigger_commit_compatibility


_STOPWORDS = {
    "a", "all", "and", "as", "current", "editor", "for", "from", "in",
    "of", "on", "selected", "the", "to", "with",
}
_VIEW_WORDS = {"collapse", "expand", "focus", "pan", "preview", "view", "zoom"}
_NAVIGATION_WORDS = {"browse", "documentation", "help", "open", "reveal", "show", "switch"}
_SETUP_WORDS = {"copy", "clipboard", "select", "selection"}
_CONNECT_RE = re.compile(
    r"(?P<object>[A-Za-z_]\w*(?:\s*->\s*[A-Za-z_]\w*\s*\(\s*\))*)\s*"
    r"->\s*connect\s*\(\s*(?P<signal>[^,\n]{1,120})\s*,\s*"
    r"(?:callable_mp|callable_mp_static)\s*\([^;]{0,180}?"
    r"&(?P<callback>[A-Za-z_]\w*(?:::[A-Za-z_]\w*)+)",
    re.DOTALL,
)
_OBJECT_CALL_RE = re.compile(
    r"(?P<object>[A-Za-z_]\w*)\s*->\s*(?P<method>[A-Za-z_]\w*)\s*\("
)
_ACTIVATION_PREFIXES = (
    "activate", "begin", "edit", "open", "popup", "request", "show", "start",
)
_NON_SEMANTIC_SIGNALS = {
    "about_to_popup", "canceled", "focus_entered", "focus_exited", "resized",
    "theme_changed", "visibility_changed",
}


def _tokens(value: str | None) -> set[str]:
    if not value:
        return set()
    return set(re.findall(r"[a-z0-9]+", value.lower().replace("_", " "))) - _STOPWORDS


def _similarity(left: set[str], right: set[str]) -> float:
    if not left or not right:
        return 0.0
    return len(left & right) / len(left | right)


def _signal_name(expression: str) -> str:
    quoted = re.search(r'"([^"\\]+)"', expression)
    if quoted:
        return quoted.group(1)
    wrapped = re.search(r"(?:SNAME|SceneStringName)\s*\(\s*([A-Za-z_]\w*)\s*\)", expression)
    return wrapped.group(1) if wrapped else expression.strip()


def _object_base(expression: str) -> str:
    return re.split(r"\s*->\s*", expression.strip(), maxsplit=1)[0]


def _event_continuation_edges(
    functions: list[SourceFunction],
) -> list[dict[str, Any]]:
    callbacks: dict[tuple[str, str], list[dict[str, str]]] = defaultdict(list)
    for function in functions:
        for match in _CONNECT_RE.finditer(function.body):
            callback = match.group("callback")
            callback_class = callback.rsplit("::", 1)[0]
            if callback_class != function.class_name:
                continue
            callbacks[(function.class_name, _object_base(match.group("object")))].append(
                {"signal": _signal_name(match.group("signal")), "callback": callback}
            )

    edges = []
    for caller in functions:
        for match in _OBJECT_CALL_RE.finditer(caller.body):
            method = match.group("method")
            if not method.startswith(_ACTIVATION_PREFIXES):
                continue
            key = (caller.class_name, match.group("object"))
            candidates = callbacks.get(key, [])
            if not candidates:
                continue
            semantic = [
                item for item in candidates if item["signal"] not in _NON_SEMANTIC_SIGNALS
            ]
            if not semantic:
                continue
            context_words = _tokens(f"{match.group('object')} {method}")
            scored = [
                (
                    _similarity(
                        context_words,
                        _tokens(f"{item['signal']} {item['callback'].rsplit('::', 1)[-1]}"),
                    ),
                    item,
                )
                for item in semantic
            ]
            scored.sort(key=lambda pair: (-pair[0], pair[1]["callback"], pair[1]["signal"]))
            selected = None
            if len(scored) == 1:
                selected = scored[0][1]
            elif scored[0][0] > 0 and scored[0][0] > scored[1][0]:
                selected = scored[0][1]
            if selected is None:
                continue
            absolute = caller.body_start_offset + match.start()
            edges.append(
                {
                    "caller": caller.symbol,
                    "caller_path": caller.path,
                    "callee": selected["callback"],
                    "callee_path": caller.path,
                    "call_line": line_number(caller.text, absolute),
                    "call_token": f"{match.group('object')}->{method}",
                    "caller_control_scopes": list(control_scopes(caller, absolute)),
                    "edge_kind": "signal_continuation",
                    "signal": selected["signal"],
                }
            )
    return edges


def _function_indexes(functions: Iterable[SourceFunction]) -> dict[str, Any]:
    by_symbol: dict[str, list[SourceFunction]] = defaultdict(list)
    by_method: dict[str, list[SourceFunction]] = defaultdict(list)
    by_class_method: dict[tuple[str, str], list[SourceFunction]] = defaultdict(list)
    by_path_method: dict[tuple[str, str], list[SourceFunction]] = defaultdict(list)
    for function in functions:
        by_symbol[function.symbol].append(function)
        by_method[function.method].append(function)
        by_class_method[(function.class_name, function.method)].append(function)
        by_path_method[(function.path, function.method)].append(function)
    return {
        "by_symbol": by_symbol,
        "by_method": by_method,
        "by_class_method": by_class_method,
        "by_path_method": by_path_method,
    }


def _resolve_indexed(
    caller: SourceFunction, call: dict[str, object], indexes: dict[str, Any]
) -> list[SourceFunction]:
    token = str(call["token"])
    method = str(call["method"])
    if "::" in token and "->" not in token and "." not in token:
        exact = indexes["by_symbol"].get(token, [])
        if exact:
            return exact
    same_class = indexes["by_class_method"].get((caller.class_name, method), [])
    if len(same_class) == 1:
        return same_class
    same_file = indexes["by_path_method"].get((caller.path, method), [])
    if len(same_file) == 1:
        return same_file
    global_matches = indexes["by_method"].get(method, [])
    return global_matches if len(global_matches) == 1 else []


def build_unique_call_graph(functions: list[SourceFunction]) -> dict[str, Any]:
    indexes = _function_indexes(functions)
    forward: dict[str, list[dict[str, Any]]] = defaultdict(list)
    ambiguous_calls = 0
    raw_calls = 0
    for caller in functions:
        for call in function_calls(caller):
            if call.get("callable_reference"):
                continue
            raw_calls += 1
            resolved = _resolve_indexed(caller, call, indexes)
            if len(resolved) != 1:
                ambiguous_calls += 1
                continue
            callee = resolved[0]
            edge = {
                "caller": caller.symbol,
                "caller_path": caller.path,
                "callee": callee.symbol,
                "callee_path": callee.path,
                "call_line": call["line"],
                "call_token": call["token"],
                "caller_control_scopes": call.get("control_scopes", []),
                "edge_kind": "direct_call",
            }
            if edge not in forward[caller.symbol]:
                forward[caller.symbol].append(edge)
    event_edges = _event_continuation_edges(functions)
    for edge in event_edges:
        if edge not in forward[edge["caller"]]:
            forward[edge["caller"]].append(edge)
    for edges in forward.values():
        edges.sort(key=lambda item: (item["callee"], item["callee_path"], item["call_line"]))
    return {
        "forward": dict(forward),
        "indexes": indexes,
        "counts": {
            "functions": len(functions),
            "raw_direct_calls": raw_calls,
            "unique_edges": sum(len(edges) for edges in forward.values()),
            "signal_continuation_edges": len(event_edges),
            "ambiguous_or_external_calls": ambiguous_calls,
        },
    }


def _paths_to_commits(
    endpoint: dict[str, Any],
    commits_by_function: dict[str, list[dict[str, Any]]],
    forward: dict[str, list[dict[str, Any]]],
    *,
    max_hops: int,
) -> list[dict[str, Any]]:
    start = str(endpoint["symbol"])
    endpoint_scope = endpoint.get("control_scope")
    state_token = str(endpoint_scope).split(":", 1)[-1] if endpoint_scope else None
    queue: deque[tuple[str, list[dict[str, Any]]]] = deque([(start, [])])
    best_depth: dict[str, int] = {start: 0}
    found: dict[str, dict[str, Any]] = {}
    while queue:
        symbol, path = queue.popleft()
        depth = len(path)
        for commit in commits_by_function.get(symbol, []):
            endpoint_scope = endpoint.get("control_scope") if depth == 0 else None
            commit_scopes = set(commit.get("control_scopes") or [])
            if not commit_scopes and commit.get("control_scope"):
                commit_scopes.add(commit["control_scope"])
            if endpoint_scope and commit_scopes and endpoint_scope not in commit_scopes:
                continue
            if depth == 0 and endpoint_scope is None and commit_scopes:
                continue
            condition_tokens = {
                scope.split(":", 1)[-1]
                for scope in commit_scopes
                if scope.startswith("condition:")
            }
            if state_token and condition_tokens and state_token not in condition_tokens:
                continue
            candidate = {
                "commit": commit,
                "hop_count": depth,
                "source_edges": path,
                "endpoint": endpoint,
            }
            existing = found.get(commit["commit_id"])
            if existing is None or depth < existing["hop_count"]:
                found[commit["commit_id"]] = candidate
        if depth >= max_hops:
            continue
        for edge in forward.get(symbol, []):
            endpoint_scope = endpoint.get("control_scope") if depth == 0 else None
            if endpoint_scope:
                edge_scopes = set(edge.get("caller_control_scopes") or [])
                if endpoint_scope not in edge_scopes:
                    continue
            edge_condition_tokens = {
                scope.split(":", 1)[-1]
                for scope in edge.get("caller_control_scopes", [])
                if scope.startswith("condition:")
            }
            if state_token and edge_condition_tokens and state_token not in edge_condition_tokens:
                continue
            callee = str(edge["callee"])
            next_depth = depth + 1
            if best_depth.get(callee, max_hops + 1) < next_depth:
                continue
            best_depth[callee] = next_depth
            queue.append((callee, path + [edge]))
    return sorted(
        found.values(),
        key=lambda item: (item["hop_count"], item["commit"]["commit_id"]),
    )


def _classify_unbound(trigger: dict[str, Any]) -> tuple[str, str]:
    words = _tokens(f"{trigger.get('action_id') or ''} {trigger.get('public_label') or ''}")
    if words & _VIEW_WORDS:
        return "excluded", "view_only"
    if words & _NAVIGATION_WORDS:
        return "excluded", "navigation_only"
    if words & _SETUP_WORDS:
        return "excluded", "setup_or_clipboard"
    if not trigger.get("runtime_candidates"):
        return "unresolved", "runtime_endpoint_unresolved"
    return "unresolved", "commit_unresolved_within_hop_budget"


def _label_core(label: str | None, *, toggle: bool) -> set[str]:
    words = _tokens(label)
    normalized = {word[:-1] if word.endswith("s") and len(word) > 3 else word for word in words}
    if toggle:
        normalized -= {"enable", "disable", "enabled", "disabled", "hide", "show"}
    return normalized


def _equivalent_variants(
    trigger: dict[str, Any], candidates: list[dict[str, Any]]
) -> bool:
    if len(candidates) < 2:
        return False
    commits = [item["commit"] for item in candidates]
    invariant = {
        (
            commit["function"],
            commit["kind"],
            commit["persistence_class"],
            commit["observer_class"],
        )
        for commit in commits
    }
    if len(invariant) != 1:
        return False
    trigger_words = _tokens(
        f"{trigger.get('action_id') or ''} {trigger.get('public_label') or ''}"
    )
    cores = [
        _label_core(commit.get("semantic_label"), toggle="toggle" in trigger_words)
        for commit in commits
    ]
    nonempty = [core for core in cores if core]
    if not nonempty:
        return True
    reference = nonempty[0]
    return all(_similarity(reference, core) >= 0.6 for core in nonempty[1:])


def _with_descendant_variants(
    trigger: dict[str, Any],
    selected: dict[str, Any],
    candidates: list[dict[str, Any]],
) -> dict[str, Any]:
    base = selected["commit"]
    base_core = _label_core(base.get("semantic_label"), toggle=False)
    if not base_core:
        return selected
    variants = [base]
    for candidate in candidates:
        commit = candidate["commit"]
        if commit["commit_id"] == base["commit_id"]:
            continue
        if candidate["hop_count"] > selected["hop_count"] + 1:
            continue
        if (
            commit["family"],
            commit["persistence_class"],
            commit["observer_class"],
        ) != (
            base["family"],
            base["persistence_class"],
            base["observer_class"],
        ):
            continue
        core = _label_core(commit.get("semantic_label"), toggle=False)
        if core and _similarity(base_core, core) >= 0.6:
            variants.append(commit)
    if len(variants) == 1:
        return selected
    result = dict(selected)
    result["commit_variants"] = sorted(
        {item["commit_id"]: item for item in variants}.values(),
        key=lambda item: item["commit_id"],
    )
    return result


def _choose_candidate(
    trigger: dict[str, Any], candidates: list[dict[str, Any]]
) -> tuple[dict[str, Any] | None, str | None]:
    if not candidates:
        return None, None
    minimum = min(item["hop_count"] for item in candidates)
    shortest = [item for item in candidates if item["hop_count"] == minimum]
    if len(shortest) == 1:
        return _with_descendant_variants(trigger, shortest[0], candidates), None
    if _equivalent_variants(trigger, shortest):
        selected = dict(
            sorted(shortest, key=lambda item: item["commit"]["commit_id"])[0]
        )
        selected["commit_variants"] = [item["commit"] for item in shortest]
        return selected, None

    trigger_words = _tokens(
        f"{trigger.get('action_id') or ''} {trigger.get('public_label') or ''}"
    )
    scored = []
    for item in shortest:
        commit = item["commit"]
        commit_semantics = " ".join(
            str(value or "")
            for value in (
                commit.get("semantic_label"),
                str(commit.get("function") or "").rsplit("::", 1)[-1],
                commit.get("kind"),
            )
        )
        score = _similarity(trigger_words, _tokens(commit_semantics))
        if trigger.get("anchor", {}).get("path") == commit["anchor"]["path"]:
            score += 0.5
        endpoint_scope = item["endpoint"].get("control_scope")
        commit_scopes = set(commit.get("control_scopes") or [])
        if not commit_scopes and commit.get("control_scope"):
            commit_scopes.add(commit["control_scope"])
        if endpoint_scope and endpoint_scope in commit_scopes:
            score += 1.0
        scored.append((score, item))
    scored.sort(key=lambda pair: (-pair[0], pair[1]["commit"]["commit_id"]))
    if scored[0][0] <= 0:
        return None, "multiple_equal_commit_candidates"
    if len(scored) > 1 and scored[0][0] - scored[1][0] < 0.15:
        return None, "multiple_equal_commit_candidates"
    return _with_descendant_variants(trigger, scored[0][1], candidates), None


def bind_triggers_to_commits(
    source_root: str | Path,
    trigger_inventory: dict[str, Any],
    commit_inventory: dict[str, Any],
    *,
    max_hops: int = 3,
    source_model: tuple[list[SourceFunction], dict[str, str]] | None = None,
) -> dict[str, Any]:
    if not 0 <= max_hops <= 3:
        raise ValueError("commit-first reverse binding requires 0 <= max_hops <= 3")
    if trigger_inventory.get("target_lane_opened") is not False:
        raise ValueError("trigger inventory is not source-only")
    if commit_inventory.get("target_lane_opened") is not False:
        raise ValueError("commit inventory is not source-only")

    functions, _texts = source_model or extract_functions(source_root)
    graph = build_unique_call_graph(functions)
    commits_by_function: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for commit in commit_inventory["commits"]:
        commits_by_function[str(commit["function"])].append(commit)

    bindings: list[dict[str, Any]] = []
    dispositions: list[dict[str, Any]] = []
    for trigger in trigger_inventory["triggers"]:
        candidates_by_commit: dict[str, dict[str, Any]] = {}
        for endpoint in trigger["runtime_candidates"]:
            for candidate in _paths_to_commits(
                endpoint,
                commits_by_function,
                graph["forward"],
                max_hops=max_hops,
            ):
                commit_id = candidate["commit"]["commit_id"]
                previous = candidates_by_commit.get(commit_id)
                if previous is None or candidate["hop_count"] < previous["hop_count"]:
                    candidates_by_commit[commit_id] = candidate
        selected, ambiguity = _choose_candidate(trigger, list(candidates_by_commit.values()))
        if selected is None:
            if ambiguity:
                disposition, reason = "unresolved", ambiguity
            else:
                disposition, reason = _classify_unbound(trigger)
            dispositions.append(
                {
                    "trigger_id": trigger["trigger_id"],
                    "disposition": disposition,
                    "reason": reason,
                    "candidate_commit_count": len(candidates_by_commit),
                    "candidate_commits": [
                        {
                            "commit_id": candidate["commit"]["commit_id"],
                            "kind": candidate["commit"]["kind"],
                            "semantic_label": candidate["commit"].get("semantic_label"),
                            "function": candidate["commit"]["function"],
                            "path": candidate["commit"]["anchor"]["path"],
                            "line": candidate["commit"]["anchor"]["line"],
                            "hop_count": candidate["hop_count"],
                            "endpoint_symbol": candidate["endpoint"]["symbol"],
                            "endpoint_scope": candidate["endpoint"].get("control_scope"),
                        }
                        for candidate in sorted(
                            candidates_by_commit.values(),
                            key=lambda item: (
                                item["hop_count"],
                                item["commit"]["commit_id"],
                            ),
                        )
                    ],
                }
            )
            continue

        hop_count = int(selected["hop_count"])
        commit_variants = selected.get("commit_variants", [selected["commit"]])
        semantic_compatibility = evaluate_trigger_commit_compatibility(
            trigger, commit_variants
        )
        if semantic_compatibility["status"] == "mismatch":
            dispositions.append(
                {
                    "trigger_id": trigger["trigger_id"],
                    "disposition": "unresolved",
                    "reason": "trigger_commit_semantic_mismatch",
                    "candidate_commit_count": len(candidates_by_commit),
                    "semantic_compatibility": semantic_compatibility,
                }
            )
            continue
        confidence = "high" if hop_count <= 1 else "medium"
        binding_id = f"binding:{trigger['trigger_id']}:{selected['commit']['commit_id']}"
        bindings.append(
            {
                "binding_id": binding_id,
                "trigger_id": trigger["trigger_id"],
                "trigger": trigger,
                "commit": selected["commit"],
                "commit_variants": commit_variants,
                "hop_count": hop_count,
                "source_edges": selected["source_edges"],
                "confidence": confidence,
                "confidence_reason": (
                    "same_function_or_unique_one_hop"
                    if confidence == "high"
                    else "unique_bounded_multi_hop"
                ),
                "semantic_compatibility": semantic_compatibility,
            }
        )
        dispositions.append(
            {
                "trigger_id": trigger["trigger_id"],
                "disposition": "bound",
                "reason": confidence,
                "binding_id": binding_id,
            }
        )

    bindings.sort(key=lambda item: item["binding_id"])
    dispositions.sort(key=lambda item: item["trigger_id"])
    hop_counts = {
        str(depth): sum(item["hop_count"] == depth for item in bindings)
        for depth in range(max_hops + 1)
    }
    return {
        "schema_version": "godot_lightweight_reverse_binding_v1",
        "source_root": str(Path(source_root).resolve()),
        "max_hops": max_hops,
        "target_lane_opened": False,
        "forbidden_input_count": 0,
        "call_graph_counts": graph["counts"],
        "counts": {
            "raw_triggers": len(trigger_inventory["triggers"]),
            "bindings": len(bindings),
            "bound_triggers": sum(item["disposition"] == "bound" for item in dispositions),
            "excluded_triggers": sum(item["disposition"] == "excluded" for item in dispositions),
            "unresolved_triggers": sum(item["disposition"] == "unresolved" for item in dispositions),
            "hop_counts": hop_counts,
            "semantic_compatible_bindings": sum(
                item["semantic_compatibility"]["status"] == "compatible"
                for item in bindings
            ),
            "semantic_unknown_bindings": sum(
                item["semantic_compatibility"]["status"] == "unknown"
                for item in bindings
            ),
            "semantic_mismatch_triggers": sum(
                item.get("reason") == "trigger_commit_semantic_mismatch"
                for item in dispositions
            ),
        },
        "bindings": bindings,
        "trigger_dispositions": dispositions,
    }
