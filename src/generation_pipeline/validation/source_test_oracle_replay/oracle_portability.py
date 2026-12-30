from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping


@dataclass(frozen=True)
class _Origin:
    kind: str
    line: int
    root_line: int


def _method(tree: ast.Module, source_symbol: str) -> ast.FunctionDef | None:
    parts = source_symbol.split(".")
    if len(parts) < 2:
        return None
    class_name, method_name = parts[-2:]
    for node in tree.body:
        if not isinstance(node, ast.ClassDef) or node.name != class_name:
            continue
        return next(
            (
                child
                for child in node.body
                if isinstance(child, ast.FunctionDef) and child.name == method_name
            ),
            None,
        )
    return None


def _attribute_name(value: ast.AST) -> str:
    if isinstance(value, ast.Attribute):
        return value.attr
    if isinstance(value, ast.Name):
        return value.id
    return ""


def _root_name(value: ast.AST) -> str | None:
    while isinstance(value, (ast.Attribute, ast.Subscript)):
        value = value.value
    return value.id if isinstance(value, ast.Name) else None


def _latest(
    origins: Mapping[str, list[_Origin]], name: str | None, line: int
) -> _Origin | None:
    if name is None:
        return None
    candidates = [item for item in origins.get(name, []) if item.line <= line]
    return max(candidates, key=lambda item: item.line) if candidates else None


def _call_origin(
    call: ast.Call,
    *,
    line: int,
    origins: Mapping[str, list[_Origin]],
    dialog_ranges: Iterable[tuple[int, int]] = (),
) -> _Origin | None:
    function = call.func
    name = _attribute_name(function)
    if name in {
        "execute_dialog_through_command",
        "execute_modeless_dialog_through_command",
        "execute_blocking_action",
    }:
        return _Origin("dialog", line, line)
    if name in {"create_doc_in_start_center", "load_file"}:
        return _Origin("document_model", line, line)
    if name == "wait_until_child_is_available":
        enclosing = [
            start for start, end in dialog_ranges if start <= line <= end
        ]
        if enclosing:
            root_line = max(enclosing)
            return _Origin("dialog_widget", line, root_line)
        return _Origin("gui_widget", line, line)
    if name == "getTopFocusWindow":
        return _Origin("top_window", line, line)
    if name == "getCurrentSelection":
        parent = _latest(origins, _root_name(function.value), line)
        return _Origin(
            "selection_snapshot",
            line,
            parent.root_line if parent is not None else line,
        )
    if name != "getChild" or not isinstance(function, ast.Attribute):
        return None
    parent = _latest(origins, _root_name(function.value), line)
    if parent is None:
        return _Origin("gui_widget", line, line)
    if parent.kind in {"dialog", "dialog_widget"}:
        return _Origin("dialog_widget", line, parent.root_line)
    if parent.kind in {"top_window", "top_window_widget"}:
        return _Origin("top_window_widget", line, parent.root_line)
    return _Origin("gui_widget", line, parent.root_line)


def _origins(method: ast.FunctionDef) -> dict[str, list[_Origin]]:
    origins: dict[str, list[_Origin]] = {}
    dialog_ranges = [
        (node.lineno, node.end_lineno)
        for node in ast.walk(method)
        if isinstance(node, ast.With)
        and any(
            isinstance(item.context_expr, ast.Call)
            and _attribute_name(item.context_expr.func)
            in {
                "execute_dialog_through_command",
                "execute_modeless_dialog_through_command",
                "execute_blocking_action",
            }
            for item in node.items
        )
    ]
    nodes = sorted(
        ast.walk(method),
        key=lambda item: (
            int(getattr(item, "lineno", 0)),
            int(getattr(item, "col_offset", 0)),
        ),
    )
    for node in nodes:
        if isinstance(node, ast.With):
            for item in node.items:
                if not isinstance(item.optional_vars, ast.Name) or not isinstance(
                    item.context_expr, ast.Call
                ):
                    continue
                origin = _call_origin(
                    item.context_expr,
                    line=node.lineno,
                    origins=origins,
                    dialog_ranges=dialog_ranges,
                )
                if origin is not None:
                    origins.setdefault(item.optional_vars.id, []).append(origin)
        if not isinstance(node, (ast.Assign, ast.AnnAssign)):
            continue
        value = node.value
        if not isinstance(value, ast.Call):
            continue
        targets: Iterable[ast.expr]
        if isinstance(node, ast.Assign):
            targets = node.targets
        else:
            targets = (node.target,)
        origin = _call_origin(
            value,
            line=node.lineno,
            origins=origins,
            dialog_ranges=dialog_ranges,
        )
        if origin is None:
            continue
        for target in targets:
            if isinstance(target, ast.Name):
                origins.setdefault(target.id, []).append(origin)
    return origins


