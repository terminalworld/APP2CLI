from __future__ import annotations

import ast
from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path
import shlex
import subprocess
from typing import Any, Iterable

from generation_pipeline.apps.libreoffice.uno_connector import LibreOfficeUNOConnector


SCHEMA_VERSION = 1


@dataclass(frozen=True)
class PriorCapabilityRecord:
    prior_id: str
    app: str
    capability_id: str
    semantic_aliases: tuple[str, ...]
    argument_schema: tuple[dict[str, Any], ...]
    effect_contract: dict[str, Any]
    implementation_ref: str | None
    observer_hints: tuple[str, ...]
    test_refs: tuple[str, ...]
    source_kind: str
    source_revision: str
    source_sha256: str
    confidence_tier: str
    executable: bool
    known_limitations: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def sha256_json(value: Any) -> str:
    encoded = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def git_revision(path: Path) -> str:
    completed = subprocess.run(
        ["git", "-C", str(path), "rev-parse", "HEAD"],
        text=True,
        capture_output=True,
        check=False,
    )
    if completed.returncode != 0:
        raise RuntimeError(
            f"cannot read git revision for {path}: {completed.stderr.strip()}"
        )
    return completed.stdout.strip()


def _literal(node: ast.AST | None) -> Any:
    if node is None:
        return None
    try:
        return ast.literal_eval(node)
    except (ValueError, TypeError):
        if isinstance(node, ast.Name):
            return node.id
        if isinstance(node, ast.Attribute):
            parts: list[str] = []
            current: ast.AST = node
            while isinstance(current, ast.Attribute):
                parts.append(current.attr)
                current = current.value
            if isinstance(current, ast.Name):
                parts.append(current.id)
            return ".".join(reversed(parts))
        if isinstance(node, ast.Call):
            name = _literal(node.func)
            if name == "click.Choice" and node.args:
                return {"kind": "choice", "choices": _literal(node.args[0])}
            return {"kind": str(name)}
    return None


def _keyword(call: ast.Call, name: str, default: Any = None) -> Any:
    for item in call.keywords:
        if item.arg == name:
            return _literal(item.value)
    return default


def _click_command(node: ast.FunctionDef) -> tuple[str, str] | None:
    for decorator in node.decorator_list:
        if not isinstance(decorator, ast.Call):
            continue
        function = decorator.func
        if (
            isinstance(function, ast.Attribute)
            and function.attr == "command"
            and isinstance(function.value, ast.Name)
        ):
            group = function.value.id
            command = (
                str(_literal(decorator.args[0]))
                if decorator.args
                else node.name.replace("_", "-")
            )
            return group, command
    return None


def _click_parameters(node: ast.FunctionDef) -> tuple[dict[str, Any], ...]:
    parameters: list[dict[str, Any]] = []
    for decorator in node.decorator_list:
        if not isinstance(decorator, ast.Call):
            continue
        function = decorator.func
        if not (
            isinstance(function, ast.Attribute)
            and isinstance(function.value, ast.Name)
            and function.value.id == "click"
            and function.attr in {"option", "argument"}
        ):
            continue
        values = [
            value
            for value in (_literal(argument) for argument in decorator.args)
            if isinstance(value, str)
        ]
        if function.attr == "argument":
            if not values:
                continue
            name = values[0]
            flags: list[str] = []
            required = bool(_keyword(decorator, "required", True))
        else:
            flags = [value for value in values if value.startswith("-")]
            explicit_names = [value for value in values if not value.startswith("-")]
            if explicit_names:
                name = explicit_names[-1]
            else:
                long_flags = [value for value in flags if value.startswith("--")]
                selected = long_flags[0] if long_flags else flags[0]
                name = selected.lstrip("-").replace("-", "_")
            required = bool(_keyword(decorator, "required", False))
        parameters.append(
            {
                "name": name,
                "kind": function.attr,
                "flags": flags,
                "required": required,
                "default": _keyword(decorator, "default"),
                "type": _keyword(decorator, "type"),
                "multiple": bool(_keyword(decorator, "multiple", False)),
                "is_flag": bool(_keyword(decorator, "is_flag", False)),
            }
        )
    return tuple(parameters)


