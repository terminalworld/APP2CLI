from __future__ import annotations

import argparse
import copy
import json
import os
from pathlib import Path
import sys
import uuid
from typing import Any

from generation_pipeline.config import PROJECT_ROOT
from generation_pipeline.generated_implementation import validate_generated_source
from generation_pipeline.task_spec import parse_typed_value


HARNESS_ROOT = (
    PROJECT_ROOT
    / "third_party"
    / "CLI-Anything"
    / "libreoffice"
    / "agent-harness"
)
sys.path.insert(0, str(HARNESS_ROOT))

from cli_anything.libreoffice.core.document import open_document, save_document


_SAFE_BUILTINS = {
    "ValueError": ValueError,
    "abs": abs,
    "all": all,
    "any": any,
    "bool": bool,
    "dict": dict,
    "enumerate": enumerate,
    "float": float,
    "int": int,
    "isinstance": isinstance,
    "len": len,
    "list": list,
    "max": max,
    "min": min,
    "range": range,
    "sorted": sorted,
    "str": str,
    "type": type,
}


def _parameter_parser(value_type: str):
    if value_type == "string":
        return str
    if value_type == "integer":
        return int
    if value_type == "number":
        return float
    if value_type == "boolean":
        def parse_boolean(value: str) -> bool:
            if value == "true":
                return True
            if value == "false":
                return False
            raise argparse.ArgumentTypeError("expected true or false")

        return parse_boolean
    if value_type == "null":
        def parse_null(value: str) -> None:
            if value != "null":
                raise argparse.ArgumentTypeError("expected null")
            return None

        return parse_null
    if value_type == "json":
        def parse_json(value: str) -> Any:
            try:
                return json.loads(value)
            except json.JSONDecodeError as error:
                raise argparse.ArgumentTypeError("expected JSON") from error

        return parse_json
    raise ValueError(f"unsupported parameter type: {value_type}")


def _parsed_choices(parameter: dict[str, Any]) -> list[Any] | None:
    if not parameter["choices"]:
        return None
    return [
        parse_typed_value(
            {"value_type": parameter["value_type"], "value": choice},
            "implementation choice",
        )
        for choice in parameter["choices"]
    ]


def build_parser(spec: dict[str, Any]) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="generated-cli-implementation",
        description="Validated generated semantic CLI command",
    )
    parser.add_argument("--project", required=True, type=Path)
    subparsers = parser.add_subparsers(dest="command", required=True)
    command = subparsers.add_parser(spec["command_name"])
    for parameter in spec["parameters"]:
        command.add_argument(
            "--" + parameter["name"].replace("_", "-"),
            dest=parameter["name"],
            required=True,
            type=_parameter_parser(parameter["value_type"]),
            choices=_parsed_choices(parameter),
        )
    return parser


def execute_generated(
    source: str,
    *,
    project: dict[str, Any],
    arguments: dict[str, Any],
    parameter_names: list[str],
) -> dict[str, Any]:
    validate_generated_source(
        source,
        parameter_names=parameter_names,
        forbidden_literals=[],
    )
    globals_scope = {"__builtins__": _SAFE_BUILTINS}
    locals_scope: dict[str, Any] = {}
    compiled = compile(source, "<generated-cli-implementation>", "exec")
    exec(compiled, globals_scope, locals_scope)
    apply = locals_scope.get("apply")
    if not callable(apply):
        raise ValueError("generated implementation did not define apply")
    result = apply(project, arguments)
    if not isinstance(result, dict):
        raise ValueError("generated apply must return a result object")
    json.dumps(project, sort_keys=True, allow_nan=False)
    json.dumps(result, sort_keys=True, allow_nan=False)
    return result


def execute(spec: dict[str, Any], namespace: argparse.Namespace) -> dict[str, Any]:
    project_path = namespace.project.resolve()
    if not project_path.is_file():
        raise FileNotFoundError(project_path)
    original = open_document(str(project_path))
    candidate = copy.deepcopy(original)
    arguments = {
        parameter["name"]: getattr(namespace, parameter["name"])
        for parameter in spec["parameters"]
    }
    result = execute_generated(
        spec["implementation_source"],
        project=candidate,
        arguments=arguments,
        parameter_names=[item["name"] for item in spec["parameters"]],
    )
    if candidate.get("type") != original.get("type"):
        raise ValueError("generated implementation changed document type")
    if not isinstance(candidate.get("content"), list):
        raise ValueError("generated implementation produced invalid document content")

    temporary = project_path.with_name(
        f".{project_path.name}.{uuid.uuid4().hex}.tmp.lo-cli.json"
    )
    try:
        save_document(candidate, str(temporary))
        os.replace(temporary, project_path)
    finally:
        if temporary.exists():
            temporary.unlink()
    return {
        "operation": spec["command_name"],
        "intent_id": spec["intent_id"],
        "result": result,
    }


def cli_main(spec: dict[str, Any], argv: list[str] | None = None) -> int:
    namespace = build_parser(spec).parse_args(argv)
    try:
        result = execute(spec, namespace)
    except (
        FileNotFoundError,
        IndexError,
        KeyError,
        OSError,
        TypeError,
        ValueError,
    ) as error:
        print(
            json.dumps({"ok": False, "error": str(error)}, ensure_ascii=False),
            file=sys.stderr,
        )
        return 1
    print(json.dumps({"ok": True, **result}, ensure_ascii=False))
    return 0


__all__ = ["build_parser", "cli_main", "execute", "execute_generated"]
