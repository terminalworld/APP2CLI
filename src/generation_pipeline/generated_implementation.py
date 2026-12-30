from __future__ import annotations

import ast
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Any

from generation_pipeline.config import PROJECT_ROOT
from generation_pipeline.contracts import ContractError, require_list, require_mapping, require_string_list
from generation_pipeline.adaptive_contracts import task_target_literals
from generation_pipeline.synthesis_context import implementation_forbidden_literals
from generation_pipeline.intent_observation import (
    observe_artifact_channel,
    observe_state_vector,
    state_vector_delta,
)
from generation_pipeline.task_spec import parse_typed_value
from generation_pipeline.runtime import default_observer_registry


HARNESS_ROOT = (
    PROJECT_ROOT
    / "third_party"
    / "CLI-Anything"
    / "libreoffice"
    / "agent-harness"
)
sys.path.insert(0, str(HARNESS_ROOT))

from cli_anything.libreoffice.core.document import open_document, save_document
from cli_anything.libreoffice.core.export import to_odt
from cli_anything.libreoffice.core.importer import import_document


COMMAND_IMPLEMENTATION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "schema_version",
        "task_id",
        "intent_id",
        "status",
        "failure_reason",
        "command_name",
        "parameters",
        "implementation_kind",
        "implementation_source",
        "evidence_ids",
        "genericity",
    ],
    "properties": {
        "schema_version": {"type": "integer", "const": 1},
        "task_id": {"type": "string"},
        "intent_id": {"type": "string"},
        "status": {
            "type": "string",
            "enum": ["generated", "unsupported"],
        },
        "failure_reason": {"type": "string"},
        "command_name": {"type": "string"},
        "parameters": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["name", "value_type", "choices"],
                "properties": {
                    "name": {"type": "string"},
                    "value_type": {
                        "type": "string",
                        "enum": [
                            "string",
                            "integer",
                            "number",
                            "boolean",
                            "null",
                            "json",
                        ],
                    },
                    "choices": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                },
            },
        },
        "implementation_kind": {
            "type": "string",
            "enum": ["project_transform_python_v1"],
        },
        "implementation_source": {"type": "string"},
        "evidence_ids": {
            "type": "array",
            "items": {"type": "string"},
        },
        "genericity": {
            "type": "object",
            "additionalProperties": False,
            "required": [
                "hardcoded_task_literals",
                "parameterized_behavior",
                "evidence",
            ],
            "properties": {
                "hardcoded_task_literals": {"type": "boolean", "const": False},
                "parameterized_behavior": {"type": "boolean"},
                "evidence": {"type": "string"},
            },
        },
    },
}


_ALLOWED_NAME_CALLS = {
    "abs",
    "all",
    "any",
    "bool",
    "chr",
    "dict",
    "enumerate",
    "float",
    "int",
    "isinstance",
    "len",
    "list",
    "max",
    "min",
    "ord",
    "range",
    "set",
    "sorted",
    "str",
    "type",
    "ValueError",
}
_ALLOWED_METHOD_CALLS = {
    "append",
    "casefold",
    "copy",
    "count",
    "endswith",
    "extend",
    "find",
    "get",
    "isalnum",
    "isalpha",
    "isdigit",
    "items",
    "insert",
    "join",
    "keys",
    "lower",
    "replace",
    "setdefault",
    "split",
    "startswith",
    "strip",
    "upper",
    "values",
}
_FORBIDDEN_AST = (
    ast.AsyncFunctionDef,
    ast.Await,
    ast.ClassDef,
    ast.Global,
    ast.Import,
    ast.ImportFrom,
    ast.Nonlocal,
    ast.Try,
    ast.With,
    ast.AsyncWith,
    ast.Yield,
    ast.YieldFrom,
)
_SAFE_COMMAND = re.compile(r"^[a-z][a-z0-9-]*$")


def canonical_generated_command_name(intent: dict[str, Any]) -> str:
    identity = intent.get("capability") or intent.get("operation")
    if not isinstance(identity, str) or not identity.strip():
        raise ContractError("semantic intent has no command identity")
    command_name = re.sub(r"[^a-z0-9]+", "-", identity.casefold()).strip("-")
    if _SAFE_COMMAND.fullmatch(command_name) is None:
        raise ContractError("semantic intent cannot produce a safe command name")
    return command_name


