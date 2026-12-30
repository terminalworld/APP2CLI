from __future__ import annotations

from pathlib import Path
import re
from typing import Any

from generation_pipeline.apps.godot.source_model import (
    SourceFunction,
    case_scope,
    control_scopes,
    column_number,
    extract_functions,
    line_number,
    source_snippet,
)


_CREATE_ACTION_RE = re.compile(r"\bcreate_action\s*\(")
_COMMIT_ACTION_RE = re.compile(r"\bcommit_action\s*\(")
_TRANSLATED_LABEL_RE = re.compile(
    r"(?:TTRC|TTR|RTR)\s*\(\s*\"(?P<label>(?:[^\"\\]|\\.)*)\""
)
_STRING_RE = re.compile(r'"(?P<label>(?:[^"\\]|\\.)*)"')

_PERSISTENCE_PATTERNS: tuple[tuple[str, re.Pattern[str], str, str], ...] = (
    (
        "resource_save",
        re.compile(r"\bResourceSaver\s*::\s*save\s*\("),
        "artifact_persistent",
        "persisted_resource",
    ),
    (
        "project_settings_save",
        re.compile(r"\bProjectSettings\s*::\s*(?:get_singleton\s*\(\s*\)\s*->\s*)?save\s*\("),
        "project_config_persistent",
        "project_config",
    ),
    (
        "config_file_save",
        re.compile(r"(?:\bConfigFile\b|\bconfig\w*|\bp_config\w*)\s*(?:::|->|\.)\s*save\s*\("),
        "project_config_persistent",
        "project_config",
    ),
    (
        "editor_reimport",
        re.compile(r"\b(?:reimport_files|reimport_file|_reimport)\s*\("),
        "artifact_persistent",
        "imported_artifact",
    ),
    (
        "script_save",
        re.compile(r"\b(?:save_resource|save_current_script|save_all_scripts)\s*\("),
        "artifact_persistent",
        "persisted_script",
    ),
)


def family_from_path(path: str) -> str:
    lowered = path.lower()
    stem = Path(path).stem.lower()
    rules = (
        (("scene_tree",), "scene_tree"),
        (("inspector", "property_editor"), "inspector"),
        (("canvas_item", "/2d/"), "canvas_2d"),
        (("node_3d", "spatial", "/3d/"), "canvas_3d"),
        (("script", "code_editor"), "script"),
        (("animation",), "animation"),
        (("import",), "import"),
        (("project_settings", "project_manager"), "project_config"),
        (("filesystem", "file_system"), "filesystem"),
        (("editor_node", "editor_main_screen"), "scene_lifecycle"),
    )
    for needles, family in rules:
        if any(needle in lowered for needle in needles):
            return family
    return stem.removesuffix("_plugin").removesuffix("_editor") or "editor_misc"


def _decode(value: str) -> str:
    return value.replace(r'\"', '"').replace(r"\\", "\\")


def _label_after(body: str, start: int) -> str | None:
    window = body[start : min(len(body), start + 320)]
    translated = _TRANSLATED_LABEL_RE.search(window)
    if translated:
        return _decode(translated.group("label"))
    literal = _STRING_RE.search(window)
    return _decode(literal.group("label")) if literal else None


