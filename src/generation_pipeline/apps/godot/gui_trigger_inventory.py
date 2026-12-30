from __future__ import annotations

from collections import defaultdict
from pathlib import Path
import re
from typing import Any

from generation_pipeline.apps.godot.source_model import (
    SourceFunction,
    column_number,
    containing_function,
    extract_functions,
    line_number,
    resolve_call,
    source_snippet,
)


_SHORTCUT_REGISTRATION_RE = re.compile(
    r"\bED_SHORTCUT(?:_AND_COMMAND)?\s*\(\s*"
    r'"(?P<action_id>[^"\\]+)"\s*,\s*'
    r"(?:TTRC|TTR|RTR)\s*\(\s*"
    r'"(?P<label>(?:[^"\\]|\\.)*)"',
    re.DOTALL,
)
_SHORTCUT_DISPATCH_RE = re.compile(
    r"\bED_IS_SHORTCUT\s*\(\s*" r'"(?P<action_id>[^"\\]+)"', re.DOTALL
)
_SHORTCUT_BINDING_RE = re.compile(
    r"\bED_GET_SHORTCUT\s*\(\s*" r'"(?P<action_id>[^"\\]+)"', re.DOTALL
)
_SIGNAL_CONNECT_RE = re.compile(
    r"(?P<object>[A-Za-z_]\w*(?:\s*->\s*[A-Za-z_]\w*\s*\(\s*\))*)\s*"
    r"->\s*connect\s*\(\s*"
    r"(?P<signal_expr>[^,\n]{1,120})\s*,\s*"
    r"(?:callable_mp|callable_mp_static)\s*\([^;]{0,180}?"
    r"&(?P<callback>[A-Za-z_]\w*(?:::[A-Za-z_]\w*)+)",
    re.DOTALL,
)
_MENU_LINE_RE = re.compile(
    r"(?P<object>[A-Za-z_]\w*)\s*->\s*"
    r"(?P<method>add_(?:icon_)?(?:check_|radio_check_)?item)\s*\("
    r"(?P<arguments>[^\n;]{1,500})\)\s*;"
)
_LABEL_RE = re.compile(r'(?:TTRC|TTR|RTR)\s*\(\s*"(?P<label>(?:[^"\\]|\\.)*)"')
_CONSTANT_RE = re.compile(r"(?P<id>[A-Z][A-Z0-9_]*(?:::[A-Z][A-Z0-9_]*)*)")
_FORWARDED_CALL_RE = re.compile(
    r"(?P<token>[A-Za-z_]\w*(?:(?:::|->|\.)[A-Za-z_]\w*)*)\s*\(\s*"
    r"(?P<argument>[A-Z][A-Z0-9_]*(?:::[A-Z][A-Z0-9_]*)*)\s*\)"
)
_SIGNAL_NAME_RE = re.compile(r'"([^"\\]+)"|(?:SNAME|SceneStringName)\s*\(\s*([A-Za-z_]\w*)\s*\)')


def _decode(value: str) -> str:
    return value.replace(r'\"', '"').replace(r"\\", "\\")


def _anchor(
    *,
    path: str,
    text: str,
    offset: int,
    kind: str,
    functions: list[SourceFunction],
) -> dict[str, Any]:
    function = containing_function(functions, path, offset)
    line = line_number(text, offset)
    return {
        "path": path,
        "line": line,
        "column": column_number(text, offset),
        "kind": kind,
        "function": function.symbol if function else None,
        "snippet": source_snippet(text, line),
    }


def _case_index(functions: list[SourceFunction]) -> dict[str, list[SourceFunction]]:
    result: dict[str, list[SourceFunction]] = defaultdict(list)
    for function in functions:
        for match in re.finditer(
            r"\bcase\s+([A-Za-z_]\w*(?:::[A-Za-z_]\w*)*)\s*:",
            function.body,
        ):
            result[match.group(1)].append(function)
    return result


