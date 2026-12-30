from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
import hashlib
import re
from typing import Any, Iterable


_CPP_SUFFIXES = {".cpp", ".h"}

_FUNCTION_RE = re.compile(
    r"(?m)^[\w:<>&*~ \t]+?\s+"
    r"(?P<class>[A-Za-z_]\w*(?:::[A-Za-z_]\w*)*)::"
    r"(?P<method>~?[A-Za-z_]\w*)\s*"
    r"\([^;{}]*\)\s*(?:const\s*)?\{"
)
_SHORTCUT_RE = re.compile(
    r"\b(?P<macro>ED_SHORTCUT(?:_AND_COMMAND)?)\s*\(\s*"
    r'"(?P<action_id>[^"\\]+)"\s*,\s*'
    r"(?:TTRC|TTR|RTR)\s*\(\s*"
    r'"(?P<label>(?:[^"\\]|\\.)*)"',
    re.DOTALL,
)
_OVERRIDE_RE = re.compile(
    r"\bED_SHORTCUT_OVERRIDE\s*\(\s*"
    r'"(?P<action_id>[^"\\]+)"\s*,\s*'
    r'"(?P<platform>[^"\\]+)"',
    re.DOTALL,
)
_DISPATCH_RE = re.compile(
    r"\bED_IS_SHORTCUT\s*\(\s*"
    r'"(?P<action_id>[^"\\]+)"',
    re.DOTALL,
)
_BINDING_RE = re.compile(
    r"\bED_GET_SHORTCUT\s*\(\s*"
    r'"(?P<action_id>[^"\\]+)"',
    re.DOTALL,
)
_COMMIT_RE = re.compile(
    r"\bcreate_action\s*\(\s*(?:vformat\s*\(\s*)?"
    r"(?:TTRC|TTR|RTR)\s*\(\s*"
    r'"(?P<label>(?:[^"\\]|\\.)*)"',
    re.DOTALL,
)

_LABEL_STOPWORDS = {
    "a",
    "an",
    "and",
    "as",
    "for",
    "in",
    "of",
    "on",
    "selected",
    "the",
    "to",
}

_ARTIFACT_WORDS = {
    "add",
    "attach",
    "change",
    "create",
    "delete",
    "detach",
    "duplicate",
    "instantiate",
    "move",
    "node",
    "property",
    "rename",
    "reparent",
    "resource",
    "save",
    "scene",
    "script",
    "visibility",
}
_CONFIG_WORDS = {"autoload", "plugin", "project", "setting", "settings"}
_SESSION_WORDS = {"dock", "layout", "selection", "tab", "workspace"}
_VIEW_WORDS = {"focus", "hover", "pan", "preview", "view", "zoom"}


@dataclass(frozen=True)
class SourceAnchor:
    path: str
    line: int
    column: int
    kind: str
    function: str | None
    snippet: str


@dataclass
class RawShortcutAction:
    action_id: str
    label: str | None = None
    registrations: list[SourceAnchor] = field(default_factory=list)
    overrides: list[SourceAnchor] = field(default_factory=list)
    dispatches: list[SourceAnchor] = field(default_factory=list)
    bindings: list[SourceAnchor] = field(default_factory=list)


@dataclass(frozen=True)
class SemanticCommit:
    label: str
    anchor: SourceAnchor


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _decode_cpp_string(value: str) -> str:
    return value.replace(r"\"", '"').replace(r"\\", "\\")


def _line_and_column(text: str, position: int) -> tuple[int, int]:
    line = text.count("\n", 0, position) + 1
    last_newline = text.rfind("\n", 0, position)
    return line, position - last_newline


def _matching_brace(text: str, opening: int) -> int:
    depth = 0
    in_string = False
    in_char = False
    escaped = False
    index = opening
    while index < len(text):
        char = text[index]
        nxt = text[index + 1] if index + 1 < len(text) else ""
        if escaped:
            escaped = False
        elif char == "\\" and (in_string or in_char):
            escaped = True
        elif not in_char and char == '"':
            in_string = not in_string
        elif not in_string and char == "'":
            in_char = not in_char
        elif not in_string and not in_char and char == "/" and nxt == "/":
            newline = text.find("\n", index + 2)
            index = len(text) if newline < 0 else newline
        elif not in_string and not in_char and char == "/" and nxt == "*":
            closing = text.find("*/", index + 2)
            index = len(text) if closing < 0 else closing + 1
        elif not in_string and not in_char:
            if char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    return index
        index += 1
    return len(text) - 1


def _function_spans(text: str) -> list[tuple[int, int, str]]:
    spans = []
    for match in _FUNCTION_RE.finditer(text):
        opening = text.find("{", match.start(), match.end())
        if opening < 0:
            continue
        spans.append(
            (
                match.start(),
                _matching_brace(text, opening),
                f"{match.group('class')}::{match.group('method')}",
            )
        )
    return spans


