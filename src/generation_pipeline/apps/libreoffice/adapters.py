from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import subprocess
import sys
from typing import Any, Callable
import xml.etree.ElementTree as ET
from zipfile import ZipFile

from generation_pipeline.config import PROJECT_ROOT
from generation_pipeline.task_spec import parse_named_values
from generation_pipeline.runtime import OperationAdapter, ObserverAdapter, PipelineRuntimeError


HARNESS_ROOT = (
    PROJECT_ROOT
    / "third_party"
    / "CLI-Anything"
    / "libreoffice"
    / "agent-harness"
)
sys.path.insert(0, str(HARNESS_ROOT))

from cli_anything.libreoffice.core.document import open_document
from cli_anything.libreoffice.core.export import to_odt
from cli_anything.libreoffice.core.importer import import_document

from generation_pipeline.intent_observation import observe_artifact_channel


def _arguments(action: dict[str, Any]) -> dict[str, Any]:
    value = action.get("arguments")
    if isinstance(value, list):
        return parse_named_values(value)
    if isinstance(value, dict):
        return dict(value)
    raise PipelineRuntimeError("action arguments must be a V3 array or legacy object")


def _require_exact_or_optional(
    arguments: dict[str, Any],
    *,
    required: set[str],
    optional: set[str] = frozenset(),
) -> None:
    missing = required - set(arguments)
    extra = set(arguments) - required - optional
    if missing or extra:
        raise PipelineRuntimeError(
            f"operation arguments mismatch: missing={sorted(missing)}, "
            f"extra={sorted(extra)}"
        )


def _check(name: str, passed: bool, detail: str = "") -> dict[str, Any]:
    return {"name": name, "passed": bool(passed), "detail": detail}


def writer_tables(project: dict[str, Any]) -> list[dict[str, Any]]:
    if project.get("type") != "writer":
        raise ValueError(
            f"Document type is {project.get('type')!r}; expected 'writer'."
        )
    return [item for item in project.get("content", []) if item.get("type") == "table"]


def get_table(project: dict[str, Any], table_number: int) -> dict[str, Any]:
    tables = writer_tables(project)
    if table_number < 1 or table_number > len(tables):
        raise IndexError(
            f"Table {table_number} out of range; document has {len(tables)} table(s)."
        )
    table = tables[table_number - 1]
    if not isinstance(table.get("data"), list):
        raise ValueError(f"Table {table_number} has invalid row data.")
    return table


def _paragraph_positions(project: dict[str, Any]) -> list[int]:
    if project.get("type") != "writer":
        raise ValueError("Paragraph operations require a Writer document.")
    return [
        index
        for index, item in enumerate(project.get("content", []))
        if item.get("type") in {"paragraph", "heading"}
    ]


def _paragraph_item(
    project: dict[str, Any], paragraph_index: int
) -> tuple[int, dict[str, Any]]:
    positions = _paragraph_positions(project)
    if paragraph_index < 0 or paragraph_index >= len(positions):
        raise IndexError(
            f"Paragraph {paragraph_index} out of range; document has "
            f"{len(positions)} paragraph(s)."
        )
    raw_index = positions[paragraph_index]
    return raw_index, project["content"][raw_index]