def _observer_names(assertion_source: str) -> set[str]:
    tree = ast.parse(assertion_source)
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id == "get_state_as_dict" and node.args:
                root = _root_name(node.args[0])
                if root is not None:
                    names.add(root)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr in {
                "getChild",
                "getChildren",
                "getState",
                "getCurrentSelection",
                "getTopFocusWindow",
            }:
                root = _root_name(node.func.value)
                if root is not None:
                    names.add(root)
                elif not isinstance(node.func.value, ast.Call):
                    names.add("__unresolved_dynamic_observer__")
        if isinstance(node, ast.Attribute) and node.attr == "CurrentSelection":
            root = _root_name(node.value)
            names.add(root or "__unresolved_dynamic_observer__")
    return names


def _post_action_history_commands(
    method: ast.FunctionDef, *, action_end_line: int
) -> list[dict[str, Any]]:
    commands = []
    for node in ast.walk(method):
        if (
            not isinstance(node, ast.Call)
            or node.lineno <= action_end_line
            or not isinstance(node.func, ast.Attribute)
            or node.func.attr != "executeCommand"
            or not node.args
            or not isinstance(node.args[0], ast.Constant)
            or node.args[0].value not in {".uno:Undo", ".uno:Redo"}
        ):
            continue
        commands.append(
            {"line": node.lineno, "command": str(node.args[0].value)}
        )
    return sorted(commands, key=lambda item: item["line"])


def _post_slice_same_dialog_uses(
    method: ast.FunctionDef,
    *,
    origins: Mapping[str, list[_Origin]],
    start_line: int,
    end_line: int,
) -> list[dict[str, Any]]:
    enclosing = [
        node
        for node in ast.walk(method)
        if isinstance(node, ast.With)
        and node.lineno <= start_line
        and node.end_lineno >= end_line
        and any(
            isinstance(item.context_expr, ast.Call)
            and _attribute_name(item.context_expr.func)
            in {
                "execute_dialog_through_command",
                "execute_modeless_dialog_through_command",
                "execute_blocking_action",
            }
            for item in node.items
        )
    ]
    if not enclosing:
        return []
    dialog = max(enclosing, key=lambda node: node.lineno)
    uses = []
    for node in ast.walk(dialog):
        if (
            not isinstance(node, ast.Name)
            or not isinstance(node.ctx, ast.Load)
            or not end_line < node.lineno <= dialog.end_lineno
        ):
            continue
        origin = _latest(origins, node.id, node.lineno)
        if (
            origin is not None
            and origin.kind in {"dialog", "dialog_widget"}
            and origin.root_line == dialog.lineno
        ):
            uses.append(
                {
                    "line": node.lineno,
                    "name": node.id,
                    "origin_kind": origin.kind,
                    "dialog_root_line": origin.root_line,
                }
            )
    unique = {
        (item["line"], item["name"], item["origin_kind"]): item for item in uses
    }
    return [unique[key] for key in sorted(unique)]


def _pre_slice_same_dialog_actions(
    source: str,
    method: ast.FunctionDef,
    *,
    start_line: int,
    end_line: int,
    other_action_sources: Iterable[str],
) -> list[dict[str, Any]]:
    enclosing = [
        node
        for node in ast.walk(method)
        if isinstance(node, ast.With)
        and node.lineno <= start_line
        and node.end_lineno >= end_line
        and any(
            isinstance(item.context_expr, ast.Call)
            and _attribute_name(item.context_expr.func)
            in {
                "execute_dialog_through_command",
                "execute_modeless_dialog_through_command",
                "execute_blocking_action",
            }
            for item in node.items
        )
    ]
    if not enclosing:
        return []
    dialog = max(enclosing, key=lambda node: node.lineno)
    lines = source.splitlines(keepends=True)
    method_start = sum(len(line) for line in lines[: method.lineno - 1])
    method_end = sum(len(line) for line in lines[: method.end_lineno])
    method_source = source[method_start:method_end]
    actions = []
    for snippet in other_action_sources:
        if not isinstance(snippet, str) or not snippet.strip():
            continue
        if method_source.count(snippet) != 1:
            continue
        offset = method_start + method_source.index(snippet)
        action_start = source[:offset].count("\n") + 1
        action_end = action_start + snippet.count("\n")
        if dialog.lineno <= action_start and action_end < start_line:
            actions.append(
                {
                    "start_line": action_start,
                    "end_line": action_end,
                    "dialog_root_line": dialog.lineno,
                }
            )
    return sorted(actions, key=lambda item: (item["start_line"], item["end_line"]))


