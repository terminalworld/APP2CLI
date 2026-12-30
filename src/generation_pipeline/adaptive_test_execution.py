from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from typing import Any

from generation_pipeline.equivalence import (
    BASELINE_CLI_MODULE,
    observe_artifact,
    task_observer_name,
)
from generation_pipeline.gui_observer_contract import normalize_gui_observer_channel
from generation_pipeline.intent_observation import artifact_channel_supported, observe_artifact_channel
from generation_pipeline.task_spec import parse_named_values, parse_typed_value
from generation_pipeline.runtime import PipelineRuntimeError, default_observer_registry


def _environment(project_root: Path, harness_root: Path) -> dict[str, str]:
    env = os.environ.copy()
    existing = env.get("PYTHONPATH")
    env["PYTHONPATH"] = os.pathsep.join(
        value
        for value in (str(project_root), str(harness_root), existing)
        if value
    )
    return env


def _run_json(
    command: list[str],
    *,
    project_root: Path,
    harness_root: Path,
    timeout_seconds: int,
) -> dict[str, Any]:
    completed = subprocess.run(
        command,
        cwd=project_root,
        env=_environment(project_root, harness_root),
        text=True,
        capture_output=True,
        timeout=timeout_seconds,
        check=False,
    )
    record = {
        "argv": command,
        "returncode": completed.returncode,
        "stdout": completed.stdout,
        "stderr": completed.stderr,
    }
    if completed.returncode != 0:
        raise RuntimeError(
            f"CLI test command failed: {command!r}\n"
            f"stdout={completed.stdout}\nstderr={completed.stderr}"
        )
    try:
        record["json"] = json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(
            f"CLI test command returned invalid JSON: {completed.stdout!r}"
        ) from exc
    return record


def evaluate_source_checkpoint(
    expression: str, state: dict[str, Any]
) -> bool:
    globals_scope = {
        "__builtins__": {},
        "any": any,
        "len": len,
        "tables": [state],
    }
    try:
        return bool(eval(expression, globals_scope, {}))
    except Exception as exc:
        raise RuntimeError(
            f"Trusted source checkpoint could not be evaluated: {expression!r}"
        ) from exc


def checkpoint_vector(
    task_spec: dict[str, Any], state: dict[str, Any]
) -> list[dict[str, Any]]:
    if task_spec.get("schema_version") == 3:
        records = []
        checkpoint_states = state.get("__checkpoint_states__")
        for checkpoint in task_spec["checkpoints"]:
            checkpoint_id = checkpoint["checkpoint_id"]
            observed_state = (
                checkpoint_states.get(checkpoint_id)
                if isinstance(checkpoint_states, dict)
                else None
            )
            actual = (
                evaluate_observed_checkpoint(
                    checkpoint["oracle"], observed_state
                )
                if isinstance(observed_state, dict)
                else evaluate_checkpoint(checkpoint["oracle"], state)
            )
            records.append(
                {
                    "checkpoint_id": checkpoint_id,
                    "description": checkpoint["description"],
                    "expected": True,
                    "actual": actual,
                }
            )
        return records
    return [
        {
            "checkpoint_id": checkpoint["checkpoint_id"],
            "description": checkpoint["description"],
            "expected": True,
            "actual": evaluate_structured_checkpoint(checkpoint["oracle"], state),
        }
        for checkpoint in task_spec["checkpoints"]
    ]


def evaluate_structured_checkpoint(
    oracle: dict[str, Any], state: dict[str, Any]
) -> bool:
    if oracle.get("kind") != "table_cells_equal" or oracle.get("table") != 1:
        raise RuntimeError(f"Unsupported structured checkpoint: {oracle!r}")
    data = state.get("data", [])
    for cell in oracle["cells"]:
        row = cell["row"] - 1
        column = cell["column"] - 1
        if row >= len(data) or column >= len(data[row]):
            return False
        if str(data[row][column]) != cell["value"]:
            return False
    return True


def evaluate_checkpoint(
    oracle: dict[str, Any], state: dict[str, Any]
) -> bool:
    observer = default_observer_registry().require(oracle["observer"])
    arguments = parse_named_values(oracle["arguments"])
    actual = observer.project(state, arguments, oracle["projection"])
    expected = parse_typed_value(oracle["expected"])
    return observer.compare(actual, oracle["comparison"], expected)


def _compare_observed_value(actual: Any, comparison: str, expected: Any) -> bool:
    if comparison == "equals":
        return actual == expected
    if comparison == "not_equals":
        return actual != expected
    if comparison == "contains":
        return expected in actual
    if comparison == "not_contains":
        return expected not in actual
    if comparison == "exists":
        present = actual if isinstance(actual, bool) else actual is not None
        return present is bool(expected)
    if comparison == "not_exists":
        present = actual if isinstance(actual, bool) else actual is not None
        return present is not bool(expected)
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
    raise RuntimeError(f"Unsupported V3 comparison: {comparison!r}")


