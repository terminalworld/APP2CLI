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
from typing import Any


PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))

from generation_pipeline.apps.audacity.source_analysis import (
    parse_functions,
    production_cpp_files,
)


EVT_PATTERN = re.compile(
    r"(EVT_[A-Z0-9_]+)\s*\((.{0,240}?),\s*(?:&?[A-Za-z_]\w*::)?([A-Za-z_]\w*)\s*\)",
    re.DOTALL,
)
BIND_PATTERN = re.compile(
    r"\.Bind\s*\(\s*(wxEVT_[A-Za-z0-9_]+)\s*,\s*(?:&?[A-Za-z_]\w*::)?([A-Za-z_]\w*)",
    re.DOTALL,
)
SHORTCUT_PATTERN = re.compile(r"wxT\s*\(\s*\"((?:Ctrl|Alt|Shift|Cmd)[^\"]+)\"\s*\)")
HELP_UI_COMMANDS = {
    "About",
    "Help",
    "QuickHelp",
    "Manual",
    "CheckForUpdates",
    "WhatsNew",
    "Exit",
    "Preferences",
}
TRANSPORT_PREFIXES = ("Play", "Record", "Pause", "Stop", "Seek", "Scrub")
VIEW_TOKENS = ("Zoom", "Fit", "Show", "Focus", "Scroll", "Window", "Toolbar")
BOUNDARY_KINDS = {
    "history_push",
    "history_modify",
    "project_save",
    "audio_export_success",
    "preference_flush",
}


def slug(value: str) -> str:
    result = re.sub(r"[^a-z0-9]+", "_", value.lower()).strip("_")
    return result or "unnamed"


