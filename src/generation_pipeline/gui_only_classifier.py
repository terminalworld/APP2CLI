from __future__ import annotations

import argparse
import ast
from dataclasses import dataclass
import json
from pathlib import Path
from typing import Any, Iterable, Mapping


SCHEMA_VERSION = 1
OUTPUT_NAME = "GUI_ONLY_CLASSIFICATION.json"

GUI = "gui"
NON_GUI = "non_gui"
UNKNOWN = "unknown"

GUI_CALLS = {
    "execute_dialog_through_action",
    "execute_dialog_through_command",
    "getAccessibleChild",
    "getAccessibleContext",
    "getAccessibleName",
    "getAccessibleRole",
    "getAccessibleStateSet",
    "getChild",
    "getChildren",
    "getPosSize",
    "getState",
    "getTopFocusWindow",
    "getType",
    "get_state_as_dict",
}

NON_GUI_CALLS = {
    "create_doc_in_start_center",
    "fromstring",
    "getCurrentComponent",
    "getDocumentProperties",
    "getPages",
    "getText",
    "get_component",
    "get_url_for_data_file",
    "load_empty_file",
    "load_file",
    "open",
    "parse",
    "read_bytes",
    "read_text",
    "store",
    "storeAsURL",
    "storeToURL",
    "ZipFile",
}

PROPAGATING_CALLS = {
    "all",
    "any",
    "bool",
    "count",
    "endswith",
    "float",
    "format",
    "int",
    "join",
    "len",
    "list",
    "lower",
    "max",
    "min",
    "replace",
    "set",
    "sorted",
    "split",
    "startswith",
    "str",
    "strip",
    "sum",
    "tuple",
    "upper",
}

NON_GUI_ATTRIBUTES = {
    "CurrentController",
    "DocumentProperties",
    "PageCount",
    "String",
    "Text",
}

LIKELY_ASSERTION_HELPER_PREFIXES = ("assert", "check", "validate", "verify")


@dataclass(frozen=True)
class Trace:
    kinds: frozenset[str] = frozenset()
    unresolved: frozenset[str] = frozenset()

    def merge(self, *others: "Trace") -> "Trace":
        kinds = set(self.kinds)
        unresolved = set(self.unresolved)
        for other in others:
            kinds.update(other.kinds)
            unresolved.update(other.unresolved)
        return Trace(frozenset(kinds), frozenset(unresolved))


EMPTY = Trace()
GUI_TRACE = Trace(frozenset({GUI}))
NON_GUI_TRACE = Trace(frozenset({NON_GUI}))


def _unknown(label: str) -> Trace:
    return Trace(frozenset({UNKNOWN}), frozenset({label}))


def _call_name(call: ast.Call) -> str:
    function = call.func
    if isinstance(function, ast.Name):
        return function.id
    if isinstance(function, ast.Attribute):
        return function.attr
    return "<dynamic-call>"


def _is_literal(node: ast.AST) -> bool:
    try:
        ast.literal_eval(node)
        return True
    except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
        return False


def _merge_traces(values: Iterable[Trace]) -> Trace:
    result = EMPTY
    for value in values:
        result = result.merge(value)
    return result


def _trace_label(trace: Trace) -> str:
    if trace.kinds == frozenset({GUI}) and not trace.unresolved:
        return "gui_state"
    if NON_GUI in trace.kinds and GUI in trace.kinds:
        return "mixed_gui_and_non_gui"
    if NON_GUI in trace.kinds:
        return "non_gui_observable"
    if UNKNOWN in trace.kinds or trace.unresolved:
        return "unresolved"
    return "no_observable"