class TableSetCellAdapter(OperationAdapter):
    capability = "writer.table.set_cell"
    operation_type = "writer_table_set_cell"
    command_name = "set-cell"
    argument_names = ("table", "row", "column", "value")
    coordinate_base = 1
    validation_group = "writer_table"

    def decode_arguments(self, action: dict[str, Any]) -> dict[str, Any]:
        arguments = _arguments(action)
        _require_exact_or_optional(arguments, required=set(self.argument_names))
        for name in ("table", "row", "column"):
            if not isinstance(arguments[name], int) or arguments[name] < 1:
                raise PipelineRuntimeError(f"{name} must be a positive integer")
        if not isinstance(arguments["value"], str):
            raise PipelineRuntimeError("value must be a string")
        return arguments

    def render_cli_argv(self, action: dict[str, Any]) -> list[str]:
        value = self.decode_arguments(action)
        return [
            self.command_name,
            "--table", str(value["table"]),
            "--row", str(value["row"]),
            "--column", str(value["column"]),
            "--value", value["value"],
        ]

    def configure_parser(self, parser: argparse.ArgumentParser) -> None:
        parser.add_argument("--table", type=int, default=1)
        parser.add_argument("--row", type=int, required=True)
        parser.add_argument("--column", type=int, required=True)
        parser.add_argument("--value", required=True)

    def execute(self, project: dict[str, Any], args: argparse.Namespace) -> dict[str, Any]:
        table = get_table(project, args.table)
        data = table["data"]
        cols = int(table.get("cols", 0))
        if args.row < 1 or args.row > len(data):
            raise IndexError(
                f"Row {args.row} out of range; table {args.table} has {len(data)} row(s)."
            )
        if args.column < 1 or args.column > cols:
            raise IndexError(
                f"Column {args.column} out of range; table {args.table} has {cols} column(s)."
            )
        if not isinstance(data[args.row - 1], list) or len(data[args.row - 1]) != cols:
            raise ValueError(f"Table {args.table} row {args.row} has invalid width.")
        old = str(data[args.row - 1][args.column - 1])
        data[args.row - 1][args.column - 1] = args.value
        table["rows"] = len(data)
        return {
            "operation": self.command_name,
            "table": args.table,
            "row": args.row,
            "column": args.column,
            "old_value": old,
            "new_value": args.value,
        }

    def validate_on_synthetic_fixture(
        self, run_command: Callable[..., Any], project_path: Path
    ) -> list[dict[str, Any]]:
        checks = []
        result = run_command(
            project_path, "set-cell", "--table", "1", "--row", "2",
            "--column", "2", "--value", "17"
        )
        payload = json.loads(result.stdout) if result.stdout else {}
        checks.append(_check(
            "set_cell_exit_and_result",
            result.returncode == 0 and payload.get("new_value") == "17",
            result.stderr,
        ))
        table = writer_tables(open_document(str(project_path)))[0]
        checks.append(_check("set_cell_persisted", table["data"][1] == ["Alpha", "17"]))
        before = project_path.read_bytes()
        invalid = run_command(
            project_path, "set-cell", "--row", "0", "--column", "1", "--value", "x"
        )
        checks.append(_check(
            "invalid_row_rejected_without_mutation",
            invalid.returncode == 1 and project_path.read_bytes() == before,
            invalid.stderr,
        ))
        roundtrip_path = project_path.with_name("set-cell-roundtrip.odt")
        to_odt(open_document(str(project_path)), str(roundtrip_path))
        table = writer_tables(import_document(str(roundtrip_path)))[0]
        checks.append(_check("odt_roundtrip_set_cell", table["data"][1] == ["Alpha", "17"]))
        return checks


class TableAppendRowAdapter(OperationAdapter):
    capability = "writer.table.append_row"
    operation_type = "writer_table_append_row"
    command_name = "append-row"
    argument_names = ("table", "values")
    coordinate_base = 1
    validation_group = "writer_table"

    def decode_arguments(self, action: dict[str, Any]) -> dict[str, Any]:
        arguments = _arguments(action)
        _require_exact_or_optional(arguments, required=set(self.argument_names))
        if not isinstance(arguments["table"], int) or arguments["table"] < 1:
            raise PipelineRuntimeError("table must be a positive integer")
        if not isinstance(arguments["values"], list) or not all(
            isinstance(value, str) for value in arguments["values"]
        ):
            raise PipelineRuntimeError("values must be an array of strings")
        return arguments

    def render_cli_argv(self, action: dict[str, Any]) -> list[str]:
        value = self.decode_arguments(action)
        return [
            self.command_name, "--table", str(value["table"]), "--values",
            *value["values"],
        ]

    def configure_parser(self, parser: argparse.ArgumentParser) -> None:
        parser.add_argument("--table", type=int, default=1)
        parser.add_argument("--values", required=True, nargs="+")

    def execute(self, project: dict[str, Any], args: argparse.Namespace) -> dict[str, Any]:
        table = get_table(project, args.table)
        cols = int(table.get("cols", 0))
        values = list(args.values)
        if len(values) != cols:
            raise ValueError(
                f"Expected {cols} value(s) for table {args.table}; got {len(values)}."
            )
        table["data"].append(values)
        table["rows"] = len(table["data"])
        return {
            "operation": self.command_name,
            "table": args.table,
            "row": table["rows"],
            "values": values,
        }

    def validate_on_synthetic_fixture(
        self, run_command: Callable[..., Any], project_path: Path
    ) -> list[dict[str, Any]]:
        checks = []
        result = run_command(
            project_path, "append-row", "--table", "1", "--values", "Gamma", "3"
        )
        payload = json.loads(result.stdout) if result.stdout else {}
        checks.append(_check(
            "append_row_exit_and_result",
            result.returncode == 0 and payload.get("row") == 4,
            result.stderr,
        ))
        table = writer_tables(open_document(str(project_path)))[0]
        checks.append(_check(
            "append_row_shape_and_data",
            table["rows"] == 4 and table["data"][-1] == ["Gamma", "3"],
        ))
        before = project_path.read_bytes()
        invalid = run_command(project_path, "append-row", "--values", "only-one")
        checks.append(_check(
            "invalid_width_rejected_without_mutation",
            invalid.returncode == 1 and project_path.read_bytes() == before,
            invalid.stderr,
        ))
        roundtrip_path = project_path.with_name("append-row-roundtrip.odt")
        to_odt(open_document(str(project_path)), str(roundtrip_path))
        table = writer_tables(import_document(str(roundtrip_path)))[0]
        checks.append(_check(
            "odt_roundtrip_append_row", table["data"][-1] == ["Gamma", "3"]
        ))
        return checks


