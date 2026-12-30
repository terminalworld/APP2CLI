from __future__ import annotations

import ast
import csv
import hashlib
import io
import json
from pathlib import Path
import re
from typing import Any, Iterable

from generation_pipeline.contracts import ContractError
from generation_pipeline.upstream_analysis import (
    _extract_actions,
    _extract_assertions,
    _extract_fixtures,
    _method_map,
    _reachable_helpers,
)


FAMILY_ORDER = ("paragraph", "format", "list", "table", "page")
FAMILY_PATTERNS = {
    "table": ("inserttable", "gettexttables", "tabledialog", "table"),
    "list": ("defaultbullet", "defaultnumbering", "numbering", "bullet"),
    "page": ("insertpage", "pagebreak", "insertbreak", "pagenumber"),
    "format": (
        "paragraphdialog",
        "bold",
        "italic",
        "charweight",
        "parastylename",
        "styleapply",
    ),
    "paragraph": ("type_text", "text.string", "inserttext", "writer_edit"),
}


def _base_name(node: ast.expr) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def _operation_family(source: str) -> str:
    lowered = source.lower()
    for family in ("table", "list", "page", "format", "paragraph"):
        if any(pattern in lowered for pattern in FAMILY_PATTERNS[family]):
            return family
    return "other"


def _case_id(relative_path: Path, class_name: str, method_name: str) -> str:
    raw = "_".join((str(relative_path.with_suffix("")), class_name, method_name))
    return re.sub(r"[^a-z0-9]+", "_", raw.lower()).strip("_")


def _excluded_symbols(old_cohort: dict[str, Any]) -> set[tuple[str, str, str]]:
    return {
        (case["path"], case["class_name"], case["method_name"])
        for case in old_cohort.get("cases", [])
    }


