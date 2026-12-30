from __future__ import annotations

from pathlib import Path
import re
from typing import Any

def _matching_lines(lines: list[str], start: int, end: int, patterns: list[str]) -> set[int]:
    result = set()
    for number in range(start, end + 1):
        text = lines[number - 1]
        if any(re.search(pattern, text) for pattern in patterns):
            result.add(number)
    return result


def _cmd_add_text_branch_lines(
    lines: list[str], start: int, end: int, input_variants: list[str]
) -> set[int]:
    tids = {
        match
        for value in input_variants
        for match in re.findall(r"Tid::([A-Z_]+)", value)
    }
    if len(tids) != 1:
        raise ValueError(f"cmdAddText must bind one Tid enum, resolved={sorted(tids)}")
    target = tids.pop()
    switch_line = next(
        number
        for number in range(start, end + 1)
        if re.search(r"switch\s*\(\s*tid\s*\)", lines[number - 1])
    )
    case_line = next(
        number
        for number in range(switch_line + 1, end + 1)
        if re.search(rf"case\s+Tid::{re.escape(target)}\s*:", lines[number - 1])
    )
    branch_start = case_line
    while branch_start > switch_line + 1 and re.search(
        r"case\s+Tid::[A-Z_]+\s*:", lines[branch_start - 2]
    ):
        branch_start -= 1
    branch_end = next(
        number
        for number in range(case_line, end + 1)
        if "break;" in lines[number - 1]
    )
    tail_start = next(
        number
        for number in range(branch_end + 1, end + 1)
        if re.search(r"\bif\s*\(\s*s\s*\)", lines[number - 1])
    )
    return (
        set(range(start, switch_line + 1))
        | set(range(branch_start, branch_end + 1))
        | set(range(tail_start, end + 1))
    )


