#!/usr/bin/env python3

from __future__ import annotations

import argparse
from collections import Counter, defaultdict, deque
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import subprocess
from typing import Any, Iterable
import xml.etree.ElementTree as ET


TEST_MACROS = {
    "kis_add_test",
    "kis_add_tests",
    "kis_add_test_maybe_broken",
    "kis_add_tests_maybe_broken",
    "krita_add_broken_unit_test",
    "krita_add_broken_unit_tests",
}
PLURAL_TEST_MACROS = {
    "kis_add_tests",
    "kis_add_tests_maybe_broken",
    "krita_add_broken_unit_tests",
}
CONTROL_TOKENS = {
    "BROKEN",
    "BROKEN_IF",
    "GUI",
    "LINK_LIBRARIES",
    "NAME_PREFIX",
    "NOT_BROKEN_IF",
    "PCH_FILE",
    "TARGET_NAME_VAR",
    "TARGET_NAMES_VAR",
    "TEST_NAME",
    "TEST_NAME_VAR",
    "TEST_NAMES_VAR",
}
SOURCE_SUFFIXES = {".c", ".cc", ".cpp", ".cxx", ".h", ".hpp"}
TEST_SOURCE_SUFFIXES = {".cc", ".cpp", ".cxx"}
EXTERNAL_GUI_DRIVER_PATTERN = re.compile(
    r"\b(?:dogtail|pyatspi|pyautogui|selenium|playwright|xdotool)\b",
    re.IGNORECASE,
)
GUI_EVENT_PATTERN = re.compile(
    r"QTest::(?:mouse|key|touch)|qWaitForWindow(?:Active|Exposed)?\s*\("
)
FUNCTION_PATTERN = re.compile(
    r"(?:^|\n)\s*(?:template\s*<[^{};]+>\s*)?"
    r"(?:[A-Za-z_][\w:<>,\s*&~]*?\s+)"
    r"(?P<name>[A-Za-z_]\w*(?:::\w+)*)\s*"
    r"\([^;{}]*\)\s*(?:const\s*)?(?:noexcept\s*)?(?:override\s*)?\{",
    re.MULTILINE,
)
CALL_PATTERN = re.compile(
    r"(?:(?:[A-Za-z_]\w*)\s*(?:->|\.)\s*)?([A-Za-z_]\w*)\s*\("
)
CONTROL_WORDS = {
    "catch",
    "for",
    "if",
    "return",
    "sizeof",
    "switch",
    "while",
}
COMMIT_PATTERNS = {
    "undo_begin_macro": re.compile(
        r"\b(?:undo\w*|\w*[Aa]dapter|\w+->undoAdapter\(\))"
        r"\s*(?:->|\.)\s*beginMacro\s*\("
    ),
    "undo_command_push": re.compile(
        r"\b(?:"
        r"(?:undo\w*|\w*[Aa]dapter|applicator|processingApplicator)\w*\s*(?:->|\.)\s*(?:addCommand|addExtraCommand|applyCommand)"
        r"|KisProcessingApplicator::runSingleCommand(?:Stroke)?"
        r"|setNodePropertyAutoUndo"
        r")\s*\("
    ),
    "node_add": re.compile(
        r"\b(?:adapter|image|juggler|nodeManager|commands)\w*\s*(?:->|\.)\s*addNode\s*\("
    ),
    "node_remove": re.compile(
        r"\b(?:adapter|image|juggler|nodeManager|commands)\w*\s*(?:->|\.)\s*removeNode\s*\("
    ),
    "node_property": re.compile(
        r"\b(?:node|layer|mask|paintLayer|active)\w*\s*(?:->|\.)\s*"
        r"(?:setOpacity|setCompositeOpId|setVisible|setUserLocked|setInheritAlpha|setAlphaLocked)\s*\("
    ),
    "image_geometry": re.compile(
        r"\b(?:image|manager|applicator)\w*\s*(?:->|\.)\s*"
        r"(?:cropImage|resizeImage|scaleImage|rotateImage|shearImage)\s*\("
    ),
    "selection_mutation": re.compile(
        r"\b(?:selection|selectionManager|image|helper)\w*\s*(?:->|\.)\s*"
        r"(?:setGlobalSelection|deselect|invertSelection|clearSelection|applySelection)\s*\("
    ),
    "pixel_write": re.compile(
        r"\b(?:painter|device|paintDevice|projection|selection|mask|dst|src)\w*"
        r"\s*(?:->|\.)\s*(?:bitBlt|paintAt|setPixel|clear)\s*\("
    ),
    "document_persist": re.compile(
        r"\b(?:doc|document|manager)\w*\s*(?:->|\.)\s*"
        r"(?:saveAs|exportDocument(?:Sync)?|saveNativeFormat|completeSaving)\s*\("
    ),
    "safe_live_canvas_resource": re.compile(r"\bsetResource\s*\("),
}
COMMIT_PRIORITY = {
    "document_persist": 0,
    "undo_command_push": 1,
    "undo_begin_macro": 2,
    "image_geometry": 3,
    "selection_mutation": 3,
    "node_add": 4,
    "node_remove": 4,
    "node_property": 4,
    "pixel_write": 5,
    "safe_live_canvas_resource": 6,
}


