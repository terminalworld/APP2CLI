from __future__ import annotations

import ast
from abc import ABC, abstractmethod
import argparse
from copy import deepcopy
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
from typing import Any, Callable

from generation_pipeline.config import PROJECT_ROOT
from generation_pipeline.task_spec import validate_task_spec


SOURCE_RESOLUTION_CONTRACT_REVISION = (
    "python_source_locations_unique_helper_callsite_compound_completion_v3"
)
SOURCE_RESOLUTION_CONTRACT_SHA256 = hashlib.sha256(
    SOURCE_RESOLUTION_CONTRACT_REVISION.encode("utf-8")
).hexdigest()


class PipelineRuntimeError(ValueError):
    pass


class OperationAdapter(ABC):
    capability: str
    operation_type: str
    command_name: str
    argument_names: tuple[str, ...]
    coordinate_base: int
    validation_group: str

    @abstractmethod
    def decode_arguments(self, action: dict[str, Any]) -> dict[str, Any]:
        pass

    @abstractmethod
    def render_cli_argv(self, action: dict[str, Any]) -> list[str]:
        pass

    @abstractmethod
    def configure_parser(self, parser: argparse.ArgumentParser) -> None:
        pass

    @abstractmethod
    def execute(
        self, project: dict[str, Any], args: argparse.Namespace
    ) -> dict[str, Any]:
        pass

    def normalize_result(self, result: dict[str, Any]) -> dict[str, Any]:
        return result

    @abstractmethod
    def validate_on_synthetic_fixture(
        self,
        run_command: Callable[..., Any],
        project_path: Path,
    ) -> list[dict[str, Any]]:
        pass


class ObserverAdapter(ABC):
    observer_name: str
    verifier_command: str

    @abstractmethod
    def observe(
        self, artifact: Path, verifier: Path, python_executable: Path
    ) -> dict[str, Any]:
        pass

    @abstractmethod
    def project(
        self,
        observation: dict[str, Any],
        arguments: dict[str, Any],
        projection: str,
    ) -> Any:
        pass

    @abstractmethod
    def compare(self, actual: Any, comparison: str, expected: Any) -> bool:
        pass

    @abstractmethod
    def state_delta(
        self, before: dict[str, Any], after: dict[str, Any]
    ) -> dict[str, Any]:
        pass