def _containing_function(
    position: int, spans: list[tuple[int, int, str]]
) -> str | None:
    candidates = [span for span in spans if span[0] <= position <= span[1]]
    if not candidates:
        return None
    return min(candidates, key=lambda span: span[1] - span[0])[2]


def _anchor(
    *,
    source_root: Path,
    path: Path,
    text: str,
    position: int,
    kind: str,
    spans: list[tuple[int, int, str]],
) -> SourceAnchor:
    line, column = _line_and_column(text, position)
    source_line = text.splitlines()[line - 1].strip()
    return SourceAnchor(
        path=path.relative_to(source_root).as_posix(),
        line=line,
        column=column,
        kind=kind,
        function=_containing_function(position, spans),
        snippet=source_line[:300],
    )


def _tokens(value: str) -> set[str]:
    words = set(re.findall(r"[a-z0-9]+", value.lower()))
    return words - _LABEL_STOPWORDS


def _action_tokens(action_id: str, label: str | None) -> set[str]:
    expanded = action_id.replace("_", " ").replace("/", " ")
    return _tokens(f"{expanded} {label or ''}")


def _overlap(left: set[str], right: set[str]) -> float:
    if not left or not right:
        return 0.0
    return len(left & right) / len(left | right)


def _family(action_id: str, label: str | None) -> str:
    tokens = _action_tokens(action_id, label)
    if action_id.startswith("scene_tree/"):
        return "scene_tree"
    if "inspector" in tokens or action_id.startswith("property_editor/"):
        return "inspector"
    if "scene" in tokens and tokens & {"close", "new", "open", "reload", "save"}:
        return "scene_lifecycle"
    return action_id.split("/", 1)[0] if "/" in action_id else "editor_misc"


def _stratum(action_id: str, label: str | None) -> str:
    tokens = _action_tokens(action_id, label)
    if tokens & _VIEW_WORDS:
        return "view_only"
    if tokens & _SESSION_WORDS and not tokens & _ARTIFACT_WORDS:
        return "editor_session"
    if tokens & _CONFIG_WORDS:
        return "project_config_persistent"
    if tokens & _ARTIFACT_WORDS:
        return "artifact_persistent"
    return "unresolved"


def _commit_matches(
    action: RawShortcutAction, commits: list[SemanticCommit]
) -> list[dict[str, Any]]:
    action_words = _action_tokens(action.action_id, action.label)
    action_functions = {
        anchor.function
        for anchor in action.dispatches + action.bindings
        if anchor.function
    }
    action_paths = {
        anchor.path for anchor in action.dispatches + action.bindings + action.registrations
    }
    matches = []
    for commit in commits:
        score = _overlap(action_words, _tokens(commit.label))
        if score == 0:
            continue
        relation = "label_only"
        if commit.anchor.function in action_functions:
            score += 1.0
            relation = "same_function"
        elif commit.anchor.path in action_paths:
            score += 0.35
            relation = "same_file"
        if score < 0.45:
            continue
        matches.append(
            {
                "label": commit.label,
                "anchor": asdict(commit.anchor),
                "score": round(score, 6),
                "relation": relation,
            }
        )
    matches.sort(
        key=lambda item: (
            -item["score"],
            item["anchor"]["path"],
            item["anchor"]["line"],
        )
    )
    return matches


def _atomicity_status(matches: list[dict[str, Any]]) -> str:
    if not matches:
        return "commit_unresolved"
    if len(matches) > 1 and matches[0]["score"] - matches[1]["score"] < 0.2:
        return "atomicity_ambiguous"
    if matches[0]["relation"] == "same_function" or matches[0]["score"] >= 0.8:
        return "candidate_atomic"
    return "commit_needs_review"


def _iter_cpp_files(source_root: Path, subtrees: Iterable[str]) -> Iterable[Path]:
    for subtree in subtrees:
        base = source_root / subtree
        if not base.is_dir():
            raise FileNotFoundError(f"Godot source subtree not found: {base}")
        for path in sorted(base.rglob("*")):
            if path.is_file() and path.suffix in _CPP_SUFFIXES:
                yield path