_WRITER_EFFECTS: dict[str, dict[str, Any]] = {
    "add-paragraph": {
        "semantic_operation": "writer.paragraph.append",
        "aliases": ["insert paragraph", "append paragraph", "add text"],
        "target_projections": [
            "paragraph.count",
            "paragraph.text",
            "paragraph.style",
        ],
        "allowed_side_effects": ["document.content.append"],
    },
    "add-heading": {
        "semantic_operation": "writer.heading.append",
        "aliases": ["insert heading", "add heading"],
        "target_projections": [
            "paragraph.count",
            "paragraph.text",
            "paragraph.style_name",
            "heading.level",
        ],
        "allowed_side_effects": ["document.content.append"],
    },
    "add-list": {
        "semantic_operation": "writer.list.append",
        "aliases": ["insert list", "add bullet list", "add numbered list"],
        "target_projections": ["list.count", "list.items", "list.style"],
        "allowed_side_effects": ["document.content.append"],
    },
    "add-table": {
        "semantic_operation": "writer.table.insert",
        "aliases": ["create table", "insert table", "add table"],
        "target_projections": [
            "table.count",
            "table.rows",
            "table.columns",
            "table.cell.text",
        ],
        "allowed_side_effects": ["document.content.append"],
    },
    "set-table-cell": {
        "semantic_operation": "writer.table.set_cell",
        "aliases": ["edit table cell", "set table cell", "replace cell text"],
        "target_projections": ["table.cell.text"],
        "allowed_side_effects": ["table.selected_cell.text"],
    },
    "add-image": {
        "semantic_operation": "writer.image.insert",
        "aliases": ["insert image", "add picture"],
        "target_projections": ["image.count", "image.name", "image.size"],
        "allowed_side_effects": ["document.content.append"],
    },
    "add-bookmark": {
        "semantic_operation": "writer.bookmark.insert",
        "aliases": ["insert bookmark", "add bookmark"],
        "target_projections": ["bookmark.names", "bookmark.text"],
        "allowed_side_effects": ["document.content.append"],
    },
    "set-header": {
        "semantic_operation": "writer.header.set_text",
        "aliases": ["set header", "edit header text"],
        "target_projections": ["page_style.header.text"],
        "allowed_side_effects": ["page_style.header.enabled"],
    },
    "set-footer": {
        "semantic_operation": "writer.footer.set_text",
        "aliases": ["set footer", "edit footer text"],
        "target_projections": ["page_style.footer.text"],
        "allowed_side_effects": ["page_style.footer.enabled"],
    },
    "import-document": {
        "semantic_operation": "writer.document.import",
        "aliases": ["import document", "open document"],
        "target_projections": ["document.content", "document.metadata"],
        "allowed_side_effects": ["document.replace"],
    },
    "add-page-break": {
        "semantic_operation": "writer.page_break.insert",
        "aliases": ["insert page break", "add page break"],
        "target_projections": ["page.count", "page_break.count"],
        "allowed_side_effects": ["document.content.append"],
    },
    "remove": {
        "semantic_operation": "writer.content.remove",
        "aliases": ["remove content", "delete content"],
        "target_projections": ["document.content", "paragraph.count", "table.count"],
        "allowed_side_effects": ["document.content.remove"],
    },
    "set-text": {
        "semantic_operation": "writer.content.set_text",
        "aliases": ["set text", "replace text"],
        "target_projections": ["paragraph.text", "heading.text", "content.text"],
        "allowed_side_effects": ["selected_content.text"],
    },
}


def _effect_contract(group: str, command: str, source_kind: str) -> dict[str, Any]:
    policy = _WRITER_EFFECTS.get(command, {})
    return {
        "semantic_operation": policy.get(
            "semantic_operation", f"{group}.{command.replace('-', '_')}"
        ),
        "preconditions": ["document_type_matches_command_group"],
        "target_projections": list(policy.get("target_projections", [])),
        "allowed_side_effects": list(policy.get("allowed_side_effects", [])),
        "forbidden_side_effects": ["modify_unselected_existing_content"],
        "atomicity": (
            "single_semantic_operation"
            if command in _WRITER_EFFECTS
            else "unknown"
        ),
        "execution_scope": (
            "artifact_model_with_libreoffice_export"
            if source_kind in {"cli_anything_upstream", "gui_vs_cli_patched"}
            else "same_application"
        ),
    }


def _test_references(harness_root: Path, command: str) -> tuple[str, ...]:
    references: list[str] = []
    tests_root = harness_root / "cli_anything" / "libreoffice" / "tests"
    if not tests_root.is_dir():
        return ()
    spellings = {
        command,
        command.replace("-", "_"),
        f"writer {command}",
    }
    for path in sorted(tests_root.glob("test_*.py")):
        source = path.read_text(encoding="utf-8")
        if any(spelling in source for spelling in spellings):
            references.append(str(path))
    return tuple(references)


