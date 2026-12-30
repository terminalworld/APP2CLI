from __future__ import annotations

import copy
from pathlib import Path
import re
import sys
from typing import Any
import xml.etree.ElementTree as ET
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from generation_pipeline.task_spec import parse_named_values, parse_typed_value
from generation_pipeline.runtime import MutationAdapter


def _import_export_functions(harness_root: Path):
    sys.path.insert(0, str(harness_root))
    from cli_anything.libreoffice.core.export import to_odt
    from cli_anything.libreoffice.core.importer import import_document

    return import_document, to_odt


class TableMutationAdapter(MutationAdapter):
    observer_name = "parse_tables"

    @staticmethod
    def _table_elements(project: dict[str, Any]) -> list[dict[str, Any]]:
        return [
            item
            for item in project.get("content", [])
            if isinstance(item, dict) and item.get("type") == "table"
        ]

    @staticmethod
    def _mutate_table_projection(
        project: dict[str, Any], checkpoint: dict[str, Any]
    ) -> str:
        oracle = checkpoint["oracle"]
        projection = oracle.get("projection")
        arguments = parse_named_values(oracle.get("arguments", []))
        tables = TableMutationAdapter._table_elements(project)
        if projection == "count":
            if tables:
                project["content"].remove(tables[0])
                return "remove one table"
            project.setdefault("content", []).append(
                {"type": "table", "rows": 1, "cols": 1, "data": [[""]]}
            )
            return "add one table"
        table_index = int(arguments.get("table", arguments.get("table_index", 0)))
        if not 0 <= table_index < len(tables):
            raise ValueError("table mutation checkpoint selects a missing table")
        table = tables[table_index]
        data = table.setdefault("data", [])
        row_projections = {"row_count", "rows.count"}
        column_projections = {"column_count", "columns.count"}
        if projection in row_projections:
            columns = max(int(table.get("cols", 0)), 1)
            if len(data) > 1:
                data.pop()
                mutation = "remove one row"
            else:
                data.append([""] * columns)
                mutation = "add one row"
            table["rows"] = len(data)
            return mutation
        if projection in column_projections:
            columns = max(int(table.get("cols", 0)), 0)
            if columns > 1:
                for row in data:
                    if row:
                        row.pop()
                columns -= 1
                mutation = "remove one column"
            else:
                for row in data:
                    row.append("")
                columns += 1
                mutation = "add one column"
            table["cols"] = columns
            return mutation
        if projection == "cells":
            if not data:
                data.append(["mutated"])
                table["rows"] = 1
                table["cols"] = max(int(table.get("cols", 0)), 1)
            elif not data[0]:
                data[0].append("mutated")
                table["cols"] = max(int(table.get("cols", 0)), 1)
            else:
                data[0][0] = "mutated" if data[0][0] != "mutated" else "changed"
            return "change one table cell"
        if projection == "name":
            table["name"] = "MutatedTableName"
            return "change table name"
        raise ValueError(f"unsupported table mutation projection: {projection}")

    def generate_behavior_mutants(
        self,
        *,
        baseline_artifact: Path,
        output_directory: Path,
        harness_root: Path,
        task_spec: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        import_document, to_odt = _import_export_functions(harness_root)
        baseline = import_document(str(baseline_artifact))
        if task_spec is not None:
            output_directory.mkdir(parents=True, exist_ok=False)
            records = []
            seen: set[tuple[str, tuple[tuple[str, Any], ...]]] = set()
            for checkpoint in task_spec["checkpoints"]:
                oracle = checkpoint["oracle"]
                if oracle.get("observer") != self.observer_name:
                    continue
                arguments = parse_named_values(oracle.get("arguments", []))
                key = (
                    str(oracle.get("projection")),
                    tuple(
                        (name, repr(value))
                        for name, value in sorted(arguments.items())
                    ),
                )
                if key in seen:
                    continue
                seen.add(key)
                project = copy.deepcopy(baseline)
                mutation = self._mutate_table_projection(project, checkpoint)
                safe_id = re.sub(
                    r"[^a-zA-Z0-9_.-]", "_", checkpoint["checkpoint_id"]
                )
                artifact = output_directory / f"wrong_{safe_id}.odt"
                to_odt(project, str(artifact))
                records.append(
                    {
                        "mutant_id": f"wrong_{safe_id}",
                        "class": "behavior_output",
                        "mutation": mutation,
                        "artifact": str(artifact),
                    }
                )
            if not records:
                raise ValueError("task exposes no mutable table checkpoint")
            return records
        table_index = next(
            index
            for index, item in enumerate(baseline["content"])
            if item.get("type") == "table"
        )
        output_directory.mkdir(parents=True, exist_ok=False)
        definitions = [
            ("wrong_laptop_stock", "B2: 75 -> 74"),
            ("wrong_mouse_price", "C4: 30 -> 29"),
            ("missing_webcam_row", "remove row 6"),
            ("wrong_webcam_values", "B6: 100 -> 101"),
        ]
        records = []
        for mutant_id, mutation in definitions:
            project = copy.deepcopy(baseline)
            table = project["content"][table_index]
            if mutant_id == "wrong_laptop_stock":
                table["data"][1][1] = "74"
            elif mutant_id == "wrong_mouse_price":
                table["data"][3][2] = "29"
            elif mutant_id == "missing_webcam_row":
                table["data"].pop(5)
                table["rows"] = len(table["data"])
            elif mutant_id == "wrong_webcam_values":
                table["data"][5][1] = "101"
            artifact = output_directory / f"{mutant_id}.odt"
            to_odt(project, str(artifact))
            records.append(
                {
                    "mutant_id": mutant_id,
                    "class": "behavior_output",
                    "mutation": mutation,
                    "artifact": str(artifact),
                }
            )
        return records


class ParagraphMutationAdapter(MutationAdapter):
    observer_name = "parse_paragraphs"

    def generate_behavior_mutants(
        self,
        *,
        baseline_artifact: Path,
        output_directory: Path,
        harness_root: Path,
        task_spec: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        del task_spec
        import_document, to_odt = _import_export_functions(harness_root)
        baseline = import_document(str(baseline_artifact))
        paragraph_index = next(
            index
            for index, item in enumerate(baseline["content"])
            if item.get("type") in {"paragraph", "heading"}
        )
        output_directory.mkdir(parents=True, exist_ok=False)
        records = []
        for mutant_id, mutation in (
            ("wrong_heading_text", "replace heading text"),
            ("wrong_heading_style", "replace Heading 1 with default paragraph"),
        ):
            project = copy.deepcopy(baseline)
            paragraph = project["content"][paragraph_index]
            if mutant_id == "wrong_heading_text":
                paragraph["text"] = "Mutated heading text"
            else:
                project["content"][paragraph_index] = {
                    "type": "paragraph",
                    "text": paragraph.get("text", ""),
                    "style": {},
                }
            artifact = output_directory / f"{mutant_id}.odt"
            to_odt(project, str(artifact))
            records.append(
                {
                    "mutant_id": mutant_id,
                    "class": "behavior_output",
                    "mutation": mutation,
                    "artifact": str(artifact),
                }
            )
        return records

    def generate_oracle_mutants(
        self, task_spec: dict[str, Any]
    ) -> list[dict[str, Any]]:
        expected = [item["checkpoint_id"] for item in task_spec["checkpoints"]]
        records = []
        for removed in expected:
            actual = [item for item in expected if item != removed]
            records.append(
                {
                    "mutant_id": f"delete_{removed}",
                    "class": "test_oracle_weakening",
                    "removed_checkpoint": removed,
                    "expected_checkpoint_ids": expected,
                    "actual_checkpoint_ids": actual,
                    "rejected": actual != expected,
                }
            )
        return records

    def evaluate_source_oracles(
        self, task_spec: dict[str, Any], state: dict[str, Any]
    ) -> list[dict[str, Any]]:
        paragraphs = state.get("paragraphs", [])
        records = []
        for checkpoint in task_spec["checkpoints"]:
            oracle = checkpoint["oracle"]
            arguments = parse_named_values(oracle["arguments"])
            index = arguments.get("paragraph_index", 0)
            paragraph = paragraphs[index] if 0 <= index < len(paragraphs) else None
            if oracle["kind"] == "paragraph_text_equal":
                actual_value = paragraph.get("text") if paragraph else None
            elif oracle["kind"] == "paragraph_style_equal":
                actual_value = paragraph.get("style_name") if paragraph else None
            else:
                raise ValueError(
                    f"unsupported heading source oracle kind: {oracle['kind']}"
                )
            expected_value = parse_typed_value(oracle["expected"])
            records.append(
                {
                    "checkpoint_id": checkpoint["checkpoint_id"],
                    "description": checkpoint["description"],
                    "expected": True,
                    "actual": actual_value == expected_value,
                    "source_assertion": checkpoint["source_assertion"],
                    "evaluator": "independent_heading_source_assert_equal",
                }
            )
        return records


class ParagraphAlignmentMutationAdapter(MutationAdapter):
    observer_name = "odt_paragraph_alignment"
    namespaces = {
        "fo": "urn:oasis:names:tc:opendocument:xmlns:xsl-fo-compatible:1.0",
        "style": "urn:oasis:names:tc:opendocument:xmlns:style:1.0",
        "text": "urn:oasis:names:tc:opendocument:xmlns:text:1.0",
    }

    def _write_mutant(
        self, source: Path, target: Path, mutation: str
    ) -> None:
        with ZipFile(source) as archive:
            members = {
                item.filename: (item, archive.read(item.filename))
                for item in archive.infolist()
            }
        root = ET.fromstring(members["content.xml"][1])
        paragraph_tags = {
            f"{{{self.namespaces['text']}}}p",
            f"{{{self.namespaces['text']}}}h",
        }
        paragraph = next(node for node in root.iter() if node.tag in paragraph_tags)
        if mutation == "wrong_text":
            for child in list(paragraph):
                paragraph.remove(child)
            paragraph.text = "Mutated paragraph text"
        elif mutation == "wrong_alignment":
            style_name = paragraph.get(
                f"{{{self.namespaces['text']}}}style-name", ""
            )
            style = next(
                node
                for node in root.findall(".//style:style", self.namespaces)
                if node.get(f"{{{self.namespaces['style']}}}name") == style_name
            )
            properties = style.find(
                "style:paragraph-properties", self.namespaces
            )
            if properties is None:
                properties = ET.SubElement(
                    style,
                    f"{{{self.namespaces['style']}}}paragraph-properties",
                )
            properties.set(f"{{{self.namespaces['fo']}}}text-align", "left")
        else:
            raise ValueError(f"unknown paragraph-alignment mutant: {mutation}")
        members["content.xml"] = (
            members["content.xml"][0],
            ET.tostring(root, encoding="utf-8", xml_declaration=True),
        )
        with ZipFile(target, "w") as output:
            for name, (info, data) in members.items():
                compression = ZIP_STORED if name == "mimetype" else ZIP_DEFLATED
                output.writestr(info, data, compress_type=compression)

    def generate_behavior_mutants(
        self,
        *,
        baseline_artifact: Path,
        output_directory: Path,
        harness_root: Path,
        task_spec: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        del harness_root, task_spec
        output_directory.mkdir(parents=True, exist_ok=False)
        records = []
        for mutant_id, mutation, description in (
            (
                "wrong_paragraph_alignment",
                "wrong_alignment",
                "replace centered alignment with left alignment",
            ),
            (
                "wrong_paragraph_text",
                "wrong_text",
                "replace paragraph text while retaining document structure",
            ),
        ):
            artifact = output_directory / f"{mutant_id}.odt"
            self._write_mutant(baseline_artifact, artifact, mutation)
            records.append(
                {
                    "mutant_id": mutant_id,
                    "class": "behavior_output",
                    "mutation": description,
                    "artifact": str(artifact),
                }
            )
        return records


    def generate_oracle_mutants(
        self, task_spec: dict[str, Any]
    ) -> list[dict[str, Any]]:
        expected = [item["checkpoint_id"] for item in task_spec["checkpoints"]]
        return [
            {
                "mutant_id": f"delete_{removed}",
                "class": "test_oracle_weakening",
                "removed_checkpoint": removed,
                "expected_checkpoint_ids": expected,
                "actual_checkpoint_ids": [
                    item for item in expected if item != removed
                ],
                "rejected": True,
            }
            for removed in expected
        ]

    def evaluate_source_oracles(
        self, task_spec: dict[str, Any], state: dict[str, Any]
    ) -> list[dict[str, Any]]:
        records = []
        for checkpoint in task_spec["checkpoints"]:
            oracle = checkpoint["oracle"]
            arguments = parse_named_values(oracle["arguments"])
            index = arguments.get("paragraph_index", 0)
            paragraph = (
                state["paragraphs"][index]
                if 0 <= index < len(state["paragraphs"])
                else None
            )
            actual_value = (
                paragraph.get(oracle["projection"]) if paragraph else None
            )
            records.append(
                {
                    "checkpoint_id": checkpoint["checkpoint_id"],
                    "description": checkpoint["description"],
                    "expected": True,
                    "actual": actual_value
                    == parse_typed_value(oracle["expected"]),
                    "source_assertion": checkpoint["source_assertion"],
                    "evaluator": "independent_paragraph_alignment_source_assert_equal",
                }
            )
        return records


class DocumentTextMutationAdapter(MutationAdapter):
    observer_name = "document_text"
    text_namespace = "urn:oasis:names:tc:opendocument:xmlns:text:1.0"

    @staticmethod
    def _text_segments(node: ET.Element):
        if node.text:
            yield node, "text", node.text
        for child in node:
            yield from DocumentTextMutationAdapter._text_segments(child)
            if child.tail:
                yield child, "tail", child.tail

    @classmethod
    def _mutate_paragraph_character(
        cls, paragraph: ET.Element, local_offset: int
    ) -> None:
        cursor = 0
        for owner, attribute, value in cls._text_segments(paragraph):
            end = cursor + len(value)
            if cursor <= local_offset < end:
                index = local_offset - cursor
                replacement = "X" if value[index] != "X" else "Y"
                setattr(
                    owner,
                    attribute,
                    value[:index] + replacement + value[index + 1 :],
                )
                return
            cursor = end
        raise ValueError("document-text mutation offset is not backed by text")

    @classmethod
    def _write_mutant(cls, source: Path, target: Path, offset: int) -> None:
        with ZipFile(source) as archive:
            members = {
                item.filename: (item, archive.read(item.filename))
                for item in archive.infolist()
            }
        root = ET.fromstring(members["content.xml"][1])
        paragraph_tags = {
            f"{{{cls.text_namespace}}}p",
            f"{{{cls.text_namespace}}}h",
        }
        cursor = 0
        for paragraph in (
            node for node in root.iter() if node.tag in paragraph_tags
        ):
            text = "".join(paragraph.itertext())
            if cursor <= offset < cursor + len(text):
                cls._mutate_paragraph_character(paragraph, offset - cursor)
                break
            cursor += len(text) + 1
        else:
            raise ValueError("document-text mutation offset is outside the document")
        members["content.xml"] = (
            members["content.xml"][0],
            ET.tostring(root, encoding="utf-8", xml_declaration=True),
        )
        with ZipFile(target, "w") as output:
            for name, (info, data) in members.items():
                compression = ZIP_STORED if name == "mimetype" else ZIP_DEFLATED
                output.writestr(info, data, compress_type=compression)

    def generate_behavior_mutants(
        self,
        *,
        baseline_artifact: Path,
        output_directory: Path,
        harness_root: Path,
        task_spec: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        del harness_root
        if task_spec is None:
            raise ValueError("document-text mutation requires the source task spec")
        output_directory.mkdir(parents=True, exist_ok=False)
        records = []
        for checkpoint in task_spec["checkpoints"]:
            oracle = checkpoint["oracle"]
            if oracle.get("observer") != self.observer_name or oracle.get(
                "projection"
            ) not in {"substring", "text_slice"}:
                continue
            arguments = parse_named_values(oracle.get("arguments", []))
            start = int(arguments.get("start_offset", arguments.get("start", 0)))
            end = int(arguments.get("end_offset", arguments.get("end", start)))
            if start < 0 or end <= start:
                raise ValueError("document-text mutation requires a non-empty range")
            safe_id = re.sub(r"[^a-zA-Z0-9_.-]", "_", checkpoint["checkpoint_id"])
            artifact = output_directory / f"wrong_{safe_id}.odt"
            self._write_mutant(baseline_artifact, artifact, start)
            records.append(
                {
                    "mutant_id": f"wrong_{safe_id}",
                    "class": "behavior_output",
                    "mutation": f"change one character in {checkpoint['checkpoint_id']}",
                    "artifact": str(artifact),
                }
            )
        if not records:
            raise ValueError("task exposes no mutable document-text checkpoint")
        return records

    def generate_oracle_mutants(
        self, task_spec: dict[str, Any]
    ) -> list[dict[str, Any]]:
        expected = [item["checkpoint_id"] for item in task_spec["checkpoints"]]
        return [
            {
                "mutant_id": f"delete_{removed}",
                "class": "test_oracle_weakening",
                "removed_checkpoint": removed,
                "expected_checkpoint_ids": expected,
                "actual_checkpoint_ids": [
                    item for item in expected if item != removed
                ],
                "rejected": True,
            }
            for removed in expected
        ]


class InspectDocumentTextMutationAdapter(DocumentTextMutationAdapter):
    observer_name = "inspect_document_text"

def writer_mutation_adapters() -> tuple[MutationAdapter, ...]:
    return (
        TableMutationAdapter(),
        ParagraphMutationAdapter(),
        ParagraphAlignmentMutationAdapter(),
        DocumentTextMutationAdapter(),
        InspectDocumentTextMutationAdapter(),
    )