def line_number(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def matching_delimiter(text: str, opening: int, left: str, right: str) -> int | None:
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
            elif char == left:
                depth += 1
            elif char == right:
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


def cmake_tokens(value: str) -> list[str]:
    without_comments = re.sub(r"(?m)#.*$", "", value)
    return [
        token[1:-1] if token.startswith('"') and token.endswith('"') else token
        for token in re.findall(r'"(?:[^"\\]|\\.)*"|[^\s()]+', without_comments)
    ]


def cmake_test_invocations(source_root: Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    macro_pattern = re.compile(
        r"(?i)(?<![A-Za-z0-9_])(" + "|".join(sorted(TEST_MACROS)) + r")\s*\("
    )
    for cmake_path in sorted(source_root.rglob("CMakeLists.txt")):
        if ".git" in cmake_path.parts:
            continue
        text = cmake_path.read_text(encoding="utf-8", errors="replace")
        relative_parent = cmake_path.parent.relative_to(source_root)
        for match in macro_pattern.finditer(text):
            opening = text.find("(", match.start(), match.end())
            closing = matching_delimiter(text, opening, "(", ")")
            if closing is None:
                continue
            macro = match.group(1).lower()
            tokens = cmake_tokens(text[opening + 1 : closing])
            sources: list[str] = []
            for token in tokens:
                if token.upper() in CONTROL_TOKENS:
                    continue
                clean = token.rstrip(",")
                if Path(clean).suffix.lower() in TEST_SOURCE_SUFFIXES:
                    sources.append(clean)
            if not sources:
                continue
            primary = sources if macro in PLURAL_TEST_MACROS else sources[:1]
            records.append(
                {
                    "macro": macro,
                    "cmake_path": cmake_path.relative_to(source_root).as_posix(),
                    "line": line_number(text, match.start()),
                    "source_directory": relative_parent.as_posix(),
                    "primary_sources": primary,
                    "support_sources": [item for item in sources if item not in primary],
                    "target_count": len(primary),
                    "broken_declared": "broken" in macro or "BROKEN" in tokens,
                    "gui_declared": "GUI" in tokens,
                }
            )
    return records


def resolve_primary_source(
    source_root: Path, registration: dict[str, Any], source: str
) -> Path | None:
    if "$<" in source or "${" in source:
        return None
    candidate = (source_root / registration["source_directory"] / source).resolve()
    try:
        candidate.relative_to(source_root.resolve())
    except ValueError:
        return None
    return candidate if candidate.is_file() else None


def classify_test_source(relative: Path, content: str) -> str:
    value = relative.as_posix().lower()
    if "benchmark" in value or "benchmark" in relative.name.lower():
        return "benchmark"
    if EXTERNAL_GUI_DRIVER_PATTERN.search(content):
        return "full_app_gui_external"
    if (
        "KisApplication" in content
        and "KisMainWindow" in content
        and GUI_EVENT_PATTERN.search(content)
    ):
        return "full_app_gui_qt_event"
    if value.startswith("plugins/impex/") or value.startswith("plugins/filters/"):
        return "filter_import_export_component"
    if value.startswith("plugins/tools/") or any(
        marker in content
        for marker in (
            "KisCanvas2",
            "KisInputManager",
            "StrokeStrategy",
            "QMouseEvent",
            "QTabletEvent",
        )
    ):
        return "canvas_tool_integration_component"
    if value.startswith(("libs/ui/", "libs/widgets/", "libs/widgetutils/")):
        return "qt_ui_component"
    if value.startswith("plugins/"):
        return "plugin_component"
    if value.startswith(
        (
            "libs/brush/",
            "libs/command/",
            "libs/flake/",
            "libs/global/",
            "libs/image/",
            "libs/libkis/",
            "libs/metadata/",
            "libs/pigment/",
            "libs/psdutils/",
            "libs/resources/",
            "libs/store/",
        )
    ):
        return "image_model_unit"
    return "other_unit"


def audit_tests(source_root: Path) -> dict[str, Any]:
    registrations = cmake_test_invocations(source_root)
    targets: list[dict[str, Any]] = []
    unresolved_sources: list[dict[str, Any]] = []
    for registration in registrations:
        for source in registration["primary_sources"]:
            path = resolve_primary_source(source_root, registration, source)
            if path is None:
                unresolved_sources.append(
                    {
                        "cmake_path": registration["cmake_path"],
                        "line": registration["line"],
                        "source": source,
                    }
                )
                continue
            relative = path.relative_to(source_root)
            content = path.read_text(encoding="utf-8", errors="replace")
            targets.append(
                {
                    "path": relative.as_posix(),
                    "stratum": classify_test_source(relative, content),
                    "registration": {
                        key: registration[key]
                        for key in (
                            "macro",
                            "cmake_path",
                            "line",
                            "broken_declared",
                            "gui_declared",
                        )
                    },
                    "uses_kistest_main": "KISTEST_MAIN" in content,
                    "uses_qt_gui_events": bool(GUI_EVENT_PATTERN.search(content)),
                    "constructs_main_window": "KisMainWindow" in content,
                    "external_gui_driver": bool(
                        EXTERNAL_GUI_DRIVER_PATTERN.search(content)
                    ),
                }
            )
    strata = Counter(item["stratum"] for item in targets)
    return {
        "cmake_invocation_count": len(registrations),
        "declared_target_count": sum(item["target_count"] for item in registrations),
        "resolved_target_count": len(targets),
        "unresolved_primary_sources": unresolved_sources,
        "unique_primary_source_count": len({item["path"] for item in targets}),
        "strata_counts": dict(sorted(strata.items())),
        "full_app_gui_migration_inputs": [
            item
            for item in targets
            if item["stratum"].startswith("full_app_gui_")
        ],
        "targets": sorted(targets, key=lambda item: item["path"]),
    }


def production_cpp_files(source_root: Path) -> list[Path]:
    roots = [source_root / "krita", source_root / "libs", source_root / "plugins"]
    files: list[Path] = []
    for root in roots:
        if not root.is_dir():
            continue
        for path in root.rglob("*.cpp"):
            lower_parts = {item.lower() for item in path.parts}
            if "tests" in lower_parts or "test" in lower_parts or "3rdparty" in lower_parts:
                continue
            files.append(path)
    return sorted(files)


def parse_functions(
    files: Iterable[Path], source_root: Path
) -> dict[str, list[dict[str, Any]]]:
    functions: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for path in files:
        text = path.read_text(encoding="utf-8", errors="replace")
        relative = path.relative_to(source_root).as_posix()
        for match in FUNCTION_PATTERN.finditer(text):
            full_name = match.group("name")
            short_name = full_name.split("::")[-1]
            if short_name in CONTROL_WORDS:
                continue
            opening = text.find("{", match.start(), match.end())
            closing = matching_delimiter(text, opening, "{", "}")
            if closing is None:
                continue
            body = text[opening + 1 : closing]
            commits: list[dict[str, Any]] = []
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
                    name
                    for name in CALL_PATTERN.findall(body)
                    if name not in CONTROL_WORDS and name != short_name
                }
            )
            functions[short_name].append(
                {
                    "name": short_name,
                    "full_name": full_name,
                    "path": relative,
                    "line": line_number(text, match.start()),
                    "end_line": line_number(text, closing),
                    "calls": calls,
                    "commits": sorted(
                        commits, key=lambda item: (item["line"], item["kind"])
                    ),
                }
            )
    return functions