class _CaseAnalyzer:
    def __init__(
        self,
        *,
        source: str,
        class_node: ast.ClassDef,
        selected: ast.FunctionDef,
    ) -> None:
        self.source = source
        self.selected = selected
        self.methods = {
            node.name: node
            for node in class_node.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        self.assertions: dict[tuple[str, int, str], dict[str, Any]] = {}
        self.unresolved_helpers: set[str] = set()

    def run(self) -> dict[str, Any]:
        self._analyze_method(self.selected, {}, ())
        assertions = []
        for key in sorted(self.assertions, key=lambda item: (item[1], item[0], item[2])):
            item = self.assertions[key]
            trace = item.pop("_trace")
            item["observable_kind"] = _trace_label(trace)
            item["trace_kinds"] = sorted(trace.kinds)
            item["unresolved"] = sorted(trace.unresolved)
            assertions.append(item)

        all_gui = bool(assertions) and all(
            item["observable_kind"] == "gui_state" for item in assertions
        )
        gui_only = all_gui and not self.unresolved_helpers
        if gui_only:
            reason = "all_reachable_assertions_are_gui_state"
        elif not assertions:
            reason = "no_reachable_assertions"
        elif self.unresolved_helpers:
            reason = "unresolved_assertion_helper"
        elif any(
            item["observable_kind"] in {"non_gui_observable", "mixed_gui_and_non_gui"}
            for item in assertions
        ):
            reason = "contains_non_gui_observable"
        else:
            reason = "contains_unresolved_assertion"
        return {
            "gui_only": gui_only,
            "reason_code": reason,
            "assertions": assertions,
            "unresolved_helpers": sorted(self.unresolved_helpers),
        }

    def _analyze_method(
        self,
        method: ast.FunctionDef | ast.AsyncFunctionDef,
        initial_env: Mapping[str, Trace],
        stack: tuple[str, ...],
    ) -> Trace:
        if method.name in stack:
            return _unknown(f"recursive-helper:{method.name}")
        env = dict(initial_env)
        env.setdefault("self", EMPTY)
        returns: list[Trace] = []
        self._process_statements(method.body, env, (*stack, method.name), returns)
        return _merge_traces(returns)

    def _process_statements(
        self,
        statements: Iterable[ast.stmt],
        env: dict[str, Trace],
        stack: tuple[str, ...],
        returns: list[Trace],
    ) -> None:
        for statement in statements:
            if isinstance(statement, (ast.Assign, ast.AnnAssign)):
                value = statement.value
                trace = self._eval(value, env, stack) if value is not None else EMPTY
                targets = statement.targets if isinstance(statement, ast.Assign) else [statement.target]
                for target in targets:
                    self._bind(target, trace, env)
            elif isinstance(statement, ast.AugAssign):
                trace = self._eval(statement.target, env, stack).merge(
                    self._eval(statement.value, env, stack)
                )
                self._bind(statement.target, trace, env)
            elif isinstance(statement, (ast.With, ast.AsyncWith)):
                local = dict(env)
                for item in statement.items:
                    trace = self._eval(item.context_expr, env, stack)
                    if item.optional_vars is not None:
                        self._bind(item.optional_vars, trace, local)
                self._process_statements(statement.body, local, stack, returns)
                self._merge_env(env, local)
            elif isinstance(statement, ast.If):
                self._eval(statement.test, env, stack)
                left = dict(env)
                right = dict(env)
                self._process_statements(statement.body, left, stack, returns)
                self._process_statements(statement.orelse, right, stack, returns)
                self._merge_env(env, left, right)
            elif isinstance(statement, (ast.For, ast.AsyncFor)):
                local = dict(env)
                self._bind(statement.target, self._eval(statement.iter, env, stack), local)
                self._process_statements(statement.body, local, stack, returns)
                self._process_statements(statement.orelse, local, stack, returns)
                self._merge_env(env, local)
            elif isinstance(statement, ast.While):
                self._eval(statement.test, env, stack)
                local = dict(env)
                self._process_statements(statement.body, local, stack, returns)
                self._process_statements(statement.orelse, local, stack, returns)
                self._merge_env(env, local)
            elif isinstance(statement, ast.Try):
                branches: list[dict[str, Trace]] = []
                for body in [statement.body, statement.orelse, statement.finalbody, *[x.body for x in statement.handlers]]:
                    local = dict(env)
                    self._process_statements(body, local, stack, returns)
                    branches.append(local)
                self._merge_env(env, *branches)
            elif isinstance(statement, ast.Return):
                returns.append(
                    self._eval(statement.value, env, stack)
                    if statement.value is not None
                    else EMPTY
                )
            elif isinstance(statement, ast.Assert):
                self._record_assertion(
                    method_name=stack[-1],
                    line=statement.lineno,
                    expression=ast.get_source_segment(self.source, statement) or ast.unparse(statement),
                    arguments=[statement.test],
                    env=env,
                    stack=stack,
                )
            elif isinstance(statement, ast.Expr):
                value = statement.value
                if isinstance(value, ast.Call) and self._is_local_helper_call(value):
                    self._eval(value, env, stack)
                elif isinstance(value, ast.Call) and _call_name(value).startswith("assert"):
                    self._record_assertion(
                        method_name=stack[-1],
                        line=value.lineno,
                        expression=ast.get_source_segment(self.source, value) or ast.unparse(value),
                        arguments=list(value.args),
                        env=env,
                        stack=stack,
                    )
                else:
                    self._eval(value, env, stack)

    def _is_local_helper_call(self, call: ast.Call) -> bool:
        return (
            isinstance(call.func, ast.Attribute)
            and isinstance(call.func.value, ast.Name)
            and call.func.value.id == "self"
            and call.func.attr in self.methods
        )

    def _record_assertion(
        self,
        *,
        method_name: str,
        line: int,
        expression: str,
        arguments: list[ast.AST],
        env: Mapping[str, Trace],
        stack: tuple[str, ...],
    ) -> None:
        relevant = [argument for argument in arguments if not _is_literal(argument)]
        trace = _merge_traces(self._eval(argument, env, stack) for argument in relevant)
        key = (method_name, line, expression)
        existing = self.assertions.get(key)
        if existing is None:
            self.assertions[key] = {
                "origin_method": method_name,
                "line": line,
                "expression": expression,
                "_trace": trace,
            }
        else:
            existing["_trace"] = existing["_trace"].merge(trace)

    def _eval(self, node: ast.AST | None, env: Mapping[str, Trace], stack: tuple[str, ...]) -> Trace:
        if node is None or isinstance(node, ast.Constant):
            return EMPTY
        if isinstance(node, ast.Name):
            return env.get(node.id, _unknown(f"name:{node.id}"))
        if isinstance(node, ast.Attribute):
            base = self._eval(node.value, env, stack)
            if GUI in base.kinds:
                return base
            if NON_GUI in base.kinds:
                return base
            if node.attr in NON_GUI_ATTRIBUTES:
                return NON_GUI_TRACE.merge(base)
            return base if base.kinds else _unknown(f"attribute:{node.attr}")
        if isinstance(node, ast.Subscript):
            return self._eval(node.value, env, stack).merge(self._eval(node.slice, env, stack))
        if isinstance(node, ast.Call):
            return self._eval_call(node, env, stack)
        if isinstance(node, ast.NamedExpr):
            trace = self._eval(node.value, env, stack)
            if isinstance(env, dict):
                self._bind(node.target, trace, env)
            return trace
        if isinstance(node, ast.Lambda):
            return _unknown("lambda")
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp)):
            values = [self._eval(node.elt, env, stack)]
            values.extend(self._eval(generator.iter, env, stack) for generator in node.generators)
            values.extend(self._eval(condition, env, stack) for generator in node.generators for condition in generator.ifs)
            return _merge_traces(values)
        if isinstance(node, ast.DictComp):
            values = [self._eval(node.key, env, stack), self._eval(node.value, env, stack)]
            values.extend(self._eval(generator.iter, env, stack) for generator in node.generators)
            return _merge_traces(values)
        if isinstance(node, ast.comprehension):
            return self._eval(node.iter, env, stack)
        fields = []
        for child in ast.iter_child_nodes(node):
            fields.append(self._eval(child, env, stack))
        return _merge_traces(fields)

    def _eval_call(self, call: ast.Call, env: Mapping[str, Trace], stack: tuple[str, ...]) -> Trace:
        name = _call_name(call)
        arguments = [self._eval(argument, env, stack) for argument in call.args]
        arguments.extend(self._eval(keyword.value, env, stack) for keyword in call.keywords)
        argument_trace = _merge_traces(arguments)

        if name in GUI_CALLS:
            return GUI_TRACE
        if name in NON_GUI_CALLS:
            return NON_GUI_TRACE

        receiver = EMPTY
        if isinstance(call.func, ast.Attribute):
            receiver = self._eval(call.func.value, env, stack)
            if isinstance(call.func.value, ast.Name) and call.func.value.id == "self":
                helper = self.methods.get(name)
                if helper is not None and name not in stack:
                    helper_env = self._helper_env(helper, call, env, stack)
                    return self._analyze_method(helper, helper_env, stack)
                if name.lower().startswith(LIKELY_ASSERTION_HELPER_PREFIXES) and not name.startswith("assert"):
                    self.unresolved_helpers.add(name)

        combined = receiver.merge(argument_trace)
        if name in PROPAGATING_CALLS:
            return combined
        if GUI in receiver.kinds:
            return receiver
        if NON_GUI in receiver.kinds:
            return receiver
        if name.startswith("assert"):
            return argument_trace
        return combined.merge(_unknown(f"call:{name}"))

    def _helper_env(
        self,
        helper: ast.FunctionDef | ast.AsyncFunctionDef,
        call: ast.Call,
        env: Mapping[str, Trace],
        stack: tuple[str, ...],
    ) -> dict[str, Trace]:
        parameters = [argument.arg for argument in helper.args.args if argument.arg != "self"]
        result: dict[str, Trace] = {}
        for parameter, argument in zip(parameters, call.args):
            result[parameter] = self._eval(argument, env, stack)
        for keyword in call.keywords:
            if keyword.arg in parameters:
                result[keyword.arg] = self._eval(keyword.value, env, stack)
        for parameter in parameters:
            result.setdefault(parameter, _unknown(f"helper-argument:{helper.name}.{parameter}"))
        return result

    @staticmethod
    def _bind(target: ast.AST, trace: Trace, env: dict[str, Trace]) -> None:
        if isinstance(target, ast.Name):
            env[target.id] = trace
        elif isinstance(target, (ast.Tuple, ast.List)):
            for child in target.elts:
                _CaseAnalyzer._bind(child, trace, env)

    @staticmethod
    def _merge_env(target: dict[str, Trace], *branches: Mapping[str, Trace]) -> None:
        for name in set(target).union(*(branch.keys() for branch in branches)):
            values = [target.get(name, EMPTY)]
            values.extend(branch.get(name, _unknown(f"branch:{name}")) for branch in branches)
            target[name] = _merge_traces(values)