class ParagraphInsertTextAdapter(OperationAdapter):
    capability = "writer.paragraph.insert_text"
    operation_type = "insert_text"
    command_name = "insert-text"
    argument_names = ("paragraph_index", "text")
    coordinate_base = 0
    validation_group = "writer_paragraph"

    def decode_arguments(self, action: dict[str, Any]) -> dict[str, Any]:
        arguments = _arguments(action)
        _require_exact_or_optional(
            arguments, required={"text"}, optional={"paragraph_index"}
        )
        arguments.setdefault("paragraph_index", 0)
        if not isinstance(arguments["paragraph_index"], int) or arguments["paragraph_index"] < 0:
            raise PipelineRuntimeError("paragraph_index must be a non-negative integer")
        if not isinstance(arguments["text"], str):
            raise PipelineRuntimeError("text must be a string")
        return arguments

    def render_cli_argv(self, action: dict[str, Any]) -> list[str]:
        value = self.decode_arguments(action)
        return [
            self.command_name,
            "--paragraph-index", str(value["paragraph_index"]),
            "--text", value["text"],
        ]

    def configure_parser(self, parser: argparse.ArgumentParser) -> None:
        parser.add_argument("--paragraph-index", type=int, default=0)
        parser.add_argument("--text", required=True)

    def execute(self, project: dict[str, Any], args: argparse.Namespace) -> dict[str, Any]:
        positions = _paragraph_positions(project)
        if args.paragraph_index == len(positions):
            project.setdefault("content", []).append(
                {"type": "paragraph", "text": args.text, "style": {}}
            )
            before = ""
        else:
            _, item = _paragraph_item(project, args.paragraph_index)
            before = str(item.get("text", ""))
            item["text"] = before + args.text
        return {
            "operation": self.command_name,
            "paragraph_index": args.paragraph_index,
            "old_text": before,
            "new_text": before + args.text,
        }

    def validate_on_synthetic_fixture(
        self, run_command: Callable[..., Any], project_path: Path
    ) -> list[dict[str, Any]]:
        result = run_command(
            project_path, "insert-text", "--paragraph-index", "0", "--text", " suffix"
        )
        payload = json.loads(result.stdout) if result.stdout else {}
        project = open_document(str(project_path))
        _, paragraph = _paragraph_item(project, 0)
        checks = [
            _check(
                "insert_text_exit_and_result",
                result.returncode == 0 and payload.get("new_text") == "Synthetic baseline suffix",
                result.stderr,
            ),
            _check("insert_text_persisted", paragraph["text"] == "Synthetic baseline suffix"),
        ]
        roundtrip_path = project_path.with_name("insert-text-roundtrip.odt")
        to_odt(project, str(roundtrip_path))
        imported = import_document(str(roundtrip_path))
        _, paragraph = _paragraph_item(imported, 0)
        checks.append(_check("odt_roundtrip_insert_text", paragraph["text"] == "Synthetic baseline suffix"))
        before = project_path.read_bytes()
        invalid = run_command(
            project_path, "insert-text", "--paragraph-index", "99", "--text", "x"
        )
        checks.append(_check(
            "invalid_paragraph_rejected_without_mutation",
            invalid.returncode == 1 and project_path.read_bytes() == before,
            invalid.stderr,
        ))
        return checks


