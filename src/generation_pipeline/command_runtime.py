from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from generation_pipeline.config import PROJECT_ROOT
from generation_pipeline.runtime import default_operation_registry
from generation_pipeline.apps.libreoffice.adapters import get_table, writer_tables


HARNESS_ROOT = (
    PROJECT_ROOT
    / "third_party"
    / "CLI-Anything"
    / "libreoffice"
    / "agent-harness"
)
sys.path.insert(0, str(HARNESS_ROOT))

from cli_anything.libreoffice.core.document import open_document, save_document


def show_table(project: dict[str, Any], table_number: int) -> dict[str, Any]:
    table = get_table(project, table_number)
    return {
        "operation": "show",
        "table": table_number,
        "rows": int(table.get("rows", len(table["data"]))),
        "cols": int(table.get("cols", 0)),
        "data": table["data"],
    }


def build_parser(extension_spec: dict[str, Any]) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=f"Generated CLI extension: {extension_spec['extension_id']}"
    )
    parser.add_argument("--project", required=True, type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    registry = default_operation_registry()
    seen_commands: set[str] = set()
    for operation in extension_spec["operations"]:
        adapter = registry.require_operation(operation["operation_type"])
        if adapter.command_name in seen_commands:
            continue
        command = commands.add_parser(adapter.command_name)
        adapter.configure_parser(command)
        seen_commands.add(adapter.command_name)

    show = commands.add_parser("show")
    show.add_argument("--table", type=int, default=1)
    return parser


def execute(extension_spec: dict[str, Any], args: argparse.Namespace) -> dict[str, Any]:
    project = open_document(str(args.project))
    if args.command == "show":
        return show_table(project, args.table)

    registry = default_operation_registry()
    by_command = {
        registry.require_operation(item["operation_type"]).command_name:
        registry.require_operation(item["operation_type"])
        for item in extension_spec["operations"]
    }
    adapter = by_command.get(args.command)
    if adapter is None:
        raise ValueError(f"Unsupported command: {args.command}")
    result = adapter.normalize_result(adapter.execute(project, args))
    save_document(project, str(args.project))
    return result


def cli_main(extension_spec: dict[str, Any], argv: list[str] | None = None) -> int:
    args = build_parser(extension_spec).parse_args(argv)
    try:
        result = execute(extension_spec, args)
    except (FileNotFoundError, IndexError, TypeError, ValueError) as exc:
        print(
            json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False),
            file=sys.stderr,
        )
        return 1
    print(json.dumps({"ok": True, **result}, ensure_ascii=False))
    return 0


__all__ = ["cli_main", "execute", "get_table", "show_table", "writer_tables"]
