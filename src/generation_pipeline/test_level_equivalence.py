from __future__ import annotations

from pathlib import Path
from typing import Any

from generation_pipeline.adaptive_test_execution import (
    checkpoint_vector,
    observe_checkpoint_states,
    source_checkpoint_vector,
)
from generation_pipeline.equivalence import observe_artifact, task_observer_name
from generation_pipeline.apps.libreoffice.app_registry import WRITER_APP, app_registration
from generation_pipeline.runtime import default_mutation_registry


def _bools(vector: list[dict[str, Any]]) -> list[bool]:
    return [item["actual"] for item in vector]


def validate_test_level_app_identity(
    task_spec: dict[str, Any], cli_test_spec: dict[str, Any]
) -> str:
    app_id = task_spec.get("app", WRITER_APP)
    if not isinstance(app_id, str):
        raise RuntimeError("Task Spec app identity must be a string")
    app_registration(app_id)
    if app_id == WRITER_APP:
        if cli_test_spec.get("schema_version") != 1 or "app" in cli_test_spec:
            raise RuntimeError("legacy Writer CLI Test identity changed")
    elif (
        cli_test_spec.get("schema_version") != 2
        or cli_test_spec.get("app") != app_id
    ):
        raise RuntimeError("CLI Test app identity differs from Task Spec")
    return app_id


def _observe_task_state(
    *,
    task_spec: dict[str, Any],
    artifact: Path,
    verifier: Path,
    python_executable: Path,
    observer_name: str,
) -> dict[str, Any]:
    if task_spec.get("schema_version") == 3:
        return observe_checkpoint_states(
            task_spec,
            artifact,
            verifier=verifier,
            python_executable=python_executable,
        )
    return observe_artifact(artifact, verifier, python_executable, observer_name)


def _checkpoint_scoped_state(state: dict[str, Any]) -> dict[str, Any]:
    if isinstance(state.get("__checkpoint_states__"), dict):
        return {"__checkpoint_states__": state["__checkpoint_states__"]}
    channels = state.get("channels")
    if isinstance(channels, list):
        return {
            "__checkpoint_states__": {
                channel["checkpoint_id"]: channel["state"]
                for channel in channels
                if isinstance(channel, dict)
                and isinstance(channel.get("checkpoint_id"), str)
                and isinstance(channel.get("state"), dict)
            }
        }
    return state


def generate_output_state_mutants(
    *, baseline_artifact: Path, output_directory: Path, harness_root: Path
) -> list[dict[str, Any]]:
    return default_mutation_registry().require(
        "parse_tables"
    ).generate_behavior_mutants(
        baseline_artifact=baseline_artifact,
        output_directory=output_directory,
        harness_root=harness_root,
    )