class MutationAdapter(ABC):
    observer_name: str

    @abstractmethod
    def generate_behavior_mutants(
        self,
        *,
        baseline_artifact: Path,
        output_directory: Path,
        harness_root: Path,
        task_spec: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        pass

    def generate_oracle_mutants(
        self, task_spec: dict[str, Any]
    ) -> list[dict[str, Any]]:
        return []

    def evaluate_source_oracles(
        self, task_spec: dict[str, Any], state: dict[str, Any]
    ) -> list[dict[str, Any]] | None:
        return None


class OperationAdapterRegistry:
    def __init__(self) -> None:
        self._by_operation: dict[str, OperationAdapter] = {}
        self._by_capability: dict[str, OperationAdapter] = {}

    def register(self, adapter: OperationAdapter) -> None:
        if (
            adapter.operation_type in self._by_operation
            or adapter.capability in self._by_capability
        ):
            raise PipelineRuntimeError(
                f"duplicate operation adapter: {adapter.operation_type}"
            )
        self._by_operation[adapter.operation_type] = adapter
        self._by_capability[adapter.capability] = adapter

    def require_operation(self, operation_type: str) -> OperationAdapter:
        adapter = self._by_operation.get(operation_type)
        if adapter is None:
            raise PipelineRuntimeError(
                "not_evaluated_unsupported_operation_adapter: "
                f"{operation_type}"
            )
        return adapter

    def require_action(self, action: dict[str, Any]) -> OperationAdapter:
        adapter = self.require_operation(str(action.get("operation_type")))
        if action.get("capability") != adapter.capability:
            raise PipelineRuntimeError(
                "operation capability mismatch: "
                f"{action.get('capability')!r} != {adapter.capability!r}"
            )
        adapter.decode_arguments(action)
        return adapter

    def adapters(self) -> tuple[OperationAdapter, ...]:
        return tuple(self._by_operation.values())

    def safe_mappings(self) -> dict[str, dict[str, Any]]:
        return {
            adapter.capability: {
                "operation_type": adapter.operation_type,
                "command_name": adapter.command_name,
                "argument_names": list(adapter.argument_names),
                "coordinate_base": adapter.coordinate_base,
            }
            for adapter in self.adapters()
        }


class ObserverAdapterRegistry:
    def __init__(self) -> None:
        self._adapters: dict[str, ObserverAdapter] = {}

    def register(self, adapter: ObserverAdapter) -> None:
        if adapter.observer_name in self._adapters:
            raise PipelineRuntimeError(
                f"duplicate observer adapter: {adapter.observer_name}"
            )
        self._adapters[adapter.observer_name] = adapter

    def require(self, observer_name: str) -> ObserverAdapter:
        adapter = self._adapters.get(observer_name)
        if adapter is None:
            raise PipelineRuntimeError(
                "not_evaluated_unsupported_observer: " f"{observer_name}"
            )
        return adapter

    def adapters(self) -> tuple[ObserverAdapter, ...]:
        return tuple(self._adapters.values())


class MutationAdapterRegistry:
    def __init__(self) -> None:
        self._adapters: dict[str, MutationAdapter] = {}

    def register(self, adapter: MutationAdapter) -> None:
        if adapter.observer_name in self._adapters:
            raise PipelineRuntimeError(
                f"duplicate mutation adapter: {adapter.observer_name}"
            )
        self._adapters[adapter.observer_name] = adapter

    def require(self, observer_name: str) -> MutationAdapter:
        adapter = self._adapters.get(observer_name)
        if adapter is None:
            raise PipelineRuntimeError(
                "not_evaluated_unsupported_mutation_adapter: "
                f"{observer_name}"
            )
        return adapter


def default_operation_registry() -> OperationAdapterRegistry:
    from generation_pipeline.apps.libreoffice.adapters import writer_operation_adapters

    registry = OperationAdapterRegistry()
    for adapter in writer_operation_adapters():
        registry.register(adapter)
    return registry


def default_observer_registry() -> ObserverAdapterRegistry:
    from generation_pipeline.apps.libreoffice.adapters import writer_observer_adapters

    registry = ObserverAdapterRegistry()
    for adapter in writer_observer_adapters():
        registry.register(adapter)
    return registry


def default_mutation_registry() -> MutationAdapterRegistry:
    from .mutation_adapters import writer_mutation_adapters

    registry = MutationAdapterRegistry()
    for adapter in writer_mutation_adapters():
        registry.register(adapter)
    return registry


APP_ALIASES = {
    "writer": "libreoffice_writer",
    "libreoffice_writer": "libreoffice_writer",
}


def canonical_app(value: str) -> str:
    if not isinstance(value, str) or not value:
        raise PipelineRuntimeError("app must be a non-empty string")
    canonical = APP_ALIASES.get(value)
    if canonical is None:
        raise PipelineRuntimeError(f"unsupported app alias: {value!r}")
    return canonical


@dataclass(frozen=True)
class SelectedTest:
    source_path: Path
    class_name: str
    method_name: str
    symbol: str
    selected_source: str
    full_source: str
    allowed_evidence_symbols: frozenset[str]
    allowed_statement_dumps: frozenset[str]


def _class_methods(class_node: ast.ClassDef) -> dict[str, ast.FunctionDef]:
    return {
        node.name: node
        for node in class_node.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }


def _self_calls(method: ast.AST) -> set[str]:
    called = set()
    for node in ast.walk(method):
        if not isinstance(node, ast.Call):
            continue
        function = node.func
        if (
            isinstance(function, ast.Attribute)
            and isinstance(function.value, ast.Name)
            and function.value.id in {"self", "cls"}
        ):
            called.add(function.attr)
    return called


def select_test_method(source_path: Path, symbol: str | None) -> SelectedTest:
    source_path = source_path.resolve()
    source = source_path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(source_path))
    test_methods = [
        (node, method)
        for node in tree.body
        if isinstance(node, ast.ClassDef)
        for method in node.body
        if isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef))
        and method.name.startswith("test")
    ]
    if symbol is None:
        if len(test_methods) != 1:
            raise PipelineRuntimeError(
                f"{source_path} contains {len(test_methods)} test methods; "
                "--test-symbol is required"
            )
        class_node, method = test_methods[0]
        symbol = f"{class_node.name}.{method.name}"
    else:
        parts = symbol.split(".")
        if len(parts) != 2 or not all(parts):
            raise PipelineRuntimeError(
                "test symbol must use exact ClassName.test_method form"
            )
        class_name, method_name = parts
        matches = [
            (node, method)
            for node, method in test_methods
            if node.name == class_name and method.name == method_name
        ]
        if len(matches) != 1:
            raise PipelineRuntimeError(
                f"Expected one test method {symbol!r}; found {len(matches)}"
            )
        class_node, method = matches[0]

    methods = _class_methods(class_node)
    reachable = {method.name}
    queue = [method.name]
    while queue:
        current = methods[queue.pop()]
        for called in _self_calls(current):
            if called in methods and called not in reachable:
                reachable.add(called)
                queue.append(called)
    allowed = frozenset(f"{class_node.name}.{name}" for name in reachable)
    statement_dumps = frozenset(
        ast.dump(node, include_attributes=False)
        for name in reachable
        for node in ast.walk(methods[name])
        if isinstance(node, ast.stmt)
    )
    selected_source = ast.get_source_segment(source, method) or ast.unparse(method)
    return SelectedTest(
        source_path=source_path,
        class_name=class_node.name,
        method_name=method.name,
        symbol=f"{class_node.name}.{method.name}",
        selected_source=selected_source,
        full_source=source,
        allowed_evidence_symbols=allowed,
        allowed_statement_dumps=statement_dumps,
    )


