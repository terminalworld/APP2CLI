from __future__ import annotations

import ast
from dataclasses import dataclass
import json
from pathlib import Path
import re
import shutil
import subprocess
from typing import Any, Iterable, Mapping

from generation_pipeline.apps.libreoffice.census import build_source_census, sha256_bytes, sha256_json


SCHEMA_VERSION = 1
CAPSULE_SOURCE_ROOT = "sw/qa/uitest"
_IPV4 = re.compile(r"(?<![0-9])(?:[0-9]{1,3}\.){3}[0-9]{1,3}(?![0-9])")
_IDENTITY_KEYS = {"commit", "libreoffice_version", "source_revision"}


@dataclass(frozen=True)
class Suite:
    name: str
    makefile: str
    module_directories: tuple[str, ...]
    definitions: tuple[tuple[str, str], ...]
    oneprocess: bool
    optional_feature: str | None = None

    @property
    def make_target(self) -> str:
        return f"UITest_{self.name}"


def _json_text(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_json_text(value), encoding="utf-8")


def _file_sha256(path: Path) -> str:
    return sha256_bytes(path.read_bytes())


def _call_body(text: str, call_name: str) -> str | None:
    match = re.search(
        rf"gb_UITest_{re.escape(call_name)}\s*,(?P<body>.*?)\n\s*\)\)",
        text,
        flags=re.DOTALL,
    )
    return match.group("body") if match else None


def _portable_definition(value: str) -> str:
    value = value.strip().strip('"')
    prefix = "$(SRCDIR)/"
    return value[len(prefix) :] if value.startswith(prefix) else value


def parse_libreoffice_suites(
    source_root: Path, *, module_name: str
) -> dict[str, Suite]:
    source_root = source_root.resolve()
    if not re.fullmatch(r"[a-z][a-z0-9_]*", module_name):
        raise ValueError(f"invalid LibreOffice module name: {module_name}")
    module_root = source_root / module_name
    optional_by_target: dict[str, str] = {}
    module_text = (module_root / f"Module_{module_name}.mk").read_text(
        encoding="utf-8"
    )
    for feature, target in re.findall(
        r"gb_Helper_optional\s*,\s*([A-Za-z0-9_]+)\s*,\s*(UITest_[A-Za-z0-9_]+)",
        module_text,
    ):
        optional_by_target[target] = feature

    suites: dict[str, Suite] = {}
    for makefile in sorted(module_root.glob("UITest_*.mk")):
        text = makefile.read_text(encoding="utf-8")
        declaration = re.search(r"gb_UITest_UITest\s*,\s*([A-Za-z0-9_]+)", text)
        if not declaration:
            raise ValueError(f"missing suite declaration: {makefile}")
        name = declaration.group(1)
        modules_body = _call_body(text, "add_modules")
        if modules_body is None:
            raise ValueError(f"missing module declaration: {makefile}")
        module_tokens = [
            token.rstrip("/")
            for token in re.findall(r"(?m)^\s*([A-Za-z0-9_./-]+/)\s*\\?\s*$", modules_body)
        ]
        if not module_tokens:
            raise ValueError(f"empty module declaration: {makefile}")
        defs_body = _call_body(text, "set_defs") or ""
        definitions = tuple(
            sorted(
                (name_, _portable_definition(quoted or bare))
                for name_, quoted, bare in re.findall(
                    r"(?m)^\s*([A-Z][A-Z0-9_]*)=(?:\"([^\"]*)\"|([^\s\\]+))",
                    defs_body,
                )
            )
        )
        oneprocess = not bool(
            re.search(rf"gb_UITest_avoid_oneprocess\s*,\s*{re.escape(name)}\b", text)
        )
        relative_makefile = makefile.relative_to(source_root).as_posix()
        suite = Suite(
            name=name,
            makefile=relative_makefile,
            module_directories=tuple(sorted(module_tokens)),
            definitions=definitions,
            oneprocess=oneprocess,
            optional_feature=optional_by_target.get(f"UITest_{name}"),
        )
        if name in suites:
            raise ValueError(f"duplicate suite declaration: {name}")
        suites[name] = suite
    return suites


def parse_writer_suites(source_root: Path) -> dict[str, Suite]:
    return parse_libreoffice_suites(source_root, module_name="sw")