def discover_candidates(
    source_root: Path,
    *,
    excluded: Iterable[tuple[str, str, str]] = (),
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    source_root = source_root.resolve()
    excluded_set = set(excluded)
    candidates: list[dict[str, Any]] = []
    metrics = {
        "python_files": 0,
        "test_methods": 0,
        "excluded_previous_cases": 0,
        "excluded_external_fixture": 0,
        "excluded_action_count": 0,
        "excluded_assertion_count": 0,
        "excluded_no_static_expected": 0,
        "excluded_source_size": 0,
    }
    for source_path in sorted(source_root.rglob("*.py")):
        metrics["python_files"] += 1
        relative_path = source_path.relative_to(source_root)
        source = source_path.read_text(encoding="utf-8")
        try:
            tree = ast.parse(source, filename=str(source_path))
        except SyntaxError:
            continue
        for class_node in tree.body:
            if not isinstance(class_node, ast.ClassDef):
                continue
            if not any(_base_name(base).endswith("UITestCase") for base in class_node.bases):
                continue
            methods = _method_map(class_node)
            for method in class_node.body:
                if not isinstance(method, ast.FunctionDef) or not method.name.startswith(
                    "test_"
                ):
                    continue
                metrics["test_methods"] += 1
                identity = (str(relative_path), class_node.name, method.name)
                if identity in excluded_set:
                    metrics["excluded_previous_cases"] += 1
                    continue
                helpers = _reachable_helpers(method, methods)
                analyzed = [method, *helpers]
                method_source = ast.get_source_segment(source, method) or ast.unparse(method)
                combined_source = "\n".join(
                    ast.get_source_segment(source, item) or ast.unparse(item)
                    for item in analyzed
                )
                fixtures = _extract_fixtures(method, source)
                if any(item["uses_external_data"] for item in fixtures):
                    metrics["excluded_external_fixture"] += 1
                    continue
                actions = _extract_actions(analyzed, source)
                assertions = _extract_assertions(analyzed, source)
                if not 1 <= len(actions) <= 6:
                    metrics["excluded_action_count"] += 1
                    continue
                if not 1 <= len(assertions) <= 6:
                    metrics["excluded_assertion_count"] += 1
                    continue
                if not any(item["expected_known"] for item in assertions):
                    metrics["excluded_no_static_expected"] += 1
                    continue
                if len(combined_source) > 6000:
                    metrics["excluded_source_size"] += 1
                    continue
                family = _operation_family(combined_source)
                if family == "other":
                    continue
                document_state_signal = int(
                    any(
                        marker in combined_source
                        for marker in (
                            " as document",
                            "document.",
                            "getTextTables",
                            "getTextFrames",
                            "getTextGraphicObjects",
                            "getFootnotes",
                        )
                    )
                )
                candidates.append(
                    {
                        "case_id": _case_id(
                            relative_path, class_node.name, method.name
                        ),
                        "path": str(relative_path),
                        "class_name": class_node.name,
                        "method_name": method.name,
                        "test_symbol": f"{class_node.name}.{method.name}",
                        "operation_family": family,
                        "action_count": len(actions),
                        "assertion_count": len(assertions),
                        "static_expected_count": sum(
                            item["expected_known"] for item in assertions
                        ),
                        "fixture_kinds": [item["kind"] for item in fixtures],
                        "helper_count": len(helpers),
                        "document_state_signal": document_state_signal,
                        "selected_source_sha256": hashlib.sha256(
                            method_source.encode("utf-8")
                        ).hexdigest(),
                        "file_sha256": hashlib.sha256(
                            source.encode("utf-8")
                        ).hexdigest(),
                    }
                )
    candidates.sort(
        key=lambda item: (
            FAMILY_ORDER.index(item["operation_family"]),
            -item["document_state_signal"],
            item["action_count"],
            item["assertion_count"],
            item["path"],
            item["test_symbol"],
        )
    )
    metrics["eligible_candidates"] = len(candidates)
    return candidates, metrics


def select_shortlist_and_development_set(
    candidates: list[dict[str, Any]], *, shortlist_size: int = 15
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    by_family = {
        family: [item for item in candidates if item["operation_family"] == family]
        for family in FAMILY_ORDER
    }
    shortlist: list[dict[str, Any]] = []
    offset = 0
    while len(shortlist) < shortlist_size:
        added = False
        for family in FAMILY_ORDER:
            rows = by_family[family]
            if offset < len(rows):
                shortlist.append(rows[offset])
                added = True
                if len(shortlist) == shortlist_size:
                    break
        if not added:
            break
        offset += 1
    selected = []
    seen: set[str] = set()
    for family in FAMILY_ORDER:
        if by_family[family]:
            item = by_family[family][0]
            selected.append(item)
            seen.add(item["case_id"])
    if len(selected) < 5:
        for item in shortlist:
            if item["case_id"] not in seen:
                selected.append(item)
                seen.add(item["case_id"])
                if len(selected) == 5:
                    break
    if len(selected) != 5:
        raise ContractError(f"Dev-5 selection requires 5 candidates, got {len(selected)}")
    return shortlist, selected


def build_inventory(
    *,
    project_root: Path,
    old_cohort_path: Path,
    libreoffice_revision: str,
    cli_anything_revision: str,
    fixed_at: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    old_cohort = json.loads(old_cohort_path.read_text(encoding="utf-8"))
    source_root_relative = Path("third_party/LibreOffice-core/sw/qa/uitest")
    source_root = project_root / source_root_relative
    candidates, discovery_metrics = discover_candidates(
        source_root, excluded=_excluded_symbols(old_cohort)
    )
    shortlist, selected = select_shortlist_and_development_set(candidates)
    inventory = {
        "schema_version": 1,
        "generated_at": fixed_at,
        "selection_policy": (
            "structural filter, family round-robin shortlist, first stable "
            "candidate per family; no LLM or GUI outcomes"
        ),
        "source_root": str(source_root_relative),
        "excluded_prior_cohort": str(old_cohort_path.relative_to(project_root)),
        "revisions": {
            "libreoffice": libreoffice_revision,
            "cli_anything": cli_anything_revision,
        },
        "metrics": {
            **discovery_metrics,
            "shortlist": len(shortlist),
            "development_set": len(selected),
        },
        "shortlist": shortlist,
    }
    cohort = {
        "schema_version": 1,
        "fixed_at": fixed_at,
        "cohort_role": "development_set",
        "selection_policy": inventory["selection_policy"],
        "libreoffice_revision": libreoffice_revision,
        "cli_anything_revision": cli_anything_revision,
        "source_root": str(source_root_relative),
        "cases": [
            {
                "case_id": item["case_id"],
                "path": item["path"],
                "class_name": item["class_name"],
                "method_name": item["method_name"],
                "selection_role": f"development_{item['operation_family']}",
                "operation_family": item["operation_family"],
                "source_sha256": item["file_sha256"],
            }
            for item in selected
        ],
    }
    return inventory, cohort


def inventory_csv(inventory: dict[str, Any]) -> str:
    output = io.StringIO()
    fieldnames = [
        "case_id",
        "path",
        "test_symbol",
        "operation_family",
        "action_count",
        "assertion_count",
        "static_expected_count",
        "helper_count",
        "document_state_signal",
    ]
    writer = csv.DictWriter(output, fieldnames=fieldnames, lineterminator="\n")
    writer.writeheader()
    for item in inventory["shortlist"]:
        writer.writerow({key: item[key] for key in fieldnames})
    return output.getvalue()


def inventory_markdown(inventory: dict[str, Any], cohort: dict[str, Any]) -> str:
    lines = [
        "# Upstream Writer V3 Dev-5 Inventory",
        "",
        f"Generated: {inventory['generated_at']}",
        "",
        "## Fixed Dev-5",
        "",
        "| Family | Case | Source | Symbol |",
        "| --- | --- | --- | --- |",
    ]
    for case in cohort["cases"]:
        lines.append(
            f"| {case['operation_family']} | `{case['case_id']}` | "
            f"`{case['path']}` | `{case['class_name']}.{case['method_name']}` |"
        )
    lines.extend(
        [
            "",
            "## Selection integrity",
            "",
            "Selection used source structure only. No LLM, GUI execution, CLI mapping, "
            "or migration result was consulted. Fixed cases cannot be replaced after failure.",
            "",
            "## Discovery metrics",
            "",
        ]
    )
    for key, value in inventory["metrics"].items():
        lines.append(f"- `{key}`: {value}")
    return "\n".join(lines) + "\n"