def source_evidence_catalog(selected: SelectedTest) -> list[dict[str, Any]]:
    tree = ast.parse(selected.full_source, filename=str(selected.source_path))
    classes = [
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == selected.class_name
    ]
    if len(classes) != 1:
        raise PipelineRuntimeError(
            f"Expected one class {selected.class_name!r}; found {len(classes)}"
        )
    methods = _class_methods(classes[0])
    source_lines = selected.full_source.splitlines()
    catalog = []
    for symbol in selected.allowed_evidence_symbols:
        method_name = symbol.rsplit(".", 1)[-1]
        method = methods.get(method_name)
        if method is None or method.end_lineno is None:
            raise PipelineRuntimeError(f"source evidence symbol is unavailable: {symbol}")
        start_line = method.lineno
        end_line = method.end_lineno
        numbered_source = "\n".join(
            f"{line_number}: {source_lines[line_number - 1]}"
            for line_number in range(start_line, end_line + 1)
        )
        catalog.append(
            {
                "symbol": symbol,
                "start_line": start_line,
                "end_line": end_line,
                "numbered_source": numbered_source,
            }
        )
    return sorted(catalog, key=lambda item: (item["start_line"], item["symbol"]))


def _execution_statement_events(selected: SelectedTest) -> list[dict[str, Any]]:
    tree = ast.parse(selected.full_source, filename=str(selected.source_path))
    classes = [
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == selected.class_name
    ]
    if len(classes) != 1:
        raise PipelineRuntimeError(
            f"Expected one class {selected.class_name!r}; found {len(classes)}"
        )
    methods = _class_methods(classes[0])
    events: list[dict[str, Any]] = []
    active: set[str] = set()

    def direct_helper_calls(statement: ast.stmt) -> list[ast.Call]:
        calls: list[ast.Call] = []
        stack = list(ast.iter_child_nodes(statement))
        while stack:
            node = stack.pop()
            if isinstance(node, ast.stmt):
                continue
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id in {"self", "cls"}
                and node.func.attr in methods
            ):
                calls.append(node)
            stack.extend(ast.iter_child_nodes(node))
        return sorted(calls, key=lambda node: (node.lineno, node.col_offset))

    def nested_statements(statement: ast.stmt) -> list[ast.stmt]:
        nested: list[ast.stmt] = []
        for _, value in ast.iter_fields(statement):
            values = value if isinstance(value, list) else [value]
            for item in values:
                if isinstance(item, ast.stmt):
                    nested.append(item)
                elif isinstance(item, ast.ExceptHandler):
                    nested.extend(item.body)
                elif isinstance(item, ast.match_case):
                    nested.extend(item.body)
        return sorted(nested, key=lambda item: (item.lineno, item.col_offset))

    def emit_statement(
        statement: ast.stmt, *, symbol: str, path: tuple[str, ...]
    ) -> None:
        for call_index, call in enumerate(direct_helper_calls(statement)):
            call_key = f"{symbol}:{call.lineno}:{call.col_offset}:{call_index}"
            emit_method(call.func.attr, (*path, call_key))
        for nested in nested_statements(statement):
            emit_statement(nested, symbol=symbol, path=path)
        events.append(
            {
                "symbol": symbol,
                "start_line": statement.lineno,
                "end_line": statement.end_lineno or statement.lineno,
                "execution_order": len(events),
                "execution_path": list(path),
            }
        )

    def emit_method(method_name: str, path: tuple[str, ...]) -> None:
        method = methods.get(method_name)
        if method is None or method_name in active:
            return
        active.add(method_name)
        symbol = f"{selected.class_name}.{method_name}"
        for statement in method.body:
            emit_statement(statement, symbol=symbol, path=path)
        active.remove(method_name)

    emit_method(selected.method_name, (selected.symbol,))
    return events


