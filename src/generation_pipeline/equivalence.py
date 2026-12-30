from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
from typing import Any

from generation_pipeline.adaptive_contracts import (
    expected_extension_argv,
    validate_action_observation_bundle,
)
from generation_pipeline.command_extension import CommandValidationAgent
from generation_pipeline.config import PROJECT_ROOT
from generation_pipeline.runtime import default_observer_registry


BASELINE_CLI_MODULE = "cli_anything.libreoffice.libreoffice_cli"


def canonical_table_state(verifier_result: dict[str, Any]) -> dict[str, Any]:
    tables = verifier_result.get("tables")
    if not isinstance(tables, list) or not tables:
        raise AssertionError(f"Verifier returned no table: {verifier_result!r}")
    table = tables[0]
    data = table.get("data")
    if not isinstance(data, list):
        raise AssertionError(f"Verifier returned invalid table data: {table!r}")
    return {
        "rows": int(table.get("rows", len(data))),
        "cols": int(table.get("cols", len(data[0]) if data else 0)),
        "data": [[str(cell) for cell in row] for row in data],
    }


def observe_odt(
    artifact: Path, verifier: Path, python_executable: Path
) -> dict[str, Any]:
    completed = subprocess.run(
        [
            str(python_executable),
            str(verifier),
            "parse-tables",
            str(artifact),
        ],
        cwd=PROJECT_ROOT,
        text=True,
        capture_output=True,
        timeout=60,
        check=False,
    )
    if completed.returncode != 0:
        raise RuntimeError(
            f"ODT observer failed for {artifact}: {completed.stderr}"
        )
    try:
        result = json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(
            f"ODT observer returned invalid JSON: {completed.stdout!r}"
        ) from exc
    return canonical_table_state(result)


def task_observer_name(task_spec: dict[str, Any]) -> str:
    if task_spec.get("schema_version") != 3:
        return "parse_tables"
    observers = {
        checkpoint["oracle"]["observer"]
        for checkpoint in task_spec["checkpoints"]
    }
    if len(observers) != 1:
        raise ValueError(
            "action equivalence currently requires one canonical observer; "
            f"got {sorted(observers)}"
        )
    return next(iter(observers))


def observe_artifact(
    artifact: Path,
    verifier: Path,
    python_executable: Path,
    observer_name: str,
) -> dict[str, Any]:
    return default_observer_registry().require(observer_name).observe(
        artifact, verifier, python_executable
    )


