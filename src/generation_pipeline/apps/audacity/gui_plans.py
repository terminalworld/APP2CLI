#!/usr/bin/env python3

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
from typing import Any


PROJECT = Path(__file__).resolve().parents[1]


def project_path(path: Path) -> str:
    resolved = path.resolve()
    try:
        return resolved.relative_to(PROJECT.resolve()).as_posix()
    except ValueError:
        return str(resolved)

def read_json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"expected JSON object: {path}")
    return value


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def display_label(action: dict[str, Any]) -> str:
    trigger = next(
        item for item in action["source_slice"]["anchors"] if item["role"] == "trigger"
    )
    match = re.search(r"XXO\(\"([^\"]+)\"\)", trigger["text"])
    if not match:
        raise ValueError(f"source trigger has no XXO label: {action['action_id']}")
    return match.group(1).replace("&", "")


def observer_relation(action: dict[str, Any]) -> str:
    names = " ".join(action["source_action_names"])
    if "Remove" in names:
        return "track_count_decreases"
    if "Unmute" in names:
        return "all_tracks_mute_false"
    if "MuteAll" in names:
        return "all_tracks_mute_true"
    if "Mute" in names:
        return "selected_tracks_mute_true"
    if "Resample" in names:
        return "project_changed_with_resample_history_commit"
    return "source_declared_semantic_delta"


def dialog_recipe(action: dict[str, Any], probes: list[dict[str, Any]]) -> dict[str, Any] | None:
    menu_name = display_label(action)
    matching = [probe for probe in probes if probe.get("menu_name") == menu_name]
    if not matching:
        return None
    probe = matching[0]
    numeric_values = sorted(
        {
            int(node["name"])
            for node in probe.get("dialog_nodes", [])
            if node.get("role") == "menu item" and str(node.get("name", "")).isdigit()
        }
    )
    setters = []
    if numeric_values:
        setters.append(
            {
                "selector": {"role": "menu item", "name": str(numeric_values[0])},
                "action": "click",
                "value_source": "source-dialog-enum",
            }
        )
    return {
        "name": probe["dialog_name"],
        "setters": setters,
        "commit_selector": {"role": "push button", "name": "OK"},
        "schema_source": str(probe.get("step", "audacity_qualification_dialog_probe")),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--cohort", type=Path, required=True)
    parser.add_argument("--seed-project", type=Path, required=True)
    parser.add_argument("--dialog-probe", type=Path, action="append", default=[])
    parser.add_argument("--accessibility-probe", type=Path)
    parser.add_argument("--output-root", type=Path, required=True)
    args = parser.parse_args()
    cohort = read_json(args.cohort)
    if cohort.get("gate", {}).get("status") != "pass":
        raise ValueError("trial cohort gate has not passed")
    seed = args.seed_project.resolve()
    if not seed.is_file():
        raise FileNotFoundError(seed)
    probes = [read_json(path) for path in args.dialog_probe]
    accessibility = (
        read_json(args.accessibility_probe)
        if args.accessibility_probe is not None
        else None
    )
    top_menus = {
        str(node.get("name"))
        for node in (accessibility or {}).get("nodes", [])
        if node.get("role") == "menu"
        and node.get("name")
        and isinstance(node.get("bounds"), dict)
        and node["bounds"].get("width", 0) > 1
    }
    label_by_name = {}
    for action in cohort["trials"]:
        for name in action["source_action_names"]:
            label_by_name[name] = display_label(action)
    output_root = args.output_root.resolve()
    output_root.mkdir(parents=True, exist_ok=False)
    plans = []
    for action in cohort["trials"]:
        names = action["source_action_names"]
        parent_candidates = {
            action["family"].title(),
            action["family"].title() + "s",
        }
        parent_menu_names = sorted(top_menus & parent_candidates)
        prelude = []
        if any("UnmuteAll" in name for name in names):
            inverse = label_by_name.get("MuteAllTracks")
            if not inverse:
                raise ValueError("UnmuteAll trial lacks source-fixed MuteAll inverse seed action")
            prelude.append(
                {
                    "kind": "menu_action",
                    "selector": {"role": "menu item", "name": inverse},
                    "parent_menu_names": parent_menu_names,
                    "purpose": "construct source-required muted pre-state before formal target run",
                }
            )
        plan = {
            "schema_version": 1,
            "action_id": action["action_id"],
            "family": action["family"],
            "stratum": action["stratum"],
            "source_action_names": names,
            "source_slice": action["source_slice"],
            "seed": {
                "path": project_path(seed),
                "sha256": file_sha256(seed),
                "kind": "GUI-generated synthetic local tone project",
            },
            "seed_prelude": prelude,
            "target": {
                "kind": "menu_action",
                "selector": {"role": "menu item", "name": display_label(action)},
                "parent_menu_names": parent_menu_names,
                "dialog": dialog_recipe(action, probes),
            },
            "observer_obligation": {
                "command": "GetInfo: Type=Tracks Format=JSON",
                "relation": observer_relation(action),
                "fields_only": ["name", "focused", "selected", "kind", "mute", "solo", "pan", "volume"],
                "expected_values_embedded": False,
            },
            "coverage_policy": {
                "minimum_action_slice_line_rate": 0.5,
                "maximum_generation_attempts": 3,
                "fresh_formal_runs_after_qualification": 1,
            },
            "provenance": {
                "source_only": True,
                "target_capability_inputs": 0,
                "cli_result_inputs": 0,
                "verifier_inputs": 0,
                "gui_post_state_inputs": 0,
            },
        }
        path = output_root / f"{action['action_id'].replace('.', '_')}.json"
        path.write_text(json.dumps(plan, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        plans.append({"action_id": action["action_id"], "path": project_path(path)})
    manifest = {
        "schema_version": 1,
        "status": "generated_expected_free_gui_plans",
        "recorded_at": datetime.now(timezone.utc).isoformat(),
        "cohort": project_path(args.cohort),
        "membership_sha256": cohort["membership_sha256"],
        "plan_count": len(plans),
        "plans": plans,
        "leakage_checks": {
            "target_inputs_zero": True,
            "verifier_inputs_zero": True,
            "expected_values_embedded": False,
        },
    }
    (output_root / "GUI_PLAN_MANIFEST.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(json.dumps(manifest, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