def canonicalize_generated_command_name(
    spec: dict[str, Any], intent: dict[str, Any]
) -> dict[str, Any]:
    result = deepcopy(spec)
    if result.get("status") == "generated":
        result["command_name"] = canonical_generated_command_name(intent)
    return result


def _contains_target_literal(candidate: str, literal: str) -> bool:
    normalized = literal.casefold()
    if not normalized:
        return False
    if len(normalized) == 1:
        return candidate.casefold() == normalized
    if any(character.isalnum() or character == "_" for character in normalized):
        return (
            re.search(
                rf"(?<!\w){re.escape(normalized)}(?!\w)",
                candidate.casefold(),
            )
            is not None
        )
    return normalized in candidate.casefold()


def _parse_choice(raw: str, value_type: str) -> Any:
    return parse_typed_value(
        {"value_type": value_type, "value": raw},
        "command_implementation.parameter.choice",
    )


def validate_generated_source(
    source: str,
    *,
    parameter_names: list[str],
    forbidden_literals: list[str],
    allowed_parameter_literals: list[str] | None = None,
) -> None:
    if not isinstance(source, str) or not source.strip():
        raise ContractError("generated implementation source is empty")
    if len(source.encode("utf-8")) > 12000:
        raise ContractError("generated implementation source exceeds 12 KB")
    try:
        tree = ast.parse(source)
    except SyntaxError as error:
        raise ContractError(f"generated implementation is invalid Python: {error}") from error
    functions = [node for node in tree.body if isinstance(node, ast.FunctionDef)]
    other = [
        node
        for node in tree.body
        if not isinstance(node, ast.FunctionDef)
        and not (
            isinstance(node, ast.Expr)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
        )
    ]
    if len(functions) != 1 or other:
        raise ContractError("generated implementation must contain exactly one function")
    function = functions[0]
    if (
        function.name != "apply"
        or [argument.arg for argument in function.args.args]
        != ["project", "arguments"]
        or function.args.vararg is not None
        or function.args.kwarg is not None
        or function.args.kwonlyargs
        or function.decorator_list
    ):
        raise ContractError(
            "generated implementation entrypoint must be apply(project, arguments)"
        )

    allowed_literals = {
        literal.casefold()
        for literal in (allowed_parameter_literals or [])
        if literal
    }
    accessed_parameters: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, _FORBIDDEN_AST):
            raise ContractError(
                f"generated implementation uses forbidden syntax {type(node).__name__}"
            )
        if isinstance(node, (ast.Name, ast.Attribute)):
            identifier = node.id if isinstance(node, ast.Name) else node.attr
            if identifier.startswith("__"):
                raise ContractError("generated implementation uses a dunder name")
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name):
                if node.func.id not in _ALLOWED_NAME_CALLS:
                    raise ContractError(
                        f"generated implementation calls forbidden name {node.func.id!r}"
                    )
                if node.func.id == "type" and (
                    len(node.args) != 1 or node.keywords
                ):
                    raise ContractError(
                        "generated implementation may call type with one argument only"
                    )
            elif isinstance(node.func, ast.Attribute):
                if node.func.attr not in _ALLOWED_METHOD_CALLS:
                    raise ContractError(
                        "generated implementation calls forbidden method "
                        f"{node.func.attr!r}"
                    )
            else:
                raise ContractError("generated implementation uses an indirect call")
        if (
            isinstance(node, ast.Subscript)
            and isinstance(node.value, ast.Name)
            and node.value.id == "arguments"
        ):
            slice_value = node.slice
            if isinstance(slice_value, ast.Constant) and isinstance(
                slice_value.value, str
            ):
                accessed_parameters.add(slice_value.value)
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            candidate = node.value.casefold()
            for literal in forbidden_literals:
                if literal.casefold() in allowed_literals:
                    continue
                if _contains_target_literal(candidate, literal):
                    raise ContractError(
                        "generated implementation embeds target-specific literal "
                        f"{literal!r}"
                    )
    if accessed_parameters != set(parameter_names):
        raise ContractError(
            "generated implementation must read every and only declared parameter; "
            f"accessed={sorted(accessed_parameters)}"
        )


