from __future__ import annotations

import ast
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from typing import Any

from generation_pipeline.config import PROJECT_ROOT


HARNESS_ROOT = (
    PROJECT_ROOT
    / "third_party"
    / "CLI-Anything"
    / "libreoffice"
    / "agent-harness"
)
sys.path.insert(0, str(HARNESS_ROOT))

from cli_anything.libreoffice.core.document import (
    create_document,
    open_document,
    save_document,
)
from cli_anything.libreoffice.core.export import to_odt
from cli_anything.libreoffice.core.importer import import_document
from cli_anything.libreoffice.core.writer import add_paragraph, add_table

from generation_pipeline.adaptive_contracts import render_generated_extension_argv
from generation_pipeline.task_spec import parse_named_values
from generation_pipeline.runtime import default_operation_registry


class SafeCommandExtensionRenderer:
    def render(self, extension_spec: dict[str, Any]) -> str:
        encoded = json.dumps(extension_spec, sort_keys=True)
        runtime = (
            "generation_pipeline.generic_command_runtime"
            if extension_spec.get("schema_version") == 2
            else "generation_pipeline.command_runtime"
        )
        return f'''#!/usr/bin/env python3
"""Deterministically rendered safe CLI extension; do not edit."""

import json

from {runtime} import cli_main


EXTENSION_SPEC = json.loads({encoded!r})


if __name__ == "__main__":
    raise SystemExit(cli_main(EXTENSION_SPEC))
'''

    def write(self, extension_spec: dict[str, Any], path: Path) -> Path:
        path.write_text(self.render(extension_spec), encoding="utf-8")
        return path


def extension_environment() -> dict[str, str]:
    env = os.environ.copy()
    existing = env.get("PYTHONPATH")
    env["PYTHONPATH"] = str(PROJECT_ROOT)
    if existing:
        env["PYTHONPATH"] += os.pathsep + existing
    return env