def _case_endpoint(
    menu_id: str,
    *,
    anchor: dict[str, Any],
    cases: dict[str, list[SourceFunction]],
    preferred_callbacks: set[str] | None = None,
) -> SourceFunction | None:
    candidates = cases.get(menu_id, [])
    if preferred_callbacks:
        preferred = [item for item in candidates if item.symbol in preferred_callbacks]
        if len(preferred) == 1:
            return preferred[0]
    if len(candidates) == 1:
        return candidates[0]
    same_path = [item for item in candidates if item.path == anchor.get("path")]
    if len(same_path) == 1:
        return same_path[0]
    anchor_function = str(anchor.get("function") or "")
    anchor_class = anchor_function.rsplit("::", 1)[0] if "::" in anchor_function else None
    same_class = [item for item in candidates if item.class_name == anchor_class]
    return same_class[0] if len(same_class) == 1 else None


def _object_base(expression: str) -> str:
    return re.split(r"\s*->\s*", expression.strip(), maxsplit=1)[0]


def _menu_object_before(text: str, offset: int) -> str | None:
    line_start = text.rfind("\n", 0, offset) + 1
    prefix = text[line_start:offset]
    matches = re.findall(r"([A-Za-z_]\w*)\s*->(?:\s*get_popup\s*\(\s*\)\s*->)?\s*add_[A-Za-z_]\w*\s*\(", prefix)
    return matches[-1] if matches else None


def _expand_same_class_callbacks(
    callbacks: set[str], functions: list[SourceFunction], *, max_hops: int = 2
) -> set[str]:
    by_symbol = {item.symbol: item for item in functions}
    by_class_method: dict[tuple[str, str], list[SourceFunction]] = defaultdict(list)
    for function in functions:
        by_class_method[(function.class_name, function.method)].append(function)
    reached = set(callbacks)
    frontier = set(callbacks)
    for _depth in range(max_hops):
        next_frontier: set[str] = set()
        for symbol in frontier:
            function = by_symbol.get(symbol)
            if function is None:
                continue
            for method in re.findall(r"(?<![\w:])([A-Za-z_]\w*)\s*\(", function.body):
                candidates = by_class_method.get((function.class_name, method), [])
                if len(candidates) == 1 and candidates[0].symbol not in reached:
                    reached.add(candidates[0].symbol)
                    next_frontier.add(candidates[0].symbol)
        frontier = next_frontier
    return reached


def _forwarded_endpoint(
    *,
    match_end: int,
    text: str,
    caller: SourceFunction | None,
    functions: list[SourceFunction],
) -> dict[str, Any] | None:
    if caller is None:
        return None
    tail = text[match_end : min(caller.end_offset, match_end + 1200)]
    next_shortcut = re.search(r"\bED_IS_SHORTCUT\s*\(", tail)
    if next_shortcut:
        tail = tail[: next_shortcut.start()]
    match = _FORWARDED_CALL_RE.search(tail)
    if not match:
        return None
    call = {"token": match.group("token"), "method": re.split(r"::|->|\.", match.group("token"))[-1]}
    resolved = resolve_call(caller, call, functions)
    if len(resolved) != 1:
        return None
    return {
        "symbol": resolved[0].symbol,
        "path": resolved[0].path,
        "control_scope": f"case:{match.group('argument')}",
        "evidence": "shortcut_forwarded_constant",
    }