def evaluate_observed_checkpoint(
    oracle: dict[str, Any], observed_state: dict[str, Any]
) -> bool:
    projection = oracle["projection"]
    canonical = normalize_gui_observer_channel(
        {
            "observer": oracle["observer"],
            "projection": projection,
            "arguments": oracle.get("arguments", []),
        }
    )
    canonical_projection = canonical["projection"]
    if projection not in observed_state and canonical_projection in observed_state:
        projection = canonical_projection
    if projection not in observed_state:
        raise RuntimeError(
            f"Observed checkpoint omitted projection {projection!r}: "
            f"{observed_state!r}"
        )
    return _compare_observed_value(
        observed_state[projection],
        oracle["comparison"],
        parse_typed_value(oracle["expected"]),
    )


def observe_checkpoint_states(
    task_spec: dict[str, Any],
    artifact: Path,
    *,
    verifier: Path | None = None,
    python_executable: Path | None = None,
) -> dict[str, Any]:
    states = {}
    for checkpoint in task_spec["checkpoints"]:
        oracle = checkpoint["oracle"]
        channel = normalize_gui_observer_channel(
            {
                "checkpoint_id": checkpoint["checkpoint_id"],
                "observer": oracle["observer"],
                "projection": oracle["projection"],
                "arguments": oracle.get("arguments", []),
            }
        )
        if artifact_channel_supported(channel):
            observed = observe_artifact_channel(artifact, channel)
            if channel["projection"] not in observed:
                if verifier is None or python_executable is None:
                    raise RuntimeError(
                        "structured checkpoint projection requires verifier and Python"
                    )
                try:
                    adapter = default_observer_registry().require(
                        channel["observer"]
                    )
                except PipelineRuntimeError as error:
                    raise RuntimeError(
                        "artifact observer omitted checkpoint projection: "
                        f"{channel['observer']}.{channel['projection']}"
                    ) from error
                full_state = adapter.observe(
                    artifact, verifier, python_executable
                )
                observed = {
                    channel["projection"]: adapter.project(
                        full_state,
                        parse_named_values(channel["arguments"]),
                        channel["projection"],
                    )
                }
        else:
            if verifier is None or python_executable is None:
                raise RuntimeError(
                    "legacy checkpoint observer requires verifier and Python"
                )
            adapter = default_observer_registry().require(channel["observer"])
            full_state = adapter.observe(artifact, verifier, python_executable)
            observed = {
                channel["projection"]: adapter.project(
                    full_state,
                    parse_named_values(channel["arguments"]),
                    channel["projection"],
                )
            }
        states[checkpoint["checkpoint_id"]] = observed
    result: dict[str, Any] = {"__checkpoint_states__": states}
    observers = {
        normalize_gui_observer_channel(
            {
                "observer": checkpoint["oracle"]["observer"],
                "projection": checkpoint["oracle"]["projection"],
                "arguments": checkpoint["oracle"].get("arguments", []),
            }
        )["observer"]
        for checkpoint in task_spec["checkpoints"]
    }
    if len(observers) == 1 and verifier is not None and python_executable is not None:
        try:
            adapter = default_observer_registry().require(next(iter(observers)))
        except PipelineRuntimeError:
            pass
        else:
            result.update(adapter.observe(artifact, verifier, python_executable))
    return result


def source_checkpoint_vector(
    task_spec: dict[str, Any], state: dict[str, Any]
) -> list[dict[str, Any]]:
    if task_spec.get("schema_version") == 3:
        return checkpoint_vector(task_spec, state)
    return [
        {
            "checkpoint_id": checkpoint["checkpoint_id"],
            "description": checkpoint["description"],
            "expected": True,
            "actual": evaluate_source_checkpoint(checkpoint["expression"], state),
        }
        for checkpoint in task_spec["checkpoints"]
    ]