def xml_action_inventory(source_root: Path) -> list[dict[str, Any]]:
    actions: list[dict[str, Any]] = []
    for path in sorted(source_root.rglob("*.action")):
        relative = path.relative_to(source_root)
        if "tests" in {part.lower() for part in relative.parts}:
            continue
        try:
            root = ET.parse(path).getroot()
        except ET.ParseError:
            continue
        for element in root.iter("Action"):
            action_id = element.attrib.get("name", "").strip()
            if not action_id:
                continue
            text_node = element.find("text")
            actions.append(
                {
                    "action_id": action_id,
                    "label": "" if text_node is None or text_node.text is None else text_node.text,
                    "path": relative.as_posix(),
                }
            )
    unique = {
        (item["action_id"], item["path"]): item
        for item in actions
    }
    return sorted(unique.values(), key=lambda item: (item["action_id"], item["path"]))


def cpp_action_registrations(
    files: Iterable[Path], source_root: Path, known_action_ids: set[str]
) -> list[dict[str, Any]]:
    assignment_pattern = re.compile(
        r"(?P<var>[A-Za-z_]\w*)\s*=\s*(?:[A-Za-z_]\w*\s*->\s*)?"
        r"createAction\s*\(\s*\"(?P<action>[^\"]+)\"\s*\)\s*;"
    )
    old_connect_template = (
        r"connect\s*\(\s*{var}\s*,\s*SIGNAL\s*\(\s*triggered\s*\([^)]*\)\s*\)\s*,"
        r"(?:(?!;).)*?SLOT\s*\(\s*(?P<handler>[A-Za-z_]\w*)\s*\([^)]*\)\s*\)"
    )
    new_connect_template = (
        r"connect\s*\(\s*{var}\s*,\s*&QAction::triggered\s*,"
        r"(?:(?!;).)*?&[A-Za-z_]\w*::(?P<handler>[A-Za-z_]\w*)"
    )
    records: list[dict[str, Any]] = []
    for path in files:
        text = path.read_text(encoding="utf-8", errors="replace")
        relative = path.relative_to(source_root).as_posix()
        for assignment in assignment_pattern.finditer(text):
            action_id = assignment.group("action")
            if action_id not in known_action_ids:
                continue
            tail = text[assignment.end() : assignment.end() + 900]
            variable = re.escape(assignment.group("var"))
            handler_match = re.search(
                old_connect_template.format(var=variable), tail, re.DOTALL
            ) or re.search(new_connect_template.format(var=variable), tail, re.DOTALL)
            if handler_match is None:
                continue
            records.append(
                {
                    "action_id": action_id,
                    "handler": handler_match.group("handler"),
                    "path": relative,
                    "line": line_number(text, assignment.start()),
                }
            )
    unique = {
        (item["action_id"], item["handler"], item["path"], item["line"]): item
        for item in records
    }
    return sorted(
        unique.values(), key=lambda item: (item["action_id"], item["path"], item["line"])
    )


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