class ParagraphApplyStyleAdapter(OperationAdapter):
    capability = "writer.paragraph.apply_style"
    operation_type = "apply_paragraph_style"
    command_name = "apply-paragraph-style"
    argument_names = ("paragraph_index", "style_name", "style_family", "target")
    coordinate_base = 0
    validation_group = "writer_paragraph"

    def decode_arguments(self, action: dict[str, Any]) -> dict[str, Any]:
        arguments = _arguments(action)
        _require_exact_or_optional(
            arguments,
            required={"style_name"},
            optional={"paragraph_index", "style_family", "target"},
        )
        arguments.setdefault("paragraph_index", 0)
        arguments.setdefault("style_family", "ParagraphStyles")
        arguments.setdefault("target", "paragraph_index")
        if not isinstance(arguments["paragraph_index"], int) or arguments["paragraph_index"] < 0:
            raise PipelineRuntimeError("paragraph_index must be a non-negative integer")
        if arguments["style_family"] != "ParagraphStyles":
            raise PipelineRuntimeError("only ParagraphStyles is supported")
        if arguments["target"] not in {"paragraph_index", "current_paragraph"}:
            raise PipelineRuntimeError("unsupported paragraph style target")
        if not isinstance(arguments["style_name"], str) or not arguments["style_name"]:
            raise PipelineRuntimeError("style_name must be a non-empty string")
        return arguments

    def render_cli_argv(self, action: dict[str, Any]) -> list[str]:
        value = self.decode_arguments(action)
        return [
            self.command_name,
            "--paragraph-index", str(value["paragraph_index"]),
            "--style-name", value["style_name"],
            "--style-family", value["style_family"],
            "--target", value["target"],
        ]

    def configure_parser(self, parser: argparse.ArgumentParser) -> None:
        parser.add_argument("--paragraph-index", type=int, default=0)
        parser.add_argument("--style-name", required=True)
        parser.add_argument("--style-family", default="ParagraphStyles")
        parser.add_argument(
            "--target",
            choices=("paragraph_index", "current_paragraph"),
            default="paragraph_index",
        )

    def execute(self, project: dict[str, Any], args: argparse.Namespace) -> dict[str, Any]:
        if args.style_family != "ParagraphStyles":
            raise ValueError("only ParagraphStyles is supported")
        positions = _paragraph_positions(project)
        paragraph_index = len(positions) - 1 if args.target == "current_paragraph" else args.paragraph_index
        raw_index, item = _paragraph_item(project, paragraph_index)
        previous_type = item.get("type")
        previous_style = item.get("style_name", "")
        match = re.fullmatch(r"Heading\s+([1-6])", args.style_name, re.IGNORECASE)
        if match is None:
            raise ValueError(
                "this first Writer adapter supports built-in Heading 1-6 paragraph styles"
            )
        project["content"][raw_index] = {
            "type": "heading",
            "level": int(match.group(1)),
            "text": str(item.get("text", "")),
            "style": {},
            "style_name": f"Heading {int(match.group(1))}",
        }
        return {
            "operation": self.command_name,
            "paragraph_index": paragraph_index,
            "old_type": previous_type,
            "old_style_name": previous_style,
            "new_style_name": f"Heading {int(match.group(1))}",
        }

    def validate_on_synthetic_fixture(
        self, run_command: Callable[..., Any], project_path: Path
    ) -> list[dict[str, Any]]:
        result = run_command(
            project_path,
            "apply-paragraph-style", "--paragraph-index", "0",
            "--style-name", "Heading 2", "--style-family", "ParagraphStyles",
            "--target", "paragraph_index",
        )
        payload = json.loads(result.stdout) if result.stdout else {}
        project = open_document(str(project_path))
        _, paragraph = _paragraph_item(project, 0)
        checks = [
            _check(
                "apply_style_exit_and_result",
                result.returncode == 0 and payload.get("new_style_name") == "Heading 2",
                result.stderr,
            ),
            _check(
                "apply_style_persisted",
                paragraph.get("type") == "heading" and paragraph.get("level") == 2,
            ),
        ]
        roundtrip_path = project_path.with_name("apply-style-roundtrip.odt")
        to_odt(project, str(roundtrip_path))
        imported = import_document(str(roundtrip_path))
        _, paragraph = _paragraph_item(imported, 0)
        checks.append(_check(
            "odt_roundtrip_apply_style",
            paragraph.get("type") == "heading" and paragraph.get("level") == 2,
        ))
        before = project_path.read_bytes()
        invalid = run_command(
            project_path,
            "apply-paragraph-style", "--paragraph-index", "0",
            "--style-name", "Unsupported Synthetic Style",
        )
        checks.append(_check(
            "unsupported_style_rejected_without_mutation",
            invalid.returncode == 1 and project_path.read_bytes() == before,
            invalid.stderr,
        ))
        return checks