def _execution_projection(
    events: list[dict[str, Any]], *, symbol: str, start_line: int, end_line: int
) -> dict[str, Any] | None:
    matches = [
        event
        for event in events
        if event["symbol"] == symbol
        and event["start_line"] <= end_line
        and start_line <= event["end_line"]
    ]
    exact = [
        event
        for event in matches
        if event["start_line"] == start_line and event["end_line"] == end_line
    ]
    contained = [
        event
        for event in matches
        if start_line <= event["start_line"]
        and event["end_line"] <= end_line
    ]
    matches = exact or contained or matches
    paths = {tuple(event["execution_path"]) for event in matches}
    if not matches or len(paths) != 1:
        return None
    return {
        "execution_order": max(event["execution_order"] for event in matches),
        "execution_path": list(next(iter(paths))),
    }


def resolve_task_spec_source_locations(
    raw_spec: dict[str, Any], selected: SelectedTest
) -> tuple[dict[str, Any], dict[str, Any]]:
    catalog = {
        item["symbol"]: item for item in source_evidence_catalog(selected)
    }
    canonical = deepcopy(raw_spec)
    source_lines = selected.full_source.splitlines()
    records = []
    execution_events = _execution_statement_events(selected)
    targets = [
        ("action", item.get("action_id"), item)
        for item in canonical.get("actions", [])
    ] + [
        ("checkpoint", item.get("checkpoint_id"), item)
        for item in canonical.get("checkpoints", [])
    ]
    for target_type, target_id, target in targets:
        evidence = target.get("source_evidence")
        label = f"{target_type} {target_id!r} source_evidence"
        if not isinstance(evidence, dict) or set(evidence) != {
            "symbol",
            "start_line",
            "end_line",
        }:
            raise PipelineRuntimeError(
                f"{label} must contain exactly symbol/start_line/end_line"
            )
        symbol = evidence["symbol"]
        if not isinstance(symbol, str) or symbol not in catalog:
            raise PipelineRuntimeError(f"{label} uses unrelated symbol {symbol!r}")
        start_line = evidence["start_line"]
        end_line = evidence["end_line"]
        if (
            isinstance(start_line, bool)
            or isinstance(end_line, bool)
            or not isinstance(start_line, int)
            or not isinstance(end_line, int)
        ):
            raise PipelineRuntimeError(f"{label} line locations must be integers")
        allowed = catalog[symbol]
        if not (
            allowed["start_line"] <= start_line <= end_line <= allowed["end_line"]
        ):
            raise PipelineRuntimeError(
                f"{label} line range {start_line}-{end_line} is outside "
                f"{symbol} ({allowed['start_line']}-{allowed['end_line']})"
            )
        snippet = "\n".join(source_lines[start_line - 1 : end_line])
        if not snippet.strip():
            raise PipelineRuntimeError(f"{label} resolves to empty source")
        target["source_evidence"] = {"symbol": symbol, "snippet": snippet}
        record = {
            "target_type": target_type,
            "target_id": target_id,
            "symbol": symbol,
            "start_line": start_line,
            "end_line": end_line,
            "snippet_sha256": hashlib.sha256(
                snippet.encode("utf-8")
            ).hexdigest(),
        }
        projection = _execution_projection(
            execution_events,
            symbol=symbol,
            start_line=start_line,
            end_line=end_line,
        )
        if projection is not None:
            record.update(projection)
        records.append(record)
    return canonical, {
        "schema_version": 1,
        "mode": "python_resolved_source_locations",
        "selected_test_symbol": selected.symbol,
        "records": records,
    }