def _anchor(
    function: SourceFunction,
    relative_offset: int,
    *,
    kind: str,
    label: str | None,
    boundary_relative_offset: int | None = None,
    persistence_class: str,
    observer_class: str,
) -> dict[str, Any]:
    semantic_offset = function.body_start_offset + relative_offset
    boundary_offset = function.body_start_offset + (
        boundary_relative_offset if boundary_relative_offset is not None else relative_offset
    )
    line = line_number(function.text, semantic_offset)
    boundary_line = line_number(function.text, boundary_offset)
    scope = case_scope(function, semantic_offset)
    return {
        "commit_id": f"commit:{function.path}:{line}:{column_number(function.text, semantic_offset)}:{kind}",
        "kind": kind,
        "semantic_label": label,
        "family": family_from_path(function.path),
        "persistence_class": persistence_class,
        "observer_class": observer_class,
        "function": function.symbol,
        "function_parameters": function.parameters,
        "control_scope": scope,
        "control_scopes": list(control_scopes(function, semantic_offset)),
        "anchor": {
            "path": function.path,
            "line": line,
            "column": column_number(function.text, semantic_offset),
            "function": function.symbol,
            "function_start_line": function.start_line,
            "function_end_line": function.end_line,
            "snippet": source_snippet(function.text, line),
        },
        "boundary": {
            "path": function.path,
            "line": boundary_line,
            "column": column_number(function.text, boundary_offset),
            "function": function.symbol,
            "function_start_line": function.start_line,
            "function_end_line": function.end_line,
            "snippet": source_snippet(function.text, boundary_line),
        },
    }


def _undo_transactions(function: SourceFunction) -> list[dict[str, Any]]:
    if function.class_name in {"EditorUndoRedoManager", "UndoRedo"}:
        return []
    creates = list(_CREATE_ACTION_RE.finditer(function.body))
    commits = list(_COMMIT_ACTION_RE.finditer(function.body))
    used_commits: set[int] = set()
    anchors: list[dict[str, Any]] = []
    for index, create in enumerate(creates):
        next_create = creates[index + 1].start() if index + 1 < len(creates) else len(function.body)
        following = [
            (commit_index, commit)
            for commit_index, commit in enumerate(commits)
            if commit_index not in used_commits
            and create.start() <= commit.start() < next_create
        ]
        boundary_index = None
        boundary = None
        if following:
            boundary_index, boundary = following[0]
            used_commits.add(boundary_index)
        anchors.append(
            _anchor(
                function,
                create.start(),
                kind="undo_redo_transaction",
                label=_label_after(function.body, create.start()),
                boundary_relative_offset=boundary.start() if boundary else None,
                persistence_class="artifact_persistent",
                observer_class="persisted_artifact",
            )
        )
    for commit_index, commit in enumerate(commits):
        if commit_index in used_commits:
            continue
        anchors.append(
            _anchor(
                function,
                commit.start(),
                kind="undo_redo_commit",
                label=None,
                persistence_class="artifact_persistent",
                observer_class="persisted_artifact",
            )
        )
    return anchors


def scan_commit_anchors(
    source_root: str | Path,
    *,
    source_model: tuple[list[SourceFunction], dict[str, str]] | None = None,
) -> dict[str, Any]:
    root = Path(source_root).resolve()
    functions, _texts = source_model or extract_functions(root)
    commits: list[dict[str, Any]] = []
    for function in functions:
        commits.extend(_undo_transactions(function))
        for kind, pattern, persistence_class, observer_class in _PERSISTENCE_PATTERNS:
            infrastructure_owner = {
                "resource_save": "ResourceSaver",
                "project_settings_save": "ProjectSettings",
                "config_file_save": "ConfigFile",
                "editor_reimport": "EditorFileSystem",
            }.get(kind)
            if infrastructure_owner and function.class_name.endswith(infrastructure_owner):
                continue
            for match in pattern.finditer(function.body):
                commits.append(
                    _anchor(
                        function,
                        match.start(),
                        kind=kind,
                        label=None,
                        persistence_class=persistence_class,
                        observer_class=observer_class,
                    )
                )
    commits.sort(key=lambda item: item["commit_id"])
    counts_by_kind: dict[str, int] = {}
    for item in commits:
        counts_by_kind[item["kind"]] = counts_by_kind.get(item["kind"], 0) + 1
    return {
        "schema_version": "godot_commit_anchor_inventory_v1",
        "source_root": str(root),
        "target_lane_opened": False,
        "forbidden_input_count": 0,
        "counts": {
            "commit_anchors": len(commits),
            "functions_scanned": len(functions),
            "by_kind": dict(sorted(counts_by_kind.items())),
        },
        "commits": commits,
    }