def semantic_fingerprint(state: dict[str, Any]) -> str:
    encoded = json.dumps(
        state, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


def table_state_delta(
    before: dict[str, Any], after: dict[str, Any]
) -> dict[str, Any]:
    before_data = before["data"]
    after_data = after["data"]
    shared_rows = min(len(before_data), len(after_data))
    shared_cols = min(before["cols"], after["cols"])
    changed_cells = []
    for row in range(shared_rows):
        for column in range(shared_cols):
            old = before_data[row][column]
            new = after_data[row][column]
            if old != new:
                changed_cells.append(
                    {
                        "row": row + 1,
                        "column": column + 1,
                        "before": old,
                        "after": new,
                    }
                )
    return {
        "rows_before": before["rows"],
        "rows_after": after["rows"],
        "cols_before": before["cols"],
        "cols_after": after["cols"],
        "changed_cells": changed_cells,
        "added_rows": after_data[len(before_data) :],
        "removed_rows": before_data[len(after_data) :],
    }


def build_action_record(
    *,
    action_id: str,
    provenance: str,
    seed_artifact: Path,
    post_artifact: Path,
    verifier: Path,
    python_executable: Path,
    observer_name: str = "parse_tables",
) -> dict[str, Any]:
    observer = default_observer_registry().require(observer_name)
    before = observer.observe(seed_artifact, verifier, python_executable)
    after = observer.observe(post_artifact, verifier, python_executable)
    return {
        "action_id": action_id,
        "provenance": provenance,
        "success": True,
        "seed_artifact": str(seed_artifact),
        "artifact": str(post_artifact),
        "seed_fingerprint": semantic_fingerprint(before),
        "pre_state": before,
        "post_state": after,
        "observer": observer_name,
        "delta": observer.state_delta(before, after),
    }


def build_gui_observation_bundle(
    *,
    task_spec: dict[str, Any],
    gui_manifest: Path,
    seed_artifact: Path | None,
    verifier: Path,
    python_executable: Path,
) -> dict[str, Any]:
    manifest = json.loads(gui_manifest.read_text(encoding="utf-8"))
    observer_name = task_observer_name(task_spec)
    manifest_records = {
        record["action_id"]: record for record in manifest["actions"]
    }
    records = []
    action_sequences: dict[str, list[str]] = {}
    for action in task_spec["actions"]:
        action_id = action["action_id"]
        manifest_record = manifest_records.get(action_id, {})
        artifact_value = manifest_record.get("artifact")
        artifact = Path(artifact_value) if artifact_value else None
        if artifact is None or not artifact.is_file():
            raise FileNotFoundError(f"GUI artifact missing for {action_id}: {artifact}")
        pre_value = manifest_record.get("pre_artifact")
        pre_artifact = Path(pre_value) if pre_value else seed_artifact
        if pre_artifact is None or not pre_artifact.is_file():
            raise FileNotFoundError(
                f"GUI pre-artifact missing for {action_id}: {pre_artifact}"
            )
        sequence = manifest_record.get("applied_action_ids", [action_id])
        if (
            not isinstance(sequence, list)
            or not all(isinstance(item, str) for item in sequence)
            or not sequence
            or sequence[-1] != action_id
        ):
            raise ValueError(f"Invalid GUI action sequence for {action_id}: {sequence}")
        action_sequences[action_id] = sequence
        records.append(
            build_action_record(
                action_id=action_id,
                provenance="live_gui",
                seed_artifact=pre_artifact,
                post_artifact=artifact,
                verifier=verifier,
                python_executable=python_executable,
                observer_name=observer_name,
            )
        )
    bundle = {
        "schema_version": 1,
        "task_id": task_spec["task_id"],
        "actions": records,
        "action_sequences": action_sequences,
        "full_test_artifact": manifest.get("full_test_artifact"),
    }
    validate_action_observation_bundle(bundle, task_spec, require_live=True)
    return bundle


def extension_action_argv(
    action: dict[str, Any], extension_spec: dict[str, Any] | None = None
) -> list[str]:
    return expected_extension_argv(action, extension_spec)


class CLIActionRunner:
    def __init__(
        self,
        *,
        python_executable: Path,
        harness_root: Path,
        extension: Path,
        verifier: Path,
        timeout_seconds: int,
    ):
        self.python_executable = python_executable
        self.harness_root = harness_root
        self.extension = extension
        self.extension_spec = CommandValidationAgent._extension_spec(extension)
        self.verifier = verifier
        self.timeout_seconds = timeout_seconds

    def environment(self) -> dict[str, str]:
        env = os.environ.copy()
        existing = env.get("PYTHONPATH")
        env["PYTHONPATH"] = os.pathsep.join(
            value
            for value in (str(PROJECT_ROOT), str(self.harness_root), existing)
            if value
        )
        return env

    def _run(self, command: list[str]) -> dict[str, Any]:
        completed = subprocess.run(
            command,
            cwd=PROJECT_ROOT,
            env=self.environment(),
            text=True,
            capture_output=True,
            timeout=self.timeout_seconds,
            check=False,
        )
        if completed.returncode != 0:
            raise RuntimeError(
                f"CLI action failed: {command!r}\n"
                f"stdout={completed.stdout}\nstderr={completed.stderr}"
            )
        return json.loads(completed.stdout)

    def run(
        self,
        *,
        task_spec: dict[str, Any],
        seed_artifact: Path | None,
        output_directory: Path,
        action_sequences: dict[str, list[str]] | None = None,
        capability_decision: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        output_directory.mkdir(parents=True, exist_ok=True)
        records = []
        observer_name = task_observer_name(task_spec)
        actions_by_id = {
            action["action_id"]: action for action in task_spec["actions"]
        }
        decisions_by_id = {
            record["action_id"]: record
            for record in capability_decision.get("actions", [])
        } if capability_decision is not None else {}
        for action in task_spec["actions"]:
            action_id = action["action_id"]
            project = output_directory / f"{action_id}.lo-cli.json"
            pre_artifact = output_directory / f"{action_id}.pre.odt"
            artifact = output_directory / f"{action_id}.odt"
            initialization = (
                [
                    str(self.python_executable), "-m", BASELINE_CLI_MODULE,
                    "--json", "document", "import", str(seed_artifact),
                    "--output", str(project),
                ]
                if seed_artifact is not None
                else [
                    str(self.python_executable), "-m", BASELINE_CLI_MODULE,
                    "--json", "document", "new", "--type", "writer",
                    "--name", task_spec["task_id"], "--output", str(project),
                ]
            )
            self._run(initialization)
            sequence = (
                action_sequences.get(action_id, [action_id])
                if action_sequences is not None
                else [action_id]
            )
            if not sequence or sequence[-1] != action_id:
                raise ValueError(
                    f"CLI action sequence must end with {action_id}: {sequence}"
                )
            for sequence_id in sequence:
                sequence_action = actions_by_id.get(sequence_id)
                if sequence_action is None:
                    raise ValueError(f"Unknown action in sequence: {sequence_id}")
                if sequence_id == action_id:
                    self._run(
                        [
                            str(self.python_executable), "-m", BASELINE_CLI_MODULE,
                            "--json", "--project", str(project), "export", "render",
                            str(pre_artifact), "--preset", "odt", "--overwrite",
                        ]
                    )
                decision = decisions_by_id.get(sequence_id)
                if decision is not None and decision.get("status") == "existing":
                    argv = [
                        str(project) if value == "{project}" else value
                        for value in decision["existing_argv"]
                    ]
                    self._run(
                        [
                            str(self.python_executable), "-m", BASELINE_CLI_MODULE,
                            "--json", *argv,
                        ]
                    )
                else:
                    self._run(
                        [
                            str(self.python_executable), str(self.extension),
                            "--project", str(project),
                            *extension_action_argv(
                                sequence_action, self.extension_spec
                            ),
                        ]
                    )
            self._run(
                [
                    str(self.python_executable),
                    "-m",
                    BASELINE_CLI_MODULE,
                    "--json",
                    "--project",
                    str(project),
                    "export",
                    "render",
                    str(artifact),
                    "--preset",
                    "odt",
                    "--overwrite",
                ]
            )
            records.append(
                build_action_record(
                    action_id=action_id,
                    provenance="live_cli",
                    seed_artifact=pre_artifact,
                    post_artifact=artifact,
                    verifier=self.verifier,
                    python_executable=self.python_executable,
                    observer_name=observer_name,
                )
            )
            records[-1]["execution"] = {
                "target_runner": (
                    "baseline"
                    if decisions_by_id.get(action_id, {}).get("status") == "existing"
                    else "extension"
                ),
                "applied_action_ids": list(sequence),
            }
        bundle = {
            "schema_version": 1,
            "task_id": task_spec["task_id"],
            "actions": records,
        }
        validate_action_observation_bundle(bundle, task_spec, require_live=False)
        return bundle


class ActionEquivalenceGate:
    def run(
        self,
        *,
        task_spec: dict[str, Any],
        gui_bundle: dict[str, Any],
        cli_bundle: dict[str, Any],
    ) -> dict[str, Any]:
        validate_action_observation_bundle(gui_bundle, task_spec, require_live=True)
        validate_action_observation_bundle(cli_bundle, task_spec, require_live=False)
        cli_by_id = {record["action_id"]: record for record in cli_bundle["actions"]}
        cases = []
        for gui in gui_bundle["actions"]:
            cli = cli_by_id[gui["action_id"]]
            checks = {
                "same_seed_fingerprint": gui["seed_fingerprint"]
                == cli["seed_fingerprint"],
                "same_pre_state": gui["pre_state"] == cli["pre_state"],
                "same_post_state": gui["post_state"] == cli["post_state"],
                "same_semantic_delta": gui["delta"] == cli["delta"],
                "live_gui_provenance": gui["provenance"] == "live_gui",
                "live_cli_provenance": cli["provenance"] == "live_cli",
            }
            cases.append(
                {
                    "action_id": gui["action_id"],
                    "checks": checks,
                    "equivalent": all(checks.values()),
                    "gui": gui,
                    "cli": cli,
                }
            )
        equivalent = sum(case["equivalent"] for case in cases)
        return {
            "schema_version": 1,
            "task_id": task_spec["task_id"],
            "cases": cases,
            "metrics": {
                "actions": len(cases),
                "equivalent": equivalent,
                "equivalence_rate": equivalent / len(cases) if cases else None,
            },
            "passed": equivalent == len(cases) and bool(cases),
        }