def _resolve_project_path(value: str, label: str) -> Path:
    if not isinstance(value, str) or not value:
        raise PipelineRuntimeError(f"{label} must be a non-empty path string")
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    return path.resolve()


def load_execution_context(path: Path) -> dict[str, Any]:
    context_path = path.resolve()
    raw = json.loads(context_path.read_text(encoding="utf-8"))
    common = {
        "schema_version",
        "task_id",
        "app",
        "source_test",
        "seed_assets",
        "verifier",
        "observer_names",
    }
    if not isinstance(raw, dict):
        raise PipelineRuntimeError("execution context must be an object")
    schema_version = raw.get("schema_version")
    if schema_version == 1:
        required = common
    elif schema_version == 2:
        required = common | {"environment_adaptations"}
    else:
        raise PipelineRuntimeError(
            "execution context schema_version must equal 1 or 2"
        )
    if set(raw) != required:
        raise PipelineRuntimeError(
            f"execution context keys mismatch: "
            f"missing={sorted(required - set(raw))}, "
            f"extra={sorted(set(raw) - required)}"
        )
    source = raw["source_test"]
    if not isinstance(source, dict) or set(source) != {"path", "test_symbol"}:
        raise PipelineRuntimeError(
            "execution context source_test needs path and test_symbol"
        )
    source_path = _resolve_project_path(source["path"], "source_test.path")
    selected = select_test_method(source_path, source["test_symbol"])
    verifier = raw["verifier"]
    if (
        not isinstance(verifier, dict)
        or set(verifier) != {"path", "provenance"}
        or not isinstance(verifier["provenance"], str)
        or not verifier["provenance"]
    ):
        raise PipelineRuntimeError(
            "execution context verifier needs path and provenance"
        )
    verifier_path = _resolve_project_path(verifier["path"], "verifier.path")
    if not verifier_path.is_file():
        raise PipelineRuntimeError(f"verifier does not exist: {verifier_path}")
    seed_assets = raw["seed_assets"]
    if not isinstance(seed_assets, list) or not all(
        isinstance(item, str) and item for item in seed_assets
    ):
        raise PipelineRuntimeError("execution context seed_assets must be path strings")
    seeds = [str(_resolve_project_path(item, "seed_assets")) for item in seed_assets]
    observers = raw["observer_names"]
    if (
        not isinstance(observers, list)
        or not observers
        or not all(isinstance(item, str) and item for item in observers)
        or len(observers) != len(set(observers))
    ):
        raise PipelineRuntimeError(
            "execution context observer_names must be unique strings"
        )
    adaptations = []
    if schema_version == 2:
        adaptations = raw["environment_adaptations"]
        if not isinstance(adaptations, list):
            raise PipelineRuntimeError(
                "execution context environment_adaptations must be an array"
            )
        seen_adaptations = set()
        for index, adaptation in enumerate(adaptations):
            label = f"environment_adaptations[{index}]"
            required_adaptation = {
                "adaptation_id",
                "kind",
                "policy",
                "parameters",
                "provenance",
                "evidence",
            }
            if (
                not isinstance(adaptation, dict)
                or set(adaptation) != required_adaptation
            ):
                raise PipelineRuntimeError(f"{label} keys mismatch")
            for field in (
                "adaptation_id",
                "kind",
                "policy",
                "provenance",
                "evidence",
            ):
                if (
                    not isinstance(adaptation[field], str)
                    or not adaptation[field]
                ):
                    raise PipelineRuntimeError(
                        f"{label}.{field} must be a non-empty string"
                    )
            adaptation_id = adaptation["adaptation_id"]
            if adaptation_id in seen_adaptations:
                raise PipelineRuntimeError(
                    "execution context adaptation IDs must be unique"
                )
            seen_adaptations.add(adaptation_id)
            if not isinstance(adaptation["parameters"], dict):
                raise PipelineRuntimeError(f"{label}.parameters must be an object")
            evidence_path = _resolve_project_path(
                adaptation["evidence"], f"{label}.evidence"
            )
            if not evidence_path.is_file():
                raise PipelineRuntimeError(
                    f"{label}.evidence does not exist: {evidence_path}"
                )
            adaptation["evidence"] = str(evidence_path)
    task_id = raw["task_id"]
    if not isinstance(task_id, str) or not task_id:
        raise PipelineRuntimeError("execution context task_id must be a string")
    return {
        "schema_version": schema_version,
        "task_id": task_id,
        "app": canonical_app(raw["app"]),
        "source_test": {
            "path": str(source_path),
            "test_symbol": selected.symbol,
        },
        "seed_assets": seeds,
        "verifier": {
            "path": str(verifier_path),
            "provenance": verifier["provenance"],
        },
        "observer_names": list(observers),
        "environment_adaptations": adaptations,
        "context_path": str(context_path),
    }


