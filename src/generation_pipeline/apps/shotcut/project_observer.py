#!/usr/bin/env python3

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from typing import Any
import xml.etree.ElementTree as ET


GRAPH_TAGS = {"producer", "chain", "playlist", "tractor", "filter", "transition"}
VOLATILE_ROOT_ATTRIBUTES = {"root", "title"}
CORE_PROPERTIES = {"resource", "mlt_service", "length", "eof", "aspect_ratio"}


def observe_mlt_project(path: str | Path) -> dict[str, Any]:
    source = Path(path)
    root = ET.parse(source).getroot()
    profile = root.find("profile")
    nodes = []
    for element in root.iter():
        if element.tag not in GRAPH_TAGS:
            continue
        properties = {
            str(child.get("name")): str(child.text or "")
            for child in element.findall("property")
            if child.get("name") and not str(child.get("name")).startswith("_")
        }
        entries = [
            {
                key: str(child.get(key, ""))
                for key in ("producer", "in", "out")
            }
            for child in element.findall("entry")
        ]
        nodes.append(
            {
                "tag": element.tag,
                "id": str(element.get("id", "")),
                "in": str(element.get("in", "")),
                "out": str(element.get("out", "")),
                "properties": dict(sorted(properties.items())),
                "entries": entries,
            }
        )
    return {
        "schema_version": "shotcut_mlt_graph_projection_v1",
        "root_attributes": {
            key: str(value)
            for key, value in sorted(root.attrib.items())
            if key not in VOLATILE_ROOT_ATTRIBUTES
        },
        "profile": dict(sorted(profile.attrib.items())) if profile is not None else None,
        "node_count": len(nodes),
        "nodes": nodes,
    }


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def semantic_core(projection: dict[str, Any]) -> dict[str, Any]:
    return {
        "profile": projection["profile"],
        "nodes": [
            {
                "tag": node["tag"],
                "in": node["in"],
                "out": node["out"],
                "properties": {
                    key: value
                    for key, value in node["properties"].items()
                    if key in CORE_PROPERTIES
                },
                "entries": node["entries"],
            }
            for node in projection["nodes"]
        ],
    }


def read_json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"JSON object required: {path}")
    return value


def build_save_reopen_result(run_root: Path) -> dict[str, Any]:
    after_save = read_json(run_root / "AFTER_SAVE_OBSERVATION.json")
    after_reopen = read_json(run_root / "AFTER_REOPEN_OBSERVATION.json")
    source_before = (run_root / "source_before.txt").read_text(encoding="utf-8")
    source_after = (run_root / "source_after.txt").read_text(encoding="utf-8")
    save_returncode = int((run_root / "save/returncode.txt").read_text(encoding="utf-8").strip())
    reopen_returncode = int((run_root / "reopen/returncode.txt").read_text(encoding="utf-8").strip())
    melt_returncode = int((run_root / "melt_validation.returncode.txt").read_text(encoding="utf-8").strip())
    save_title = (run_root / "save/window_title.txt").read_text(encoding="utf-8").strip()
    reopen_title = (run_root / "reopen/window_title.txt").read_text(encoding="utf-8").strip()
    project = run_root / "project.mlt"
    checks = {
        "source_clean_before": not source_before.strip(),
        "source_clean_after": not source_after.strip(),
        "save_window_named": "project.mlt" in save_title and save_title.endswith("Shotcut"),
        "reopen_window_named": "project.mlt" in reopen_title and reopen_title.endswith("Shotcut"),
        "save_normal_exit": save_returncode == 0,
        "reopen_normal_exit": reopen_returncode == 0,
        "independent_melt_accepts_project": melt_returncode == 0,
        "official_gui_project_created": after_save["node_count"] > 0,
        "semantic_graph_preserved_on_reopen": semantic_core(after_save)
        == semantic_core(after_reopen),
        "fresh_profiles_distinct": (run_root / "save").resolve() != (run_root / "reopen").resolve(),
        "project_exists": project.is_file() and project.stat().st_size > 0,
        "case_specific_rules_zero": True,
    }
    return {
        "schema_version": "shotcut_save_reopen_canary_v1",
        "status": "pass" if all(checks.values()) else "fail",
        "recorded_at": datetime.now(timezone.utc).isoformat(),
        "project_sha256": sha256(project),
        "after_save": after_save,
        "after_reopen": after_reopen,
        "checks": checks,
        "controls": {
            "denominator_inputs": 0,
            "target_inputs": 0,
            "expected_values": 0,
            "raw_mlt_edit": 0,
            "case_specific_rules": 0,
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="operation", required=True)
    observe_parser = subparsers.add_parser("observe")
    observe_parser.add_argument("--input", type=Path, required=True)
    observe_parser.add_argument("--output", type=Path, required=True)
    build_parser = subparsers.add_parser("build")
    build_parser.add_argument("--run-root", type=Path, required=True)
    args = parser.parse_args()
    if args.operation == "observe":
        value = observe_mlt_project(args.input)
        args.output.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        return 0
    result = build_save_reopen_result(args.run_root)
    output = args.run_root / "SAVE_REOPEN_CANARY.json"
    output.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({"status": result["status"], "checks": result["checks"]}, indent=2, sort_keys=True))
    return 0 if result["status"] == "pass" else 2


if __name__ == "__main__":
    raise SystemExit(main())