def validate_command_implementation(
    spec: dict[str, Any],
    *,
    task_spec: dict[str, Any],
    intent: dict[str, Any],
    context: dict[str, Any],
) -> None:
    spec = require_mapping(spec, "command_implementation")
    required_keys = {
        "schema_version",
        "task_id",
        "intent_id",
        "status",
        "failure_reason",
        "command_name",
        "parameters",
        "implementation_kind",
        "implementation_source",
        "evidence_ids",
        "genericity",
    }
    if set(spec) != required_keys:
        raise ContractError("command_implementation keys mismatch")
    if spec.get("schema_version") != 1:
        raise ContractError("command_implementation.schema_version must equal 1")
    if spec.get("task_id") != task_spec["task_id"]:
        raise ContractError("command_implementation changed task_id")
    if spec.get("intent_id") != intent["intent_id"]:
        raise ContractError("command_implementation changed intent_id")
    if spec.get("implementation_kind") != "project_transform_python_v1":
        raise ContractError("command_implementation selected an unsupported interface")
    status = spec.get("status")
    if status not in {"generated", "unsupported"}:
        raise ContractError("command_implementation.status is invalid")
    failure_reason = spec.get("failure_reason")
    if not isinstance(failure_reason, str):
        raise ContractError("command_implementation.failure_reason must be a string")
    parameters = require_list(
        spec.get("parameters"), "command_implementation.parameters"
    )
    evidence_ids = require_string_list(
        spec.get("evidence_ids"), "command_implementation.evidence_ids"
    )
    if len(evidence_ids) != len(set(evidence_ids)):
        raise ContractError("command_implementation evidence IDs must be unique")
    available_evidence = set(context["evidence_ids"])
    if any(item not in available_evidence for item in evidence_ids):
        raise ContractError("command_implementation cites unknown evidence")
    genericity = require_mapping(
        spec.get("genericity"), "command_implementation.genericity"
    )
    if set(genericity) != {
        "hardcoded_task_literals",
        "parameterized_behavior",
        "evidence",
    }:
        raise ContractError("command_implementation.genericity keys mismatch")
    if genericity.get("hardcoded_task_literals") is not False:
        raise ContractError("command implementation admits target-specific literals")
    if not isinstance(genericity.get("parameterized_behavior"), bool):
        raise ContractError("command implementation genericity flag is invalid")
    if not isinstance(genericity.get("evidence"), str):
        raise ContractError("command implementation genericity evidence is invalid")

    if status == "unsupported":
        if (
            not failure_reason.strip()
            or spec.get("command_name") != ""
            or parameters
            or spec.get("implementation_source") != ""
        ):
            raise ContractError(
                "unsupported command implementation must not define executable content"
            )
        return
    if failure_reason:
        raise ContractError("generated command implementation cannot have a failure")
    command_name = spec.get("command_name")
    if not isinstance(command_name, str) or _SAFE_COMMAND.fullmatch(command_name) is None:
        raise ContractError("command_implementation.command_name is unsafe")
    policy = context.get("generation_evidence_policy")
    if policy == "outcome_blind_external_knowledge_v1":
        forbidden_context_keys = {
            "gui_evidence",
            "source_checkpoints",
            "pre_state",
            "post_state",
            "expected",
        }

        def context_keys(value: Any) -> set[str]:
            if isinstance(value, dict):
                return set(value) | set().union(
                    *(context_keys(item) for item in value.values()), set()
                )
            if isinstance(value, list):
                return set().union(*(context_keys(item) for item in value), set())
            return set()

        leaked = forbidden_context_keys & context_keys(context)
        if leaked:
            raise ContractError(
                "outcome-blind synthesis context contains validation outcome keys: "
                + ", ".join(sorted(leaked))
            )
        required_evidence = {
            *(
                f"source_action:{item['action_id']}"
                for item in context["source_actions"]
            ),
            "interface:project_transform_python_v1",
        }
        if any(
            item.startswith(("checkpoint:", "live_gui_action:"))
            for item in evidence_ids
        ):
            raise ContractError(
                "outcome-blind implementation cites GUI or checkpoint outcomes"
            )
    else:
        if context["gui_evidence"]["complete"] is not True:
            raise ContractError(
                "generated command implementation requires complete live GUI evidence"
            )
        required_evidence = {
            *(
                f"source_action:{item['action_id']}"
                for item in context["source_actions"]
            ),
            *(
                f"checkpoint:{item['checkpoint_id']}"
                for item in context["source_checkpoints"]
            ),
            *(
                f"live_gui_action:{item['action_id']}"
                for item in context["gui_evidence"]["records"]
            ),
        }
    if not required_evidence.issubset(evidence_ids):
        raise ContractError(
            "generated command implementation omitted required grounding evidence"
        )

    bound_arguments = intent["bound_arguments"]
    expected_names = [item["name"] for item in bound_arguments]
    actual_names = [item.get("name") for item in parameters]
    if actual_names != expected_names or len(actual_names) != len(set(actual_names)):
        raise ContractError(
            "command implementation parameters must preserve intent bindings"
        )
    bound_by_name = {item["name"]: item for item in bound_arguments}
    parameterized = False
    action_literals = set(task_target_literals(task_spec))
    allowed_parameter_literals: list[str] = []
    for index, raw_parameter in enumerate(parameters):
        parameter = require_mapping(
            raw_parameter, f"command_implementation.parameters[{index}]"
        )
        if set(parameter) != {"name", "value_type", "choices"}:
            raise ContractError("command implementation parameter keys mismatch")
        name = parameter["name"]
        expected = bound_by_name[name]
        if parameter.get("value_type") != expected["value_type"]:
            raise ContractError(f"command parameter {name} changed value_type")
        choices = require_string_list(
            parameter.get("choices"), f"command parameter {name}.choices"
        )
        parsed_choices = [
            _parse_choice(choice, parameter["value_type"]) for choice in choices
        ]
        source_value = _parse_choice(expected["value"], expected["value_type"])
        if choices and source_value not in parsed_choices:
            raise ContractError(
                f"command parameter {name} choices exclude the source value"
            )
        parameterized = parameterized or any(
            choice != source_value for choice in parsed_choices
        )
        if any(choice != source_value for choice in parsed_choices):
            allowed_parameter_literals.extend(
                choice
                for choice in parsed_choices
                if isinstance(choice, str)
                and choice in action_literals
                and choice not in allowed_parameter_literals
            )
    if genericity["parameterized_behavior"] is not parameterized:
        raise ContractError(
            "command implementation parameterized_behavior does not match choices"
        )
    validate_generated_source(
        spec.get("implementation_source"),
        parameter_names=expected_names,
        forbidden_literals=implementation_forbidden_literals(task_spec),
        allowed_parameter_literals=allowed_parameter_literals,
    )