def suite_for_path(relative_path: str, suites: Mapping[str, Suite]) -> Suite:
    candidates = [
        suite
        for suite in suites.values()
        if any(
            relative_path == module or relative_path.startswith(module + "/")
            for module in suite.module_directories
        )
    ]
    if len(candidates) != 1:
        names = ", ".join(sorted(item.name for item in candidates)) or "none"
        raise ValueError(f"expected one suite for {relative_path}, found: {names}")
    return candidates[0]


def _source_context(source_path: Path, class_name: str) -> tuple[list[str], list[str]]:
    tree = ast.parse(source_path.read_text(encoding="utf-8"), filename=str(source_path))
    imports = [
        ast.unparse(node)
        for node in tree.body
        if isinstance(node, (ast.Import, ast.ImportFrom))
    ]
    classes = [
        node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == class_name
    ]
    if len(classes) != 1:
        raise ValueError(f"expected one class {class_name} in {source_path}")
    bases = [ast.unparse(base) for base in classes[0].bases]
    return imports, bases


def _seed_assets(
    source_root: Path, literal_assets: Iterable[str]
) -> list[dict[str, str]]:
    data_root = (source_root / "sw/qa/uitest/data").resolve()
    records: list[dict[str, str]] = []
    for literal in sorted(set(literal_assets)):
        path = (data_root / literal).resolve()
        if data_root not in path.parents or not path.is_file():
            raise ValueError(f"seed asset is missing or escapes TDOC: {literal}")
        records.append(
            {
                "literal": literal,
                "source_path": path.relative_to(source_root).as_posix(),
                "sha256": _file_sha256(path),
            }
        )
    return records


def _source_identity(source_root: Path, inventory_sha256: str) -> dict[str, Any]:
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
        "corpus": "LibreOffice Writer GUI Tests",
        "libreoffice_version": version.group(1),
        "source_revision": revision,
        "source_scope": CAPSULE_SOURCE_ROOT,
        "inventory_sha256": inventory_sha256,
    }


def _schema_document() -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "artifact": "logical_single_case_capsules",
        "authority": "original LibreOffice Python module",
        "fixed_files": [
            "CORPUS_IDENTITY.json",
            "SOURCE_INVENTORY.json",
            "CASE_INDEX.json",
            "GENERATION_SUMMARY.json",
            "SCHEMA.json",
            "cases/<case_id>/MANIFEST.json",
            "cases/<case_id>/CONTEXT.json",
        ],
        "execution": {
            "selection": "UITEST_TEST_NAME=<module.Class.method>",
            "backends": ["installed-linux", "official-make"],
        },
        "constraints": [
            "no copied or rewritten upstream test source",
            "no absolute paths or VM addresses in static capsule files",
            "LibreOffice version and revision appear only in CORPUS_IDENTITY.json",
        ],
    }


