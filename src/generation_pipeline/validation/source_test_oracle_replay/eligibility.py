from __future__ import annotations

import ast
from dataclasses import asdict
import textwrap
from typing import Any, Mapping

from generation_pipeline.validation.source_test_oracle_replay.contracts import ActionSlice, ResolvedSTORInput


_SESSION_ORACLE_MARKERS = (
    "get_state_as_dict(",
    "getTopFocusWindow(",
    ".CurrentSelection",
    ".getCurrentSelection(",
    "getChild(",
    "wait_until_child_is_available(",
)


def _assertion_calls(tree: ast.AST) -> list[ast.Call]:
    calls = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        if node.func.attr.startswith("assert"):
            calls.append(node)
    return sorted(calls, key=lambda item: (item.lineno, item.col_offset))


def _names(tree: ast.AST, context: type[ast.expr_context]) -> set[str]:
    return {
        node.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Name) and isinstance(node.ctx, context)
    }


def _target_actions(
    intent: Mapping[str, Any], task_spec: Mapping[str, Any]
) -> list[Mapping[str, Any]]:
    source_ids = set(intent.get("source_action_ids", []))
    capability = intent.get("capability")
    candidates: list[Mapping[str, Any]] = [
        action
        for action in task_spec.get("actions", [])
        if isinstance(action, Mapping)
        and action.get("action_id") in source_ids
        and action.get("capability") == capability
    ]
    if candidates:
        return candidates
    aggregate = [
        action
        for action in task_spec.get("actions", [])
        if isinstance(action, Mapping) and action.get("action_id") in source_ids
    ]
    return aggregate if len(aggregate) == len(source_ids) and aggregate else []