def source_test_identity(context: dict[str, Any]) -> str:
    source = context["source_test"]
    return f"{source['path']}#{source['test_symbol']}"


def immutable_task_identity(context: dict[str, Any]) -> dict[str, Any]:
    return {
        "task_id": context["task_id"],
        "app": context["app"],
        "source_test": source_test_identity(context),
        "seed_assets": list(context["seed_assets"]),
    }


def _normalized_text(value: str) -> str:
    return " ".join(value.split())


def _snippet_is_traceable(snippet: str, selected: SelectedTest) -> bool:
    if _normalized_text(snippet) in _normalized_text(selected.full_source):
        return True
    try:
        parsed = ast.parse(snippet)
    except SyntaxError:
        return False
    statements = [
        ast.dump(node, include_attributes=False)
        for node in parsed.body
        if isinstance(node, ast.stmt)
    ]
    return bool(statements) and all(
        statement in selected.allowed_statement_dumps
        for statement in statements
    )


def _json_sha256(value: Any) -> str:
    encoded = json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def bind_task_spec_to_context(
    spec: dict[str, Any],
    context: dict[str, Any],
    selected: SelectedTest | None = None,
) -> dict[str, Any]:
    validate_task_spec(spec)
    expected = immutable_task_identity(context)
    for field in ("task_id", "app", "source_test", "seed_assets"):
        if spec.get(field) != expected[field]:
            raise PipelineRuntimeError(
                f"context binding failed for {field}: "
                f"expected {expected[field]!r}, got {spec.get(field)!r}"
            )
    if spec["app"] != canonical_app(spec["app"]):
        raise PipelineRuntimeError("task spec app must already use the canonical id")

    if selected is None:
        source = context["source_test"]
        selected = select_test_method(
            Path(source["path"]), source["test_symbol"]
        )
    if selected.source_path != Path(context["source_test"]["path"]):
        raise PipelineRuntimeError("selected source path does not match context")
    if selected.symbol != context["source_test"]["test_symbol"]:
        raise PipelineRuntimeError("selected test symbol does not match context")

    evidence_records = [
        action["source_evidence"] for action in spec["actions"]
    ] + [
        checkpoint["source_evidence"] for checkpoint in spec["checkpoints"]
    ]
    for index, evidence in enumerate(evidence_records):
        symbol = evidence["symbol"]
        if symbol not in selected.allowed_evidence_symbols:
            raise PipelineRuntimeError(
                f"source evidence {index} uses unrelated symbol {symbol!r}"
            )
        if not _snippet_is_traceable(evidence["snippet"], selected):
            raise PipelineRuntimeError(
                f"source evidence {index} snippet is not present in source"
            )

    required_observers = {
        checkpoint["oracle"]["observer"] for checkpoint in spec["checkpoints"]
    }
    available_observers = set(context["observer_names"])
    automated_observers = sorted(required_observers & available_observers)
    manual_observers = sorted(required_observers - available_observers)
    manual_requirements = [
        {
            "checkpoint_id": checkpoint["checkpoint_id"],
            "observer": checkpoint["oracle"]["observer"],
            "source_assertion": checkpoint["source_assertion"],
            "expected": dict(checkpoint["oracle"]["expected"]),
            "status": "pending_manual_validation",
        }
        for checkpoint in spec["checkpoints"]
        if checkpoint["oracle"]["observer"] in manual_observers
    ]
    return {
        "schema_version": 1,
        "passed": True,
        "task_id": spec["task_id"],
        "app": spec["app"],
        "source_test": spec["source_test"],
        "test_symbol": selected.symbol,
        "seed_assets": list(spec["seed_assets"]),
        "verifier": dict(context["verifier"]),
        "observers": sorted(required_observers),
        "automated_observers": automated_observers,
        "manual_observers": manual_observers,
        "requires_manual_validation": bool(manual_requirements),
        "manual_validation_requirements": manual_requirements,
        "task_spec_sha256": _json_sha256(spec),
        "execution_context_sha256": _json_sha256(context),
    }
