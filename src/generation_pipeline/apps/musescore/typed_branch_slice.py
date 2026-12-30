#!/usr/bin/env python3

from __future__ import annotations

import argparse
import json
from pathlib import Path


def read_json(path: Path) -> dict:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"expected JSON object: {path}")
    return value


def expand_ranges(ranges: list[list[int]]) -> list[int]:
    lines = set()
    for item in ranges:
        if not isinstance(item, list) or len(item) != 2:
            raise ValueError("source ranges must be [start,end]")
        start, end = map(int, item)
        if start <= 0 or end < start:
            raise ValueError("invalid source range")
        lines.update(range(start, end + 1))
    return sorted(lines)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--contract", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--action-id", action="append")
    args = parser.parse_args()
    contract = read_json(args.contract.resolve())
    if contract.get("controls") != {
        "dynamic_results": 0,
        "expected_values": 0,
        "target_inputs": 0,
        "case_specific_rules": 0,
    }:
        raise ValueError("typed branch contract controls are not source-only")
    output_root = args.output_root.resolve()
    output_root.mkdir(parents=True, exist_ok=False)
    records = []
    requested = set(args.action_id or [])
    selected_records = [
        record
        for record in contract["records"]
        if not requested or record["action_id"] in requested
    ]
    if requested and {record["action_id"] for record in selected_records} != requested:
        raise ValueError("requested action ID is outside the typed branch contract")
    for record in selected_records:
        original = read_json(Path(record["original_slice"]).resolve())
        if original["action_id"] != record["action_id"]:
            raise ValueError("typed branch contract action mismatch")
        lines_by_path = {}
        phases = {key: [] for key in ("registration", "dispatch", "handler", "commit")}
        for phase in ("registration", "dispatch"):
            for item in original["phases"][phase]:
                lines = sorted(set(map(int, item["lines"])))
                lines_by_path.setdefault(item["path"], set()).update(lines)
                phases[phase].append({"path": item["path"], "lines": lines})
        for region in record["handler_regions"]:
            lines = expand_ranges(region["ranges"])
            lines_by_path.setdefault(region["path"], set()).update(lines)
            phases["handler"].append({"path": region["path"], "lines": lines})
        for item in record["commit_lines"]:
            lines = sorted(set(map(int, item["lines"])))
            if not lines or any(line <= 0 for line in lines):
                raise ValueError("commit lines must be positive")
            lines_by_path.setdefault(item["path"], set()).update(lines)
            phases["commit"].append({"path": item["path"], "lines": lines})
        result = {
            "schema_version": "musescore_typed_element_branch_slice_v1",
            "action_id": record["action_id"],
            "semantic_operation": original["semantic_operation"],
            "typed_input": {
                **original.get("typed_input", {}),
                "selection_kind": record["selection_kind"],
            },
            "lines_by_path": {
                path: sorted(lines) for path, lines in sorted(lines_by_path.items())
            },
            "phases": phases,
            "source_rationale": record["source_rationale"],
            "controls": {
                "target_inputs": 0,
                "expected_values": 0,
                "dynamic_results": 0,
                "case_specific_rules": 0,
            },
        }
        path = output_root / record["action_id"].replace(".", "_") / "ACTION_SLICE.json"
        path.parent.mkdir()
        path.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        records.append({"action_id": record["action_id"], "action_slice": str(path)})
    print(json.dumps({"status": "pass", "records": records}, indent=2))


if __name__ == "__main__":
    main()
