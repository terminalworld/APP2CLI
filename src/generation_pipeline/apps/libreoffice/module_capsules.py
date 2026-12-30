from __future__ import annotations

import ast
from copy import deepcopy
from dataclasses import dataclass
import json
from pathlib import Path
import re
import shutil
import subprocess
from typing import Any, Iterable, Mapping

from generation_pipeline.gui_case_capsules import (
    SCHEMA_VERSION,
    Suite,
    _file_sha256,
    _source_context,
    parse_libreoffice_suites,
    suite_for_path,
)
from generation_pipeline.apps.libreoffice.census import build_source_census, sha256_json


@dataclass(frozen=True)
class LibreOfficeModuleSpec:
    app_id: str
    corpus: str
    module_name: str
    source_scope: str
    source_id_prefix: str
    excluded_document_apps: tuple[str, ...] = ()


CALC_SPEC = LibreOfficeModuleSpec(
    app_id="libreoffice_calc",
    corpus="LibreOffice Calc GUI Tests",
    module_name="sc",
    source_scope="sc/qa/uitest",
    source_id_prefix="calc",
)


IMPRESS_SPEC = LibreOfficeModuleSpec(
    app_id="libreoffice_impress",
    corpus="LibreOffice Impress GUI Tests",
    module_name="sd",
    source_scope="sd/qa/uitest",
    source_id_prefix="impress",
    excluded_document_apps=("draw",),
)

_IPV4 = re.compile(r"(?<![0-9])(?:[0-9]{1,3}\.){3}[0-9]{1,3}(?![0-9])")


def _json_text(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_json_text(value), encoding="utf-8")


def _walk(value: Any) -> Iterable[Any]:
    if isinstance(value, Mapping):
        for child in value.values():
            yield child
            yield from _walk(child)
    elif isinstance(value, list):
        for child in value:
            yield child
            yield from _walk(child)


def _method_document_apps(source_method: str) -> set[str]:
    tree = ast.parse(source_method)
    result: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not node.args:
            continue
        name = ""
        if isinstance(node.func, ast.Attribute):
            name = node.func.attr
        elif isinstance(node.func, ast.Name):
            name = node.func.id
        if name not in {"create_doc_in_start_center", "load_empty_file"}:
            continue
        try:
            value = ast.literal_eval(node.args[0])
        except (TypeError, ValueError, SyntaxError):
            continue
        if isinstance(value, str) and value:
            result.add(value.lower())
    return result


