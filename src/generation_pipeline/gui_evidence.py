from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .adaptive_test_execution import checkpoint_vector
from generation_pipeline.equivalence import build_gui_observation_bundle, observe_artifact, task_observer_name
from generation_pipeline.runtime import bind_task_spec_to_context


def _write_json(path: Path, value: Any) -> None:
    path.write_text(
        json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def finalize_live_gui_evidence(
    *,
    run_directory: Path,
    task_spec: dict[str, Any],
    execution_context: dict[str, Any],
    python_executable: Path,
) -> dict[str, Any]:
    binding = bind_task_spec_to_context(task_spec, execution_context)
    result_path = run_directory / "probe_result.json"
    manifest_path = run_directory / "gui_artifact_manifest.json"
    if not result_path.is_file() or not manifest_path.is_file():
        raise RuntimeError("live GUI evidence lacks result or manifest")
    result = json.loads(result_path.read_text(encoding="utf-8"))
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    cleanup = result.get("cleanup", {})
    if result.get("passed") is not True or cleanup.get("remaining") != []:
        raise RuntimeError("live GUI run or cleanup did not pass")
    if manifest.get("provenance") != "live_gui":
        raise RuntimeError("GUI manifest provenance is not live_gui")
    if manifest.get("test_symbol") != execution_context["source_test"]["test_symbol"]:
        raise RuntimeError("GUI manifest test symbol changed")

    seed = (
        Path(execution_context["seed_assets"][0])
        if execution_context["seed_assets"]
        else None
    )
    verifier = Path(execution_context["verifier"]["path"])
    observations = build_gui_observation_bundle(
        task_spec=task_spec,
        gui_manifest=manifest_path,
        seed_artifact=seed,
        verifier=verifier,
        python_executable=python_executable,
    )
    full_artifact = Path(manifest["full_test_artifact"])
    if not full_artifact.is_file():
        raise RuntimeError("full-test GUI artifact is missing")
    observer_name = task_observer_name(task_spec)
    full_state = observe_artifact(
        full_artifact, verifier, python_executable, observer_name
    )
    checkpoints = checkpoint_vector(task_spec, full_state)
    passed_checkpoints = sum(item["actual"] is True for item in checkpoints)
    summary = {
        "schema_version": 1,
        "passed": passed_checkpoints == len(checkpoints) and bool(checkpoints),
        "provenance": "live_gui",
        "task_id": task_spec["task_id"],
        "test_symbol": manifest["test_symbol"],
        "binding": binding,
        "observer": observer_name,
        "actions": len(observations["actions"]),
        "checkpoints": {
            "total": len(checkpoints),
            "passed": passed_checkpoints,
        },
        "full_test_artifact": str(full_artifact),
        "full_state": full_state,
        "cleanup": cleanup,
    }
    _write_json(run_directory / "normalized_gui_observations.json", observations)
    _write_json(run_directory / "gui_evidence_summary.json", summary)
    if not summary["passed"]:
        raise RuntimeError("live GUI artifact failed structured checkpoints")
    return summary

