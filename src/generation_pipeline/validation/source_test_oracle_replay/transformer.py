from __future__ import annotations

import ast
import hashlib
from pathlib import Path
from typing import Any, Mapping

from generation_pipeline.validation.source_test_oracle_replay.contracts import STORContractError, validate_lifecycle


_IMPORT = (
    "from generation_pipeline.validation.source_test_oracle_replay.bridge import "
    "stor_execute_fixed_action\n"
)


def _assertions(source: str) -> list[dict[str, Any]]:
    tree = ast.parse(source)
    nodes = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr.startswith("assert")
        ):
            nodes.append(node)
    result = []
    for node in sorted(nodes, key=lambda item: (item.lineno, item.col_offset)):
        segment = ast.get_source_segment(source, node) or ""
        result.append(
                {
                    "source": segment,
                    "ast": ast.dump(node, include_attributes=False),
                    "sha256": hashlib.sha256(segment.encode("utf-8")).hexdigest(),
                    "line": node.lineno,
                    "end_line": node.end_lineno,
                }
            )
    return result


def _assertion_identity(records: list[dict[str, Any]]) -> list[dict[str, str]]:
    return [
        {key: str(record[key]) for key in ("source", "ast", "sha256")}
        for record in records
    ]


def _oracle_evaluation_lines(source: str, *, action_line: int) -> list[int]:
    tree = ast.parse(source)
    assertions = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr.startswith("assert")
        and node.lineno > action_line
    ]
    definitions = [
        node
        for node in ast.walk(tree)
        if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign))
        and node.lineno > action_line
    ]
    lines: set[int] = set()
    for assertion in assertions:
        lines.update(range(assertion.lineno, assertion.end_lineno + 1))
        needed = {
            node.id
            for node in ast.walk(assertion)
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)
        }
        boundary = assertion.lineno
        while needed:
            candidates = [
                node
                for node in definitions
                if node.end_lineno < boundary
                and any(
                    isinstance(name, ast.Name)
                    and isinstance(name.ctx, ast.Store)
                    and name.id in needed
                    for name in ast.walk(node)
                )
            ]
            if not candidates:
                break
            selected = max(candidates, key=lambda node: node.end_lineno)
            lines.update(range(selected.lineno, selected.end_lineno + 1))
            stored = {
                node.id
                for node in ast.walk(selected)
                if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store)
            }
            needed -= stored
            needed.update(
                node.id
                for node in ast.walk(selected)
                if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)
            )
            boundary = selected.lineno
    return sorted(lines)


def _enclosing_dialog_context(
    source: str, *, start_line: int, end_line: int
) -> dict[str, Any] | None:
    candidates: list[tuple[ast.With, ast.withitem, ast.Call]] = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.With):
            continue
        if not (node.lineno <= start_line and node.end_lineno >= end_line):
            continue
        for item in node.items:
            expression = item.context_expr
            if not isinstance(expression, ast.Call):
                continue
            function = expression.func
            if not (
                isinstance(function, ast.Attribute)
                and function.attr
                in {
                    "execute_dialog_through_command",
                    "execute_modeless_dialog_through_command",
                }
            ):
                continue
            if not isinstance(item.optional_vars, ast.Name):
                continue
            candidates.append((node, item, expression))
    if not candidates:
        return None
    _, item, expression = max(
        candidates, key=lambda value: (value[0].lineno, -value[0].end_lineno)
    )
    keyword = next(
        (value for value in expression.keywords if value.arg == "close_button"),
        None,
    )
    role = "ok"
    if keyword is not None:
        if not isinstance(keyword.value, ast.Constant) or not isinstance(
            keyword.value.value, str
        ):
            return None
        role = keyword.value.value
    return {
        "handle": item.optional_vars.id,
        "call": expression,
        "close_keyword": keyword,
        "close_role": role,
    }


def _node_offsets(source: str, node: ast.AST) -> tuple[int, int]:
    starts = [0]
    starts.extend(index + 1 for index, value in enumerate(source) if value == "\n")
    return (
        starts[node.lineno - 1] + node.col_offset,
        starts[node.end_lineno - 1] + node.end_col_offset,
    )


def _suppress_dialog_autoclose(source: str, context: Mapping[str, Any]) -> str:
    keyword = context["close_keyword"]
    if keyword is not None:
        start, end = _node_offsets(source, keyword.value)
        return source[:start] + '""' + source[end:]
    call = context["call"]
    start, end = _node_offsets(source, call)
    if source[end - 1] != ")":
        raise STORContractError("dialog call has an unexpected source boundary")
    body = source[start : end - 1]
    insertion = start + len(body.rstrip())
    return source[:insertion] + ', close_button=""' + source[insertion:]