def materialize_command_arguments(
    spec: dict[str, Any], intent: dict[str, Any]
) -> list[str]:
    values = {item["name"]: item for item in intent["bound_arguments"]}
    argv = [spec["command_name"]]
    for parameter in spec["parameters"]:
        bound = values[parameter["name"]]
        argv.extend(
            ["--" + parameter["name"].replace("_", "-"), bound["value"]]
        )
    return argv


class GeneratedImplementationRenderer:
    def render(self, spec: dict[str, Any]) -> str:
        encoded = json.dumps(spec, sort_keys=True)
        return f'''#!/usr/bin/env python3
"""Deterministic wrapper for a validated generated CLI implementation."""

import json

from generation_pipeline.generated_implementation_runtime import cli_main


IMPLEMENTATION_SPEC = json.loads({encoded!r})


if __name__ == "__main__":
    raise SystemExit(cli_main(IMPLEMENTATION_SPEC))
'''

    def write(self, spec: dict[str, Any], path: Path) -> Path:
        path.write_text(self.render(spec), encoding="utf-8")
        return path


def implementation_environment() -> dict[str, str]:
    env = {
        "PATH": os.environ.get("PATH", ""),
        "PYTHONPATH": str(PROJECT_ROOT),
        "PYTHONNOUSERSITE": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "LC_ALL": "C",
        "LANG": "C",
    }
    existing = os.environ.get("PYTHONPATH")
    if existing:
        env["PYTHONPATH"] += os.pathsep + existing
    return env


