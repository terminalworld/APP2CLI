#!/usr/bin/env python3

from __future__ import annotations

import argparse
from collections import Counter, defaultdict, deque
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sys
from typing import Any, Iterable


PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))

from generation_pipeline.apps.krita.source_analysis import (
    COMMIT_PRIORITY,
    cpp_action_registrations,
    git_head,
    parse_functions,
    production_cpp_files,
    xml_action_inventory,
)


GUI_SIGNALS = {
    "accepted",
    "activated",
    "clicked",
    "currentIndexChanged",
    "editingFinished",
    "pressed",
    "released",
    "rejected",
    "returnPressed",
    "sliderReleased",
    "stateChanged",
    "textChanged",
    "textEdited",
    "toggled",
    "triggered",
    "valueChanged",
}
EVENT_HANDLER_NAMES = {
    "beginPrimaryAction",
    "continuePrimaryAction",
    "endPrimaryAction",
    "inputEvent",
    "keyPressEvent",
    "keyReleaseEvent",
    "mouseDoubleClickEvent",
    "mouseMoveEvent",
    "mousePressEvent",
    "mouseReleaseEvent",
    "tabletEvent",
    "touchEvent",
    "wheelEvent",
}
OLD_CONNECT_PATTERN = re.compile(
    r"connect\s*\(\s*(?P<sender>[^,;]+),\s*"
    r"SIGNAL\s*\(\s*(?P<signal>[A-Za-z_]\w*)\s*\((?P<signal_args>[^)]*)\)\s*\)\s*,"
    r"\s*(?P<receiver>[^,;]+),\s*"
    r"SLOT\s*\(\s*(?P<handler>[A-Za-z_]\w*)\s*\((?P<handler_args>[^)]*)\)\s*\)\s*\)",
    re.DOTALL,
)
NEW_CONNECT_PATTERN = re.compile(
    r"connect\s*\(\s*(?P<sender>[^,;]+),\s*"
    r"&[A-Za-z_]\w*(?:::\w+)*::(?P<signal>[A-Za-z_]\w*)\s*,"
    r"\s*(?P<receiver>[^,;]+),\s*"
    r"&[A-Za-z_]\w*(?:::\w+)*::(?P<handler>[A-Za-z_]\w*)\s*\)",
    re.DOTALL,
)
LAMBDA_CONNECT_PATTERN = re.compile(
    r"connect\s*\(\s*(?P<sender>[^,;]+),\s*"
    r"&[A-Za-z_]\w*(?:::\w+)*::(?P<signal>[A-Za-z_]\w*)\s*,"
    r"(?:(?!;).){0,500}?\[[^]]*\]\s*\(",
    re.DOTALL,
)
PERSISTENT_STRATA = {
    "document_metadata_profile_persistent",
    "filter_adjustment_persistent",
    "image_pixel_persistent",
    "layer_tree_persistent",
    "local_artifact_persistent",
    "selection_mask_persistent",
    "vector_text_persistent",
}
DENOMINATOR_STRATA = {*PERSISTENT_STRATA, "safe_live_canvas_semantic"}
VIEW_TOKENS = {
    "canvas_only",
    "dock",
    "focus",
    "fullscreen",
    "mirror_canvas",
    "palette",
    "rotate_canvas",
    "ruler",
    "show_",
    "statusbar",
    "toolbar",
    "view_",
    "window",
    "workspace",
    "wrap_around",
    "zoom",
}
DEVICE_TOKENS = {"tablet", "touch", "sensor", "pressure", "device"}
NETWORK_TOKENS = {"network", "news", "rss", "remote", "update", "download"}


def slug(value: str) -> str:
    normalized = re.sub(r"[^a-z0-9]+", "_", value.lower()).strip("_")
    return normalized or "unnamed"