def analyze_oracle_portability(
    *,
    source_path: Path,
    source_symbol: str,
    action_slice: Mapping[str, Any],
    assertions: Iterable[Mapping[str, Any]],
    other_action_sources: Iterable[str] = (),
    lifecycle: str | None = None,
) -> dict[str, Any]:
    source = source_path.read_text(encoding="utf-8")
    tree = ast.parse(source)
    method = _method(tree, source_symbol)
    if method is None:
        return {
            "classification": "review_unresolved_session_oracle",
            "reason_code": "source_method_missing",
            "observer_evidence": [],
        }
    start_line = int(action_slice["start_line"])
    end_line = int(action_slice["end_line"])
    history_commands = _post_action_history_commands(
        method, action_end_line=end_line
    )
    if lifecycle == "artifact_reopen_rebind" and history_commands:
        return {
            "classification": "exclude_post_reopen_history_dependency",
            "reason_code": "post_reopen_undo_redo_history_not_portable",
            "action_start_line": start_line,
            "action_end_line": end_line,
            "history_commands": history_commands,
            "observer_evidence": [],
            "prior_same_dialog_actions": [],
            "post_slice_dialog_uses": [],
        }
    origins = _origins(method)
    prior_dialog_actions = _pre_slice_same_dialog_actions(
        source,
        method,
        start_line=start_line,
        end_line=end_line,
        other_action_sources=other_action_sources,
    )
    if prior_dialog_actions:
        return {
            "classification": "exclude_prior_same_dialog_intent_dependency",
            "reason_code": (
                "prior_same_dialog_intents_rolled_back_when_dialog_is_cancelled"
            ),
            "action_start_line": start_line,
            "action_end_line": end_line,
            "observer_evidence": [],
            "history_commands": [],
            "prior_same_dialog_actions": prior_dialog_actions,
            "post_slice_dialog_uses": [],
        }
    retained_dialog_uses = _post_slice_same_dialog_uses(
        method,
        origins=origins,
        start_line=start_line,
        end_line=end_line,
    )
    if retained_dialog_uses:
        return {
            "classification": "exclude_post_slice_same_dialog_dependency",
            "reason_code": (
                "post_slice_uses_dialog_that_must_close_before_external_cli"
            ),
            "action_start_line": start_line,
            "action_end_line": end_line,
            "observer_evidence": [],
            "history_commands": [],
            "prior_same_dialog_actions": [],
            "post_slice_dialog_uses": retained_dialog_uses,
        }
    evidence = []
    has_pre_action_dialog = False
    has_pre_action_live_gui = False
    has_unresolved = False
    for assertion in assertions:
        assertion_line = int(assertion["line"])
        for name in sorted(_observer_names(str(assertion["source"]))):
            origin = _latest(origins, name, assertion_line)
            evidence.append(
                {
                    "assertion_line": assertion_line,
                    "observer_name": name,
                    "origin_kind": (
                        origin.kind if origin is not None else "unresolved"
                    ),
                    "origin_line": origin.line if origin is not None else None,
                    "origin_root_line": (
                        origin.root_line if origin is not None else None
                    ),
                }
            )
            if origin is None:
                has_unresolved = True
            elif (
                origin.kind in {"dialog", "dialog_widget"}
                and origin.root_line < start_line
            ):
                has_pre_action_dialog = True
            elif (
                origin.kind
                in {"top_window", "top_window_widget", "gui_widget"}
                and origin.line < start_line
            ):
                has_pre_action_live_gui = True
    if has_pre_action_dialog:
        classification = "exclude_pre_action_dialog_oracle"
        reason_code = (
            "pre_action_dialog_widget_cannot_observe_external_model_mutation"
        )
    elif has_unresolved:
        classification = "review_unresolved_session_oracle"
        reason_code = "session_observer_origin_unresolved"
    elif has_pre_action_live_gui:
        classification = "review_pre_action_live_gui_oracle"
        reason_code = "pre_action_live_gui_refresh_not_guaranteed"
    else:
        classification = "portable_fresh_or_model_oracle"
        reason_code = ""
    return {
        "classification": classification,
        "reason_code": reason_code,
        "action_start_line": start_line,
        "action_end_line": end_line,
        "observer_evidence": evidence,
        "history_commands": [],
        "prior_same_dialog_actions": [],
        "post_slice_dialog_uses": [],
    }


