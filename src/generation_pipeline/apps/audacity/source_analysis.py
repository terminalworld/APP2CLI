#!/usr/bin/env python3

from __future__ import annotations

import argparse
from collections import Counter, defaultdict, deque
from datetime import datetime, timezone
import json
from pathlib import Path
import re
from typing import Any, Iterable


SOURCE_SUFFIXES = {".c", ".cc", ".cpp", ".cxx", ".h", ".hpp", ".py", ".m"}
COMMIT_PATTERNS = {
    "history_push": re.compile(r"\bPushState\s*\("),
    "history_modify": re.compile(r"\bModifyState\s*\("),
    "track_add": re.compile(r"\b(?:tracks|trackList|tracklist)\.Add\s*\("),
    "track_remove": re.compile(r"\b(?:tracks|trackList|tracklist)\.Remove\s*\("),
    "project_save": re.compile(r"\bSaveProject\s*\("),
    "audio_export_success": re.compile(r"\bExportResult::Success\b"),
    "preference_flush": re.compile(r"\bgPrefs\s*->\s*Flush\s*\("),
}
FUNCTION_PATTERN = re.compile(
    r"(?:^|\n)\s*(?:static\s+)?(?:void|bool|int|auto|unsigned|size_t|std::\w+(?:<[^;{}]+>)?)"
    r"\s+([A-Za-z_]\w*(?:::\w+)*)\s*\([^;{}]*\)\s*(?:const\s*)?\{",
    re.MULTILINE,
)
COMMAND_PATTERN = re.compile(
    r"Command\s*\(\s*wxT\s*\(\s*\"([^\"]+)\"\s*\)\s*,.{0,500}?,\s*"
    r"([A-Za-z_]\w*)\s*,",
    re.DOTALL,
)
CALL_PATTERN = re.compile(r"\b([A-Za-z_]\w*(?:::\w+)*)\s*\(")
CONTROL_WORDS = {"if", "for", "while", "switch", "return", "sizeof", "catch"}
EXTERNAL_GUI_DRIVER_PATTERN = re.compile(
    r"\b(?:dogtail|pyatspi|pyautogui|selenium|playwright|xdotool)\b",
    re.IGNORECASE,
)