def find_binding(
    registration: dict[str, Any],
    functions: dict[str, list[dict[str, Any]]],
    max_hops: int,
) -> dict[str, Any] | None:
    queue = deque([(registration["handler"], 1, [], registration["path"])])
    visited: set[tuple[str, str]] = set()
    while queue:
        name, hops, chain, preferred_path = queue.popleft()
        if hops > max_hops or (name, preferred_path) in visited:
            continue
        visited.add((name, preferred_path))
        definition = choose_definition(name, functions, preferred_path)
        if definition is None:
            continue
        next_chain = [
            *chain,
            {
                key: definition[key]
                for key in ("name", "full_name", "path", "line", "end_line")
            },
        ]
        if definition["commits"]:
            commit = min(
                definition["commits"],
                key=lambda item: (COMMIT_PRIORITY[item["kind"]], item["line"]),
            )
            return {
                **registration,
                "reverse_hops": hops,
                "call_chain": next_chain,
                "commit": {
                    **commit,
                    "path": definition["path"],
                    "function": definition["full_name"],
                },
            }
        for called in definition["calls"]:
            queue.append((called, hops + 1, next_chain, definition["path"]))
    return None


def stratified_samples(bindings: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    ordered = sorted(
        bindings,
        key=lambda item: (
            item["commit"]["kind"],
            -item["reverse_hops"],
            item["action_id"],
            item["path"],
        ),
    )
    samples: list[dict[str, Any]] = []
    used_kinds: set[str] = set()
    for item in ordered:
        kind = item["commit"]["kind"]
        if kind not in used_kinds:
            samples.append(item)
            used_kinds.add(kind)
            if len(samples) == limit:
                return samples
    selected_keys = {
        (item["action_id"], item["handler"], item["path"]) for item in samples
    }
    used_paths = {item["path"] for item in samples}
    for item in ordered:
        key = (item["action_id"], item["handler"], item["path"])
        if key in selected_keys or item["path"] in used_paths:
            continue
        samples.append(item)
        selected_keys.add(key)
        used_paths.add(item["path"])
        if len(samples) == limit:
            return samples
    for item in ordered:
        key = (item["action_id"], item["handler"], item["path"])
        if key in selected_keys:
            continue
        samples.append(item)
        selected_keys.add(key)
        if len(samples) == limit:
            break
    return samples


def git_head(source_root: Path) -> str:
    return subprocess.run(
        ["git", "-C", str(source_root), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def markdown_report(report: dict[str, Any]) -> str:
    lines = [
        "# Krita Source analysis Source-only Audit",
        "",
        f"**Gate 2:** `{report['gate']['status'].upper()}`",
        "",
        "## Upstream test strata",
        "",
        "| Stratum | Registered targets |",
        "|---|---:|",
    ]
    for name, count in report["test_audit"]["strata_counts"].items():
        lines.append(f"| `{name}` | {count} |")
    lines.extend(
        [
            "",
            f"- CMake test invocations: **{report['test_audit']['cmake_invocation_count']}**",
            f"- Resolved registered targets: **{report['test_audit']['resolved_target_count']}**",
            f"- Full-app GUI migration inputs: **{len(report['test_audit']['full_app_gui_migration_inputs'])}**",
            "- Qt/component tests can support source understanding, but do not automatically become GUI-to-CLI migration inputs.",
            "",
            "## Trigger-to-commit calibration",
            "",
            f"- Official XML action records: **{report['calibration']['xml_action_count']}**",
            f"- Source-bound action-to-handler registrations: **{report['calibration']['registration_count']}**",
            f"- <=3-hop persistent commit bindings: **{report['calibration']['bounded_binding_count']}**",
            f"- Fixed source-only samples: **{len(report['calibration']['samples'])}**",
            f"- Maximum sample hops: **{report['calibration']['max_sample_hops']}**",
            "- Target/CLI/evaluator inputs: **0**",
            "",
            "Source analysis calibrates only test strata and the three-hop rule; full action conservation, canonicalization, and the denominator belong to the source census.",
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
    if args.max_reverse_hops <= 0 or args.sample_count < 5:
        parser.error("max hops must be positive and sample count must be at least five")
    source_root = args.source_root.resolve()
    output_root = args.output_root.resolve()
    if not (source_root / "CMakeLists.txt").is_file():
        parser.error("source root is not a Krita checkout")
    output_root.mkdir(parents=True, exist_ok=False)

    test_audit = audit_tests(source_root)
    production_files = production_cpp_files(source_root)
    actions = xml_action_inventory(source_root)
    action_ids = {item["action_id"] for item in actions}
    functions = parse_functions(production_files, source_root)
    registrations = cpp_action_registrations(
        production_files, source_root, action_ids
    )
    bindings = [
        binding
        for registration in registrations
        if (
            binding := find_binding(
                registration, functions, args.max_reverse_hops
            )
        )
        is not None
    ]
    samples = stratified_samples(bindings, args.sample_count)
    hop_counts = Counter(item["reverse_hops"] for item in bindings)
    sample_hops = [item["reverse_hops"] for item in samples]
    checks = {
        "registered_target_conservation": (
            test_audit["declared_target_count"]
            == test_audit["resolved_target_count"]
            + len(test_audit["unresolved_primary_sources"])
        ),
        "all_primary_test_sources_resolved": not test_audit[
            "unresolved_primary_sources"
        ],
        "no_migratable_full_app_gui_suite_detected": not test_audit[
            "full_app_gui_migration_inputs"
        ],
        "official_action_inventory_nonempty": len(actions) > 0,
        "source_registration_calibration_nonempty": len(registrations) >= 5,
        "bounded_binding_sample_sufficient": len(samples) >= 5,
        "three_hop_budget_respected": bool(sample_hops)
        and max(sample_hops) <= args.max_reverse_hops,
        "target_inputs_zero": True,
    }
    report = {
        "schema_version": "krita_source_analysis_source_audit_v1",
        "step": "krita_source_analysis_source_only_audit",
        "recorded_at": datetime.now(timezone.utc).isoformat(),
        "source_root": str(source_root),
        "source_commit": git_head(source_root),
        "inputs": {
            "source_file_count": len(production_files),
            "target_input_count": 0,
            "cli_result_input_count": 0,
            "expected_input_count": 0,
            "verifier_input_count": 0,
        },
        "test_audit": test_audit,
        "calibration": {
            "max_reverse_hops": args.max_reverse_hops,
            "xml_action_count": len(actions),
            "xml_actions": actions,
            "registration_count": len(registrations),
            "registrations": registrations,
            "bounded_binding_count": len(bindings),
            "binding_hop_counts": {
                str(key): value for key, value in sorted(hop_counts.items())
            },
            "samples": samples,
            "max_sample_hops": max(sample_hops) if sample_hops else None,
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
    print(
        json.dumps(
            {
                "gate": report["gate"],
                "test_strata": test_audit["strata_counts"],
                "calibration": {
                    "xml_actions": len(actions),
                    "registrations": len(registrations),
                    "bindings": len(bindings),
                    "samples": len(samples),
                    "max_hops": report["calibration"]["max_sample_hops"],
                },
            },
            indent=2,
            sort_keys=True,
        )
    )
    if report["gate"]["status"] != "pass":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