def _run_verifier(
    command: str, artifact: Path, verifier: Path, python_executable: Path
) -> dict[str, Any]:
    completed = subprocess.run(
        [str(python_executable), str(verifier), command, str(artifact)],
        cwd=PROJECT_ROOT,
        text=True,
        capture_output=True,
        timeout=60,
        check=False,
    )
    if completed.returncode != 0:
        raise RuntimeError(
            f"ODT observer {command} failed for {artifact}: {completed.stderr}"
        )
    try:
        result = json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(
            f"ODT observer returned invalid JSON: {completed.stdout!r}"
        ) from exc
    if not isinstance(result, dict) or result.get("error"):
        raise RuntimeError(f"ODT observer failed: {result!r}")
    return result


def _generic_compare(actual: Any, comparison: str, expected: Any) -> bool:
    if comparison == "equals":
        return actual == expected
    if comparison == "not_equals":
        return actual != expected
    if comparison == "contains":
        return expected in actual
    if comparison == "not_contains":
        return expected not in actual
    if comparison == "exists":
        return actual is not None
    if comparison == "not_exists":
        return actual is None
    if comparison == "matches":
        return isinstance(actual, str) and re.search(str(expected), actual) is not None
    if comparison == "greater_than":
        return actual > expected
    if comparison == "greater_or_equal":
        return actual >= expected
    if comparison == "less_than":
        return actual < expected
    if comparison == "less_or_equal":
        return actual <= expected
    raise PipelineRuntimeError(f"unsupported comparison: {comparison}")