def analyze_eligibility(
    resolved: ResolvedSTORInput, *, allow_session_oracle: bool = False
) -> dict[str, Any]:
    source = resolved.source_path.read_text(encoding="utf-8")
    tree = ast.parse(source)
    method_parts = resolved.source_symbol.split(".")
    method = None
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == method_parts[0]:
            method = next(
                (
                    child
                    for child in node.body
                    if isinstance(child, ast.FunctionDef)
                    and child.name == method_parts[1]
                ),
                None,
            )
            break
    targets = _target_actions(resolved.intent, resolved.task_spec)
    base = {
        "module": resolved.module,
        "app": resolved.app,
        "source_id": resolved.source_id,
        "intent_id": resolved.intent_id,
        "source_path": str(resolved.source_path),
        "source_symbol": resolved.source_symbol,
        "source_method_sha256": resolved.source_method_sha256,
        "fixed_cli_test": str(resolved.fixed_cli_test_path),
        "source_provenance": resolved.provenance,
    }
    if not targets:
        return {**base, "eligible": False, "reason_code": "source_slice_ambiguous"}
    if method is None:
        return {**base, "eligible": False, "reason_code": "source_method_missing"}
    lines = source.splitlines(keepends=True)
    method_start = sum(len(line) for line in lines[: method.lineno - 1])
    method_end = sum(len(line) for line in lines[: method.end_lineno])
    method_source = source[method_start:method_end]
    spans = []
    for target in targets:
        evidence = target.get("source_evidence")
        snippet = evidence.get("snippet") if isinstance(evidence, Mapping) else None
        if (
            not isinstance(snippet, str)
            or not snippet.strip()
            or method_source.count(snippet) != 1
        ):
            return {
                **base,
                "eligible": False,
                "reason_code": "source_slice_ambiguous",
            }
        snippet_offset = method_start + method_source.index(snippet)
        start = source[:snippet_offset].count("\n") + 1
        spans.append((start, start + snippet.count("\n")))
    start_line = min(start for start, _ in spans)
    end_line = max(end for _, end in spans)
    snippet = "".join(lines[start_line - 1 : end_line]).rstrip("\r\n")
    document_handle_name = None
    enclosing_with = [
        node
        for node in ast.walk(method)
        if isinstance(node, (ast.With, ast.AsyncWith))
        and node.lineno < start_line <= node.end_lineno
    ]
    for node in sorted(enclosing_with, key=lambda item: item.lineno, reverse=True):
        for with_item in node.items:
            call = with_item.context_expr
            function = call.func if isinstance(call, ast.Call) else None
            name = (
                function.attr
                if isinstance(function, ast.Attribute)
                else function.id
                if isinstance(function, ast.Name)
                else ""
            )
            if name in {"load_file", "create_doc_in_start_center"} and isinstance(
                with_item.optional_vars, ast.Name
            ):
                document_handle_name = with_item.optional_vars.id
                break
        if document_handle_name is not None:
            break
    compound_headers = (
        ast.With,
        ast.AsyncWith,
        ast.If,
        ast.For,
        ast.AsyncFor,
        ast.While,
        ast.Try,
        ast.Match,
    )
    if any(
        isinstance(node, compound_headers)
        and node.lineno == start_line
        and node.end_lineno > end_line
        for node in ast.walk(method)
    ):
        return {
            **base,
            "eligible": False,
            "reason_code": "interleaved_intents",
        }
    target_ids = {str(target["action_id"]) for target in targets}
    for other in resolved.task_spec.get("actions", []):
        if not isinstance(other, Mapping) or str(other.get("action_id")) in target_ids:
            continue
        other_evidence = other.get("source_evidence")
        other_snippet = (
            other_evidence.get("snippet")
            if isinstance(other_evidence, Mapping)
            else None
        )
        if isinstance(other_snippet, str) and other_snippet.strip() in snippet:
            return {
                **base,
                "eligible": False,
                "reason_code": "interleaved_intents",
            }
    try:
        snippet_tree = ast.parse(textwrap.dedent(snippet))
    except SyntaxError:
        return {**base, "eligible": False, "reason_code": "source_slice_ambiguous"}
    if _assertion_calls(snippet_tree):
        return {**base, "eligible": False, "reason_code": "interleaved_intents"}

    defined = _names(snippet_tree, ast.Store)
    post_nodes = [
        node
        for node in ast.walk(method)
        if hasattr(node, "lineno") and int(node.lineno) > end_line
    ]
    post_uses = {
        node.id
        for root in post_nodes
        for node in ast.walk(root)
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)
    }
    escaped = sorted(defined & post_uses)
    if escaped:
        return {
            **base,
            "eligible": False,
            "reason_code": "escaped_gui_variable",
            "escaped_names": escaped,
        }

    assertions = [call for call in _assertion_calls(method) if call.lineno > end_line]
    if not assertions:
        return {**base, "eligible": False, "reason_code": "source_oracle_missing"}
    assertion_records = []
    for call in assertions:
        segment = ast.get_source_segment(source, call) or ""
        assertion_records.append(
            {
                "line": call.lineno,
                "source": segment,
                "ast": ast.dump(call, include_attributes=False),
            }
        )
    session_oracle = any(
        marker in record["source"]
        for record in assertion_records
        for marker in _SESSION_ORACLE_MARKERS
    )
    if session_oracle and not allow_session_oracle:
        return {
            **base,
            "eligible": False,
            "reason_code": "session_oracle",
            "assertions": assertion_records,
        }
    action_slice = ActionSlice(
        start_line=start_line,
        end_line=end_line,
        source_text=snippet,
        action_ids=tuple(str(target["action_id"]) for target in targets),
        defined_names=tuple(sorted(defined)),
        post_slice_uses=tuple(sorted(post_uses)),
    )
    return {
        **base,
        "eligible": True,
        "reason_code": "",
        "action_slice": asdict(action_slice),
        "assertions": assertion_records,
        "capability": resolved.intent["capability"],
        "command": resolved.approved_request["command"],
        "document_handle_name": document_handle_name,
        "session_oracle_extension": session_oracle,
    }


__all__ = ["analyze_eligibility"]