def index_click_harness(
    *,
    repository_root: Path,
    harness_root: Path,
    source_kind: str,
    confidence_tier: str,
) -> list[PriorCapabilityRecord]:
    cli_path = (
        harness_root
        / "cli_anything"
        / "libreoffice"
        / "libreoffice_cli.py"
    )
    tree = ast.parse(cli_path.read_text(encoding="utf-8"))
    revision = git_revision(repository_root)
    source_hash = sha256_file(cli_path)
    records: list[PriorCapabilityRecord] = []
    for node in tree.body:
        if not isinstance(node, ast.FunctionDef):
            continue
        command = _click_command(node)
        if command is None:
            continue
        group, name = command
        if group != "writer":
            continue
        effect = _effect_contract(group, name, source_kind)
        aliases = [name.replace("-", " ")]
        aliases.extend(_WRITER_EFFECTS.get(name, {}).get("aliases", []))
        records.append(
            PriorCapabilityRecord(
                prior_id=f"{source_kind}:{group}.{name}",
                app="libreoffice_writer",
                capability_id=str(effect["semantic_operation"]),
                semantic_aliases=tuple(dict.fromkeys(aliases)),
                argument_schema=_click_parameters(node),
                effect_contract=effect,
                implementation_ref=str(cli_path),
                observer_hints=tuple(effect["target_projections"]),
                test_refs=_test_references(harness_root, name),
                source_kind=source_kind,
                source_revision=revision,
                source_sha256=source_hash,
                confidence_tier=confidence_tier,
                executable=True,
                known_limitations=(
                    "Candidate is not GUI/CLI equivalence evidence.",
                    "Semantic mutation occurs in the harness document model; "
                    "real LibreOffice qualification is still required.",
                ),
            )
        )
    return records


_CERTIFICATE_REFS: dict[str, tuple[str, ...]] = {}


def index_project_capabilities(project_root: Path) -> list[PriorCapabilityRecord]:
    source_path = (
        Path(__file__).resolve().parent
        / "apps"
        / "libreoffice"
        / "uno_connector.py"
    )
    source_hash = sha256_file(source_path)
    revision = git_revision(project_root)
    records: list[PriorCapabilityRecord] = []
    for capability, value in sorted(
        LibreOfficeUNOConnector.capability_catalog.items()
    ):
        projections = sorted(value.get("semantic_projection_map", {}))
        arguments = tuple(
            {
                "name": name,
                "kind": "argument",
                "flags": [],
                "required": name in value.get("arguments", []),
                "default": value.get("argument_defaults", {}).get(name),
                "type": None,
                "multiple": False,
                "is_flag": False,
            }
            for name in (
                list(value.get("arguments", []))
                + [
                    name
                    for name in value.get("argument_defaults", {})
                    if name not in value.get("arguments", [])
                ]
            )
        )
        certificate_refs = tuple(
            str(project_root / path)
            for path in _CERTIFICATE_REFS.get(capability, ())
            if (project_root / path).is_file()
        )
        records.append(
            PriorCapabilityRecord(
                prior_id=f"project_verified:{capability}",
                app="libreoffice_writer",
                capability_id=capability,
                semantic_aliases=(
                    capability.replace(".", " ").replace("_", " "),
                    str(value.get("command") or capability),
                ),
                argument_schema=arguments,
                effect_contract={
                    "semantic_operation": capability,
                    "preconditions": ["writer_document_is_open"],
                    "target_projections": projections,
                    "allowed_side_effects": [],
                    "forbidden_side_effects": [
                        "modify_unselected_existing_content"
                    ],
                    "atomicity": "single_semantic_operation",
                    "execution_scope": "same_application",
                },
                implementation_ref=str(source_path),
                observer_hints=tuple(projections),
                test_refs=(
                    str(
                        project_root
                        / "pipeline_tests"
                        / "test_same_app_connector.py"
                    ),
                    *certificate_refs,
                ),
                source_kind="project_verified",
                source_revision=revision,
                source_sha256=source_hash,
                confidence_tier="T1",
                executable=True,
                known_limitations=(
                    "T1 certificate reuse is allowed only when every referenced "
                    "implementation and observer hash remains unchanged.",
                ),
            )
        )
    return records


