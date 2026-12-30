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


HARNESS_ROOT = (
    PROJECT_ROOT
    / "third_party"
    / "CLI-Anything"
    / "libreoffice"
    / "agent-harness"
)
sys.path.insert(0, str(HARNESS_ROOT))

from cli_anything.libreoffice.core.document import open_document, save_document


def _boolean(value: str) -> bool:
    normalized = value.lower()
    if normalized == "true":
        return True
    if normalized == "false":
        return False
    raise argparse.ArgumentTypeError("expected true or false")


def _parameter_type(value_type: str):
    return {
        "string": str,
        "integer": int,
        "number": float,
        "boolean": _boolean,
        "string_list": str,
    }[value_type]


def _read_path(value: Any, path: list[str]) -> Any:
    current = value
    for segment in path:
        if not isinstance(current, dict) or segment not in current:
            return None
        current = current[segment]
    return current


def _set_path(value: dict[str, Any], path: list[str], replacement: Any) -> Any:
    current = value
    for segment in path[:-1]:
        child = current.get(segment)
        if child is None:
            child = {}
            current[segment] = child
        if not isinstance(child, dict):
            raise ValueError(
                f"cannot descend through non-object field {segment!r}"
            )
        current = child
    previous = current.get(path[-1])
    current[path[-1]] = replacement
    return previous


def _generated_operations(extension_spec: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        operation
        for operation in extension_spec["operations"]
        if operation["status"] == "generated"
    ]


def build_parser(extension_spec: dict[str, Any]) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=f"Generated CLI extension: {extension_spec['extension_id']}"
    )
    parser.add_argument("--project", required=True, type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    for operation in _generated_operations(extension_spec):
        command = commands.add_parser(operation["command_name"])
        for parameter in operation["parameters"]:
            kwargs: dict[str, Any] = {
                "required": True,
                "type": _parameter_type(parameter["value_type"]),
            }
            if parameter["choices"]:
                kwargs["choices"] = parameter["choices"]
            if parameter["value_type"] == "string_list":
                kwargs["nargs"] = "+"
            command.add_argument(
                "--" + parameter["name"].replace("_", "-"),
                dest=parameter["name"],
                **kwargs,
            )
    return parser


def _select_item(
    project: dict[str, Any],
    operation: dict[str, Any],
    arguments: argparse.Namespace,
) -> tuple[int, dict[str, Any]]:
    selector = operation["selector"]
    collection = _read_path(project, selector["collection_path"])
    if not isinstance(collection, list):
        raise ValueError("selector collection is not an array")
    candidates: list[tuple[int, dict[str, Any]]] = []
    for raw_index, item in enumerate(collection):
        if not isinstance(item, dict):
            continue
        if all(
            _read_path(item, item_filter["field_path"])
            in item_filter["allowed_values"]
            for item_filter in selector["filters"]
        ):
            candidates.append((raw_index, item))
    requested = getattr(arguments, selector["index_argument"])
    logical_index = requested - selector["coordinate_base"]
    if logical_index < 0 or logical_index >= len(candidates):
        raise IndexError(
            f"selector index {requested} out of range; matched "
            f"{len(candidates)} item(s)"
        )
    return candidates[logical_index]


def execute(
    extension_spec: dict[str, Any], arguments: argparse.Namespace
) -> dict[str, Any]:
    by_command = {
        operation["command_name"]: operation
        for operation in _generated_operations(extension_spec)
    }
    operation = by_command.get(arguments.command)
    if operation is None:
        raise ValueError(f"unsupported command: {arguments.command}")
    project_path = arguments.project
    project = open_document(str(project_path))
    if project.get("type") != "writer":
        raise ValueError("document-patch-v1 requires a Writer project")
    candidate = copy.deepcopy(project)
    raw_index, selected = _select_item(candidate, operation, arguments)
    changes = []
    for mutation in operation["mutations"]:
        replacement = getattr(arguments, mutation["value_argument"])
        previous = _set_path(selected, mutation["field_path"], replacement)
        changes.append(
            {
                "field_path": mutation["field_path"],
                "before": previous,
                "after": replacement,
            }
        )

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
        "operation": operation["command_name"],
        "capability": operation["capability"],
        "selected_content_index": raw_index,
        "changes": changes,
    }


def cli_main(extension_spec: dict[str, Any], argv: list[str] | None = None) -> int:
    arguments = build_parser(extension_spec).parse_args(argv)
    try:
        result = execute(extension_spec, arguments)
    except (FileNotFoundError, IndexError, KeyError, OSError, TypeError, ValueError) as error:
        print(
            json.dumps({"ok": False, "error": str(error)}, ensure_ascii=False),
            file=sys.stderr,
        )
        return 1
    print(json.dumps({"ok": True, **result}, ensure_ascii=False))
    return 0


__all__ = ["build_parser", "cli_main", "execute"]