def _selection_inventory(
    *, source_root: Path, spec: LibreOfficeModuleSpec
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    inventory, raw_records = build_source_census(source_root / spec.source_scope)
    raw_by_id = {item["source_id"]: item for item in raw_records}
    kept_records: list[dict[str, Any]] = []
    kept_raw: list[dict[str, Any]] = []
    exclusions: list[dict[str, Any]] = []
    excluded_apps = set(spec.excluded_document_apps)

    for original in inventory["records"]:
        old_id = str(original["source_id"])
        raw = raw_by_id[old_id]
        apps = _method_document_apps(str(raw["source"]["source_method"]))
        if len(apps & excluded_apps) > 1 or (
            apps & excluded_apps and len(apps) > 1
        ):
            raise ValueError(
                f"ambiguous document app literals for {old_id}: {sorted(apps)}"
            )
        if apps & excluded_apps:
            exclusions.append(
                {
                    "source_id": f"{spec.source_id_prefix}_{old_id}",
                    "relative_path": original["relative_path"],
                    "class_name": original["class_name"],
                    "method_name": original["method_name"],
                    "document_apps": sorted(apps),
                    "reason": "excluded_document_app",
                }
            )
            continue

        new_id = f"{spec.source_id_prefix}_{old_id}"
        record = deepcopy(original)
        record["source_id"] = new_id
        raw_record = deepcopy(raw)
        raw_record["source_id"] = new_id
        raw_record["source"]["source_id"] = new_id
        raw_record["document_app_hints"] = sorted(apps)
        kept_records.append(record)
        kept_raw.append(raw_record)

    kept_records.sort(key=lambda item: item["source_id"])
    kept_raw.sort(key=lambda item: item["source_id"])
    exclusions.sort(key=lambda item: item["source_id"])
    ids = [item["source_id"] for item in kept_records]
    if len(ids) != len(set(ids)):
        raise ValueError(f"duplicate source IDs for {spec.app_id}")

    metrics = dict(inventory["metrics"])
    metrics.update(
        {
            "pre_filter_test_methods": inventory["metrics"]["test_methods"],
            "test_methods": len(kept_records),
            "files_with_test_methods": len(
                {item["relative_path"] for item in kept_records}
            ),
            "excluded_methods": len(exclusions),
            "methods_with_actions": sum(
                bool(item["action_count"]) for item in kept_records
            ),
            "methods_with_assertions": sum(
                bool(item["assertion_count"]) for item in kept_records
            ),
            "methods_with_literal_seed_assets": sum(
                bool(item["literal_seed_asset_count"]) for item in kept_records
            ),
        }
    )
    fixed = {
        "schema_version": SCHEMA_VERSION,
        "source_root": spec.source_scope,
        "app": spec.app_id,
        "selection_policy": (
            "all class-level test_* methods in the fixed module scope; "
            "exclude only methods with an explicit disallowed document-app literal; "
            "no GUI, LLM, or migration outcomes"
        ),
        "records": kept_records,
        "file_failures": inventory["file_failures"],
        "metrics": metrics,
    }
    fixed["inventory_sha256"] = sha256_json(
        {
            "records": kept_records,
            "file_failures": inventory["file_failures"],
            "exclusions": exclusions,
        }
    )
    return fixed, kept_raw, exclusions


def build_module_source_records(
    *, source_root: Path, spec: LibreOfficeModuleSpec
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    return _selection_inventory(source_root=source_root.resolve(), spec=spec)


def _source_identity(
    *,
    source_root: Path,
    spec: LibreOfficeModuleSpec,
    inventory_sha256: str,
) -> dict[str, Any]:
    configure = (source_root / "configure.ac").read_text(encoding="utf-8")
    version = re.search(r"AC_INIT\(\[LibreOffice\],\[([^]]+)\]", configure)
    if not version:
        raise ValueError("could not read LibreOffice version from configure.ac")
    revision = subprocess.run(
        ["git", "-C", str(source_root), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    return {
        "schema_version": SCHEMA_VERSION,
        "app": spec.app_id,
        "corpus": spec.corpus,
        "libreoffice_version": version.group(1),
        "source_revision": revision,
        "source_scope": spec.source_scope,
        "inventory_sha256": inventory_sha256,
    }


def _portable_definitions(
    *, source_root: Path, suite: Suite
) -> list[dict[str, str]]:
    result = []
    for name, value in suite.definitions:
        path = source_root / value
        if not Path(value).is_absolute() and path.exists():
            result.append({"name": name, "source_path": value})
        else:
            result.append({"name": name, "value": value})
    return result


def _seed_assets(
    *, source_root: Path, suite: Suite, literal_assets: Iterable[str]
) -> list[dict[str, str]]:
    literals = sorted(set(literal_assets))
    if not literals:
        return []
    definitions = dict(suite.definitions)
    tdoc = definitions.get("TDOC")
    if not tdoc:
        raise ValueError(f"suite {suite.name} has seed assets but no TDOC definition")
    data_root = (source_root / tdoc).resolve()
    records = []
    for literal in literals:
        path = (data_root / literal).resolve()
        if data_root not in path.parents or not path.is_file():
            raise ValueError(
                f"seed asset is missing or escapes {suite.name} TDOC: {literal}"
            )
        records.append(
            {
                "literal": literal,
                "source_path": path.relative_to(source_root).as_posix(),
                "sha256": _file_sha256(path),
            }
        )
    return records


def _schema_document(spec: LibreOfficeModuleSpec) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "artifact": "logical_single_case_capsules",
        "app": spec.app_id,
        "authority": "original LibreOffice Python module",
        "execution": {
            "selection": "UITEST_TEST_NAME=<module.Class.method>",
            "backends": ["installed-linux", "official-make"],
        },
        "constraints": [
            "no copied or rewritten upstream test source",
            "no absolute paths or VM addresses in static capsule files",
            "no GUI, LLM, or migration outcomes used for membership",
        ],
    }


def build_module_case_capsules(
    *,
    source_root: Path,
    output_root: Path,
    spec: LibreOfficeModuleSpec,
    expected_cases: int | None = None,
    expected_files: int | None = None,
) -> dict[str, Any]:
    source_root = source_root.resolve()
    output_root = output_root.resolve()
    inventory, raw_records, exclusions = _selection_inventory(
        source_root=source_root, spec=spec
    )
    records = inventory["records"]
    if expected_cases is not None and len(records) != expected_cases:
        raise ValueError(f"expected {expected_cases} cases, found {len(records)}")
    if (
        expected_files is not None
        and inventory["metrics"]["files_with_test_methods"] != expected_files
    ):
        raise ValueError(
            "expected "
            f"{expected_files} test files, found "
            f"{inventory['metrics']['files_with_test_methods']}"
        )
    if inventory["file_failures"]:
        raise ValueError("source census contains Python parse failures")
    suites = parse_libreoffice_suites(
        source_root, module_name=spec.module_name
    )
    raw_by_id = {item["source_id"]: item for item in raw_records}

    if output_root.exists():
        raise FileExistsError(f"output root already exists: {output_root}")
    output_root.mkdir(parents=True)
    try:
        identity = _source_identity(
            source_root=source_root,
            spec=spec,
            inventory_sha256=inventory["inventory_sha256"],
        )
        index_records = []
        for record in records:
            case_id = str(record["source_id"])
            relative_path = str(record["relative_path"])
            source_path = source_root / spec.source_scope / relative_path
            suite = suite_for_path(relative_path, suites)
            raw = raw_by_id[case_id]
            imports, class_bases = _source_context(
                source_path, str(record["class_name"])
            )
            module = Path(relative_path).stem
            selector = (
                f"{module}.{record['class_name']}.{record['method_name']}"
            )
            module_directory = next(
                module_dir
                for module_dir in suite.module_directories
                if relative_path == module_dir
                or relative_path.startswith(module_dir + "/")
            )
            manifest = {
                "schema_version": SCHEMA_VERSION,
                "case_id": case_id,
                "app": spec.app_id,
                "source": {
                    "path": f"{spec.source_scope}/{relative_path}",
                    "module": module,
                    "class_name": record["class_name"],
                    "method_name": record["method_name"],
                    "start_line": record["source_start_line"],
                    "end_line": record["source_end_line"],
                    "file_sha256": record["source_sha256"],
                    "method_sha256": record["source_method_sha256"],
                },
                "official_uitest": {
                    "suite": suite.name,
                    "make_target": suite.make_target,
                    "makefile": suite.makefile,
                    "makefile_sha256": _file_sha256(source_root / suite.makefile),
                    "module_directory": module_directory,
                    "selector": selector,
                    "oneprocess": suite.oneprocess,
                    "definitions": _portable_definitions(
                        source_root=source_root, suite=suite
                    ),
                    "optional_feature": suite.optional_feature,
                },
            }
            context = {
                "schema_version": SCHEMA_VERSION,
                "case_id": case_id,
                "app": spec.app_id,
                "runtime_context": {
                    "mode": "original_module",
                    "source_path": manifest["source"]["path"],
                },
                "class_bases": class_bases,
                "module_imports": imports,
                "reachable_helper_calls": raw["helper_calls"],
                "document_app_hints": raw["document_app_hints"],
                "seed_assets": _seed_assets(
                    source_root=source_root,
                    suite=suite,
                    literal_assets=raw["literal_seed_assets"],
                ),
                "semantic_artifacts": {
                    "task_spec": None,
                    "intent_observation_plan": None,
                    "status": "not_attached_to_this_source_identity",
                },
            }
            case_dir = output_root / "cases" / case_id
            manifest_path = case_dir / "MANIFEST.json"
            context_path = case_dir / "CONTEXT.json"
            _write_json(manifest_path, manifest)
            _write_json(context_path, context)
            index_records.append(
                {
                    "case_id": case_id,
                    "manifest": f"cases/{case_id}/MANIFEST.json",
                    "manifest_sha256": _file_sha256(manifest_path),
                    "context": f"cases/{case_id}/CONTEXT.json",
                    "context_sha256": _file_sha256(context_path),
                    "suite": suite.name,
                    "selector": selector,
                }
            )

        case_index = {
            "schema_version": SCHEMA_VERSION,
            "app": spec.app_id,
            "case_count": len(index_records),
            "cases": index_records,
        }
        case_index["case_index_sha256"] = sha256_json(index_records)
        summary = {
            "schema_version": SCHEMA_VERSION,
            "status": "pass",
            "app": spec.app_id,
            "case_count": len(index_records),
            "test_file_count": inventory["metrics"]["files_with_test_methods"],
            "suite_count": len({item["suite"] for item in index_records}),
            "excluded_methods": len(exclusions),
            "inventory_sha256": inventory["inventory_sha256"],
            "case_index_sha256": case_index["case_index_sha256"],
            "copied_source_files": 0,
        }
        _write_json(output_root / "CORPUS_IDENTITY.json", identity)
        _write_json(output_root / "SOURCE_INVENTORY.json", inventory)
        _write_json(output_root / "CASE_INDEX.json", case_index)
        _write_json(output_root / "EXCLUSIONS.json", exclusions)
        _write_json(output_root / "GENERATION_SUMMARY.json", summary)
        _write_json(output_root / "SCHEMA.json", _schema_document(spec))
        (output_root / "run_case.py").write_text(
            "#!/usr/bin/env python3\n"
            "from pathlib import Path\n"
            "import sys\n"
            "PROJECT = Path(__file__).resolve().parents[2]\n"
            "sys.path.insert(0, str(PROJECT))\n"
            "from generation_pipeline.gui_case_runner import main\n"
            "raise SystemExit(main())\n",
            encoding="utf-8",
        )
        return summary
    except Exception:
        shutil.rmtree(output_root)
        raise


def validate_module_case_capsules(
    *,
    capsule_root: Path,
    source_root: Path,
    spec: LibreOfficeModuleSpec,
) -> dict[str, Any]:
    capsule_root = capsule_root.resolve()
    source_root = source_root.resolve()
    errors: list[str] = []
    required = (
        "CORPUS_IDENTITY.json",
        "SOURCE_INVENTORY.json",
        "CASE_INDEX.json",
        "EXCLUSIONS.json",
        "GENERATION_SUMMARY.json",
        "SCHEMA.json",
        "run_case.py",
    )
    for name in required:
        if not (capsule_root / name).is_file():
            errors.append(f"missing {name}")
    if errors:
        return {"status": "fail", "case_count": 0, "errors": errors}

    identity = json.loads((capsule_root / "CORPUS_IDENTITY.json").read_text())
    inventory = json.loads((capsule_root / "SOURCE_INVENTORY.json").read_text())
    index = json.loads((capsule_root / "CASE_INDEX.json").read_text())
    exclusions = json.loads((capsule_root / "EXCLUSIONS.json").read_text())
    summary = json.loads((capsule_root / "GENERATION_SUMMARY.json").read_text())
    records = index.get("cases", [])
    ids = [item.get("case_id") for item in records]
    inventory_ids = [item.get("source_id") for item in inventory.get("records", [])]
    if ids != inventory_ids:
        errors.append("CASE_INDEX and SOURCE_INVENTORY membership/order mismatch")
    if len(ids) != len(set(ids)):
        errors.append("duplicate case IDs")
    if index.get("case_count") != len(records):
        errors.append("CASE_INDEX case_count mismatch")
    if sha256_json(records) != index.get("case_index_sha256"):
        errors.append("CASE_INDEX hash mismatch")
    if summary.get("case_count") != len(records):
        errors.append("GENERATION_SUMMARY case_count mismatch")
    if summary.get("excluded_methods") != len(exclusions):
        errors.append("GENERATION_SUMMARY exclusion count mismatch")
    if identity.get("inventory_sha256") != inventory.get("inventory_sha256"):
        errors.append("identity/inventory hash mismatch")

    portable_json = [
        capsule_root / name
        for name in required
        if name.endswith(".json") and name != "CORPUS_IDENTITY.json"
    ]
    portable_json.extend(capsule_root.glob("cases/*/*.json"))
    for path in portable_json:
        if not path.is_file():
            continue
        value = json.loads(path.read_text(encoding="utf-8"))
        for child in _walk(value):
            if isinstance(child, str) and (
                child.startswith("/") or _IPV4.search(child)
            ):
                errors.append(
                    f"non-portable value in {path.relative_to(capsule_root)}: {child}"
                )

    fresh_inventory, _, fresh_exclusions = _selection_inventory(
        source_root=source_root, spec=spec
    )
    if fresh_inventory.get("inventory_sha256") != inventory.get("inventory_sha256"):
        errors.append("source inventory drift")
    if fresh_exclusions != exclusions:
        errors.append("source exclusion drift")
    fresh_identity = _source_identity(
        source_root=source_root,
        spec=spec,
        inventory_sha256=fresh_inventory["inventory_sha256"],
    )
    if fresh_identity != identity:
        errors.append("source identity drift")

    suites = parse_libreoffice_suites(source_root, module_name=spec.module_name)
    inventory_by_id = {
        item["source_id"]: item for item in fresh_inventory["records"]
    }
    case_dirs = sorted(
        path.name
        for path in (capsule_root / "cases").iterdir()
        if path.is_dir()
    )
    if case_dirs != sorted(str(item) for item in ids):
        errors.append("case directory membership mismatch")

    for item in records:
        case_id = str(item["case_id"])
        manifest_path = capsule_root / str(item["manifest"])
        context_path = capsule_root / str(item["context"])
        if not manifest_path.is_file() or not context_path.is_file():
            errors.append(f"missing case files for {case_id}")
            continue
        if _file_sha256(manifest_path) != item.get("manifest_sha256"):
            errors.append(f"manifest hash mismatch for {case_id}")
        if _file_sha256(context_path) != item.get("context_sha256"):
            errors.append(f"context hash mismatch for {case_id}")
        manifest = json.loads(manifest_path.read_text())
        context = json.loads(context_path.read_text())
        if manifest.get("case_id") != case_id or context.get("case_id") != case_id:
            errors.append(f"case ID mismatch for {case_id}")
        if manifest.get("app") != spec.app_id or context.get("app") != spec.app_id:
            errors.append(f"app identity mismatch for {case_id}")
        record = inventory_by_id.get(case_id)
        if not record:
            continue
        source_path = source_root / spec.source_scope / record["relative_path"]
        if _file_sha256(source_path) != record["source_sha256"]:
            errors.append(f"source hash mismatch for {case_id}")
        suite = suite_for_path(record["relative_path"], suites)
        official = manifest.get("official_uitest", {})
        selector = (
            f"{Path(record['relative_path']).stem}."
            f"{record['class_name']}.{record['method_name']}"
        )
        if official.get("suite") != suite.name:
            errors.append(f"suite drift for {case_id}")
        if official.get("selector") != selector:
            errors.append(f"selector drift for {case_id}")
        for asset in context.get("seed_assets", []):
            asset_path = source_root / str(asset["source_path"])
            if not asset_path.is_file() or _file_sha256(asset_path) != asset.get(
                "sha256"
            ):
                errors.append(f"seed asset drift for {case_id}")

    return {
        "status": "pass" if not errors else "fail",
        "case_count": len(records),
        "errors": errors,
    }


__all__ = [
    "CALC_SPEC",
    "IMPRESS_SPEC",
    "LibreOfficeModuleSpec",
    "build_module_case_capsules",
    "build_module_source_records",
    "validate_module_case_capsules",
]
