from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import time
from typing import Any

from generation_pipeline.contracts import ContractError
from generation_pipeline.runtime import default_observer_registry, load_execution_context


PROVIDER_STARTUP_MARKERS = (
    "failed to initialize in-process app-server client",
    "could not create PATH aliases: Operation not permitted",
)


def classify_task_spec_attempt(
    *, returncode: int, run_dir: Path, stderr: str
) -> tuple[str, str | None, dict[str, Any] | None]:
    summary_path = run_dir / "summary.json"
    binding_failure = run_dir / "02_context_binding_failure.json"
    if returncode == 0 and summary_path.is_file():
        return (
            "passed",
            None,
            json.loads(summary_path.read_text(encoding="utf-8")),
        )
    if any(marker in stderr for marker in PROVIDER_STARTUP_MARKERS):
        return "infrastructure_failed", "provider_infrastructure_failed", None
    if binding_failure.is_file():
        return (
            "failed",
            "context_binding_failed",
            json.loads(binding_failure.read_text(encoding="utf-8")),
        )
    return "failed", "task_spec_invalid", None


def load_fixed_cohort(path: Path, project_root: Path) -> dict[str, Any]:
    cohort = json.loads(path.read_text(encoding="utf-8"))
    required = {
        "schema_version",
        "fixed_at",
        "cohort_role",
        "selection_policy",
        "libreoffice_revision",
        "cli_anything_revision",
        "source_root",
        "cases",
    }
    if not isinstance(cohort, dict) or set(cohort) != required:
        raise ContractError("fixed cohort keys mismatch")
    if cohort["schema_version"] != 1 or cohort["cohort_role"] != "development_set":
        raise ContractError("unsupported fixed cohort")
    cases = cohort["cases"]
    if not isinstance(cases, list) or len(cases) != 5:
        raise ContractError("fixed cohort must contain exactly five cases")
    source_root = project_root / cohort["source_root"]
    seen: set[str] = set()
    for case in cases:
        case_id = case.get("case_id")
        if (
            not isinstance(case_id, str)
            or not re.fullmatch(r"[a-z0-9_]+", case_id)
            or case_id in seen
        ):
            raise ContractError(f"invalid or duplicate case_id: {case_id!r}")
        seen.add(case_id)
        relative = Path(case["path"])
        if relative.is_absolute() or ".." in relative.parts:
            raise ContractError(f"unsafe source path: {relative}")
        source = source_root / relative
        if not source.is_file():
            raise ContractError(f"source test is missing: {source}")
        actual_hash = hashlib.sha256(source.read_bytes()).hexdigest()
        if actual_hash != case["source_sha256"]:
            raise ContractError(f"source hash mismatch: {case_id}")
    return cohort