class GeneratedImplementationExecutor:
    def __init__(self, python_executable: Path, timeout_seconds: int = 30):
        self.python_executable = python_executable
        self.timeout_seconds = timeout_seconds

    def run(
        self,
        extension: Path,
        project: Path,
        argv: list[str],
        *,
        working_directory: Path,
    ) -> subprocess.CompletedProcess:
        return subprocess.run(
            [
                str(self.python_executable),
                str(extension),
                "--project",
                str(project),
                *argv,
            ],
            cwd=working_directory,
            env=implementation_environment(),
            text=True,
            capture_output=True,
            timeout=self.timeout_seconds,
            check=False,
        )


def _fingerprint(state: dict[str, Any]) -> str:
    encoded = json.dumps(
        state, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


def _replace_argument(argv: list[str], name: str, value: str) -> list[str]:
    flag = "--" + name.replace("_", "-")
    index = argv.index(flag)
    result = list(argv)
    result[index + 1] = value
    return result


class GeneratedImplementationValidationAgent:
    def __init__(
        self,
        python_executable: Path,
        verifier: Path,
        timeout_seconds: int = 30,
    ):
        self.python_executable = python_executable
        self.verifier = verifier
        self.timeout_seconds = timeout_seconds
        self.executor = GeneratedImplementationExecutor(
            python_executable, timeout_seconds
        )

    @staticmethod
    def _record(
        checks: list[dict[str, Any]],
        name: str,
        passed: bool,
        detail: str = "",
    ) -> None:
        checks.append({"name": name, "passed": bool(passed), "detail": detail})

    def run(
        self,
        *,
        spec: dict[str, Any],
        task_spec: dict[str, Any],
        intent: dict[str, Any],
        context: dict[str, Any],
        gui_validation_context: dict[str, Any] | None = None,
        extension: Path,
        output_directory: Path,
    ) -> dict[str, Any]:
        validate_command_implementation(
            spec,
            task_spec=task_spec,
            intent=intent,
            context=context,
        )
        if output_directory.exists():
            shutil.rmtree(output_directory)
        output_directory.mkdir(parents=True, exist_ok=False)
        checks: list[dict[str, Any]] = []
        validation_context = gui_validation_context or context
        gui_records = validation_context["gui_evidence"]["records"]
        observers = {record["observer"] for record in gui_records}
        if len(observers) != 1:
            raise ContractError(
                "intent validation requires one canonical live GUI observer"
            )
        observer_name = next(iter(observers))
        gui_first = gui_records[0]
        gui_last = gui_records[-1]
        if observer_name == "multi_channel":
            channel_templates = gui_first["pre_state"]["channels"]

            def observe(artifact: Path) -> dict[str, Any]:
                channels = [
                    {
                        key: deepcopy(template[key])
                        for key in (
                            "checkpoint_id",
                            "observer",
                            "projection",
                            "arguments",
                        )
                    }
                    for template in channel_templates
                ]
                vector = observe_state_vector(
                    channels,
                    lambda channel: observe_artifact_channel(artifact, channel),
                )
                result: dict[str, Any] = {"channels": []}
                if "schema_version" in gui_first["pre_state"]:
                    result["schema_version"] = vector["schema_version"]
                for template, observed in zip(
                    channel_templates, vector["channels"], strict=True
                ):
                    result["channels"].append(
                        {
                            key: deepcopy(observed[key])
                            for key in observed
                            if key in template
                            or key
                            in {
                                "checkpoint_id",
                                "observer",
                                "projection",
                                "arguments",
                                "state",
                            }
                        }
                    )
                return result

            def normalize_vector(state: dict[str, Any]) -> dict[str, Any]:
                return {
                    "schema_version": state.get("schema_version", 1),
                    "channels": [
                        {
                            **deepcopy(channel),
                            "status": channel.get("status", "observed"),
                            "error": channel.get("error", ""),
                        }
                        for channel in state["channels"]
                    ],
                }

            def delta(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
                return state_vector_delta(
                    normalize_vector(before), normalize_vector(after)
                )

        else:
            observer = default_observer_registry().require(observer_name)

            def observe(artifact: Path) -> dict[str, Any]:
                return observer.observe(
                    artifact, self.verifier, self.python_executable
                )

            delta = observer.state_delta
        seed_artifact = Path(gui_first["seed_artifact"])
        if not seed_artifact.is_file():
            raise FileNotFoundError(seed_artifact)

        seed_project = output_directory / "seed.lo-cli.json"
        save_document(import_document(str(seed_artifact)), str(seed_project))
        seed_roundtrip = output_directory / "seed-roundtrip.odt"
        try:
            to_odt(open_document(str(seed_project)), str(seed_roundtrip))
            original_obligation_state = observe(seed_artifact)
            roundtrip_obligation_state = observe(seed_roundtrip)
            seed_roundtrip_preserved = (
                original_obligation_state == roundtrip_obligation_state
            )
            seed_roundtrip_detail = (
                ""
                if seed_roundtrip_preserved
                else "project model changed obligation-relevant seed state"
            )
        except Exception as error:
            seed_roundtrip_preserved = False
            seed_roundtrip_detail = f"{type(error).__name__}: {error}"
        self._record(
            checks,
            "project_model_roundtrip_preserves_obligation_state",
            seed_roundtrip_preserved,
            seed_roundtrip_detail,
        )
        target_project = output_directory / "target.lo-cli.json"
        shutil.copyfile(seed_project, target_project)
        argv = materialize_command_arguments(spec, intent)

        help_result = subprocess.run(
            [str(self.python_executable), str(extension), "--help"],
            cwd=output_directory,
            env=implementation_environment(),
            text=True,
            capture_output=True,
            timeout=self.timeout_seconds,
            check=False,
        )
        self._record(
            checks,
            "generated_implementation_help",
            help_result.returncode == 0,
            help_result.stderr,
        )
        target_result = self.executor.run(
            extension,
            target_project,
            argv,
            working_directory=output_directory,
        )
        target_payload = (
            json.loads(target_result.stdout) if target_result.stdout else {}
        )
        self._record(
            checks,
            "target_execution",
            target_result.returncode == 0 and target_payload.get("ok") is True,
            target_result.stderr,
        )

        before_invalid = seed_project.read_bytes()
        invalid_project = output_directory / "invalid.lo-cli.json"
        shutil.copyfile(seed_project, invalid_project)
        invalid_parameter = spec["parameters"][0]
        invalid_value = (
            "-999999"
            if invalid_parameter["value_type"] in {"integer", "number"}
            else "__invalid_choice__"
        )
        invalid_argv = _replace_argument(
            argv, invalid_parameter["name"], invalid_value
        )
        invalid_result = self.executor.run(
            extension,
            invalid_project,
            invalid_argv,
            working_directory=output_directory,
        )
        self._record(
            checks,
            "invalid_argument_no_mutation",
            invalid_result.returncode != 0
            and invalid_project.read_bytes() == before_invalid,
            invalid_result.stderr,
        )

        source_values = {
            item["name"]: parse_typed_value(
                {"value_type": item["value_type"], "value": item["value"]}
            )
            for item in intent["bound_arguments"]
        }
        action_literals = set(task_target_literals(task_spec))
        alternate_details = []
        parameter_sensitivity: dict[str, bool] = {}
        required_sensitivity: set[str] = set()
        for parameter in spec["parameters"]:
            parsed_choices = [
                _parse_choice(choice, parameter["value_type"])
                for choice in parameter["choices"]
            ]
            alternatives = [
                choice
                for choice in parameter["choices"]
                if _parse_choice(choice, parameter["value_type"])
                != source_values[parameter["name"]]
            ]
            if alternatives and any(
                isinstance(choice, str) and choice in action_literals
                for choice in parsed_choices
            ):
                required_sensitivity.add(parameter["name"])
            for alternative in alternatives:
                alternate_project = output_directory / (
                    f"alternate-{parameter['name']}.lo-cli.json"
                )
                shutil.copyfile(seed_project, alternate_project)
                alternate_result = self.executor.run(
                    extension,
                    alternate_project,
                    _replace_argument(argv, parameter["name"], alternative),
                    working_directory=output_directory,
                )
                alternate_details.append(alternate_result.stderr)
                if (
                    alternate_result.returncode == 0
                    and alternate_project.read_bytes() != before_invalid
                    and alternate_project.read_bytes()
                    != target_project.read_bytes()
                ):
                    parameter_sensitivity[parameter["name"]] = True
                    break
            if alternatives and parameter["name"] not in parameter_sensitivity:
                parameter_sensitivity[parameter["name"]] = False
        if required_sensitivity:
            alternate_passed = all(
                parameter_sensitivity.get(name) is True
                for name in required_sensitivity
            )
        else:
            alternate_passed = any(parameter_sensitivity.values())
        self._record(
            checks,
            "alternate_parameter_sensitivity",
            alternate_passed,
            json.dumps(
                {
                    "required": sorted(required_sensitivity),
                    "observed": parameter_sensitivity,
                },
                sort_keys=True,
            )
            + "\n"
            + "".join(alternate_details),
        )

        target_artifact = output_directory / "target.odt"
        try:
            to_odt(open_document(str(target_project)), str(target_artifact))
            cli_pre = observe(seed_artifact)
            cli_post = observe(target_artifact)
            cli_delta = delta(cli_pre, cli_post)
            roundtrip_ok = True
            roundtrip_detail = ""
        except Exception as error:
            cli_pre = {}
            cli_post = {}
            cli_delta = {}
            roundtrip_ok = False
            roundtrip_detail = str(error)
        self._record(
            checks,
            "odt_roundtrip_observable",
            roundtrip_ok,
            roundtrip_detail,
        )
        equivalence_checks = {
            "same_seed_fingerprint": (
                gui_first["seed_fingerprint"] == _fingerprint(cli_pre)
            ),
            "same_pre_state": gui_first["pre_state"] == cli_pre,
            "same_post_state": gui_last["post_state"] == cli_post,
            "same_semantic_delta": (
                delta(gui_first["pre_state"], gui_last["post_state"])
                == cli_delta
            ),
            "live_gui_provenance": all(
                record["provenance"] == "live_gui" for record in gui_records
            ),
            "live_cli_provenance": True,
        }
        action_equivalence = {
            "schema_version": 1,
            "task_id": task_spec["task_id"],
            "intent_id": intent["intent_id"],
            "checks": equivalence_checks,
            "equivalent": all(equivalence_checks.values()),
            "gui": {
                "source_action_ids": intent["source_action_ids"],
                "pre_state": gui_first["pre_state"],
                "post_state": gui_last["post_state"],
                "delta": delta(
                    gui_first["pre_state"], gui_last["post_state"]
                ),
                "seed_fingerprint": gui_first["seed_fingerprint"],
                "provenance": "live_gui",
            },
            "cli": {
                "pre_state": cli_pre,
                "post_state": cli_post,
                "delta": cli_delta,
                "seed_fingerprint": _fingerprint(cli_pre),
                "provenance": "live_cli",
                "artifact": str(target_artifact),
            },
        }
        self._record(
            checks,
            "live_gui_cli_semantic_equivalence",
            action_equivalence["equivalent"],
        )
        passed = sum(check["passed"] for check in checks)
        return {
            "schema_version": 1,
            "task_id": task_spec["task_id"],
            "intent_id": intent["intent_id"],
            "checks": checks,
            "metrics": {
                "checks": len(checks),
                "passed": passed,
                "failed": len(checks) - passed,
            },
            "action_equivalence": action_equivalence,
            "passed": passed == len(checks) and bool(checks),
        }