def derive_stor_test(
    *,
    source_path: Path,
    eligibility: Mapping[str, Any],
    lifecycle: str,
    output_path: Path,
) -> dict[str, Any]:
    validate_lifecycle(lifecycle)
    if eligibility.get("eligible") is not True:
        raise STORContractError("cannot transform an ineligible STOR source")
    source = source_path.read_text(encoding="utf-8")
    action_slice = eligibility.get("action_slice")
    if not isinstance(action_slice, Mapping):
        raise STORContractError("eligibility record omitted action slice")
    snippet = action_slice.get("source_text")
    if not isinstance(snippet, str):
        raise STORContractError("approved action slice no longer matches source")
    start_line = int(action_slice["start_line"])
    end_line = int(action_slice["end_line"])
    original_lines = source.splitlines(keepends=True)
    bounded_source = "".join(original_lines[start_line - 1 : end_line])
    if bounded_source.rstrip("\r\n") != snippet.rstrip("\r\n"):
        raise STORContractError("approved action slice no longer matches source")
    indent = snippet[: len(snippet) - len(snippet.lstrip())]
    handle = eligibility.get("document_handle_name") or "document"
    if not isinstance(handle, str) or not handle.isidentifier():
        raise STORContractError("invalid source document handle")
    call = (
        f"{handle} = stor_execute_fixed_action("
        f"document=locals().get(\"{handle}\"), "
        "lifecycle=\"artifact_reopen_rebind\")"
        if lifecycle == "artifact_reopen_rebind"
        else "stor_execute_fixed_action("
        f"document=locals().get(\"{handle}\"), "
        "lifecycle=\"attached_uno_session\")"
    )
    dialog_context = _enclosing_dialog_context(
        source, start_line=start_line, end_line=end_line
    )
    dialog_handle = None
    if (
        lifecycle == "artifact_reopen_rebind"
        and dialog_context is not None
        and dialog_context["close_role"] == ""
    ):
        dialog_handle = dialog_context["handle"]
    elif (
        lifecycle == "attached_uno_session"
        and dialog_context is not None
        and dialog_context["close_role"].casefold() in {"ok", "yes"}
    ):
        dialog_handle = dialog_context["handle"]
        source = _suppress_dialog_autoclose(source, dialog_context)
    lines = source.splitlines(keepends=True)
    replacement = []
    if dialog_handle is not None:
        replacement.append(
            indent
            + "self.ui_test.close_dialog_through_button("
            + f'{dialog_handle}.getChild("cancel"), {dialog_handle})\n'
        )
    replacement.append(indent + call + "\n")
    transformed = "".join(
        [*lines[: start_line - 1], *replacement, *lines[end_line:]]
    )
    tree = ast.parse(transformed)
    insert_line = 0
    if tree.body and isinstance(tree.body[0], ast.Expr) and isinstance(
        tree.body[0].value, ast.Constant
    ) and isinstance(tree.body[0].value.value, str):
        insert_line = int(tree.body[0].end_lineno)
    lines = transformed.splitlines(keepends=True)
    lines.insert(insert_line, _IMPORT)
    derived = "".join(lines)
    ast.parse(derived)
    before = _assertions(source)
    after = _assertions(derived)
    if _assertion_identity(before) != _assertion_identity(after):
        raise STORContractError("assertion drift detected")
    derived_tree = ast.parse(derived)
    action_lines = [
        node.lineno
        for node in ast.walk(derived_tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "stor_execute_fixed_action"
    ]
    if len(action_lines) != 1:
        raise STORContractError("derived test must contain one STOR action")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(derived, encoding="utf-8")
    return {
        "source_path": str(source_path),
        "derived_path": str(output_path),
        "source_symbol": eligibility["source_symbol"],
        "source_method_sha256": eligibility["source_method_sha256"],
        "lifecycle": lifecycle,
        "document_handle_name": handle,
        "pre_bridge_dialog_cancel_handle": dialog_handle,
        "action_slice": dict(action_slice),
        "assertion_count": len(before),
        "assertion_preserved": True,
        "source_assertions": before,
        "derived_assertions": after,
        "oracle_evaluation_lines": _oracle_evaluation_lines(
            derived, action_line=action_lines[0]
        ),
    }


__all__ = ["derive_stor_test"]
