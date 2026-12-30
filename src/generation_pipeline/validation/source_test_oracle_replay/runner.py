from __future__ import annotations

from collections import Counter
import json
import os
from pathlib import Path
import re
import subprocess
from typing import Any, Iterable, Mapping

from generation_pipeline.validation.source_test_oracle_replay.contracts import STORContractError, validate_lifecycle
from generation_pipeline.validation.source_test_oracle_replay.evidence_resolver import resolve_cohort_intent
from generation_pipeline.validation.source_test_oracle_replay.eligibility import analyze_eligibility
from generation_pipeline.validation.source_test_oracle_replay.transformer import derive_stor_test


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def selection_trial_cohort(
    *,
    project_root: Path,
    cohort_path: Path,
    selections: Iterable[Mapping[str, str]],
    output_root: Path,
    member_directory: str = "trials",
    summary_name: str = "STOR_TRIAL_COHORT.json",
    selection_policy: str | None = None,
) -> dict[str, Any]:
    cohort = json.loads(cohort_path.read_text(encoding="utf-8"))
    cases = {item["source_id"]: item for item in cohort["cases"]}
    records = []
    for selection in selections:
        source_id = selection["source_id"]
        lifecycle = selection["lifecycle"]
        validate_lifecycle(lifecycle)
        case = cases.get(source_id)
        if case is None:
            raise STORContractError(f"trial source_id is outside cohort: {source_id}")
        case_intents = case.get("intents", [])
        selected_intent_id = selection.get("intent_id")
        if selected_intent_id is None:
            if len(case_intents) != 1:
                raise STORContractError(
                    f"multi-intent selection requires intent_id: {source_id}"
                )
            intent_index = 0
        else:
            matches = [
                index
                for index, item in enumerate(case_intents)
                if item.get("intent_id") == selected_intent_id
            ]
            if len(matches) != 1:
                raise STORContractError(
                    f"intent identity is not unique in case: {source_id}"
                )
            intent_index = matches[0]
        try:
            resolved = resolve_cohort_intent(
                project_root=project_root, case=case, intent_index=intent_index
            )
        except STORContractError as error:
            reason = str(error)
            records.append(
                {
                    "source_id": source_id,
                    "lifecycle": lifecycle,
                    "status": (
                        "stor_not_applicable_dataless"
                        if reason == "dataless_no_verified_copy"
                        else "stor_not_applicable"
                    ),
                    "reason_code": reason,
                }
            )
            continue
        eligibility = analyze_eligibility(resolved)
        if eligibility["eligible"] is not True:
            records.append(
                {
                    **eligibility,
                    "lifecycle": lifecycle,
                    "status": "stor_not_applicable",
                }
            )
            continue
        case_root = output_root / member_directory / source_id
        if selected_intent_id is not None or len(case_intents) > 1:
            case_root = case_root / resolved.intent_id
        derived_path = case_root / "derived_test.py"
        transformation = derive_stor_test(
            source_path=resolved.source_path,
            eligibility=eligibility,
            lifecycle=lifecycle,
            output_path=derived_path,
        )
        payload = {
            "schema_version": 1,
            "app": resolved.app,
            "source_id": resolved.source_id,
            "intent_id": resolved.intent_id,
            "request": dict(resolved.approved_request),
            "seed": dict(resolved.seed),
        }
        payload_path = case_root / "fixed_cli_payload.json"
        _write_json(payload_path, payload)
        record = {
            **eligibility,
            "status": "fixed",
            "lifecycle": lifecycle,
            "derived_test": str(derived_path.relative_to(project_root)),
            "payload": str(payload_path.relative_to(project_root)),
            "source_repo_relpath": case["source_repo_relpaths"][0],
            "transformation": transformation,
        }
        _write_json(case_root / "SELECTION_RECORD.json", record)
        records.append(record)
    summary = {
        "schema_version": 1,
        "method": "source_oracle_replay",
        "scope": {
            "source_cases": cohort["case_count"],
            "accepted_intents_in_fully_accepted_cases": cohort["intent_count"],
            "mixed_cases_deferred": 46,
        },
        "selection_policy": selection_policy
        or (
            "module-balanced, one single-intent case per lifecycle and module; "
            "selected before STOR execution using source shape and oracle portability"
        ),
        "records": records,
        "counts": {
            "selected": len(records),
            "fixed": sum(item.get("status") == "fixed" for item in records),
            "not_applicable": sum(
                item.get("status") == "stor_not_applicable" for item in records
            ),
            "not_applicable_dataless": sum(
                item.get("status") == "stor_not_applicable_dataless"
                for item in records
            ),
        },
    }
    _write_json(output_root / summary_name, summary)
    return summary