def build_execution_contexts(
    cohort: dict[str, Any], project_root: Path, output_directory: Path
) -> list[dict[str, Any]]:
    output_directory.mkdir(parents=True, exist_ok=False)
    observers = sorted(
        adapter.observer_name for adapter in default_observer_registry().adapters()
    )
    verifier = "third_party/gui-vs-cli/verifiers/libreoffice_writer/libreoffice_writer.py"
    contexts = []
    for case in cohort["cases"]:
        relative_source = str(Path(cohort["source_root"]) / case["path"])
        context = {
            "schema_version": 1,
            "task_id": case["case_id"],
            "app": "libreoffice_writer",
            "source_test": {
                "path": relative_source,
                "test_symbol": f"{case['class_name']}.{case['method_name']}",
            },
            "seed_assets": [],
            "verifier": {
                "path": verifier,
                "provenance": "gui_vs_cli_verifier",
            },
            "observer_names": observers,
        }
        path = output_directory / f"{case['case_id']}.json"
        path.write_text(
            json.dumps(context, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        validated = load_execution_context(path)
        contexts.append(
            {
                "case_id": case["case_id"],
                "source_path": str((project_root / relative_source).resolve()),
                "test_symbol": context["source_test"]["test_symbol"],
                "context_path": str(path.resolve()),
                "context": context,
                "validated_context": validated,
            }
        )
    return contexts


def run_task_spec_batch(
    *,
    project_root: Path,
    batch_directory: Path,
    contexts: list[dict[str, Any]],
    provider: str,
    model: str | None,
    run_prefix: str,
) -> dict[str, Any]:
    results = []
    generator = (
        project_root
        / "writer_harness/task_spec_generator.py"
    )
    python = Path(sys.executable)
    logs = batch_directory / "task_spec_logs"
    logs.mkdir()
    for index, item in enumerate(contexts, start=1):
        run_id = f"{run_prefix}_{index:02d}"
        print(
            json.dumps(
                {
                    "event": "task_spec_case_started",
                    "index": index,
                    "case_id": item["case_id"],
                    "run_id": run_id,
                }
            ),
            flush=True,
        )
        command = [
            str(python),
            str(generator),
            "--gui-test",
            item["source_path"],
            "--test-symbol",
            item["test_symbol"],
            "--execution-context",
            item["context_path"],
            "--run-id",
            run_id,
            "--provider",
            provider,
        ]
        if model:
            command.extend(["--model", model])
        started = time.monotonic()
        completed = subprocess.run(
            command,
            cwd=project_root,
            capture_output=True,
            text=True,
            check=False,
        )
        duration = time.monotonic() - started
        (logs / f"{index:02d}_stdout.log").write_text(
            completed.stdout, encoding="utf-8"
        )
        (logs / f"{index:02d}_stderr.log").write_text(
            completed.stderr, encoding="utf-8"
        )
        run_dir = project_root / "task_spec_generation_runs" / run_id
        raw_generated_path = run_dir / "01_raw_task_spec.json"
        generated_path = run_dir / "01_generated_task_spec.json"
        status, earliest_step, summary = classify_task_spec_attempt(
            returncode=completed.returncode,
            run_dir=run_dir,
            stderr=completed.stderr,
        )
        results.append(
            {
                "case_id": item["case_id"],
                "run_id": run_id,
                "status": status,
                "earliest_failure_step": earliest_step,
                "returncode": completed.returncode,
                "duration_seconds": duration,
                "raw_llm_response_present": raw_generated_path.is_file(),
                "generated_artifact_present": generated_path.is_file(),
                "context_binding_passed": (
                    summary.get("context_binding_passed")
                    if isinstance(summary, dict)
                    else False
                ),
                "requires_manual_validation": (
                    summary.get("requires_manual_validation")
                    if isinstance(summary, dict)
                    else None
                ),
                "manual_validation_checkpoint_count": (
                    summary.get("manual_validation_checkpoint_count")
                    if isinstance(summary, dict)
                    else None
                ),
                "run_directory": str(run_dir.resolve()),
            }
        )
        print(
            json.dumps(
                {
                    "event": "task_spec_case_finished",
                    "index": index,
                    "case_id": item["case_id"],
                    "status": status,
                    "earliest_failure_step": earliest_step,
                    "duration_seconds": duration,
                }
            ),
            flush=True,
        )
    return {
        "schema_version": 1,
        "phase": "source_to_task_spec",
        "provider": provider,
        "model": model or "",
        "provider_invocations": len(contexts),
        "confirmed_llm_responses": sum(
            item["raw_llm_response_present"] for item in results
        ),
        "manual_edit_count": 0,
        "cases": results,
        "metrics": {
            "attempted": len(results),
            "passed": sum(item["status"] == "passed" for item in results),
            "passed_automatic_only": sum(
                item["status"] == "passed"
                and item["requires_manual_validation"] is False
                for item in results
            ),
            "passed_pending_manual_validation": sum(
                item["status"] == "passed"
                and item["requires_manual_validation"] is True
                for item in results
            ),
            "task_spec_invalid": sum(
                item["earliest_failure_step"] == "task_spec_invalid"
                for item in results
            ),
            "context_binding_failed": sum(
                item["earliest_failure_step"] == "context_binding_failed"
                for item in results
            ),
            "provider_infrastructure_failed": sum(
                item["earliest_failure_step"] == "provider_infrastructure_failed"
                for item in results
            ),
        },
    }


def run_source_gui_batch(
    *,
    project_root: Path,
    batch_directory: Path,
    phase_b_summary: dict[str, Any],
    phase_b_directory: Path,
    runtime_app: Path,
    profile_template: Path,
    run_prefix: str,
    probe_timeout_seconds: int,
    startup_wait_seconds: int = 12,
    external_writer_timeout_seconds: int = 90,
    adapted_writer_creation: bool = True,
) -> dict[str, Any]:
    if probe_timeout_seconds <= 0:
        raise ContractError("probe timeout must be positive")
    if startup_wait_seconds <= 0:
        raise ContractError("startup wait must be positive")
    if external_writer_timeout_seconds <= 0:
        raise ContractError("external Writer timeout must be positive")
    if not (profile_template / "user").is_dir():
        raise ContractError("profile template must contain a user directory")
    launcher = (
        project_root
        / "writer_harness/gui/two_step_probe.py"
    )
    python = Path(sys.executable)
    logs = batch_directory / "gui_logs"
    logs.mkdir()
    results = []
    manual_checklist = []
    for index, case in enumerate(phase_b_summary["cases"], start=1):
        case_id = case["case_id"]
        binding_path = Path(case["run_directory"]) / "02_context_binding.json"
        if binding_path.is_file():
            binding = json.loads(binding_path.read_text(encoding="utf-8"))
            for requirement in binding.get(
                "manual_validation_requirements", []
            ):
                manual_checklist.append(
                    {"case_id": case_id, **requirement}
                )
        else:
            binding = None
        if case["status"] != "passed":
            results.append(
                {
                    "case_id": case_id,
                    "status": "not_evaluated",
                    "earliest_failure_step": case["earliest_failure_step"],
                    "gui_attempted": False,
                    "run_id": None,
                    "run_directory": None,
                    "requires_manual_validation": None,
                }
            )
            continue
        context_path = phase_b_directory / "execution_contexts" / f"{case_id}.json"
        context = load_execution_context(context_path)
        run_id = f"{run_prefix}_{index:02d}"
        command = [
            str(python),
            str(launcher),
            "--run-id",
            run_id,
            "--mode",
            "source",
            "--parent-mode",
            "direct",
            "--lo-app",
            str(runtime_app),
            "--profile-template",
            str(profile_template),
            "--gui-test",
            context["source_test"]["path"],
            "--test-symbol",
            context["source_test"]["test_symbol"],
            "--execution-context",
            str(context_path.resolve()),
            "--probe-timeout-seconds",
            str(probe_timeout_seconds),
            "--startup-wait-seconds",
            str(startup_wait_seconds),
            "--external-writer-timeout-seconds",
            str(external_writer_timeout_seconds),
        ]
        if adapted_writer_creation:
            command.append("--adapted-writer-creation")
        print(
            json.dumps(
                {
                    "event": "source_gui_case_started",
                    "index": index,
                    "case_id": case_id,
                    "run_id": run_id,
                }
            ),
            flush=True,
        )
        started = time.monotonic()
        completed = subprocess.run(
            command,
            cwd=project_root,
            capture_output=True,
            text=True,
            check=False,
        )
        duration = time.monotonic() - started
        (logs / f"{index:02d}_stdout.log").write_text(
            completed.stdout, encoding="utf-8"
        )
        (logs / f"{index:02d}_stderr.log").write_text(
            completed.stderr, encoding="utf-8"
        )
        run_dir = (
            project_root
            / "writer_harness/gui/runs"
            / run_id
        )
        probe_path = run_dir / "probe_result.json"
        probe = (
            json.loads(probe_path.read_text(encoding="utf-8"))
            if probe_path.is_file()
            else None
        )
        passed = (
            completed.returncode == 0
            and isinstance(probe, dict)
            and probe.get("passed") is True
        )
        probe_classification = (
            probe.get("classification") if isinstance(probe, dict) else None
        )
        failure_step = None
        if not passed:
            if probe_classification == "adapted_harness_failure":
                failure_step = "gui_adapted_harness_failed"
            elif probe_classification == "source_test_import_failure":
                failure_step = "gui_source_import_failed"
            else:
                failure_step = "gui_execution_failed"
        results.append(
            {
                "case_id": case_id,
                "status": "passed" if passed else "failed",
                "earliest_failure_step": failure_step,
                "gui_attempted": True,
                "returncode": completed.returncode,
                "duration_seconds": duration,
                "run_id": run_id,
                "run_directory": str(run_dir.resolve()),
                "probe_result_present": probe is not None,
                "probe_classification": probe_classification,
                "adapted_harness": adapted_writer_creation,
                "adaptation_checks": (
                    probe.get("adaptation", {}).get("checks")
                    if isinstance(probe, dict)
                    and isinstance(probe.get("adaptation"), dict)
                    else None
                ),
                "requires_manual_validation": (
                    binding.get("requires_manual_validation")
                    if isinstance(binding, dict)
                    else None
                ),
            }
        )
        print(
            json.dumps(
                {
                    "event": "source_gui_case_finished",
                    "index": index,
                    "case_id": case_id,
                    "status": results[-1]["status"],
                    "duration_seconds": duration,
                }
            ),
            flush=True,
        )
    attempted = sum(item["gui_attempted"] for item in results)
    passed = sum(item["status"] == "passed" for item in results)
    return {
        "schema_version": 1,
        "phase": "live_exact_source_gui",
        "runtime_app": str(runtime_app.resolve()),
        "profile_template": str(profile_template.resolve()),
        "adapted_harness": adapted_writer_creation,
        "source_methods_modified": False,
        "semantic_completion_policy": (
            [
                "OnNew",
                "OnLayoutFinished",
                "writer_edit_available",
                "active_document_available",
            ]
            if adapted_writer_creation
            else []
        ),
        "formal_attempts_per_eligible_case": 1,
        "cases": results,
        "manual_validation_checklist": manual_checklist,
        "metrics": {
            "eligible": sum(case["status"] == "passed" for case in phase_b_summary["cases"]),
            "attempted": attempted,
            "passed": passed,
            "failed": sum(item["status"] == "failed" for item in results),
            "not_evaluated": sum(
                item["status"] == "not_evaluated" for item in results
            ),
            "gui_executability_rate": passed / attempted if attempted else None,
            "pending_manual_checkpoint_count": len(manual_checklist),
        },
    }


def replace_phase_c_gui_evidence(
    base_summary: dict[str, Any], case_id: str, replacement_run: Path
) -> dict[str, Any]:
    probe_path = replacement_run / "probe_result.json"
    attempt_path = replacement_run / "attempt.json"
    if not probe_path.is_file() or not attempt_path.is_file():
        raise ContractError("replacement GUI run lacks probe/attempt evidence")
    probe = json.loads(probe_path.read_text(encoding="utf-8"))
    attempt = json.loads(attempt_path.read_text(encoding="utf-8"))
    if probe.get("passed") is not True or probe.get("mode") != "source":
        raise ContractError("replacement GUI run is not a passed source run")
    if probe.get("source_method_unchanged") is not True:
        raise ContractError("replacement GUI run changed the source method")
    if attempt.get("context_task_id") != case_id:
        raise ContractError("replacement GUI run task binding mismatch")

    merged = deepcopy(base_summary)
    matches = [case for case in merged["cases"] if case["case_id"] == case_id]
    if len(matches) != 1:
        raise ContractError("replacement case must occur exactly once")
    case = matches[0]
    case.update(
        {
            "status": "passed",
            "earliest_failure_step": None,
            "gui_attempted": True,
            "returncode": 0,
            "duration_seconds": probe.get("duration_seconds"),
            "run_id": replacement_run.name,
            "run_directory": str(replacement_run.resolve()),
            "probe_result_present": True,
            "probe_classification": probe.get("classification"),
            "adapted_harness": probe.get("adapted_harness"),
            "adaptation_checks": (
                probe.get("adaptation", {}).get("checks")
                if isinstance(probe.get("adaptation"), dict)
                else None
            ),
        }
    )
    attempted = sum(item.get("gui_attempted") is True for item in merged["cases"])
    passed = sum(item.get("status") == "passed" for item in merged["cases"])
    merged["schema_version"] = 2
    merged["evidence_replacements"] = [
        {
            "case_id": case_id,
            "replacement_run": str(replacement_run.resolve()),
            "policy": "independently_passed_exact_source_run",
        }
    ]
    merged["metrics"].update(
        {
            "attempted": attempted,
            "passed": passed,
            "failed": sum(
                item.get("status") == "failed" for item in merged["cases"]
            ),
            "not_evaluated": sum(
                item.get("status") == "not_evaluated" for item in merged["cases"]
            ),
            "gui_executability_rate": passed / attempted if attempted else None,
        }
    )
    return merged