def _writer_task_files(tasks_root: Path) -> Iterable[Path]:
    yield from sorted(tasks_root.glob("libreoffice_writer_*/task.json"))


def index_gui_vs_cli_verifier_hints(
    *,
    repository_root: Path,
    tasks_root: Path,
) -> list[PriorCapabilityRecord]:
    revision = git_revision(repository_root)
    families: dict[str, dict[str, Any]] = {}
    for task_path in _writer_task_files(tasks_root):
        task = json.loads(task_path.read_text(encoding="utf-8"))
        for verification in task.get("verification", []):
            command = verification.get("command")
            if not isinstance(command, str) or not command:
                continue
            try:
                family = shlex.split(command)[0]
            except ValueError:
                family = command.split(maxsplit=1)[0]
            bucket = families.setdefault(
                family,
                {"tasks": set(), "descriptions": set(), "files": set()},
            )
            bucket["tasks"].add(str(task.get("id")))
            description = verification.get("description")
            if isinstance(description, str):
                bucket["descriptions"].add(description)
            bucket["files"].add(str(task_path))
    records: list[PriorCapabilityRecord] = []
    for family, bucket in sorted(families.items()):
        source_files = sorted(bucket["files"])
        source_hash = sha256_json(
            [(path, sha256_file(Path(path))) for path in source_files]
        )
        records.append(
            PriorCapabilityRecord(
                prior_id=f"gui_vs_cli_verifier:{family}",
                app="libreoffice_writer",
                capability_id=f"observer.{family.replace('-', '_')}",
                semantic_aliases=tuple(
                    dict.fromkeys(
                        [family.replace("-", " ")]
                        + sorted(bucket["descriptions"])[:20]
                    )
                ),
                argument_schema=(),
                effect_contract={
                    "semantic_operation": None,
                    "preconditions": [],
                    "target_projections": [family],
                    "allowed_side_effects": [],
                    "forbidden_side_effects": [],
                    "atomicity": "observation_hint_only",
                    "execution_scope": "non_executable_hint",
                },
                implementation_ref=None,
                observer_hints=(family,),
                test_refs=tuple(source_files),
                source_kind="gui_vs_cli_verifier_hint",
                source_revision=revision,
                source_sha256=source_hash,
                confidence_tier="T4",
                executable=False,
                known_limitations=(
                    "Natural-language benchmark task/verifier metadata is not "
                    "an executable GUI regression test or CLI command.",
                    f"Observed in {len(bucket['tasks'])} Writer benchmark task(s).",
                ),
            )
        )
    return records


def build_libreoffice_writer_prior_index(project_root: Path) -> dict[str, Any]:
    upstream_repo = project_root / "third_party" / "CLI-Anything"
    upstream_harness = upstream_repo / "libreoffice" / "agent-harness"
    gui_vs_cli_repo = project_root / "third_party" / "gui-vs-cli"
    patched_harness = (
        gui_vs_cli_repo / "CLI-Anything" / "libreoffice" / "agent-harness"
    )
    tasks_root = gui_vs_cli_repo / "task_generator" / "tasks"
    records = index_project_capabilities(project_root)
    records.extend(
        index_click_harness(
            repository_root=upstream_repo,
            harness_root=upstream_harness,
            source_kind="cli_anything_upstream",
            confidence_tier="T2",
        )
    )
    records.extend(
        index_click_harness(
            repository_root=gui_vs_cli_repo,
            harness_root=patched_harness,
            source_kind="gui_vs_cli_patched",
            confidence_tier="T3",
        )
    )
    records.extend(
        index_gui_vs_cli_verifier_hints(
            repository_root=gui_vs_cli_repo,
            tasks_root=tasks_root,
        )
    )
    payload = {
        "schema_version": SCHEMA_VERSION,
        "app": "libreoffice_writer",
        "records": [
            record.to_dict()
            for record in sorted(records, key=lambda item: item.prior_id)
        ],
    }
    payload["index_sha256"] = sha256_json(payload)
    payload["metrics"] = {
        "records": len(records),
        "executable": sum(record.executable for record in records),
        "by_tier": {
            tier: sum(record.confidence_tier == tier for record in records)
            for tier in ("T1", "T2", "T3", "T4")
        },
    }
    return payload


__all__ = [
    "PriorCapabilityRecord",
    "build_libreoffice_writer_prior_index",
    "git_revision",
    "index_click_harness",
    "index_gui_vs_cli_verifier_hints",
    "index_project_capabilities",
    "sha256_file",
    "sha256_json",
]