def classify_case_source(*, source: str, class_name: str, method_name: str) -> dict[str, Any]:
    tree = ast.parse(source)
    classes = [node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == class_name]
    if len(classes) != 1:
        raise ValueError(f"expected one class {class_name}, found {len(classes)}")
    methods = [
        node
        for node in classes[0].body
        if isinstance(node, ast.FunctionDef) and node.name == method_name
    ]
    if len(methods) != 1:
        raise ValueError(f"expected one method {class_name}.{method_name}, found {len(methods)}")
    return _CaseAnalyzer(source=source, class_node=classes[0], selected=methods[0]).run()


def classify_gui_only_cases(*, capsule_root: Path, source_root: Path) -> dict[str, Any]:
    capsule_root = capsule_root.resolve()
    source_root = source_root.resolve()
    index = json.loads((capsule_root / "CASE_INDEX.json").read_text(encoding="utf-8"))
    cases = []
    for entry in index["cases"]:
        manifest = json.loads((capsule_root / entry["manifest"]).read_text(encoding="utf-8"))
        source_info = manifest["source"]
        source_path = source_root / source_info["path"]
        source = source_path.read_text(encoding="utf-8")
        result = classify_case_source(
            source=source,
            class_name=source_info["class_name"],
            method_name=source_info["method_name"],
        )
        cases.append(
            {
                "case_id": entry["case_id"],
                "selector": entry["selector"],
                "source_path": source_info["path"],
                **result,
            }
        )
    gui_only = sum(item["gui_only"] for item in cases)
    return {
        "schema_version": SCHEMA_VERSION,
        "classification_unit": "gui_test_case",
        "policy": (
            "gui_only=true only when at least one reachable assertion exists and "
            "every assertion is statically proven to depend exclusively on GUI state; "
            "mixed, assertion-free, and unresolved cases are false"
        ),
        "total_cases": len(cases),
        "gui_only_cases": gui_only,
        "non_gui_only_cases": len(cases) - gui_only,
        "cases": cases,
    }


def write_gui_only_classification(*, capsule_root: Path, source_root: Path) -> dict[str, Any]:
    result = classify_gui_only_cases(capsule_root=capsule_root, source_root=source_root)
    output = capsule_root.resolve() / OUTPUT_NAME
    output.write_text(
        json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capsule-root", type=Path, required=True)
    parser.add_argument("--source-root", type=Path, required=True)
    args = parser.parse_args()
    result = write_gui_only_classification(
        capsule_root=args.capsule_root,
        source_root=args.source_root,
    )
    print(json.dumps({key: value for key, value in result.items() if key != "cases"}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