def _table_delta(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    before_data = before["data"]
    after_data = after["data"]
    shared_rows = min(len(before_data), len(after_data))
    shared_cols = min(before["cols"], after["cols"])
    changed = []
    for row in range(shared_rows):
        for column in range(shared_cols):
            if before_data[row][column] != after_data[row][column]:
                changed.append({
                    "row": row + 1,
                    "column": column + 1,
                    "before": before_data[row][column],
                    "after": after_data[row][column],
                })
    return {
        "rows_before": before["rows"],
        "rows_after": after["rows"],
        "cols_before": before["cols"],
        "cols_after": after["cols"],
        "changed_cells": changed,
        "added_rows": after_data[len(before_data):],
        "removed_rows": before_data[len(after_data):],
    }


class TableObserverAdapter(ObserverAdapter):
    observer_name = "parse_tables"
    verifier_command = "parse-tables"

    def observe(self, artifact: Path, verifier: Path, python_executable: Path) -> dict[str, Any]:
        result = _run_verifier(self.verifier_command, artifact, verifier, python_executable)
        tables = result.get("tables")
        if not isinstance(tables, list):
            raise RuntimeError(f"Verifier returned invalid tables: {result!r}")
        if not tables:
            return {"count": 0, "rows": 0, "cols": 0, "data": []}
        table = tables[0]
        data = table.get("data")
        if not isinstance(data, list):
            raise RuntimeError(f"Verifier returned invalid table: {table!r}")
        return {
            "count": len(tables),
            "rows": int(table.get("rows", len(data))),
            "cols": int(table.get("cols", len(data[0]) if data else 0)),
            "data": [[str(cell) for cell in row] for row in data],
        }

    def project(self, observation: dict[str, Any], arguments: dict[str, Any], projection: str) -> Any:
        if arguments.get("table", 1) != 1:
            raise PipelineRuntimeError("first table observer currently exposes table 1")
        if projection in {"", "table"}:
            return observation
        if projection == "cells":
            return observation["data"]
        return observation[projection]

    def compare(self, actual: Any, comparison: str, expected: Any) -> bool:
        if comparison == "equals" and isinstance(actual, list) and isinstance(expected, list) and expected and isinstance(expected[0], dict):
            return all(
                actual[cell["row"] - 1][cell["column"] - 1] == str(cell["value"])
                for cell in expected
            )
        return _generic_compare(actual, comparison, expected)

    def state_delta(self, before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
        return _table_delta(before, after)


def _normalize_style(style: str, *, heading: bool, level: int | None) -> str:
    if heading and level:
        return f"Heading {level}"
    normalized = style.replace("_20_", " ").strip()
    if (
        normalized.lower()
        in {"", "standard", "default paragraph style", "text body"}
        or re.fullmatch(r"P[0-9]+", normalized) is not None
    ):
        return "default"
    return normalized


class ParagraphObserverAdapter(ObserverAdapter):
    observer_name = "parse_paragraphs"
    verifier_command = "parse-paragraphs"

    def observe(self, artifact: Path, verifier: Path, python_executable: Path) -> dict[str, Any]:
        result = _run_verifier(self.verifier_command, artifact, verifier, python_executable)
        raw = result.get("paragraphs")
        if not isinstance(raw, list):
            raise RuntimeError(f"Verifier returned invalid paragraphs: {result!r}")
        paragraphs = []
        for paragraph in raw:
            text = str(paragraph.get("text", ""))
            heading = bool(paragraph.get("heading"))
            level = paragraph.get("level") if heading else None
            paragraphs.append({
                "index": len(paragraphs),
                "text": text,
                "style_name": _normalize_style(
                    str(paragraph.get("style", "")), heading=heading, level=level
                ),
                "heading": heading,
                "level": int(level) if level is not None else None,
            })
        while paragraphs and paragraphs[-1]["text"] == "" and not paragraphs[-1]["heading"]:
            paragraphs.pop()
        for index, paragraph in enumerate(paragraphs):
            paragraph["index"] = index
        return {"count": len(paragraphs), "paragraphs": paragraphs}

    def project(self, observation: dict[str, Any], arguments: dict[str, Any], projection: str) -> Any:
        index = arguments.get("paragraph_index", 0)
        if not isinstance(index, int) or index < 0:
            raise PipelineRuntimeError("paragraph_index must be a non-negative integer")
        paragraphs = observation["paragraphs"]
        if index >= len(paragraphs):
            return None
        paragraph = paragraphs[index]
        if projection in {"", "paragraph"}:
            return paragraph
        if projection not in paragraph:
            raise PipelineRuntimeError(f"unsupported paragraph projection: {projection}")
        return paragraph[projection]

    def compare(self, actual: Any, comparison: str, expected: Any) -> bool:
        return _generic_compare(actual, comparison, expected)

    def state_delta(self, before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
        before_items = before["paragraphs"]
        after_items = after["paragraphs"]
        changed = []
        for index in range(min(len(before_items), len(after_items))):
            old = before_items[index]
            new = after_items[index]
            if old != new:
                changed.append({"index": index, "before": old, "after": new})
        return {
            "count_before": before["count"],
            "count_after": after["count"],
            "changed_paragraphs": changed,
            "added_paragraphs": after_items[len(before_items):],
            "removed_paragraphs": before_items[len(after_items):],
        }


class ParagraphAlignmentObserverAdapter(ObserverAdapter):
    observer_name = "odt_paragraph_alignment"
    verifier_command = "odt-xml"
    namespaces = {
        "fo": "urn:oasis:names:tc:opendocument:xmlns:xsl-fo-compatible:1.0",
        "style": "urn:oasis:names:tc:opendocument:xmlns:style:1.0",
        "text": "urn:oasis:names:tc:opendocument:xmlns:text:1.0",
    }

    @classmethod
    def _canonical_alignment(cls, value: str | None) -> str:
        return {
            None: "left",
            "": "left",
            "start": "left",
            "end": "right",
        }.get(value, str(value))

    def observe(
        self, artifact: Path, verifier: Path, python_executable: Path
    ) -> dict[str, Any]:
        del verifier, python_executable
        with ZipFile(artifact) as archive:
            roots = [ET.fromstring(archive.read("content.xml"))]
            if "styles.xml" in archive.namelist():
                roots.append(ET.fromstring(archive.read("styles.xml")))
        style_alignment: dict[str, str] = {}
        for root in roots:
            for style in root.findall(".//style:style", self.namespaces):
                name = style.get(f"{{{self.namespaces['style']}}}name")
                properties = style.find(
                    "style:paragraph-properties", self.namespaces
                )
                if name and properties is not None:
                    style_alignment[name] = self._canonical_alignment(
                        properties.get(f"{{{self.namespaces['fo']}}}text-align")
                    )
        paragraphs = []
        paragraph_tags = {
            f"{{{self.namespaces['text']}}}p",
            f"{{{self.namespaces['text']}}}h",
        }
        for node in roots[0].iter():
            if node.tag not in paragraph_tags:
                continue
            style_name = node.get(f"{{{self.namespaces['text']}}}style-name", "")
            paragraphs.append(
                {
                    "index": len(paragraphs),
                    "text": "".join(node.itertext()),
                    "alignment": style_alignment.get(style_name, "left"),
                }
            )
        while paragraphs and paragraphs[-1]["text"] == "":
            paragraphs.pop()
        return {"count": len(paragraphs), "paragraphs": paragraphs}

    def project(
        self,
        observation: dict[str, Any],
        arguments: dict[str, Any],
        projection: str,
    ) -> Any:
        index = arguments.get("paragraph_index", 0)
        if not isinstance(index, int) or index < 0:
            raise PipelineRuntimeError("paragraph_index must be a non-negative integer")
        paragraphs = observation["paragraphs"]
        if index >= len(paragraphs):
            return None
        paragraph = paragraphs[index]
        if projection in {"", "paragraph"}:
            return paragraph
        if projection not in paragraph:
            raise PipelineRuntimeError(
                f"unsupported paragraph-alignment projection: {projection}"
            )
        return paragraph[projection]

    def compare(self, actual: Any, comparison: str, expected: Any) -> bool:
        return _generic_compare(actual, comparison, expected)

    def state_delta(
        self, before: dict[str, Any], after: dict[str, Any]
    ) -> dict[str, Any]:
        before_items = before["paragraphs"]
        after_items = after["paragraphs"]
        changed = []
        for index in range(min(len(before_items), len(after_items))):
            old = before_items[index]
            new = after_items[index]
            if old != new:
                changed.append({"index": index, "before": old, "after": new})
        return {
            "count_before": before["count"],
            "count_after": after["count"],
            "changed_paragraphs": changed,
            "added_paragraphs": after_items[len(before_items) :],
            "removed_paragraphs": before_items[len(after_items) :],
        }


class PersistedPageCountObserverAdapter(ObserverAdapter):
    verifier_command = "odt-metadata"

    def __init__(self, observer_name: str):
        self.observer_name = observer_name

    def observe(
        self, artifact: Path, verifier: Path, python_executable: Path
    ) -> dict[str, Any]:
        del verifier, python_executable
        return observe_artifact_channel(
            artifact,
            {
                "checkpoint_id": "persisted_page_count",
                "observer": self.observer_name,
                "projection": "page_count",
                "arguments": [],
            },
        )

    def project(
        self,
        observation: dict[str, Any],
        arguments: dict[str, Any],
        projection: str,
    ) -> Any:
        if arguments:
            raise PipelineRuntimeError("page-count observer takes no arguments")
        if projection != "page_count":
            raise PipelineRuntimeError(
                f"unsupported persisted-page-count projection: {projection}"
            )
        return observation["page_count"]

    def compare(self, actual: Any, comparison: str, expected: Any) -> bool:
        return _generic_compare(actual, comparison, expected)

    def state_delta(
        self, before: dict[str, Any], after: dict[str, Any]
    ) -> dict[str, Any]:
        return {
            "page_count_before": before["page_count"],
            "page_count_after": after["page_count"],
            "changed": before["page_count"] != after["page_count"],
        }


def writer_operation_adapters() -> tuple[OperationAdapter, ...]:
    return (
        TableSetCellAdapter(),
        TableAppendRowAdapter(),
        ParagraphInsertTextAdapter(),
        ParagraphApplyStyleAdapter(),
    )


def writer_observer_adapters() -> tuple[ObserverAdapter, ...]:
    return (
        TableObserverAdapter(),
        ParagraphObserverAdapter(),
        ParagraphAlignmentObserverAdapter(),
        PersistedPageCountObserverAdapter("document_layout"),
        PersistedPageCountObserverAdapter("inspect_document"),
    )