def screen_fully_accepted_cohort(
    *, project_root: Path, cohort_path: Path, output_path: Path
) -> dict[str, Any]:
    cohort = json.loads(cohort_path.read_text(encoding="utf-8"))
    records = []
    for case in cohort["cases"]:
        for intent_index, item in enumerate(case["intents"]):
            identity = {
                "module": case["module"],
                "source_id": case["source_id"],
                "intent_id": item["intent_id"],
                "intent_index": intent_index,
            }
            try:
                resolved = resolve_cohort_intent(
                    project_root=project_root,
                    case=case,
                    intent_index=intent_index,
                )
                eligibility = analyze_eligibility(resolved)
            except STORContractError as error:
                reason = str(error)
                records.append(
                    {
                        **identity,
                        "status": (
                            "stor_not_applicable_dataless"
                            if reason == "dataless_no_verified_copy"
                            else "stor_not_applicable"
                        ),
                        "reason_code": reason,
                    }
                )
                continue
            if eligibility["eligible"] is not True:
                records.append(
                    {
                        **eligibility,
                        "intent_index": intent_index,
                        "status": "stor_not_applicable",
                    }
                )
                continue
            request = resolved.approved_request
            capability = str(request["capability"])
            history_bound = bool(request.get("history_replay")) or capability.endswith(
                (".undo", ".redo")
            )
            lifecycle_candidates = ["attached_uno_session"]
            if not history_bound:
                lifecycle_candidates.append("artifact_reopen_rebind")
            recommended = (
                "artifact_reopen_rebind"
                if request.get("verify_persistence") is True and not history_bound
                else "attached_uno_session"
            )
            records.append(
                {
                    **eligibility,
                    "intent_index": intent_index,
                    "status": "eligible",
                    "lifecycle_candidates": lifecycle_candidates,
                    "recommended_lifecycle": recommended,
                }
            )
    counts = Counter(item["status"] for item in records)
    result = {
        "schema_version": 1,
        "scope": {
            "fully_accepted_cases": cohort["case_count"],
            "accepted_intents": cohort["intent_count"],
            "mixed_cases_deferred": 46,
        },
        "policy": (
            "static AST/source binding only; no LibreOffice execution and no "
            "STOR outcome-based selection"
        ),
        "records": records,
        "counts": dict(sorted(counts.items())),
    }
    _write_json(output_path, result)
    return result


def run_derived_source_test(
    *,
    project_root: Path,
    record: Mapping[str, Any],
    run_id: str,
    lo_app: Path,
    source_root: Path,
    profile_template: Path,
    omit_command: bool,
    timeout_seconds: int = 150,
    evidence_test: Path | None = None,
    extra_definitions: Iterable[str] = (),
) -> dict[str, Any]:
    if record.get("status") != "fixed":
        raise STORContractError("only fixed STOR records can execute")
    launcher = (
        project_root
        / "writer_harness/gui/two_step_probe.py"
    )
    source_test = source_root / str(record["source_repo_relpath"])
    derived_test = (
        evidence_test
        if evidence_test is not None
        else project_root / str(record["derived_test"])
    )
    payload = project_root / str(record["payload"])
    command = [
        "/usr/bin/python3",
        str(launcher),
        "--run-id",
        run_id,
        "--mode",
        "source",
        "--parent-mode",
        "direct",
        "--lo-app",
        str(lo_app),
        "--source-root",
        str(source_root),
        "--profile-template",
        str(profile_template),
        "--gui-test",
        str(source_test),
        "--evidence-test",
        str(derived_test),
        "--test-symbol",
        str(record["source_symbol"]),
        "--define",
        "GUI_CLI_STOR_PAYLOAD=" + str(payload),
        "--startup-wait-seconds",
        "8",
        "--probe-timeout-seconds",
        str(timeout_seconds),
    ]
    if omit_command:
        command.extend(["--define", "GUI_CLI_STOR_OMIT_COMMAND=1"])
    for definition in extra_definitions:
        command.extend(["--define", definition])
    completed = subprocess.run(
        command,
        cwd=project_root,
        text=True,
        capture_output=True,
        timeout=timeout_seconds + 45,
        check=False,
        env=os.environ.copy(),
    )
    run_dir = launcher.parent / "runs" / run_id
    probe_path = run_dir / "probe_result.json"
    probe = (
        json.loads(probe_path.read_text(encoding="utf-8"))
        if probe_path.is_file()
        else None
    )
    passed = bool(
        completed.returncode == 0
        and isinstance(probe, Mapping)
        and probe.get("passed") is True
    )
    return {
        "run_id": run_id,
        "source_id": record["source_id"],
        "intent_id": record["intent_id"],
        "module": record["module"],
        "lifecycle": record["lifecycle"],
        "command_omitted": omit_command,
        "passed": passed,
        "returncode": completed.returncode,
        "stdout": completed.stdout,
        "stderr": completed.stderr,
        "probe_result": probe,
    }


def classify_omission_variant(
    *,
    project_root: Path,
    run: Mapping[str, Any],
    oracle_evaluation_lines: Iterable[int],
) -> tuple[str | None, str]:
    if run.get("passed") is True:
        return "oracle_mutWeak", ""
    probe = run.get("probe_result")
    checks = probe.get("uitest_checks") if isinstance(probe, Mapping) else None
    if not isinstance(checks, Mapping) or checks.get("one_test_run") is not True:
        return None, "omission_run_inconclusive"
    run_id = run.get("run_id")
    if not isinstance(run_id, str):
        return None, "omission_run_inconclusive"
    log_path = (
        project_root
        / "writer_harness/gui/runs"
        / run_id
        / "gui_test.log"
    )
    if not log_path.is_file():
        return None, "omission_run_inconclusive"
    primary = log_path.read_text(encoding="utf-8").split(
        "During handling of the above exception", 1
    )[0]
    semantic_exceptions = re.findall(
        r"^(AssertionError|IndexError|KeyError|AttributeError):", primary, re.MULTILINE
    )
    traceback_lines = {
        int(value)
        for value in re.findall(r'File "[^"]*derived_test\.py", line ([0-9]+)', primary)
    }
    oracle_lines = {int(value) for value in oracle_evaluation_lines}
    if semantic_exceptions and traceback_lines & oracle_lines:
        return "oracle_mutStrong", ""
    return None, "omission_run_inconclusive"


__all__ = [
    "classify_omission_variant",
    "selection_trial_cohort",
    "run_derived_source_test",
    "screen_fully_accepted_cohort",
]