def _last_selected_cell_before(method: ast.FunctionDef, line: int) -> str | None:
    selections: list[tuple[int, str]] = []
    for node in ast.walk(method):
        if (
            not isinstance(node, ast.Call)
            or node.lineno >= line
            or not isinstance(node.func, ast.Attribute)
            or node.func.attr != "executeAction"
            or len(node.args) < 2
            or not isinstance(node.args[0], ast.Constant)
            or node.args[0].value != "SELECT"
        ):
            continue
        properties = node.args[1]
        if (
            not isinstance(properties, ast.Call)
            or not properties.args
            or not isinstance(properties.args[0], ast.Dict)
        ):
            continue
        for key, value in zip(properties.args[0].keys, properties.args[0].values):
            if (
                isinstance(key, ast.Constant)
                and key.value == "CELL"
                and isinstance(value, ast.Constant)
                and isinstance(value.value, str)
            ):
                selections.append((node.lineno, value.value))
    return max(selections)[1] if selections else None


def adjudicate_live_gui_refresh(
    *,
    source_path: Path,
    source_symbol: str,
    action_slice: Mapping[str, Any],
    capability: str,
    request_arguments: Mapping[str, Any],
) -> dict[str, Any]:
    tree = ast.parse(source_path.read_text(encoding="utf-8"))
    method = _method(tree, source_symbol)
    if method is None:
        return {
            "classification": "review_pre_action_live_gui_oracle",
            "reason_code": "source_method_missing",
        }
    if capability == "spreadsheet.sheet.activate":
        return {
            "classification": "portable_fresh_or_model_oracle",
            "reason_code": "active_sheet_is_controller_view_state",
            "semantic_basis": (
                "XSpreadsheetView.setActiveSheet sets the sheet shown in the view"
            ),
        }
    if capability == "presentation.slide.duplicate":
        return {
            "classification": "portable_fresh_or_model_oracle",
            "reason_code": "duplicated_slide_is_set_as_current_controller_page",
            "semantic_basis": (
                "the capability duplicates the current XDrawPage, calls "
                "controller.setCurrentPage on the duplicate, and processes events"
            ),
        }
    if capability == "spreadsheet.comment.set":
        target = request_arguments.get("cell")
        selected = _last_selected_cell_before(
            method, int(action_slice["start_line"])
        )
        if isinstance(target, str) and selected == target:
            return {
                "classification": "portable_fresh_or_model_oracle",
                "reason_code": "comment_target_matches_preserved_current_cell",
                "semantic_basis": (
                    "the connector mutates the selected target annotation and "
                    "processes pending view events"
                ),
                "preserved_selected_cell": selected,
                "target_cell": target,
            }
        return {
            "classification": "exclude_pre_action_live_gui_oracle",
            "reason_code": "comment_target_not_selected_after_slice_replacement",
            "semantic_basis": (
                "the connector mutates the target annotation but does not select "
                "that cell; CurrentCellCommentText observes the preserved selection"
            ),
            "preserved_selected_cell": selected,
            "target_cell": target,
        }
    if capability == "calc.named_range.configure":
        return {
            "classification": "exclude_pre_action_live_gui_oracle",
            "reason_code": "named_range_creation_does_not_set_position_display",
            "semantic_basis": (
                "NamedRanges.addNewByName creates the model object, but the fixed "
                "connector does not select the name or update the position display"
            ),
        }
    return {
        "classification": "review_pre_action_live_gui_oracle",
        "reason_code": "live_gui_refresh_semantics_unresolved",
    }


__all__ = ["adjudicate_live_gui_refresh", "analyze_oracle_portability"]