def build_case_capsules(
    *, source_root: Path, output_root: Path, expected_cases: int | None = None
) -> dict[str, Any]:
    source_root = source_root.resolve()
    output_root = output_root.resolve()
    inventory, raw_records = build_source_census(source_root / CAPSULE_SOURCE_ROOT)
    records = inventory["records"]
    if expected_cases is not None and len(records) != expected_cases:
        raise ValueError(f"expected {expected_cases} cases, found {len(records)}")
    if inventory["file_failures"]:
        raise ValueError("source census contains Python parse failures")
    suites = parse_writer_suites(source_root)
    raw_by_id = {record["source_id"]: record for record in raw_records}

    if output_root.exists():
        raise FileExistsError(f"output root already exists: {output_root}")
    output_root.mkdir(parents=True)
    try:
        identity = _source_identity(source_root, inventory["inventory_sha256"])
        portable_inventory = {
            key: value
            for key, value in inventory.items()
            if key not in {"generated_at", "source_root"}
        }
        portable_inventory["source_root"] = CAPSULE_SOURCE_ROOT
        index_records: list[dict[str, Any]] = []
        for record in records:
            case_id = record["source_id"]
            relative_path = record["relative_path"]
            source_path = source_root / CAPSULE_SOURCE_ROOT / relative_path
            suite = suite_for_path(relative_path, suites)
            raw = raw_by_id[case_id]
            imports, class_bases = _source_context(source_path, record["class_name"])
            module = Path(relative_path).stem
            selector = f"{module}.{record['class_name']}.{record['method_name']}"
            definitions = [
                {"name": name, "source_path": value}
                if value.startswith("sw/")
                else {"name": name, "value": value}
                for name, value in suite.definitions
            ]
            manifest = {
                "schema_version": SCHEMA_VERSION,
                "case_id": case_id,
                "source": {
                    "path": f"{CAPSULE_SOURCE_ROOT}/{relative_path}",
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
                    "module_directory": next(
                        module_dir
                        for module_dir in suite.module_directories
                        if relative_path == module_dir
                        or relative_path.startswith(module_dir + "/")
                    ),
                    "selector": selector,
                    "oneprocess": suite.oneprocess,
                    "definitions": definitions,
                    "optional_feature": suite.optional_feature,
                },
            }
            context = {
                "schema_version": SCHEMA_VERSION,
                "case_id": case_id,
                "runtime_context": {
                    "mode": "original_module",
                    "source_path": manifest["source"]["path"],
                },
                "class_bases": class_bases,
                "module_imports": imports,
                "reachable_helper_calls": raw["helper_calls"],
                "seed_assets": _seed_assets(
                    source_root, raw["literal_seed_assets"]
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
            "case_count": len(index_records),
            "cases": index_records,
        }
        case_index["case_index_sha256"] = sha256_json(index_records)
        summary = {
            "schema_version": SCHEMA_VERSION,
            "status": "pass",
            "case_count": len(index_records),
            "suite_count": len({item["suite"] for item in index_records}),
            "inventory_sha256": inventory["inventory_sha256"],
            "case_index_sha256": case_index["case_index_sha256"],
            "copied_source_files": 0,
        }
        _write_json(output_root / "CORPUS_IDENTITY.json", identity)
        _write_json(output_root / "SOURCE_INVENTORY.json", portable_inventory)
        _write_json(output_root / "CASE_INDEX.json", case_index)
        _write_json(output_root / "GENERATION_SUMMARY.json", summary)
        _write_json(output_root / "SCHEMA.json", _schema_document())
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


def _walk(value: Any) -> Iterable[tuple[str | None, Any]]:
    if isinstance(value, Mapping):
        for key, child in value.items():
            yield key, child
            yield from _walk(child)
    elif isinstance(value, list):
        for child in value:
            yield None, child
            yield from _walk(child)


def validate_case_capsules(
    *, capsule_root: Path, source_root: Path | None = None
) -> dict[str, Any]:
    capsule_root = capsule_root.resolve()
    errors: list[str] = []
    required = (
        "CORPUS_IDENTITY.json",
        "SOURCE_INVENTORY.json",
        "CASE_INDEX.json",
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
    summary = json.loads((capsule_root / "GENERATION_SUMMARY.json").read_text())
    records = index.get("cases", [])
    ids = [item.get("case_id") for item in records]
    if len(ids) != len(set(ids)):
        errors.append("duplicate case IDs")
    if index.get("case_count") != len(records):
        errors.append("CASE_INDEX case_count mismatch")
    inventory_ids = [item["source_id"] for item in inventory.get("records", [])]
    if ids != inventory_ids:
        errors.append("CASE_INDEX and SOURCE_INVENTORY membership/order mismatch")
    if sha256_json(records) != index.get("case_index_sha256"):
        errors.append("CASE_INDEX hash mismatch")
    if identity.get("inventory_sha256") != inventory.get("inventory_sha256"):
        errors.append("CORPUS_IDENTITY and SOURCE_INVENTORY hash mismatch")
    if summary.get("case_count") != len(records):
        errors.append("GENERATION_SUMMARY case_count mismatch")
    if summary.get("inventory_sha256") != identity.get("inventory_sha256"):
        errors.append("GENERATION_SUMMARY inventory hash mismatch")
    if summary.get("case_index_sha256") != index.get("case_index_sha256"):
        errors.append("GENERATION_SUMMARY case-index hash mismatch")
    case_dirs = sorted(
        path.name for path in (capsule_root / "cases").iterdir() if path.is_dir()
    ) if (capsule_root / "cases").is_dir() else []
    if case_dirs != sorted(ids):
        errors.append("case directory membership mismatch")

    for name in (
        "SOURCE_INVENTORY.json",
        "CASE_INDEX.json",
        "GENERATION_SUMMARY.json",
        "SCHEMA.json",
    ):
        value = json.loads((capsule_root / name).read_text(encoding="utf-8"))
        for key, child in _walk(value):
            if key in _IDENTITY_KEYS:
                errors.append(f"identity duplicated in {name}: {key}")
            if isinstance(child, str) and (
                child.startswith("/") or _IPV4.search(child)
            ):
                errors.append(f"non-portable value in {name}: {child}")

    for item in records:
        for kind in ("manifest", "context"):
            relative = item.get(kind)
            path = capsule_root / str(relative)
            if not path.is_file():
                errors.append(f"missing {kind} for {item.get('case_id')}")
                continue
            if _file_sha256(path) != item.get(f"{kind}_sha256"):
                errors.append(f"{kind} hash mismatch for {item.get('case_id')}")
            value = json.loads(path.read_text(encoding="utf-8"))
            if value.get("case_id") != item.get("case_id"):
                errors.append(f"{kind} case ID mismatch for {item.get('case_id')}")
            for key, child in _walk(value):
                if key in _IDENTITY_KEYS:
                    errors.append(f"identity duplicated in {relative}: {key}")
                if isinstance(child, str) and (
                    child.startswith("/") or _IPV4.search(child)
                ):
                    errors.append(f"non-portable value in {relative}: {child}")

    if source_root is not None:
        source_root = source_root.resolve()
        current_inventory, _ = build_source_census(source_root / CAPSULE_SOURCE_ROOT)
        if current_inventory["inventory_sha256"] != identity.get("inventory_sha256"):
            errors.append("source inventory drift")
        try:
            current_identity = _source_identity(
                source_root, current_inventory["inventory_sha256"]
            )
        except (OSError, subprocess.CalledProcessError, ValueError) as error:
            errors.append(f"source identity unavailable: {error}")
        else:
            if current_identity != identity:
                errors.append("source identity drift")
        suites = parse_writer_suites(source_root)
        by_id = {item["source_id"]: item for item in current_inventory["records"]}
        for item in records:
            case_id = item["case_id"]
            manifest_path = capsule_root / item["manifest"]
            if not manifest_path.is_file() or case_id not in by_id:
                continue
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            record = by_id[case_id]
            suite = suite_for_path(record["relative_path"], suites)
            official = manifest.get("official_uitest", {})
            expected_selector = (
                f"{Path(record['relative_path']).stem}."
                f"{record['class_name']}.{record['method_name']}"
            )
            if official.get("suite") != suite.name:
                errors.append(f"suite drift for {case_id}")
            if official.get("selector") != expected_selector:
                errors.append(f"selector drift for {case_id}")
            source = manifest.get("source", {})
            expected_source = {
                "path": f"{CAPSULE_SOURCE_ROOT}/{record['relative_path']}",
                "module": Path(record["relative_path"]).stem,
                "class_name": record["class_name"],
                "method_name": record["method_name"],
                "start_line": record["source_start_line"],
                "end_line": record["source_end_line"],
                "file_sha256": record["source_sha256"],
                "method_sha256": record["source_method_sha256"],
            }
            if source != expected_source:
                errors.append(f"source metadata drift for {case_id}")
            if source.get("file_sha256") != record["source_sha256"] or source.get(
                "method_sha256"
            ) != record["source_method_sha256"]:
                errors.append(f"source hash drift for {case_id}")
            expected_definitions = [
                {"name": name, "source_path": value}
                if value.startswith("sw/")
                else {"name": name, "value": value}
                for name, value in suite.definitions
            ]
            expected_module = next(
                module_dir
                for module_dir in suite.module_directories
                if record["relative_path"] == module_dir
                or record["relative_path"].startswith(module_dir + "/")
            )
            expected_official = {
                "suite": suite.name,
                "make_target": suite.make_target,
                "makefile": suite.makefile,
                "makefile_sha256": _file_sha256(source_root / suite.makefile),
                "module_directory": expected_module,
                "selector": expected_selector,
                "oneprocess": suite.oneprocess,
                "definitions": expected_definitions,
                "optional_feature": suite.optional_feature,
            }
            if official != expected_official:
                errors.append(f"official UITest metadata drift for {case_id}")
            context = json.loads(
                (capsule_root / item["context"]).read_text(encoding="utf-8")
            )
            if context.get("runtime_context") != {
                "mode": "original_module",
                "source_path": expected_source["path"],
            }:
                errors.append(f"runtime context drift for {case_id}")
            for asset in context.get("seed_assets", []):
                asset_path = source_root / asset["source_path"]
                if not asset_path.is_file() or _file_sha256(asset_path) != asset["sha256"]:
                    errors.append(f"seed asset drift for {case_id}: {asset['source_path']}")

    return {
        "status": "pass" if not errors else "fail",
        "case_count": len(records),
        "errors": errors,
    }
