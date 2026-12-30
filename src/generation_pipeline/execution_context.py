from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shlex
from typing import Any, Iterable


class ExecutionContextError(ValueError):
    pass


SHELL_CONTROL_TOKENS = {"|", "||", "&&", ";", ">", ">>", "<", "<<"}


def _mapping(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ExecutionContextError(f"{label} must be an object")
    return value


def _list(value: Any, label: str) -> list[Any]:
    if not isinstance(value, list):
        raise ExecutionContextError(f"{label} must be an array")
    return value


def _string(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise ExecutionContextError(f"{label} must be a non-empty string")
    return value


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def parse_observer_argv(record: dict[str, Any], label: str) -> list[str]:
    command = _string(record.get("command"), f"{label}.command")
    if "args" in record:
        args = _list(record["args"], f"{label}.args")
        if not all(isinstance(value, str) for value in args):
            raise ExecutionContextError(f"{label}.args must contain only strings")
        argv = [command, *args]
    else:
        try:
            argv = shlex.split(command, posix=True)
        except ValueError as exc:
            raise ExecutionContextError(
                f"{label}.command is not valid shell-like argument text: {exc}"
            ) from exc
    if not argv:
        raise ExecutionContextError(f"{label}.command produced empty argv")
    if any(token in SHELL_CONTROL_TOKENS for token in argv):
        raise ExecutionContextError(
            f"{label}.command contains forbidden shell control tokens"
        )
    return argv


def discover_task_paths(tasks_root: Path, app: str) -> list[Path]:
    records: list[tuple[str, Path]] = []
    for path in sorted(tasks_root.glob("*/task.json")):
        raw = json.loads(path.read_text(encoding="utf-8"))
        if raw.get("app") != app:
            continue
        task_id = _string(raw.get("id"), f"{path}.id")
        records.append((task_id, path))
    ids = [task_id for task_id, _ in records]
    duplicates = sorted({task_id for task_id in ids if ids.count(task_id) > 1})
    if duplicates:
        raise ExecutionContextError(f"Duplicate task IDs: {duplicates}")
    return [path for _, path in sorted(records)]


def _seed_assets(task_dir: Path, env: dict[str, Any]) -> list[dict[str, Any]]:
    files = _list(env.get("files", []), "env.files")
    assets = []
    for index, value in enumerate(files):
        record = _mapping(value, f"env.files[{index}]")
        filename = _string(record.get("filename"), f"env.files[{index}].filename")
        if Path(filename).name != filename:
            raise ExecutionContextError(
                f"env.files[{index}].filename must be a basename"
            )
        sandbox_path = _string(
            record.get("sandbox_path"), f"env.files[{index}].sandbox_path"
        )
        source = task_dir / "env" / filename
        generator = task_dir / "env" / "create_env.py"
        if source.is_file():
            resolution = "static_file"
            sha256 = _sha256(source)
            generated_by = None
        elif generator.is_file():
            resolution = "generated_by_script"
            sha256 = None
            generated_by = str(generator)
        else:
            raise ExecutionContextError(
                f"Seed has neither a static file nor create_env.py: {source}"
            )
        assets.append(
            {
                "filename": filename,
                "dataset_source": str(source),
                "sandbox_target": sandbox_path,
                "resolution": resolution,
                "resolved": True,
                "exists": source.is_file(),
                "sha256": sha256,
                "generated_by": generated_by,
                "provenance": "dataset_manifest",
            }
        )
    return assets


def _reload_artifacts(env: dict[str, Any]) -> list[dict[str, str]]:
    values = _list(env.get("reload_files", []), "env.reload_files")
    artifacts = []
    for index, value in enumerate(values):
        artifacts.append(
            {
                "sandbox_path": _string(value, f"env.reload_files[{index}]"),
                "provenance": "dataset_manifest",
            }
        )
    return artifacts


def _observations(verification: list[Any]) -> list[dict[str, Any]]:
    if not verification:
        raise ExecutionContextError("verification must contain at least one record")
    observations = []
    for index, value in enumerate(verification):
        label = f"verification[{index}]"
        record = _mapping(value, label)
        argv = parse_observer_argv(record, label)
        has_key = "key" in record
        has_eval = "eval" in record
        if has_key == has_eval:
            raise ExecutionContextError(
                f"{label} must contain exactly one of key or eval"
            )
        if has_key:
            projection = _string(record["key"], f"{label}.key")
            expected = record.get("expected")
            if "expected" not in record:
                raise ExecutionContextError(f"{label}.expected is required with key")
            evaluation = None
        else:
            projection = None
            expected = True
            evaluation = _string(record["eval"], f"{label}.eval")
        observations.append(
            {
                "observation_id": f"checkpoint_{index + 1:03d}",
                "command": record["command"],
                "argv": argv,
                "observer_command": argv[0],
                "projection": projection,
                "evaluation": evaluation,
                "expected": expected,
                "description": _string(
                    record.get("description"), f"{label}.description"
                ),
                "provenance": "dataset_manifest",
            }
        )
    return observations


def extract_execution_context(
    task_path: Path,
    *,
    verifier_root: Path,
) -> dict[str, Any]:
    raw = _mapping(
        json.loads(task_path.read_text(encoding="utf-8")), str(task_path)
    )
    task_id = _string(raw.get("id"), "task.id")
    app = _string(raw.get("app"), "task.app")
    if task_path.parent.name != task_id:
        raise ExecutionContextError(
            f"Task directory {task_path.parent.name!r} does not match id {task_id!r}"
        )
    env = _mapping(raw.get("env"), "task.env")
    verification = _list(raw.get("verification"), "task.verification")
    verifier = verifier_root / app / f"{app}.py"
    if not verifier.is_file():
        raise ExecutionContextError(f"Verifier does not exist: {verifier}")
    observations = _observations(verification)
    manifest = task_path.parent / "env_manifest.json"
    return {
        "schema_version": 1,
        "task_id": task_id,
        "app": app,
        "task_path": str(task_path),
        "seed_assets": _seed_assets(task_path.parent, env),
        "reload_artifacts": _reload_artifacts(env),
        "verifier": {
            "path": str(verifier),
            "provenance": "app_verifier_mapping",
        },
        "observations": observations,
        "observer_commands": sorted(
            {record["observer_command"] for record in observations}
        ),
        "env_manifest": str(manifest) if manifest.is_file() else None,
        "provenance": {
            "kind": "dataset_manifest",
            "task_json": str(task_path),
        },
        "status": "complete",
        "issues": [],
    }


def source_availability(
    *,
    task_id: str,
    task_dir: Path,
    trajectory_roots: Iterable[Path] = (),
) -> dict[str, Any]:
    gui_sources = sorted(
        str(path)
        for path in task_dir.rglob("*.py")
        if path.name != "__init__.py"
        and "env" not in path.relative_to(task_dir).parts
    )
    trajectory_candidates = []
    for root in trajectory_roots:
        candidate = root / task_id / "trajectory.json"
        if candidate.is_file():
            trajectory_candidates.append(str(candidate))
    gui_status = "available" if gui_sources else "missing"
    trajectory_status = "available" if trajectory_candidates else "missing"
    eligible = gui_status == "available" or trajectory_status == "available"
    return {
        "gui_source_status": gui_status,
        "gui_source_candidates": gui_sources,
        "trajectory_status": trajectory_status,
        "trajectory_candidates": trajectory_candidates,
        "migration_status": (
            "eligible" if eligible else "not_evaluated_missing_gui_test"
        ),
        "reason": (
            "A GUI test source or trajectory is available."
            if eligible
            else "Dataset task has no GUI test source or saved GUI trajectory."
        ),
    }


def extract_batch(
    *,
    tasks_root: Path,
    verifier_root: Path,
    app: str,
    trajectory_roots: Iterable[Path] = (),
) -> list[dict[str, Any]]:
    results = []
    for task_path in discover_task_paths(tasks_root, app):
        try:
            context = extract_execution_context(
                task_path, verifier_root=verifier_root
            )
            availability = source_availability(
                task_id=context["task_id"],
                task_dir=task_path.parent,
                trajectory_roots=trajectory_roots,
            )
            results.append({"context": context, "eligibility": availability})
        except (ExecutionContextError, json.JSONDecodeError) as exc:
            raw = json.loads(task_path.read_text(encoding="utf-8"))
            results.append(
                {
                    "context": {
                        "schema_version": 1,
                        "task_id": raw.get("id", task_path.parent.name),
                        "app": raw.get("app"),
                        "task_path": str(task_path),
                        "status": "invalid",
                        "issues": [str(exc)],
                    },
                    "eligibility": {
                        "gui_source_status": "not_checked",
                        "gui_source_candidates": [],
                        "trajectory_status": "not_checked",
                        "trajectory_candidates": [],
                        "migration_status": "not_evaluated_invalid_context",
                        "reason": str(exc),
                    },
                }
            )
    return results