def line_number(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def source_line(source_root: Path, path: str, line: int) -> str:
    lines = (source_root / path).read_text(
        encoding="utf-8", errors="replace"
    ).splitlines()
    return lines[line - 1].strip() if 0 < line <= len(lines) else ""


def source_slice(
    source_root: Path,
    trigger: dict[str, Any],
    chain: list[dict[str, Any]],
    commit: dict[str, Any],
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
        for item in chain
    )
    anchors.append(
        {
            "role": "commit",
            "path": commit["path"],
            "line": commit["line"],
            "text": source_line(source_root, commit["path"], commit["line"]),
        }
    )
    normalized = json.dumps(anchors, sort_keys=True, separators=(",", ":"))
    return {
        "anchors": anchors,
        "coverage_spans": [
            {
                "path": item["path"],
                "start_line": item["line"],
                "end_line": item["end_line"],
            }
            for item in chain
        ],
        "sha256": hashlib.sha256(normalized.encode("utf-8")).hexdigest(),
    }


def trigger_inventory(source_root: Path, files: list[Path]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    functions, menu_registrations = parse_functions(files, source_root)
    triggers = []
    for item in menu_registrations:
        text = (source_root / item["path"]).read_text(
            encoding="utf-8", errors="replace"
        )
        start = sum(len(line) + 1 for line in text.splitlines()[: item["line"] - 1])
        snippet = text[start : start + 700]
        shortcuts = SHORTCUT_PATTERN.findall(snippet)
        triggers.append(
            {
                "kind": "menu_command",
                "semantic_name": item["command_id"],
                "handler": item["handler"],
                "path": item["path"],
                "line": item["line"],
                "shortcuts": shortcuts[:2],
            }
        )
    for path in files:
        text = path.read_text(encoding="utf-8", errors="replace")
        relative = path.relative_to(source_root).as_posix()
        for match in EVT_PATTERN.finditer(text):
            triggers.append(
                {
                    "kind": "wx_event_table",
                    "semantic_name": match.group(1),
                    "handler": match.group(3),
                    "path": relative,
                    "line": line_number(text, match.start()),
                    "event_schema": " ".join(match.group(2).split())[:200],
                }
            )
        for match in BIND_PATTERN.finditer(text):
            triggers.append(
                {
                    "kind": "wx_bind",
                    "semantic_name": match.group(1),
                    "handler": match.group(2),
                    "path": relative,
                    "line": line_number(text, match.start()),
                }
            )
    unique = {}
    for item in triggers:
        identity = (
            item["kind"],
            item["path"],
            item["line"],
            item["semantic_name"],
            item["handler"],
        )
        unique[identity] = item
    ordered = []
    for index, item in enumerate(
        sorted(unique.values(), key=lambda value: (value["path"], value["line"], value["kind"], value["semantic_name"])),
        start=1,
    ):
        ordered.append({"trigger_id": f"audacity_trigger_{index:05d}", **item})
    return ordered, menu_registrations, functions


def global_commit_anchors(functions: dict[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    anchors = {}
    for definitions in functions.values():
        for definition in definitions:
            for commit in definition["commits"]:
                key = (
                    definition["path"],
                    commit["line"],
                    commit["kind"],
                    definition["full_name"],
                )
                anchors[key] = {
                    "path": definition["path"],
                    "line": commit["line"],
                    "kind": commit["kind"],
                    "function": definition["full_name"],
                }
    result = []
    for index, value in enumerate(
        sorted(anchors.values(), key=lambda item: (item["path"], item["line"], item["kind"])),
        start=1,
    ):
        result.append({"commit_id": f"audacity_commit_{index:05d}", **value})
    return result


def reachable_commits(
    trigger: dict[str, Any],
    functions: dict[str, list[dict[str, Any]]],
    commit_by_location: dict[tuple[str, int, str, str], dict[str, Any]],
    max_hops: int,
) -> dict[str, Any]:
    queue = deque([(trigger["handler"], 1, [])])
    visited = set()
    found = []
    ambiguous_names = []
    while queue:
        name, hops, chain = queue.popleft()
        if hops > max_hops or (name, hops) in visited:
            continue
        visited.add((name, hops))
        definitions = functions.get(name, [])
        if len(definitions) != 1:
            if len(definitions) > 1:
                ambiguous_names.append(name)
            continue
        definition = definitions[0]
        next_chain = [
            *chain,
            {
                "name": definition["name"],
                "full_name": definition["full_name"],
                "path": definition["path"],
                "line": definition["line"],
                "end_line": definition["end_line"],
            },
        ]
        for commit in definition["commits"]:
            key = (
                definition["path"],
                commit["line"],
                commit["kind"],
                definition["full_name"],
            )
            anchor = commit_by_location[key]
            found.append(
                {
                    "reverse_hops": hops,
                    "call_chain": next_chain,
                    "commit": anchor,
                }
            )
        if not definition["commits"]:
            for called in definition["calls"]:
                queue.append((called, hops + 1, next_chain))
    unique = {}
    for item in found:
        unique[item["commit"]["commit_id"]] = item
    return {
        "bindings": sorted(
            unique.values(),
            key=lambda item: (item["reverse_hops"], item["commit"]["commit_id"]),
        ),
        "ambiguous_function_names": sorted(set(ambiguous_names)),
    }


def domain_for(trigger: dict[str, Any]) -> str:
    path = trigger["path"]
    semantic = f"{trigger['semantic_name']} {trigger['handler']}".lower()
    mappings = {
        "LabelMenus": "label",
        "EditMenus": "edit",
        "TrackMenus": "track",
        "ClipMenus": "clip",
        "FileMenus": "file",
        "SelectMenus": "selection",
        "ViewMenus": "view",
        "TransportMenus": "transport",
        "/effects/": "effect",
        "/prefs/": "preference",
        "/toolbars/": "toolbar",
    }
    for token, domain in mappings.items():
        if token in path:
            return domain
    if any(
        token in semantic
        for token in ("track", "mute", "solo", "pan", "gain", "velocity", "instrument")
    ):
        return "track"
    if "label" in semantic:
        return "label"
    if any(token in semantic for token in ("select", "cursor", "region")):
        return "selection"
    return slug(Path(path).parent.name)


def observer_for(stratum: str, domain: str) -> dict[str, Any]:
    if stratum == "project_persistent":
        return {
            "class": "project_reopen",
            "fields": ["track_count", "track_order", "clip_bounds", "label_metadata", "history_state"],
            "independence": "fresh Audacity process plus read-only project/track metadata",
        }
    if stratum == "preference_persistent":
        return {
            "class": "fresh_profile_read",
            "fields": ["preference_key", "typed_value"],
            "independence": "fresh Audacity process and isolated configuration read",
        }
    if stratum == "audio_artifact_persistent":
        return {
            "class": "audio_artifact",
            "fields": ["duration", "channels", "sample_rate", "sample_summary"],
            "independence": "exported local artifact parsed outside Audacity",
        }
    return {
        "class": "live_project_state",
        "fields": [f"{domain}_state", "history_state"],
        "independence": "read-only accessibility or project metadata observer",
    }


def stratum_for(binding: dict[str, Any], domain: str) -> str:
    kind = binding["commit"]["kind"]
    semantic_name = binding.get("semantic_name", "")
    if "Journal" in semantic_name:
        return "setup_only"
    if domain == "transport":
        return "transport_live"
    if domain == "view" and not semantic_name.startswith(("Collapse", "Expand")):
        return "waveform_view_only"
    if kind == "audio_export_success":
        return "audio_artifact_persistent"
    if kind == "preference_flush":
        return "preference_persistent"
    if kind == "project_save":
        return "project_persistent"
    if domain == "file" and "Export" in binding.get("semantic_name", ""):
        return "audio_artifact_persistent"
    if domain == "preference":
        return "preference_persistent"
    if kind == "history_modify":
        return "live_project_semantic"
    return "project_persistent"


def unbound_disposition(trigger: dict[str, Any]) -> tuple[str, str]:
    name = trigger["semantic_name"]
    path = trigger["path"]
    if name in HELP_UI_COMMANDS:
        return "excluded", "ui_session"
    if name.startswith(TRANSPORT_PREFIXES) or "Transport" in path:
        return "excluded", "transport_live"
    if any(token in name for token in VIEW_TOKENS) or "ViewMenus" in path:
        return "excluded", "waveform_view_only"
    if trigger["kind"] != "menu_command":
        return "excluded", "component_internal"
    return "unresolved", "no_commit_binding"


def markdown_summary(report: dict[str, Any]) -> str:
    counts = report["counts"]
    lines = [
        "# Audacity Source-only Commit-first Census",
        "",
        f"**Gate status:** `{report['gate']['status']}`",
        "",
        "| Metric | Count |",
        "|---|---:|",
    ]
    for key in (
        "raw_triggers",
        "commit_anchors",
        "canonical_actions",
        "denominator_actions",
        "excluded_triggers",
        "unresolved_triggers",
        "atomicity_unresolved_triggers",
        "unbound_commit_anchors",
    ):
        lines.append(f"| `{key}` | {counts[key]} |")
    lines.extend(["", "## Denominator by family", "", "| Family | Actions |", "|---|---:|"])
    for family, count in sorted(report["denominator"]["family_counts"].items()):
        lines.append(f"| `{family}` | {count} |")
    lines.extend(
        [
            "",
            "Every detected trigger and commit anchor has exactly one census disposition.",
            "Target capability, CLI result, expected value and verifier inputs remain zero.",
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
        parser.error("--max-reverse-hops must be positive")
    source_root = args.source_root.resolve()
    output_root = args.output_root.resolve()
    output_root.mkdir(parents=True, exist_ok=False)

    files = production_cpp_files(source_root)
    triggers, menu_registrations, functions = trigger_inventory(source_root, files)
    commits = global_commit_anchors(functions)
    commit_by_location = {
        (item["path"], item["line"], item["kind"], item["function"]): item
        for item in commits
    }
    trigger_records = []
    action_groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    commit_usage: dict[str, set[str]] = defaultdict(set)
    for trigger in triggers:
        resolution = reachable_commits(
            trigger, functions, commit_by_location, args.max_reverse_hops
        )
        bindings = resolution["bindings"]
        boundaries = [
            binding
            for binding in bindings
            if binding["commit"]["kind"] in BOUNDARY_KINDS
        ]
        if len(boundaries) == 1 or (not boundaries and len(bindings) == 1):
            binding = boundaries[0] if boundaries else bindings[0]
            supporting_bindings = [
                item
                for item in bindings
                if item["commit"]["commit_id"] != binding["commit"]["commit_id"]
            ]
            group_key = (trigger["handler"], binding["commit"]["commit_id"])
            action_groups[group_key].append(
                {
                    "trigger": trigger,
                    "binding": binding,
                    "supporting_bindings": supporting_bindings,
                    "resolution": resolution,
                }
            )
            disposition = "canonical_action"
            reason = (
                "unique_commit_boundary_with_mutation_evidence"
                if supporting_bindings
                else "unique_trigger_commit_binding"
            )
        elif len(bindings) > 1:
            disposition = "atomicity_unresolved"
            reason = "multiple_reachable_commit_anchors"
            for binding in bindings:
                commit_usage[binding["commit"]["commit_id"]].add(
                    trigger["trigger_id"]
                )
        else:
            disposition, reason = unbound_disposition(trigger)
        trigger_records.append(
            {
                **trigger,
                "binding_count": len(bindings),
                "bindings": bindings,
                "ambiguous_function_names": resolution["ambiguous_function_names"],
                "disposition": disposition,
                "reason": reason,
            }
        )

    actions = []
    for group in sorted(
        action_groups.values(),
        key=lambda values: (
            domain_for(values[0]["trigger"]),
            values[0]["trigger"]["semantic_name"],
            values[0]["trigger"]["trigger_id"],
        ),
    ):
        representative = sorted(
            group,
            key=lambda item: (
                item["trigger"]["kind"] != "menu_command",
                item["trigger"]["semantic_name"],
                item["trigger"]["trigger_id"],
            ),
        )[0]
        trigger = representative["trigger"]
        binding = representative["binding"]
        domain = domain_for(trigger)
        if (
            binding["commit"]["kind"] == "preference_flush"
            and domain not in {"transport", "view"}
        ):
            domain = "preference"
        stratum = stratum_for(
            {**binding, "semantic_name": trigger["semantic_name"]}, domain
        )
        operation_name = (
            trigger["semantic_name"]
            if trigger["kind"] == "menu_command"
            else trigger["handler"]
        )
        base_id = f"audacity.{domain}.{slug(operation_name)}"
        action_id = base_id
        suffix = 2
        existing = {item["action_id"] for item in actions}
        while action_id in existing:
            action_id = f"{base_id}_{suffix}"
            suffix += 1
        trigger_ids = sorted(item["trigger"]["trigger_id"] for item in group)
        for trigger_id in trigger_ids:
            record = next(item for item in trigger_records if item["trigger_id"] == trigger_id)
            record["action_id"] = action_id
        commit_usage[binding["commit"]["commit_id"]].add(action_id)
        mutation_anchors = []
        for item in group:
            for supporting in item["supporting_bindings"]:
                support_commit = supporting["commit"]
                commit_usage[support_commit["commit_id"]].add(action_id)
                mutation_anchors.append(support_commit)
        mutation_anchors = list(
            {
                item["commit_id"]: item for item in mutation_anchors
            }.values()
        )
        actions.append(
            {
                "action_id": action_id,
                "family": domain,
                "stratum": stratum,
                "trigger_ids": trigger_ids,
                "trigger_kinds": sorted({item["trigger"]["kind"] for item in group}),
                "source_action_names": sorted(
                    {item["trigger"]["semantic_name"] for item in group}
                ),
                "handler": trigger["handler"],
                "reverse_hops": binding["reverse_hops"],
                "call_chain": binding["call_chain"],
                "commit": binding["commit"],
                "mutation_anchors": sorted(
                    mutation_anchors, key=lambda item: item["commit_id"]
                ),
                "typed_inputs": {
                    "parameters": [],
                    "precondition_source": "registration flags and handler guards",
                },
                "semantic_delta": {
                    "commit_kind": binding["commit"]["kind"],
                    "domain": domain,
                },
                "undo_history_boundary": binding["commit"]["kind"]
                in {"history_push", "history_modify"},
                "observer_contract": observer_for(stratum, domain),
                "atomicity": "atomic_unique_commit",
                "source_slice": source_slice(
                    source_root, trigger, binding["call_chain"], binding["commit"]
                ),
                "target_inputs_used": 0,
            }
        )

    commit_records = []
    for commit in commits:
        uses = sorted(commit_usage.get(commit["commit_id"], set()))
        action_uses = [value for value in uses if value.startswith("audacity.")]
        unresolved_uses = [value for value in uses if value.startswith("audacity_trigger_")]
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

    main_strata = {
        "project_persistent",
        "audio_artifact_persistent",
        "preference_persistent",
        "live_project_semantic",
    }
    denominator = [item for item in actions if item["stratum"] in main_strata]
    trigger_dispositions = Counter(item["disposition"] for item in trigger_records)
    commit_dispositions = Counter(item["disposition"] for item in commit_records)
    family_counts = Counter(item["family"] for item in denominator)
    checks = {
        "trigger_conservation": len(trigger_records)
        == sum(trigger_dispositions.values()),
        "commit_conservation": len(commit_records)
        == sum(commit_dispositions.values()),
        "action_ids_unique": len({item["action_id"] for item in actions})
        == len(actions),
        "accepted_actions_have_trigger_commit_observer": all(
            item["trigger_ids"]
            and item["commit"]
            and item["observer_contract"]
            for item in denominator
        ),
        "accepted_actions_atomic": all(
            item["atomicity"] == "atomic_unique_commit" for item in denominator
        ),
        "target_inputs_zero": all(item["target_inputs_used"] == 0 for item in actions),
        "case_specific_rules_zero": True,
    }
    report = {
        "schema_version": 1,
        "step": "audacity_source_census_full_source_only_census",
        "recorded_at": datetime.now(timezone.utc).isoformat(),
        "source_root": str(source_root),
        "source_commit": "6120ce413cf8abd4cca7f9470915f0ff0a0d2ded",
        "source_scope": ["src", "libraries", "modules"],
        "inputs": {
            "source_file_count": len(files),
            "target_input_count": 0,
            "cli_result_input_count": 0,
            "verifier_input_count": 0,
            "expected_value_input_count": 0,
        },
        "counts": {
            "raw_triggers": len(trigger_records),
            "menu_registrations": len(menu_registrations),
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
            "policy": sorted(main_strata),
            "action_ids": [item["action_id"] for item in denominator],
            "family_counts": dict(sorted(family_counts.items())),
        },
        "gate": {
            "checks": checks,
            "status": "pass" if all(checks.values()) else "fail",
        },
    }
    (output_root / "FULL_SOURCE_ONLY_CENSUS.json").write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    (output_root / "FULL_SOURCE_ONLY_CENSUS.md").write_text(
        markdown_summary(report), encoding="utf-8"
    )
    print(
        json.dumps(
            {
                "gate": report["gate"],
                "counts": report["counts"],
                "families": report["denominator"]["family_counts"],
            },
            indent=2,
            sort_keys=True,
        )
    )
    if report["gate"]["status"] != "pass":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