class CommandValidationAgent:
    def __init__(self, python_executable: Path, timeout_seconds: int = 30):
        self.python_executable = python_executable
        self.timeout_seconds = timeout_seconds

    def run_command(
        self, extension: Path, project: Path, *argv: str
    ) -> subprocess.CompletedProcess:
        return subprocess.run(
            [
                str(self.python_executable),
                str(extension),
                "--project",
                str(project),
                *argv,
            ],
            cwd=PROJECT_ROOT,
            env=extension_environment(),
            text=True,
            capture_output=True,
            timeout=self.timeout_seconds,
            check=False,
        )

    @staticmethod
    def _record(
        checks: list[dict[str, Any]], name: str, passed: bool, detail: str = ""
    ) -> None:
        checks.append({"name": name, "passed": bool(passed), "detail": detail})

    @staticmethod
    def _extension_spec(extension: Path) -> dict[str, Any]:
        tree = ast.parse(extension.read_text(encoding="utf-8"))
        for node in tree.body:
            if not isinstance(node, ast.Assign):
                continue
            if not any(
                isinstance(target, ast.Name) and target.id == "EXTENSION_SPEC"
                for target in node.targets
            ):
                continue
            call = node.value
            if (
                isinstance(call, ast.Call)
                and isinstance(call.func, ast.Attribute)
                and call.func.attr == "loads"
                and len(call.args) == 1
                and isinstance(call.args[0], ast.Constant)
                and isinstance(call.args[0].value, str)
            ):
                return json.loads(call.args[0].value)
        raise ValueError("rendered extension does not expose a literal EXTENSION_SPEC")

    @staticmethod
    def _read_path(value: Any, path: list[str]) -> Any:
        current = value
        for segment in path:
            if not isinstance(current, dict) or segment not in current:
                return None
            current = current[segment]
        return current

    @staticmethod
    def _set_path(value: dict[str, Any], path: list[str], replacement: Any) -> None:
        current = value
        for segment in path[:-1]:
            child = current.get(segment)
            if not isinstance(child, dict):
                child = {}
                current[segment] = child
            current = child
        current[path[-1]] = replacement

    @staticmethod
    def _replace_argument(argv: list[str], name: str, values: list[str]) -> list[str]:
        flag = "--" + name.replace("_", "-")
        index = argv.index(flag)
        result = list(argv)
        result[index + 1 : index + 2] = values
        return result

    def _run_generic(
        self,
        extension: Path,
        extension_spec: dict[str, Any],
        task_spec: dict[str, Any],
    ) -> dict[str, Any]:
        checks: list[dict[str, Any]] = []
        operations = extension_spec["operations"]
        generated = [item for item in operations if item["status"] == "generated"]
        self._record(
            checks,
            "all_missing_capabilities_representable",
            len(generated) == len(operations) and bool(operations),
        )
        help_result = subprocess.run(
            [str(self.python_executable), str(extension), "--help"],
            cwd=PROJECT_ROOT,
            env=extension_environment(),
            text=True,
            capture_output=True,
            timeout=self.timeout_seconds,
            check=False,
        )
        self._record(
            checks,
            "generated_extension_help",
            help_result.returncode == 0,
            help_result.stderr,
        )
        with tempfile.TemporaryDirectory(prefix="generic-command-validation-") as tmp:
            tmp_dir = Path(tmp)
            for operation in generated:
                action = next(
                    action
                    for action in task_spec["actions"]
                    if action["capability"] == operation["capability"]
                )
                selector = operation["selector"]
                item: dict[str, Any] = {
                    "type": "paragraph",
                    "text": "Different synthetic paragraph",
                    "style": {},
                }
                for item_filter in selector["filters"]:
                    self._set_path(
                        item,
                        item_filter["field_path"],
                        item_filter["allowed_values"][0],
                    )
                project = create_document(
                    doc_type="writer", name="generic-command-validation"
                )
                project.setdefault("content", []).append(item)
                project_path = tmp_dir / f"{operation['command_name']}.lo-cli.json"
                save_document(project, str(project_path))
                argv = render_generated_extension_argv(action, extension_spec)
                result = self.run_command(extension, project_path, *argv)
                payload = json.loads(result.stdout) if result.stdout else {}
                after = open_document(str(project_path))
                selected = after["content"][0]
                source_arguments = parse_named_values(action["arguments"])
                mutations_applied = all(
                    self._read_path(selected, mutation["field_path"])
                    == source_arguments[mutation["value_argument"]]
                    for mutation in operation["mutations"]
                )
                self._record(
                    checks,
                    f"{operation['command_name']}_execution_and_mutation",
                    result.returncode == 0
                    and payload.get("ok") is True
                    and mutations_applied
                    and selected.get("text") == "Different synthetic paragraph",
                    result.stderr,
                )

                before_invalid = project_path.read_bytes()
                invalid_argv = self._replace_argument(
                    argv, selector["index_argument"], ["999999"]
                )
                invalid = self.run_command(
                    extension, project_path, *invalid_argv
                )
                self._record(
                    checks,
                    f"{operation['command_name']}_invalid_index_no_mutation",
                    invalid.returncode != 0
                    and project_path.read_bytes() == before_invalid,
                    invalid.stderr,
                )

                alternate_parameter = next(
                    (
                        parameter
                        for parameter in operation["parameters"]
                        if parameter["name"] != selector["index_argument"]
                        and len(parameter["choices"]) >= 2
                    ),
                    None,
                )
                if alternate_parameter is not None:
                    current = source_arguments[alternate_parameter["name"]]
                    alternate = next(
                        value
                        for value in alternate_parameter["choices"]
                        if value != current
                    )
                    alternate_path = tmp_dir / (
                        f"{operation['command_name']}.alternate.lo-cli.json"
                    )
                    alternate_project = create_document(
                        doc_type="writer", name="alternate-command-validation"
                    )
                    alternate_project.setdefault("content", []).append(item)
                    save_document(alternate_project, str(alternate_path))
                    alternate_argv = self._replace_argument(
                        argv, alternate_parameter["name"], [str(alternate)]
                    )
                    alternate_result = self.run_command(
                        extension, alternate_path, *alternate_argv
                    )
                    alternate_after = open_document(str(alternate_path))["content"][0]
                    affected = [
                        mutation
                        for mutation in operation["mutations"]
                        if mutation["value_argument"] == alternate_parameter["name"]
                    ]
                    self._record(
                        checks,
                        f"{operation['command_name']}_parameter_sensitivity",
                        alternate_result.returncode == 0
                        and all(
                            self._read_path(alternate_after, mutation["field_path"])
                            == alternate
                            for mutation in affected
                        )
                        and alternate_after.get("text")
                        == "Different synthetic paragraph",
                        alternate_result.stderr,
                    )
                else:
                    checks.append(
                        {
                            "name": f"{operation['command_name']}_parameter_sensitivity",
                            "passed": None,
                            "status": "not_evaluated_no_alternate_choice",
                            "detail": "",
                        }
                    )

                roundtrip = tmp_dir / f"{operation['command_name']}.odt"
                try:
                    to_odt(after, str(roundtrip))
                    imported = import_document(str(roundtrip))
                    roundtrip_ok = imported.get("type") == "writer"
                    detail = ""
                except Exception as error:
                    roundtrip_ok = False
                    detail = str(error)
                self._record(
                    checks,
                    f"{operation['command_name']}_odt_roundtrip_parseable",
                    roundtrip_ok,
                    detail,
                )

        evaluated = [check for check in checks if check.get("passed") is not None]
        passed = sum(check["passed"] is True for check in evaluated)
        return {
            "schema_version": 2,
            "backend": extension_spec["backend"],
            "checks": checks,
            "metrics": {
                "checks": len(evaluated),
                "passed": passed,
                "failed": len(evaluated) - passed,
                "not_evaluated": len(checks) - len(evaluated),
            },
            "passed": passed == len(evaluated) and bool(evaluated),
        }

    def run(
        self,
        extension: Path,
        synthetic_fixture: Path,
        task_spec: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        extension_spec = self._extension_spec(extension)
        if extension_spec.get("schema_version") == 2:
            if task_spec is None:
                raise ValueError("V2 command validation requires a task_spec")
            return self._run_generic(extension, extension_spec, task_spec)
        fixture = json.loads(synthetic_fixture.read_text(encoding="utf-8"))
        table_fixture = fixture["table"]
        checks: list[dict[str, Any]] = []
        with tempfile.TemporaryDirectory(prefix="adaptive-command-validation-") as tmp:
            tmp_dir = Path(tmp)
            project = create_document(
                doc_type="writer", name="synthetic-command-validation"
            )
            add_paragraph(project, text="Synthetic baseline")
            add_table(
                project,
                rows=table_fixture["rows"],
                cols=table_fixture["cols"],
                data=table_fixture["data"],
            )
            project_path = tmp_dir / "synthetic.lo-cli.json"
            save_document(project, str(project_path))
            extension_spec = self._extension_spec(extension)
            registry = default_operation_registry()
            adapters = []
            seen = set()
            for operation in extension_spec["operations"]:
                adapter = registry.require_operation(operation["operation_type"])
                if adapter.operation_type not in seen:
                    adapters.append(adapter)
                    seen.add(adapter.operation_type)

            def invoke(project: Path, *argv: str) -> subprocess.CompletedProcess:
                return self.run_command(extension, project, *argv)

            for adapter in adapters:
                checks.extend(
                    adapter.validate_on_synthetic_fixture(invoke, project_path)
                )

            if any(adapter.validation_group == "writer_table" for adapter in adapters):
                before_show = project_path.read_bytes()
                show_result = self.run_command(
                    extension, project_path, "show", "--table", "1"
                )
                show_json = json.loads(show_result.stdout) if show_result.stdout else {}
                self._record(
                    checks,
                    "show_is_read_only",
                    show_result.returncode == 0
                    and show_json.get("rows") == 4
                    and project_path.read_bytes() == before_show,
                    show_result.stderr,
                )

        passed = sum(check["passed"] for check in checks)
        return {
            "schema_version": 1,
            "fixture": str(synthetic_fixture),
            "checks": checks,
            "metrics": {
                "checks": len(checks),
                "passed": passed,
                "failed": len(checks) - passed,
            },
            "passed": passed == len(checks),
        }


def extend_cli_catalog(
    catalog: dict[str, Any], extension_spec: dict[str, Any], extension_path: Path
) -> dict[str, Any]:
    result = json.loads(json.dumps(catalog))
    generated = result.setdefault("generated_extensions", {})
    if extension_spec.get("schema_version") == 2:
        generated[extension_spec["extension_id"]] = {
            "path": str(extension_path),
            "backend": extension_spec["backend"],
            "commands": {
                operation["command_name"]: operation
                for operation in extension_spec["operations"]
                if operation["status"] == "generated"
            },
        }
        return result
    registry = default_operation_registry()
    operations = [
        registry.require_operation(operation["operation_type"])
        for operation in extension_spec["operations"]
    ]
    commands = {
        operation["command_name"]: operation
        for operation in extension_spec["operations"]
    }
    if any(adapter.validation_group == "writer_table" for adapter in operations):
        commands["show"] = {"operation_type": "writer_table_show"}
    generated[extension_spec["extension_id"]] = {
        "path": str(extension_path),
        "commands": commands,
    }
    return result