def execute_adaptive_cli_test(
    *,
    project_root: Path,
    python_executable: Path,
    harness_root: Path,
    extension: Path,
    seed_artifact: Path | None,
    verifier: Path,
    task_spec: dict[str, Any],
    cli_test_spec: dict[str, Any],
    output_directory: Path,
    timeout_seconds: int,
) -> dict[str, Any]:
    if output_directory.exists():
        shutil.rmtree(output_directory)
    output_directory.mkdir(parents=True, exist_ok=False)
    project = output_directory / "migrated-test.lo-cli.json"
    artifact = output_directory / "migrated-test.odt"
    commands = []
    initialization = (
        [
            str(python_executable), "-m", BASELINE_CLI_MODULE, "--json",
            "document", "import", str(seed_artifact), "--output", str(project),
        ]
        if seed_artifact is not None
        else [
            str(python_executable), "-m", BASELINE_CLI_MODULE, "--json",
            "document", "new", "--type", "writer", "--name",
            task_spec["task_id"], "--output", str(project),
        ]
    )
    commands.append(
        _run_json(
            initialization,
            project_root=project_root,
            harness_root=harness_root,
            timeout_seconds=timeout_seconds,
        )
    )
    for action in cli_test_spec["actions"]:
        if cli_test_spec.get("schema_version") in {2, 3}:
            argv = [
                str(project) if value == "{project}" else value
                for value in action["argv"]
            ]
            if action["runner"] == "baseline_cli":
                command = [
                    str(python_executable), "-m", BASELINE_CLI_MODULE,
                    "--json", *argv,
                ]
            elif action["runner"] == "generated_extension":
                command = [
                    str(python_executable), str(extension),
                    "--project", str(project), *argv,
                ]
            elif action["runner"] == "generated_implementation":
                command = [
                    str(python_executable), str(extension),
                    "--project", str(project), *argv,
                ]
            else:
                raise RuntimeError(f"Unsupported CLI test runner: {action['runner']}")
        else:
            command = [
                str(python_executable), str(extension), "--project", str(project),
                *action["extension_argv"],
            ]
        record = _run_json(
            command,
            project_root=project_root,
            harness_root=harness_root,
            timeout_seconds=timeout_seconds,
        )
        record["action_id"] = action["action_id"]
        commands.append(record)
    commands.append(
        _run_json(
            [
                str(python_executable),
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
            ],
            project_root=project_root,
            harness_root=harness_root,
            timeout_seconds=timeout_seconds,
        )
    )
    observer_name = task_observer_name(task_spec)
    final_state = (
        observe_checkpoint_states(
            task_spec,
            artifact,
            verifier=verifier,
            python_executable=python_executable,
        )
        if task_spec.get("schema_version") == 3
        else observe_artifact(artifact, verifier, python_executable, observer_name)
    )
    checkpoints = checkpoint_vector(task_spec, final_state)
    passed_count = sum(item["actual"] is item["expected"] for item in checkpoints)
    return {
        "schema_version": 1,
        "task_id": task_spec["task_id"],
        "provenance": "live_cli",
        "seed_artifact": str(seed_artifact) if seed_artifact is not None else None,
        "observer": observer_name,
        "project": str(project),
        "artifact": str(artifact),
        "commands": commands,
        "final_state": final_state,
        "checkpoints": checkpoints,
        "metrics": {
            "checkpoints": len(checkpoints),
            "passed": passed_count,
            "failed": len(checkpoints) - passed_count,
        },
        "passed": passed_count == len(checkpoints) and bool(checkpoints),
    }


class AdaptiveCLITestRenderer:

    @staticmethod
    def _test_name(checkpoint_id: str) -> str:
        safe = re.sub(r"[^a-zA-Z0-9_]", "_", checkpoint_id)
        if not safe or safe[0].isdigit():
            safe = "checkpoint_" + safe
        return safe.lower()

    def render(
        self,
        *,
        project_root: Path,
        python_executable: Path,
        harness_root: Path,
        extension: Path,
        seed_artifact: Path | None,
        verifier: Path,
        task_spec: dict[str, Any],
        cli_test_spec: dict[str, Any],
        output_directory: Path,
        result_path: Path,
        timeout_seconds: int,
    ) -> str:
        inputs = {
            "project_root": str(project_root),
            "python_executable": str(python_executable),
            "harness_root": str(harness_root),
            "extension": str(extension),
            "seed_artifact": str(seed_artifact) if seed_artifact is not None else None,
            "verifier": str(verifier),
            "task_spec": task_spec,
            "cli_test_spec": cli_test_spec,
            "output_directory": str(output_directory),
            "result_path": str(result_path),
            "timeout_seconds": timeout_seconds,
        }
        encoded = json.dumps(inputs, sort_keys=True)
        tests = []
        for checkpoint in cli_test_spec["checkpoints"]:
            checkpoint_id = checkpoint["checkpoint_id"]
            tests.append(
                f'''\n\ndef test_{self._test_name(checkpoint_id)}(execution_result):
    checkpoint = CHECKPOINTS[{checkpoint_id!r}]
    assert checkpoint["actual"] is True
'''
            )
        return f'''"""Deterministically rendered CLI test; no LLM code is executed."""

import json
from pathlib import Path

import pytest

from generation_pipeline.adaptive_test_execution import execute_adaptive_cli_test


INPUTS = json.loads({encoded!r})
CHECKPOINTS = {{}}


@pytest.fixture(scope="module")
def execution_result():
    result = execute_adaptive_cli_test(
        project_root=Path(INPUTS["project_root"]),
        python_executable=Path(INPUTS["python_executable"]),
        harness_root=Path(INPUTS["harness_root"]),
        extension=Path(INPUTS["extension"]),
        seed_artifact=(
            Path(INPUTS["seed_artifact"])
            if INPUTS["seed_artifact"] is not None
            else None
        ),
        verifier=Path(INPUTS["verifier"]),
        task_spec=INPUTS["task_spec"],
        cli_test_spec=INPUTS["cli_test_spec"],
        output_directory=Path(INPUTS["output_directory"]),
        timeout_seconds=INPUTS["timeout_seconds"],
    )
    Path(INPUTS["result_path"]).write_text(
        json.dumps(result, indent=2, sort_keys=True) + "\\n",
        encoding="utf-8",
    )
    CHECKPOINTS.update(
        {{item["checkpoint_id"]: item for item in result["checkpoints"]}}
    )
    return result
{''.join(tests)}'''

    def write(self, path: Path, **kwargs: Any) -> Path:
        path.write_text(self.render(**kwargs), encoding="utf-8")
        return path