def run_test_level_equivalence(
    *,
    task_spec: dict[str, Any],
    cli_test_spec: dict[str, Any],
    gui_artifact: Path | None,
    cli_artifact: Path,
    verifier: Path,
    python_executable: Path,
    harness_root: Path,
    mutant_directory: Path,
    gui_state: dict[str, Any] | None = None,
) -> dict[str, Any]:
    app_id = validate_test_level_app_identity(task_spec, cli_test_spec)
    expected_ids = [item["checkpoint_id"] for item in cli_test_spec["checkpoints"]]
    source_ids = [item["checkpoint_id"] for item in task_spec["checkpoints"]]
    if expected_ids != source_ids:
        raise RuntimeError("CLI test checkpoint coverage changed before Phase E")

    observer_name = task_observer_name(task_spec)
    if gui_state is None:
        if gui_artifact is None:
            raise RuntimeError("GUI equivalence requires an artifact or post-state")
        gui_state = _observe_task_state(
            task_spec=task_spec,
            artifact=gui_artifact,
            verifier=verifier,
            python_executable=python_executable,
            observer_name=observer_name,
        )
    gui_state = _checkpoint_scoped_state(gui_state)
    cli_state = _checkpoint_scoped_state(
        _observe_task_state(
            task_spec=task_spec,
            artifact=cli_artifact,
            verifier=verifier,
            python_executable=python_executable,
            observer_name=observer_name,
        )
    )
    mutation_adapter = default_mutation_registry().require(observer_name)
    independent_source = mutation_adapter.evaluate_source_oracles(
        task_spec, gui_state
    )
    gui_vector = (
        independent_source
        if independent_source is not None
        else source_checkpoint_vector(task_spec, gui_state)
    )
    cli_vector = checkpoint_vector(task_spec, cli_state)
    baseline_checks = {
        "gui_all_checkpoints_pass": all(_bools(gui_vector)),
        "cli_all_checkpoints_pass": all(_bools(cli_vector)),
        "same_checkpoint_vector": _bools(gui_vector) == _bools(cli_vector),
        "same_final_state": gui_state == cli_state,
    }

    mutants = mutation_adapter.generate_behavior_mutants(
        baseline_artifact=cli_artifact,
        output_directory=mutant_directory,
        harness_root=harness_root,
        task_spec=task_spec,
    )
    source_kill_set = []
    cli_kill_set = []
    for mutant in mutants:
        state = _observe_task_state(
            task_spec=task_spec,
            artifact=Path(mutant["artifact"]),
            verifier=verifier,
            python_executable=python_executable,
            observer_name=observer_name,
        )
        independent_source = mutation_adapter.evaluate_source_oracles(
            task_spec, state
        )
        source_vector = (
            independent_source
            if independent_source is not None
            else source_checkpoint_vector(task_spec, state)
        )
        migrated_vector = checkpoint_vector(task_spec, state)
        source_killed = not all(_bools(source_vector))
        cli_killed = not all(_bools(migrated_vector))
        if source_killed:
            source_kill_set.append(mutant["mutant_id"])
        if cli_killed:
            cli_kill_set.append(mutant["mutant_id"])
        mutant.update(
            {
                "source_gui_oracle": source_vector,
                "migrated_cli_oracle": migrated_vector,
                "source_killed": source_killed,
                "cli_killed": cli_killed,
                "same_checkpoint_vector": _bools(source_vector)
                == _bools(migrated_vector),
            }
        )
    mutation_checks = {
        "source_killed_all": len(source_kill_set) == len(mutants),
        "cli_killed_all": len(cli_kill_set) == len(mutants),
        "same_kill_set": source_kill_set == cli_kill_set,
        "same_vectors_for_all_mutants": all(
            mutant["same_checkpoint_vector"] for mutant in mutants
        ),
    }
    oracle_mutants = mutation_adapter.generate_oracle_mutants(task_spec)
    oracle_checks = {
        "oracle_weakening_rejected_all": all(
            mutant["rejected"] for mutant in oracle_mutants
        )
    }
    passed = (
        all(baseline_checks.values())
        and all(mutation_checks.values())
        and all(oracle_checks.values())
    )
    result = {
        "schema_version": 1,
        "task_id": task_spec["task_id"],
        "mutation_type": "behavior-output plus test-oracle weakening",
        "observer": observer_name,
        "baseline": {
            "gui_artifact": str(gui_artifact) if gui_artifact is not None else None,
            "cli_artifact": str(cli_artifact),
            "gui_state": gui_state,
            "cli_state": cli_state,
            "source_gui_checkpoint_vector": gui_vector,
            "migrated_cli_checkpoint_vector": cli_vector,
            "checks": baseline_checks,
        },
        "mutants": mutants,
        "oracle_mutants": oracle_mutants,
        "mutation": {
            "source_kill_set": source_kill_set,
            "cli_kill_set": cli_kill_set,
            "checks": mutation_checks,
            "metrics": {
                "mutants": len(mutants),
                "source_killed": len(source_kill_set),
                "cli_killed": len(cli_kill_set),
            },
        },
        "oracle_weakening": {
            "mutants": oracle_mutants,
            "checks": oracle_checks,
            "metrics": {
                "mutants": len(oracle_mutants),
                "rejected": sum(
                    mutant["rejected"] for mutant in oracle_mutants
                ),
            },
        },
        "passed": passed,
    }
    if app_id != WRITER_APP:
        result["schema_version"] = 2
        result["app"] = app_id
    return result