def scan_gui_triggers(
    source_root: str | Path,
    *,
    source_model: tuple[list[SourceFunction], dict[str, str]] | None = None,
) -> dict[str, Any]:
    root = Path(source_root).resolve()
    functions, texts = source_model or extract_functions(root)
    cases = _case_index(functions)
    menu_callbacks: dict[tuple[str, str], set[str]] = defaultdict(set)
    for callback_path, callback_text in sorted(texts.items()):
        for callback_match in _SIGNAL_CONNECT_RE.finditer(callback_text):
            menu_callbacks[(callback_path, _object_base(callback_match.group("object")))].add(
                callback_match.group("callback")
            )
    menu_callbacks = {
        key: _expand_same_class_callbacks(callbacks, functions)
        for key, callbacks in menu_callbacks.items()
    }
    shortcuts: dict[str, dict[str, Any]] = {}
    signal_triggers: list[dict[str, Any]] = []
    menu_triggers: list[dict[str, Any]] = []

    def shortcut(action_id: str) -> dict[str, Any]:
        return shortcuts.setdefault(
            action_id,
            {
                "action_id": action_id,
                "public_label": None,
                "registrations": [],
                "dispatches": [],
                "bindings": [],
                "runtime_candidates": [],
            },
        )

    for path, text in sorted(texts.items()):
        path_functions = [item for item in functions if item.path == path]
        for match in _SHORTCUT_REGISTRATION_RE.finditer(text):
            item = shortcut(match.group("action_id"))
            label = _decode(match.group("label"))
            if item["public_label"] not in {None, label}:
                item["label_conflict"] = True
            elif item["public_label"] is None:
                item["public_label"] = label
            item["registrations"].append(
                _anchor(
                    path=path,
                    text=text,
                    offset=match.start(),
                    kind="shortcut_registration",
                    functions=path_functions,
                )
            )
            anchor = item["registrations"][-1]
            prefix = text[max(0, match.start() - 160) : match.start()]
            variable_match = re.search(r"([A-Za-z_]\w*)\s*=\s*$", prefix)
            if variable_match:
                variable = variable_match.group(1)
                variable_dispatch = re.compile(
                    rf"\b{re.escape(variable)}\s*->\s*matches_event\s*\("
                )
                for occurrence in variable_dispatch.finditer(text):
                    caller = containing_function(path_functions, path, occurrence.start())
                    forwarded = _forwarded_endpoint(
                        match_end=occurrence.end(),
                        text=text,
                        caller=caller,
                        functions=functions,
                    )
                    if forwarded:
                        item["runtime_candidates"].append(forwarded)
                    elif caller:
                        item["runtime_candidates"].append(
                            {
                                "symbol": caller.symbol,
                                "path": caller.path,
                                "control_scope": None,
                                "evidence": "stored_shortcut_matches_event",
                            }
                        )
            registration_tail = text[match.end() : min(len(text), match.end() + 420)]
            menu_match = re.search(
                r"\)+\s*,\s*([A-Z][A-Z0-9_]*(?:::[A-Z][A-Z0-9_]*)*)\s*\)\s*;",
                registration_tail,
            )
            if menu_match:
                menu_id = menu_match.group(1)
                menu_object = _menu_object_before(text, match.start())
                preferred = (
                    menu_callbacks.get((path, menu_object), set()) if menu_object else set()
                )
                function = _case_endpoint(
                    menu_id,
                    anchor=anchor,
                    cases=cases,
                    preferred_callbacks=preferred,
                )
                if function:
                    item["runtime_candidates"].append(
                        {
                            "symbol": function.symbol,
                            "path": function.path,
                            "control_scope": f"case:{menu_id}",
                            "evidence": "shortcut_menu_id_case",
                        }
                    )

        for match in _SHORTCUT_DISPATCH_RE.finditer(text):
            item = shortcut(match.group("action_id"))
            anchor = _anchor(
                path=path,
                text=text,
                offset=match.start(),
                kind="shortcut_dispatch",
                functions=path_functions,
            )
            item["dispatches"].append(anchor)
            caller = containing_function(path_functions, path, match.start())
            forwarded = _forwarded_endpoint(
                match_end=match.end(), text=text, caller=caller, functions=functions
            )
            if forwarded:
                item["runtime_candidates"].append(forwarded)
            elif caller:
                item["runtime_candidates"].append(
                    {
                        "symbol": caller.symbol,
                        "path": caller.path,
                        "control_scope": None,
                        "evidence": "shortcut_dispatch_function",
                    }
                )

        for match in _SHORTCUT_BINDING_RE.finditer(text):
            item = shortcut(match.group("action_id"))
            anchor = _anchor(
                path=path,
                text=text,
                offset=match.start(),
                kind="shortcut_binding",
                functions=path_functions,
            )
            statement = text[match.end() : min(len(text), match.end() + 220)]
            identifiers = _CONSTANT_RE.findall(statement.split(");", 1)[0])
            menu_id = identifiers[-1] if identifiers else None
            anchor["menu_id"] = menu_id
            item["bindings"].append(anchor)
            menu_object = _menu_object_before(text, match.start())
            preferred = (
                menu_callbacks.get((path, menu_object), set()) if menu_object else set()
            )
            function = (
                _case_endpoint(
                    menu_id,
                    anchor=anchor,
                    cases=cases,
                    preferred_callbacks=preferred,
                )
                if menu_id
                else None
            )
            if function:
                item["runtime_candidates"].append(
                    {
                        "symbol": function.symbol,
                        "path": function.path,
                        "control_scope": f"case:{menu_id}",
                        "evidence": "menu_id_unique_case",
                    }
                )

        for match in _SIGNAL_CONNECT_RE.finditer(text):
            anchor = _anchor(
                path=path,
                text=text,
                offset=match.start(),
                kind="signal_connection",
                functions=path_functions,
            )
            callback = match.group("callback")
            signal_match = _SIGNAL_NAME_RE.search(match.group("signal_expr"))
            signal = (
                next((group for group in signal_match.groups() if group), "signal")
                if signal_match
                else "signal"
            )
            if signal in {"id_pressed", "index_pressed"}:
                continue
            signal_triggers.append(
                {
                    "trigger_id": f"signal:{path}:{anchor['line']}:{anchor['column']}",
                    "kind": "signal",
                    "public_label": f"{_object_base(match.group('object'))}.{signal}",
                    "action_id": None,
                    "anchor": anchor,
                    "runtime_candidates": [
                        {
                            "symbol": callback,
                            "path": path,
                            "control_scope": None,
                            "evidence": "explicit_signal_callback",
                        }
                    ],
                }
            )

        for match in _MENU_LINE_RE.finditer(text):
            label_match = _LABEL_RE.search(match.group("arguments"))
            identifiers = _CONSTANT_RE.findall(match.group("arguments"))
            if not label_match or not identifiers:
                continue
            menu_id = identifiers[-1]
            anchor = _anchor(
                path=path,
                text=text,
                offset=match.start(),
                kind="menu_item_registration",
                functions=path_functions,
            )
            endpoints = []
            menu_object = _object_base(match.group("object"))
            function = _case_endpoint(
                menu_id,
                anchor=anchor,
                cases=cases,
                preferred_callbacks=menu_callbacks.get((path, menu_object), set()),
            )
            if function:
                endpoints.append(
                    {
                        "symbol": function.symbol,
                        "path": function.path,
                        "control_scope": f"case:{menu_id}",
                        "evidence": "menu_id_unique_case",
                    }
                )
            menu_triggers.append(
                {
                    "trigger_id": f"menu:{path}:{anchor['line']}:{anchor['column']}",
                    "kind": "menu_item",
                    "public_label": _decode(label_match.group("label")),
                    "action_id": None,
                    "menu_id": menu_id,
                    "anchor": anchor,
                    "runtime_candidates": endpoints,
                }
            )

    raw_triggers: list[dict[str, Any]] = []
    for action_id, item in sorted(shortcuts.items()):
        candidates = {
            (
                str(candidate["symbol"]),
                str(candidate["path"]),
                candidate.get("control_scope"),
                str(candidate["evidence"]),
            ): candidate
            for candidate in item["runtime_candidates"]
        }
        anchor = (
            item["registrations"] or item["dispatches"] or item["bindings"]
        )[0]
        raw_triggers.append(
            {
                "trigger_id": f"shortcut:{action_id}",
                "kind": "shortcut",
                "public_label": item["public_label"],
                "action_id": action_id,
                "anchor": anchor,
                "registrations": item["registrations"],
                "dispatches": item["dispatches"],
                "bindings": item["bindings"],
                "runtime_candidates": [candidates[key] for key in sorted(candidates)],
                "label_conflict": bool(item.get("label_conflict")),
            }
        )

    raw_triggers.extend(signal_triggers)
    raw_triggers.extend(menu_triggers)
    raw_triggers.sort(key=lambda item: item["trigger_id"])
    counts = {
        "raw_triggers": len(raw_triggers),
        "shortcut_triggers": sum(item["kind"] == "shortcut" for item in raw_triggers),
        "signal_triggers": len(signal_triggers),
        "menu_item_triggers": len(menu_triggers),
        "triggers_with_runtime_candidate": sum(bool(item["runtime_candidates"]) for item in raw_triggers),
        "triggers_without_runtime_candidate": sum(not item["runtime_candidates"] for item in raw_triggers),
    }
    return {
        "schema_version": "godot_gui_trigger_inventory_v1",
        "source_root": str(root),
        "target_lane_opened": False,
        "forbidden_input_count": 0,
        "counts": counts,
        "triggers": raw_triggers,
    }