def scan_godot_editor_actions(
    source_root: str | Path,
    *,
    subtrees: tuple[str, ...] = ("editor",),
) -> dict[str, Any]:
    root = Path(source_root).resolve()
    shortcuts: dict[str, RawShortcutAction] = {}
    commits: list[SemanticCommit] = []
    scanned_files = []

    def action_for(action_id: str) -> RawShortcutAction:
        return shortcuts.setdefault(action_id, RawShortcutAction(action_id=action_id))

    for path in _iter_cpp_files(root, subtrees):
        raw = path.read_bytes()
        text = raw.decode("utf-8")
        spans = _function_spans(text)
        scanned_files.append(
            {
                "path": path.relative_to(root).as_posix(),
                "size": len(raw),
                "sha256": _sha256_bytes(raw),
            }
        )
        for match in _SHORTCUT_RE.finditer(text):
            action = action_for(match.group("action_id"))
            label = _decode_cpp_string(match.group("label"))
            if action.label is None:
                action.label = label
            elif action.label != label:
                raise ValueError(
                    f"conflicting labels for {action.action_id}: "
                    f"{action.label!r} vs {label!r}"
                )
            action.registrations.append(
                _anchor(
                    source_root=root,
                    path=path,
                    text=text,
                    position=match.start(),
                    kind="shortcut_registration",
                    spans=spans,
                )
            )
        for match in _OVERRIDE_RE.finditer(text):
            action_for(match.group("action_id")).overrides.append(
                _anchor(
                    source_root=root,
                    path=path,
                    text=text,
                    position=match.start(),
                    kind=f"shortcut_override:{match.group('platform')}",
                    spans=spans,
                )
            )
        for match in _DISPATCH_RE.finditer(text):
            action_for(match.group("action_id")).dispatches.append(
                _anchor(
                    source_root=root,
                    path=path,
                    text=text,
                    position=match.start(),
                    kind="shortcut_dispatch",
                    spans=spans,
                )
            )
        for match in _BINDING_RE.finditer(text):
            action_for(match.group("action_id")).bindings.append(
                _anchor(
                    source_root=root,
                    path=path,
                    text=text,
                    position=match.start(),
                    kind="control_shortcut_binding",
                    spans=spans,
                )
            )
        for match in _COMMIT_RE.finditer(text):
            commits.append(
                SemanticCommit(
                    label=_decode_cpp_string(match.group("label")),
                    anchor=_anchor(
                        source_root=root,
                        path=path,
                        text=text,
                        position=match.start(),
                        kind="undo_redo_commit",
                        spans=spans,
                    ),
                )
            )

    actions = []
    for action_id in sorted(shortcuts):
        raw_action = shortcuts[action_id]
        matches = _commit_matches(raw_action, commits)
        stratum = _stratum(action_id, raw_action.label)
        actions.append(
            {
                "action_id": action_id,
                "label": raw_action.label,
                "family": _family(action_id, raw_action.label),
                "stratum": stratum,
                "source_eligible": stratum
                in {"artifact_persistent", "project_config_persistent"},
                "registrations": [asdict(item) for item in raw_action.registrations],
                "overrides": [asdict(item) for item in raw_action.overrides],
                "dispatches": [asdict(item) for item in raw_action.dispatches],
                "bindings": [asdict(item) for item in raw_action.bindings],
                "commit_matches": matches,
                "atomicity_status": _atomicity_status(matches),
            }
        )

    registered = {item["action_id"] for item in actions if item["registrations"]}
    unresolved_references = sorted(set(shortcuts) - registered)
    counts = {
        "scanned_files": len(scanned_files),
        "raw_shortcut_occurrences": sum(
            len(item.registrations) + len(item.overrides)
            for item in shortcuts.values()
        ),
        "canonical_shortcut_actions": len(actions),
        "registered_actions": len(registered),
        "unresolved_reference_actions": len(unresolved_references),
        "semantic_commit_sites": len(commits),
        "source_eligible_actions": sum(item["source_eligible"] for item in actions),
    }
    conservation = {
        "status": "pass"
        if counts["canonical_shortcut_actions"]
        == counts["registered_actions"] + counts["unresolved_reference_actions"]
        else "fail",
        "canonical_equals_registered_plus_unresolved": (
            counts["canonical_shortcut_actions"]
            == counts["registered_actions"] + counts["unresolved_reference_actions"]
        ),
    }
    return {
        "schema_version": "godot_source_action_census_v1",
        "source_root": str(root),
        "subtrees": list(subtrees),
        "target_lane_opened": False,
        "forbidden_inputs": [
            "cli_capability_results",
            "expected_commands",
            "generated_cli_outcomes",
            "gui_vs_cli_verifiers",
            "patched_harnesses",
        ],
        "counts": counts,
        "conservation": conservation,
        "scanned_files": scanned_files,
        "commit_sites": [
            {"label": commit.label, "anchor": asdict(commit.anchor)}
            for commit in commits
        ],
        "actions": actions,
        "unresolved_reference_actions": unresolved_references,
    }


def action_by_id(inventory: dict[str, Any], action_id: str) -> dict[str, Any]:
    matches = [item for item in inventory["actions"] if item["action_id"] == action_id]
    if len(matches) != 1:
        raise KeyError(f"expected one Godot action {action_id!r}, found {len(matches)}")
    return matches[0]