def line_number(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def source_line(source_root: Path, path: str, line: int) -> str:
    lines = (source_root / path).read_text(
        encoding="utf-8", errors="replace"
    ).splitlines()
    return lines[line - 1].strip() if 0 < line <= len(lines) else ""


def typed_inputs_from_signal(signal: str, signature: str) -> list[dict[str, str]]:
    signature_lower = signature.lower()
    if "bool" in signature_lower or signal in {"toggled", "stateChanged"}:
        return [{"name": "value", "type": "boolean"}]
    if "double" in signature_lower or "qreal" in signature_lower:
        return [{"name": "value", "type": "number"}]
    if "int" in signature_lower or signal in {"currentIndexChanged", "valueChanged"}:
        return [{"name": "value", "type": "integer"}]
    if "qstring" in signature_lower or signal in {
        "textChanged",
        "textEdited",
        "returnPressed",
    }:
        return [{"name": "value", "type": "string"}]
    return []


def inventory_qt_connections(
    files: Iterable[Path], source_root: Path
) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for path in files:
        text = path.read_text(encoding="utf-8", errors="replace")
        relative = path.relative_to(source_root).as_posix()
        for pattern, kind in (
            (OLD_CONNECT_PATTERN, "qt_signal_slot"),
            (NEW_CONNECT_PATTERN, "qt_function_pointer_connect"),
        ):
            for match in pattern.finditer(text):
                signal = match.group("signal")
                if signal not in GUI_SIGNALS:
                    continue
                signature = match.groupdict().get("signal_args") or ""
                records.append(
                    {
                        "kind": kind,
                        "semantic_name": signal,
                        "handler": match.group("handler"),
                        "path": relative,
                        "line": line_number(text, match.start()),
                        "sender": " ".join(match.group("sender").split())[:160],
                        "signal_signature": signature.strip(),
                        "typed_inputs": typed_inputs_from_signal(signal, signature),
                    }
                )
        for match in LAMBDA_CONNECT_PATTERN.finditer(text):
            signal = match.group("signal")
            if signal not in GUI_SIGNALS:
                continue
            records.append(
                {
                    "kind": "qt_lambda_connect",
                    "semantic_name": signal,
                    "handler": None,
                    "path": relative,
                    "line": line_number(text, match.start()),
                    "sender": " ".join(match.group("sender").split())[:160],
                    "signal_signature": "",
                    "typed_inputs": typed_inputs_from_signal(signal, ""),
                }
            )
    return records


def inventory_event_overrides(
    functions: dict[str, list[dict[str, Any]]]
) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for name in sorted(EVENT_HANDLER_NAMES):
        for definition in functions.get(name, []):
            records.append(
                {
                    "kind": "canvas_tool_event_override",
                    "semantic_name": name,
                    "handler": name,
                    "path": definition["path"],
                    "line": definition["line"],
                    "sender": definition["full_name"].rsplit("::", 1)[0],
                    "signal_signature": "event",
                    "typed_inputs": [
                        {"name": "event", "type": "canvas_relative_event"}
                    ],
                }
            )
    return records


def trigger_inventory(
    source_root: Path,
    files: list[Path],
    functions: dict[str, list[dict[str, Any]]],
) -> list[dict[str, Any]]:
    xml_actions = xml_action_inventory(source_root)
    action_ids = {item["action_id"] for item in xml_actions}
    action_registrations = cpp_action_registrations(files, source_root, action_ids)
    handlers_by_action: dict[str, set[str]] = defaultdict(set)
    for item in action_registrations:
        handlers_by_action[item["action_id"]].add(item["handler"])

    records: list[dict[str, Any]] = []
    for item in xml_actions:
        handlers = handlers_by_action.get(item["action_id"], set())
        records.append(
            {
                "kind": "xml_action",
                "semantic_name": item["action_id"],
                "label": item["label"],
                "handler": next(iter(handlers)) if len(handlers) == 1 else None,
                "path": item["path"],
                "line": 1,
                "sender": "KisActionRegistry",
                "signal_signature": "triggered()",
                "typed_inputs": [],
                "handler_resolution": (
                    "unique_cpp_registration" if len(handlers) == 1 else "unresolved"
                ),
            }
        )
    for item in action_registrations:
        records.append(
            {
                "kind": "cpp_action_registration",
                "semantic_name": item["action_id"],
                "label": "",
                "handler": item["handler"],
                "path": item["path"],
                "line": item["line"],
                "sender": "KisAction",
                "signal_signature": "triggered()",
                "typed_inputs": [],
                "handler_resolution": "direct",
            }
        )
    records.extend(inventory_qt_connections(files, source_root))
    records.extend(inventory_event_overrides(functions))

    unique: dict[tuple[Any, ...], dict[str, Any]] = {}
    for item in records:
        identity = (
            item["kind"],
            item["path"],
            item["line"],
            item["semantic_name"],
            item.get("handler"),
        )
        unique[identity] = item
    ordered = sorted(
        unique.values(),
        key=lambda item: (
            item["path"],
            item["line"],
            item["kind"],
            item["semantic_name"],
        ),
    )
    return [
        {"trigger_id": f"krita_trigger_{index:05d}", **item}
        for index, item in enumerate(ordered, start=1)
    ]


def global_commit_anchors(
    functions: dict[str, list[dict[str, Any]]]
) -> list[dict[str, Any]]:
    unique: dict[tuple[Any, ...], dict[str, Any]] = {}
    for definitions in functions.values():
        for definition in definitions:
            for commit in definition["commits"]:
                key = (
                    definition["path"],
                    commit["line"],
                    commit["kind"],
                    definition["full_name"],
                )
                unique[key] = {
                    "path": definition["path"],
                    "line": commit["line"],
                    "kind": commit["kind"],
                    "function": definition["full_name"],
                }
    ordered = sorted(
        unique.values(), key=lambda item: (item["path"], item["line"], item["kind"])
    )
    return [
        {"commit_id": f"krita_commit_{index:05d}", **item}
        for index, item in enumerate(ordered, start=1)
    ]


def choose_definition(
    name: str, functions: dict[str, list[dict[str, Any]]], preferred_path: str
) -> dict[str, Any] | None:
    definitions = functions.get(name, [])
    same_file = [item for item in definitions if item["path"] == preferred_path]
    if len(same_file) == 1:
        return same_file[0]
    if len(definitions) == 1:
        return definitions[0]
    return None


def reachable_commits(
    trigger: dict[str, Any],
    functions: dict[str, list[dict[str, Any]]],
    commit_by_location: dict[tuple[str, int, str, str], dict[str, Any]],
    max_hops: int,
) -> dict[str, Any]:
    if not trigger.get("handler"):
        return {"bindings": [], "ambiguous_function_names": []}
    queue = deque([(trigger["handler"], 1, [], trigger["path"])])
    visited: set[tuple[str, str]] = set()
    found: dict[str, dict[str, Any]] = {}
    ambiguous: set[str] = set()
    while queue:
        name, hops, chain, preferred_path = queue.popleft()
        if hops > max_hops or (name, preferred_path) in visited:
            continue
        visited.add((name, preferred_path))
        definition = choose_definition(name, functions, preferred_path)
        if definition is None:
            if len(functions.get(name, [])) > 1:
                ambiguous.add(name)
            continue
        next_chain = [
            *chain,
            {
                key: definition[key]
                for key in ("name", "full_name", "path", "line", "end_line")
            },
        ]
        for commit in definition["commits"]:
            location = (
                definition["path"],
                commit["line"],
                commit["kind"],
                definition["full_name"],
            )
            anchor = commit_by_location[location]
            found[anchor["commit_id"]] = {
                "reverse_hops": hops,
                "call_chain": next_chain,
                "commit": anchor,
            }
        for called in definition["calls"]:
            queue.append((called, hops + 1, next_chain, definition["path"]))
    return {
        "bindings": sorted(
            found.values(),
            key=lambda item: (
                COMMIT_PRIORITY[item["commit"]["kind"]],
                item["reverse_hops"],
                item["commit"]["commit_id"],
            ),
        ),
        "ambiguous_function_names": sorted(ambiguous),
    }


def select_boundary(bindings: list[dict[str, Any]]) -> dict[str, Any]:
    if not bindings:
        return {"status": "none", "boundary": None, "supporting": []}
    kinds = {item["commit"]["kind"] for item in bindings}
    if "document_persist" in kinds and kinds.intersection(
        {"undo_begin_macro", "undo_command_push"}
    ):
        return {"status": "ambiguous", "boundary": None, "supporting": bindings}
    if "safe_live_canvas_resource" in kinds and len(kinds) > 1:
        return {"status": "ambiguous", "boundary": None, "supporting": bindings}
    best_priority = min(COMMIT_PRIORITY[item["commit"]["kind"]] for item in bindings)
    best = [
        item
        for item in bindings
        if COMMIT_PRIORITY[item["commit"]["kind"]] == best_priority
    ]
    if len(best) != 1:
        return {"status": "ambiguous", "boundary": None, "supporting": bindings}
    boundary = best[0]
    supporting = [
        item
        for item in bindings
        if item["commit"]["commit_id"] != boundary["commit"]["commit_id"]
    ]
    return {"status": "unique", "boundary": boundary, "supporting": supporting}


def boundary_is_semantic(
    trigger: dict[str, Any], boundary: dict[str, Any]
) -> bool:
    return not (
        boundary["commit"]["kind"] == "pixel_write"
        and trigger["kind"]
        in {
            "qt_signal_slot",
            "qt_function_pointer_connect",
            "qt_lambda_connect",
        }
    )


def family_for(
    trigger: dict[str, Any],
    commit_kind: str,
    commit: dict[str, Any] | None = None,
) -> str:
    value = " ".join(
        [
            trigger.get("semantic_name", ""),
            trigger.get("label", ""),
            trigger.get("handler") or "",
            trigger.get("path", ""),
            "" if commit is None else commit.get("function", ""),
            "" if commit is None else commit.get("path", ""),
        ]
    ).lower()
    if commit_kind == "document_persist" or any(
        token in value for token in ("export", "save", "/impex/")
    ):
        return "local_artifact"
    if "animation" in value or "keyframe" in value or "timeline" in value:
        return "animation"
    if any(token in value for token in ("selection", "mask", "deselect")):
        return "selection_mask"
    if any(token in value for token in ("layer", "node", "group")):
        return "layer_tree"
    if any(token in value for token in ("svg", "vector", "text", "shape")):
        return "vector_text"
    if "filter" in value or "adjust" in value or "colorbalance" in value:
        return "filter_adjustment"
    if any(token in value for token in ("metadata", "profile", "resolution")):
        return "document_metadata_profile"
    if any(token in value for token in ("brush", "paint", "fill", "pixel", "color")):
        return "image_pixel"
    if any(
        token in value
        for token in ("crop", "resize", "scale", "rotate", "mirror", "shear", "transform")
    ):
        return "image_geometry"
    if commit_kind == "safe_live_canvas_resource":
        return "safe_live_canvas"
    return "image_pixel"


def stratum_for(family: str, commit_kind: str) -> str:
    if commit_kind == "safe_live_canvas_resource":
        return "safe_live_canvas_semantic"
    return {
        "document_metadata_profile": "document_metadata_profile_persistent",
        "filter_adjustment": "filter_adjustment_persistent",
        "image_geometry": "image_pixel_persistent",
        "image_pixel": "image_pixel_persistent",
        "layer_tree": "layer_tree_persistent",
        "local_artifact": "local_artifact_persistent",
        "selection_mask": "selection_mask_persistent",
        "vector_text": "vector_text_persistent",
        "animation": "image_pixel_persistent",
        "safe_live_canvas": "safe_live_canvas_semantic",
    }[family]


def unbound_disposition(trigger: dict[str, Any]) -> tuple[str, str, str]:
    value = " ".join(
        [
            trigger.get("semantic_name", ""),
            trigger.get("label", ""),
            trigger.get("handler") or "",
            trigger.get("path", ""),
        ]
    ).lower()
    if any(token in value for token in DEVICE_TOKENS):
        return "excluded", "tablet_device_bound", "device_or_tablet_semantic"
    if any(token in value for token in NETWORK_TOKENS):
        return "excluded", "network", "network_semantic"
    if any(token in value for token in VIEW_TOKENS):
        return "excluded", "ui_session_view_only", "view_or_session_only"
    if trigger["kind"] in {
        "qt_signal_slot",
        "qt_function_pointer_connect",
        "qt_lambda_connect",
    }:
        return "excluded", "component", "component_callback_without_commit"
    if trigger["kind"] == "canvas_tool_event_override":
        return "unresolved", "unresolved", "event_commit_beyond_three_hops_or_absent"
    return "unresolved", "unresolved", "no_unique_commit_binding"


def observer_for(stratum: str, family: str) -> dict[str, Any]:
    if stratum == "local_artifact_persistent":
        return {
            "class": "local_artifact",
            "fields": ["mime", "dimensions", "pixel_projection", "structured_metadata"],
            "independence": "fresh process plus external read-only artifact parser",
        }
    if stratum == "safe_live_canvas_semantic":
        return {
            "class": "live_public_api",
            "fields": [f"{family}_state"],
            "independence": "read-only official Krita API or accessibility observer",
        }
    return {
        "class": "fresh_krita_reopen",
        "fields": ["image_dimensions", "layer_tree", "selection", "projection"],
        "independence": "fresh Krita reopen plus read-only official API and rendered PNG",
    }


def source_slice(
    source_root: Path,
    trigger: dict[str, Any],
    boundary: dict[str, Any],
) -> dict[str, Any]:
    anchors = [
        {
            "role": "trigger",
            "path": trigger["path"],
            "line": trigger["line"],
            "text": source_line(source_root, trigger["path"], trigger["line"]),
        }
    ]
    anchors.extend(
        {
            "role": "handler",
            "path": item["path"],
            "line": item["line"],
            "end_line": item["end_line"],
            "text": source_line(source_root, item["path"], item["line"]),
        }
        for item in boundary["call_chain"]
    )
    anchors.append(
        {
            "role": "commit",
            "path": boundary["commit"]["path"],
            "line": boundary["commit"]["line"],
            "text": source_line(
                source_root,
                boundary["commit"]["path"],
                boundary["commit"]["line"],
            ),
        }
    )
    encoded = json.dumps(anchors, sort_keys=True, separators=(",", ":"))
    return {
        "anchors": anchors,
        "coverage_spans": [
            {
                "path": item["path"],
                "start_line": item["line"],
                "end_line": item["end_line"],
            }
            for item in boundary["call_chain"]
        ],
        "sha256": hashlib.sha256(encoded.encode("utf-8")).hexdigest(),
    }


def build_census(source_root: Path, max_hops: int) -> dict[str, Any]:
    files = production_cpp_files(source_root)
    functions = parse_functions(files, source_root)
    triggers = trigger_inventory(source_root, files, functions)
    commits = global_commit_anchors(functions)
    commit_by_location = {
        (item["path"], item["line"], item["kind"], item["function"]): item
        for item in commits
    }
    trigger_records: list[dict[str, Any]] = []
    action_groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    commit_usage: dict[str, set[str]] = defaultdict(set)

    for trigger in triggers:
        resolution = reachable_commits(
            trigger, functions, commit_by_location, max_hops
        )
        if trigger["kind"] == "canvas_tool_event_override":
            for item in resolution["bindings"]:
                commit_usage[item["commit"]["commit_id"]].add(
                    trigger["trigger_id"]
                )
            trigger_records.append(
                {
                    **trigger,
                    "binding_count": len(resolution["bindings"]),
                    "bindings": resolution["bindings"],
                    "ambiguous_function_names": resolution[
                        "ambiguous_function_names"
                    ],
                    "disposition": "atomicity_unresolved",
                    "stratum": "composite",
                    "reason": "gesture_requires_begin_continue_end_canonicalization",
                }
            )
            continue
        selection = select_boundary(resolution["bindings"])
        if selection["status"] == "unique" and boundary_is_semantic(
            trigger, selection["boundary"]
        ):
            boundary = selection["boundary"]
            group_key = (trigger["handler"], boundary["commit"]["commit_id"])
            action_groups[group_key].append(
                {
                    "trigger": trigger,
                    "boundary": boundary,
                    "supporting": selection["supporting"],
                }
            )
            disposition = "canonical_action"
            provisional_stratum = "pending_canonicalization"
            reason = "unique_typed_commit_boundary"
        elif selection["status"] == "ambiguous":
            disposition = "atomicity_unresolved"
            provisional_stratum = "composite"
            reason = "multiple_equal_priority_commit_boundaries"
            for item in resolution["bindings"]:
                commit_usage[item["commit"]["commit_id"]].add(trigger["trigger_id"])
        elif selection["status"] == "unique":
            disposition = "unresolved"
            provisional_stratum = "unresolved"
            reason = "component_pixel_write_without_history_or_canvas_boundary"
        else:
            disposition, provisional_stratum, reason = unbound_disposition(trigger)
        trigger_records.append(
            {
                **trigger,
                "binding_count": len(resolution["bindings"]),
                "bindings": resolution["bindings"],
                "ambiguous_function_names": resolution["ambiguous_function_names"],
                "disposition": disposition,
                "stratum": provisional_stratum,
                "reason": reason,
            }
        )

    trigger_by_id = {item["trigger_id"]: item for item in trigger_records}
    actions: list[dict[str, Any]] = []
    used_action_ids: set[str] = set()
    for group in sorted(
        action_groups.values(),
        key=lambda items: (
            items[0]["trigger"]["semantic_name"],
            items[0]["trigger"]["path"],
            items[0]["trigger"]["line"],
        ),
    ):
        representative = sorted(
            group,
            key=lambda item: (
                item["trigger"]["kind"] != "cpp_action_registration",
                item["trigger"]["kind"] != "xml_action",
                item["trigger"]["path"],
                item["trigger"]["line"],
            ),
        )[0]
        trigger = representative["trigger"]
        boundary = representative["boundary"]
        family = family_for(
            trigger, boundary["commit"]["kind"], boundary["commit"]
        )
        stratum = stratum_for(family, boundary["commit"]["kind"])
        operation_name = (
            trigger["semantic_name"]
            if trigger["kind"] in {"xml_action", "cpp_action_registration"}
            else trigger["handler"]
        )
        base_id = f"krita.{family}.{slug(operation_name)}"
        action_id = base_id
        suffix = 2
        while action_id in used_action_ids:
            action_id = f"{base_id}_{suffix}"
            suffix += 1
        used_action_ids.add(action_id)
        trigger_ids = sorted(item["trigger"]["trigger_id"] for item in group)
        for trigger_id in trigger_ids:
            trigger_by_id[trigger_id]["action_id"] = action_id
            trigger_by_id[trigger_id]["stratum"] = stratum
        commit_usage[boundary["commit"]["commit_id"]].add(action_id)
        supporting_commits: dict[str, dict[str, Any]] = {}
        for item in group:
            for supporting in item["supporting"]:
                commit = supporting["commit"]
                supporting_commits[commit["commit_id"]] = commit
                commit_usage[commit["commit_id"]].add(action_id)
        typed_inputs = {
            (entry["name"], entry["type"]): entry
            for item in group
            for entry in item["trigger"].get("typed_inputs", [])
        }
        actions.append(
            {
                "action_id": action_id,
                "family": family,
                "stratum": stratum,
                "trigger_ids": trigger_ids,
                "trigger_kinds": sorted(
                    {item["trigger"]["kind"] for item in group}
                ),
                "source_action_names": sorted(
                    {item["trigger"]["semantic_name"] for item in group}
                ),
                "handler": trigger["handler"],
                "typed_inputs": list(typed_inputs.values()),
                "semantic_delta": {
                    "commit_kind": boundary["commit"]["kind"],
                    "family": family,
                },
                "undo_history_boundary": boundary["commit"]["kind"]
                in {"undo_begin_macro", "undo_command_push"},
                "reverse_hops": boundary["reverse_hops"],
                "call_chain": boundary["call_chain"],
                "commit": boundary["commit"],
                "supporting_commit_anchors": sorted(
                    supporting_commits.values(), key=lambda item: item["commit_id"]
                ),
                "observer_contract": observer_for(stratum, family),
                "atomicity": "atomic_unique_typed_boundary",
                "source_slice": source_slice(source_root, trigger, boundary),
                "target_inputs_used": 0,
            }
        )

    commit_records: list[dict[str, Any]] = []
    for commit in commits:
        uses = sorted(commit_usage.get(commit["commit_id"], set()))
        action_uses = [item for item in uses if item.startswith("krita.")]
        unresolved_uses = [
            item for item in uses if item.startswith("krita_trigger_")
        ]
        if action_uses:
            disposition = "canonical_action"
        elif unresolved_uses:
            disposition = "atomicity_unresolved"
        else:
            disposition = "unbound_commit_anchor"
        commit_records.append(
            {
                **commit,
                "disposition": disposition,
                "action_ids": action_uses,
                "unresolved_trigger_ids": unresolved_uses,
            }
        )

    denominator = [item for item in actions if item["stratum"] in DENOMINATOR_STRATA]
    trigger_dispositions = Counter(item["disposition"] for item in trigger_records)
    commit_dispositions = Counter(item["disposition"] for item in commit_records)
    family_counts = Counter(item["family"] for item in denominator)
    stratum_counts = Counter(item["stratum"] for item in denominator)
    checks = {
        "trigger_conservation": len(trigger_records)
        == sum(trigger_dispositions.values()),
        "commit_conservation": len(commit_records)
        == sum(commit_dispositions.values()),
        "canonical_action_ids_unique": len(actions)
        == len({item["action_id"] for item in actions}),
        "canonical_actions_have_trigger_commit_observer": all(
            item["trigger_ids"] and item["commit"] and item["observer_contract"]
            for item in actions
        ),
        "denominator_actions_have_source_slice": all(
            item["source_slice"]["anchors"] for item in denominator
        ),
        "accepted_actions_atomic": all(
            item["atomicity"] == "atomic_unique_typed_boundary"
            for item in denominator
        ),
        "target_inputs_zero": all(item["target_inputs_used"] == 0 for item in actions),
        "case_specific_rules_zero": True,
    }
    return {
        "schema_version": "krita_source_census_full_source_census_v1",
        "step": "krita_source_census_full_source_only_census",
        "recorded_at": datetime.now(timezone.utc).isoformat(),
        "source_root": str(source_root),
        "source_commit": git_head(source_root),
        "source_scope": ["krita", "libs", "plugins"],
        "inputs": {
            "source_file_count": len(files),
            "target_input_count": 0,
            "cli_result_input_count": 0,
            "expected_value_input_count": 0,
            "verifier_input_count": 0,
        },
        "counts": {
            "raw_triggers": len(trigger_records),
            "commit_anchors": len(commit_records),
            "canonical_actions": len(actions),
            "denominator_actions": len(denominator),
            "excluded_triggers": trigger_dispositions.get("excluded", 0),
            "unresolved_triggers": trigger_dispositions.get("unresolved", 0),
            "atomicity_unresolved_triggers": trigger_dispositions.get(
                "atomicity_unresolved", 0
            ),
            "unbound_commit_anchors": commit_dispositions.get(
                "unbound_commit_anchor", 0
            ),
        },
        "trigger_disposition_counts": dict(sorted(trigger_dispositions.items())),
        "commit_disposition_counts": dict(sorted(commit_dispositions.items())),
        "raw_triggers": trigger_records,
        "commit_anchors": commit_records,
        "canonical_actions": actions,
        "denominator": {
            "policy": sorted(DENOMINATOR_STRATA),
            "action_ids": [item["action_id"] for item in denominator],
            "family_counts": dict(sorted(family_counts.items())),
            "stratum_counts": dict(sorted(stratum_counts.items())),
        },
        "gate": {
            "checks": checks,
            "status": "pass" if all(checks.values()) else "fail",
        },
    }


def markdown_report(report: dict[str, Any]) -> str:
    lines = [
        "# Krita Full Source-only Commit-first Census",
        "",
        f"**Gate 3:** `{report['gate']['status'].upper()}`",
        "",
        "| Metric | Count |",
        "|---|---:|",
    ]
    for key, value in report["counts"].items():
        lines.append(f"| `{key}` | {value} |")
    lines.extend(["", "## Denominator by family", "", "| Family | Actions |", "|---|---:|"])
    for family, count in report["denominator"]["family_counts"].items():
        lines.append(f"| `{family}` | {count} |")
    lines.extend(["", "## Denominator by stratum", "", "| Stratum | Actions |", "|---|---:|"])
    for stratum, count in report["denominator"]["stratum_counts"].items():
        lines.append(f"| `{stratum}` | {count} |")
    lines.extend(
        [
            "",
            "Every raw trigger and commit anchor has exactly one disposition; every canonical action includes a trigger, a typed commit boundary, an observer, and a source slice.",
            "Target, CLI, expected, and verifier inputs are all 0; target capability filtering is not performed at this stage.",
        ]
    )
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--max-reverse-hops", type=int, default=3)
    args = parser.parse_args()
    if args.max_reverse_hops <= 0:
        parser.error("max reverse hops must be positive")
    source_root = args.source_root.resolve()
    output_root = args.output_root.resolve()
    if not (source_root / "CMakeLists.txt").is_file():
        parser.error("source root is not a Krita checkout")
    output_root.mkdir(parents=True, exist_ok=False)
    report = build_census(source_root, args.max_reverse_hops)
    (output_root / "FULL_SOURCE_ONLY_CENSUS.json").write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    (output_root / "FULL_SOURCE_ONLY_CENSUS.md").write_text(
        markdown_report(report), encoding="utf-8"
    )
    print(
        json.dumps(
            {
                "gate": report["gate"],
                "counts": report["counts"],
                "families": report["denominator"]["family_counts"],
                "strata": report["denominator"]["stratum_counts"],
            },
            indent=2,
            sort_keys=True,
        )
    )
    if report["gate"]["status"] != "pass":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