def build_musescore_action_slice(
    source_root: str | Path,
    packet: dict[str, Any],
    dispatch_inventory: dict[str, Any],
) -> dict[str, Any]:
    root = Path(source_root)
    if packet["semantic_operation"] != "padToggle":
        lines_by_path: dict[str, set[int]] = {}
        phases: dict[str, list[dict[str, Any]]] = {key: [] for key in ("registration", "dispatch", "handler", "commit")}
        for trigger in packet.get("trigger_evidence", []):
            path = trigger["path"]
            lines = {int(trigger["line"])}
            lines_by_path.setdefault(path, set()).update(lines)
            phases["registration"].append({"path": path, "lines": sorted(lines)})
        dispatch_by_id = {record["dispatch_id"]: record for record in dispatch_inventory["records"]}
        for binding in packet.get("binding_evidence", []):
            dispatch = dispatch_by_id[binding["dispatch_id"]]
            dispatch_lines = set(range(int(dispatch["start_line"]), int(dispatch["end_line"]) + 1))
            lines_by_path.setdefault(dispatch["path"], set()).update(dispatch_lines)
            phases["dispatch"].append({"path": dispatch["path"], "lines": sorted(dispatch_lines)})
            definition = binding["handler_definition"]
            if definition["method"] == "cmdAddText":
                source_lines = (root / definition["path"]).read_text(
                    encoding="utf-8", errors="replace"
                ).splitlines()
                handler_lines = _cmd_add_text_branch_lines(
                    source_lines,
                    int(definition["start_line"]),
                    int(definition["end_line"]),
                    packet.get("input_variants", []),
                )
            else:
                handler_lines = set(range(int(definition["start_line"]), int(definition["end_line"]) + 1))
            lines_by_path.setdefault(definition["path"], set()).update(handler_lines)
            phases["handler"].append({"path": definition["path"], "lines": sorted(handler_lines)})
            commit_by_path: dict[str, set[int]] = {}
            for anchor in binding.get("commit_evidence", []):
                commit_by_path.setdefault(anchor["path"], set()).add(int(anchor["line"]))
            for path, commit_lines in commit_by_path.items():
                lines_by_path.setdefault(path, set()).update(commit_lines)
                phases["commit"].append({"path": path, "lines": sorted(commit_lines)})
        if not lines_by_path:
            raise ValueError("source packet has no registration/dispatch/handler slice")
        return {
            "schema_version": "musescore_action_source_slice_v2",
            "action_id": packet["action_id"],
            "semantic_operation": packet["semantic_operation"],
            "typed_input": {"action_codes": packet.get("action_codes", [])},
            "lines_by_path": {path: sorted(lines) for path, lines in sorted(lines_by_path.items())},
            "phases": phases,
            "controls": {"target_inputs": 0, "expected_values": 0, "case_specific_rules": 0},
        }
    from generation_pipeline.apps.musescore.duration_semantics import duration_semantics_from_source_packet

    semantic = duration_semantics_from_source_packet(packet)
    lines_by_path: dict[str, set[int]] = {}
    phases: dict[str, list[dict[str, Any]]] = {key: [] for key in ("registration", "dispatch", "handler", "commit")}

    trigger_path = "mscore/shortcut.cpp"
    trigger_lines = set()
    trigger_source = (root / trigger_path).read_text(encoding="utf-8").splitlines()
    for trigger in packet["trigger_evidence"]:
        line = int(trigger["line"])
        end = min(len(trigger_source), line + 14)
        for number in range(line, end + 1):
            trigger_lines.add(number)
            if number > line and trigger_source[number - 1].strip() == "},":
                break
    lines_by_path.setdefault(trigger_path, set()).update(trigger_lines)
    phases["registration"].append({"path": trigger_path, "lines": sorted(trigger_lines)})

    dispatch_by_id = {record["dispatch_id"]: record for record in dispatch_inventory["records"]}
    for binding in packet["binding_evidence"]:
        dispatch = dispatch_by_id[binding["dispatch_id"]]
        dispatch_lines = set(range(int(dispatch["start_line"]), int(dispatch["end_line"]) + 1))
        lines_by_path.setdefault(dispatch["path"], set()).update(dispatch_lines)
        phases["dispatch"].append({"path": dispatch["path"], "lines": sorted(dispatch_lines)})

        definition = binding["handler_definition"]
        path = definition["path"]
        source = (root / path).read_text(encoding="utf-8").splitlines()
        start = int(definition["start_line"])
        end = int(definition["end_line"])
        handler_lines = {start, end}
        case_pattern = rf"case\s+Pad::{re.escape(semantic['pad_enum'])}\s*:"
        case_start = next(
            number for number in range(start, end + 1)
            if re.search(case_pattern, source[number - 1])
        )
        for number in range(case_start, end + 1):
            handler_lines.add(number)
            if number > case_start and "break;" in source[number - 1]:
                break
        handler_lines.update(
            _matching_lines(
                source,
                start,
                end,
                [
                    r"switch\s*\(p\)",
                    r"if\s*\(p\s*>=\s*Pad::NOTE00",
                    r"_is\.setDots\(0\)",
                    r"if\s*\(selection\(\)\.isSingle\(\)\)",
                    r"Element\* e = selection\(\)\.element\(\)",
                    r"ChordRest\* cr = InputState::chordRest\(e\)",
                    r"if\s*\(cr\)\s*\{",
                    r"crs\.push_back\(cr\)",
                    r"for\s*\(ChordRest\* cr : crs\)",
                    r"cr->isChord\(\).*isGrace",
                    r"undoChangeChordRestLen\(",
                    r"changeCRlen\(",
                ],
            )
        )
        lines_by_path.setdefault(path, set()).update(handler_lines)
        phases["handler"].append({"path": path, "lines": sorted(handler_lines)})
        commit_lines = {
            int(anchor["line"])
            for anchor in binding["commit_evidence"]
            if anchor["path"] == path
        }
        lines_by_path.setdefault(path, set()).update(commit_lines)
        phases["commit"].append({"path": path, "lines": sorted(commit_lines)})
    return {
        "schema_version": "musescore_action_source_slice_v1",
        "action_id": packet["action_id"],
        "semantic_operation": packet["semantic_operation"],
        "typed_input": semantic,
        "lines_by_path": {path: sorted(lines) for path, lines in sorted(lines_by_path.items())},
        "phases": phases,
        "controls": {"target_inputs": 0, "expected_values": 0, "case_specific_rules": 0},
    }


def action_slice_coverage(slice_record: dict[str, Any], lcov_path: str | Path, source_root: str | Path) -> dict[str, Any]:
    root = Path(source_root).as_posix().rstrip("/")
    coverage: dict[str, dict[int, int]] = {}
    current = None
    for line in Path(lcov_path).read_text(encoding="utf-8", errors="replace").splitlines():
        if line.startswith("SF:"):
            source = line[3:].rstrip("/")
            prefix = root + "/"
            current = source[len(prefix) :] if source.startswith(prefix) else None
        elif current is not None and line.startswith("DA:"):
            number, hits, *_ = line[3:].split(",")
            coverage.setdefault(current, {})[int(number)] = int(hits)
    eligible = []
    covered = []
    holes = []
    for path, lines in slice_record["lines_by_path"].items():
        file_coverage = coverage.get(path, {})
        for number in lines:
            if number not in file_coverage:
                continue
            item = {"path": path, "line": number, "hits": file_coverage[number]}
            eligible.append(item)
            if file_coverage[number] > 0:
                covered.append(item)
            else:
                holes.append(item)
    percent = 100.0 * len(covered) / len(eligible) if eligible else 0.0
    return {
        "schema_version": "musescore_action_slice_coverage_v1",
        "action_id": slice_record["action_id"],
        "executable_lines": len(eligible),
        "covered_lines": len(covered),
        "line_coverage_pct": percent,
        "coverage_holes": holes,
    }