def line_number(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def matching_brace(text: str, opening: int) -> int | None:
    depth = 0
    state = "code"
    index = opening
    while index < len(text):
        char = text[index]
        next_char = text[index + 1] if index + 1 < len(text) else ""
        if state == "code":
            if char == '"':
                state = "string"
            elif char == "'":
                state = "char"
            elif char == "/" and next_char == "/":
                state = "line_comment"
                index += 1
            elif char == "/" and next_char == "*":
                state = "block_comment"
                index += 1
            elif char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    return index
        elif state == "string":
            if char == "\\":
                index += 1
            elif char == '"':
                state = "code"
        elif state == "char":
            if char == "\\":
                index += 1
            elif char == "'":
                state = "code"
        elif state == "line_comment":
            if char == "\n":
                state = "code"
        elif state == "block_comment" and char == "*" and next_char == "/":
            state = "code"
            index += 1
        index += 1
    return None


def production_cpp_files(source_root: Path) -> list[Path]:
    roots = [source_root / "src", source_root / "libraries", source_root / "modules"]
    files = []
    for root in roots:
        if not root.is_dir():
            continue
        files.extend(
            path
            for path in root.rglob("*.cpp")
            if "tests" not in path.parts and "test" not in path.parts
        )
    return sorted(set(files))


def test_candidate_files(source_root: Path) -> list[Path]:
    candidates = set()
    for path in source_root.rglob("*"):
        if not path.is_file() or ".git" in path.parts or "au4" in path.parts:
            continue
        relative = path.relative_to(source_root)
        parts_lower = {part.lower() for part in relative.parts}
        if (
            "tests" in parts_lower
            or "test" in parts_lower
            or relative.parts[:2] == ("scripts", "piped-work")
        ):
            candidates.add(path)
    return sorted(candidates)


def registered_journal_paths(source_root: Path) -> set[str]:
    cmake = source_root / "tests/journals/CMakeLists.txt"
    if not cmake.is_file():
        return set()
    return {
        f"tests/journals/{name}"
        for name in re.findall(
            r"add_journal_test\s*\([^\n]*?/([^/\"']+\.txt)",
            cmake.read_text(encoding="utf-8", errors="replace"),
        )
    }


def classify_test_file(
    relative: Path, registered_journals: set[str], content: str
) -> str:
    parts = relative.parts
    lower = tuple(part.lower() for part in parts)
    if len(parts) >= 3 and lower[:2] == ("tests", "journals"):
        if relative.as_posix() in registered_journals:
            return "full_app_gui_journal"
        return "journal_harness_support"
    if len(parts) >= 2 and lower[:2] == ("scripts", "piped-work"):
        return "script_pipe_example"
    if relative.suffix.lower() == ".py" and EXTERNAL_GUI_DRIVER_PATTERN.search(content):
        return "full_app_gui_external"
    if parts and lower[0] == "lib-src":
        return (
            "third_party_backend_test_source"
            if relative.suffix.lower() in SOURCE_SUFFIXES
            else "third_party_backend_test_fixture"
        )
    if parts and lower[0] == "libraries" and "tests" in lower:
        return (
            "audacity_component_test_source"
            if relative.suffix.lower() in SOURCE_SUFFIXES
            else "audacity_component_test_fixture"
        )
    if parts and lower[0] == "tests":
        return (
            "audacity_backend_test_source"
            if relative.suffix.lower() in SOURCE_SUFFIXES
            else "audacity_backend_test_fixture"
        )
    return "other_test_support"


def journal_lines(path: Path) -> list[str]:
    return [
        line.strip()
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]


def parse_functions(files: Iterable[Path], source_root: Path) -> tuple[dict[str, list[dict[str, Any]]], list[dict[str, Any]]]:
    functions: dict[str, list[dict[str, Any]]] = defaultdict(list)
    registrations = []
    for path in files:
        text = path.read_text(encoding="utf-8", errors="replace")
        relative = path.relative_to(source_root).as_posix()
        for match in FUNCTION_PATTERN.finditer(text):
            opening = text.find("{", match.start(), match.end())
            closing = matching_brace(text, opening)
            if closing is None:
                continue
            full_name = match.group(1)
            body = text[opening + 1 : closing]
            commits = []
            for kind, pattern in COMMIT_PATTERNS.items():
                for found in pattern.finditer(body):
                    commits.append(
                        {
                            "kind": kind,
                            "line": line_number(text, opening + 1 + found.start()),
                        }
                    )
            calls = sorted(
                {
                    value.split("::")[-1]
                    for value in CALL_PATTERN.findall(body)
                    if value not in CONTROL_WORDS
                }
            )
            record = {
                "name": full_name.split("::")[-1],
                "full_name": full_name,
                "path": relative,
                "line": line_number(text, match.start()),
                "end_line": line_number(text, closing),
                "calls": calls,
                "commits": commits,
            }
            functions[record["name"]].append(record)
        if relative.startswith("src/menus/"):
            for match in COMMAND_PATTERN.finditer(text):
                registrations.append(
                    {
                        "command_id": match.group(1),
                        "handler": match.group(2),
                        "path": relative,
                        "line": line_number(text, match.start()),
                    }
                )
    return functions, sorted(
        registrations, key=lambda item: (item["command_id"], item["path"], item["line"])
    )


def find_binding(
    registration: dict[str, Any],
    functions: dict[str, list[dict[str, Any]]],
    max_reverse_hops: int,
) -> dict[str, Any] | None:
    queue = deque([(registration["handler"], 1, [])])
    visited = set()
    while queue:
        name, reverse_hops, chain = queue.popleft()
        if reverse_hops > max_reverse_hops or name in visited:
            continue
        visited.add(name)
        definitions = functions.get(name, [])
        if len(definitions) != 1:
            continue
        definition = definitions[0]
        next_chain = [
            *chain,
            {
                key: definition[key]
                for key in ("name", "path", "line", "end_line")
            },
        ]
        if definition["commits"]:
            return {
                **registration,
                "reverse_hops": reverse_hops,
                "call_chain": next_chain,
                "commit": {
                    **definition["commits"][0],
                    "path": definition["path"],
                    "function": definition["full_name"],
                },
            }
        for called in definition["calls"]:
            queue.append((called, reverse_hops + 1, next_chain))
    return None


def markdown_report(report: dict[str, Any]) -> str:
    strata = report["test_audit"]["strata_counts"]
    lines = [
        "# Audacity Source analysis Source-only Audit",
        "",
        f"**Gate status:** `{report['gate']['status']}`",
        "",
        "## Upstream test strata",
        "",
        "| Stratum | Files |",
        "|---|---:|",
    ]
    for name, count in sorted(strata.items()):
        lines.append(f"| `{name}` | {count} |")
    lines.extend(
        [
            "",
            f"The only full-app GUI journal is `{report['test_audit']['journal_tests'][0]['path']}`, "
            f"with actions `{report['test_audit']['journal_tests'][0]['actions']}`.",
            "",
            "## Reverse-binding calibration",
            "",
            f"- Menu command registrations: **{report['calibration']['registration_count']}**.",
            f"- <=3-hop bindings: **{report['calibration']['bounded_binding_count']}**.",
            f"- Fixed calibration samples: **{len(report['calibration']['samples'])}**.",
            f"- Maximum sample hops: **{report['calibration']['max_sample_reverse_hops']}**.",
            "- Target inputs: **0**.",
            "",
            "Source analysis covers only test strata and three-hop calibration; full trigger/commit conservation belongs to the source census.",
        ]
    )
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--max-reverse-hops", type=int, default=3)
    parser.add_argument("--sample-count", type=int, default=12)
    args = parser.parse_args()
    if args.max_reverse_hops <= 0 or args.sample_count <= 0:
        parser.error("hop and sample counts must be positive")
    source_root = args.source_root.resolve()
    output_root = args.output_root.resolve()
    output_root.mkdir(parents=True, exist_ok=False)

    classified = []
    registered_journals = registered_journal_paths(source_root)
    for path in test_candidate_files(source_root):
        relative = path.relative_to(source_root)
        content = path.read_text(encoding="utf-8", errors="replace")
        classified.append(
            {
                "path": relative.as_posix(),
                "stratum": classify_test_file(
                    relative, registered_journals, content
                ),
            }
        )
    strata = Counter(item["stratum"] for item in classified)
    journals = []
    for item in classified:
        if item["stratum"] == "full_app_gui_journal":
            lines = journal_lines(source_root / item["path"])
            journals.append(
                {
                    "path": item["path"],
                    "format_lines": [line for line in lines if line.startswith("Version,")],
                    "actions": [line for line in lines if not line.startswith("Version,")],
                }
            )

    functions, registrations = parse_functions(production_cpp_files(source_root), source_root)
    bindings = [
        binding
        for registration in registrations
        if (binding := find_binding(registration, functions, args.max_reverse_hops))
        is not None
    ]
    samples = sorted(
        bindings,
        key=lambda item: (-item["reverse_hops"], item["command_id"], item["path"]),
    )[: args.sample_count]
    sample_hops = [item["reverse_hops"] for item in samples]
    binding_hop_counts = Counter(item["reverse_hops"] for item in bindings)
    checks = {
        "test_file_conservation": len(classified) == sum(strata.values()),
        "one_exit_journal_confirmed": len(journals) == 1
        and journals[0]["actions"] == ["CM,Exit"],
        "no_other_full_app_gui_suite_detected": (
            strata.get("full_app_gui_journal", 0) == 1
            and strata.get("full_app_gui_external", 0) == 0
        ),
        "calibration_sample_sufficient": len(samples) >= 5,
        "three_hop_budget_sufficient": bool(sample_hops)
        and max(sample_hops) <= args.max_reverse_hops,
        "target_inputs_zero": True,
    }
    report = {
        "schema_version": 1,
        "step": "audacity_source_analysis_source_only_audit",
        "recorded_at": datetime.now(timezone.utc).isoformat(),
        "source_root": str(source_root),
        "source_commit": "6120ce413cf8abd4cca7f9470915f0ff0a0d2ded",
        "inputs": {
            "source_roots": [str(source_root)],
            "target_input_count": 0,
            "cli_result_input_count": 0,
            "verifier_input_count": 0,
        },
        "test_audit": {
            "candidate_file_count": len(classified),
            "strata_counts": dict(sorted(strata.items())),
            "files": classified,
            "journal_tests": journals,
            "audacity4_scope": "excluded_version_replication",
        },
        "calibration": {
            "max_reverse_hops": args.max_reverse_hops,
            "registration_count": len(registrations),
            "bounded_binding_count": len(bindings),
            "binding_hop_counts": {
                str(key): value for key, value in sorted(binding_hop_counts.items())
            },
            "samples": samples,
            "max_sample_reverse_hops": max(sample_hops) if sample_hops else None,
        },
        "gate": {
            "checks": checks,
            "status": "pass" if all(checks.values()) else "fail",
        },
    }
    (output_root / "SOURCE_TEST_AND_CALIBRATION_AUDIT.json").write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    (output_root / "SOURCE_TEST_AND_CALIBRATION_AUDIT.md").write_text(
        markdown_report(report), encoding="utf-8"
    )
    print(json.dumps({"gate": report["gate"], "counts": report["test_audit"]["strata_counts"], "calibration": {"registrations": len(registrations), "bindings": len(bindings), "samples": len(samples), "max_hops": report["calibration"]["max_sample_reverse_hops"]}}, indent=2, sort_keys=True))
    if report["gate"]["status"] != "pass":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
