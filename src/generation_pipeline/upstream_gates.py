from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
from typing import Any

from generation_pipeline.adaptive_agents import (
    CapabilityMatchingAgent,
    CommandGenerationAgent,
    ObligationAnalysisAgent,
)
from generation_pipeline.adaptive_contracts import (
    missing_capabilities,
    validate_capability_decision,
    validate_command_extension_spec,
    validate_command_extension_operations_v2,
)
from generation_pipeline.command_extension import CommandValidationAgent, SafeCommandExtensionRenderer
from generation_pipeline.config import PipelineConfig
from generation_pipeline.contracts import ContractError
from generation_pipeline.obligations import (
    materialize_obligation_analysis,
    semantic_task_spec,
    validate_obligation_analysis,
)
from generation_pipeline.providers import LLMProvider, ProviderError
from generation_pipeline.task_spec import validate_task_spec
from generation_pipeline.runtime import PipelineRuntimeError, default_operation_registry


BASELINE_WRITER_CAPABILITY_COMMANDS = {
    "writer.document.set_text": ("set_text", "set-text"),
    "writer.heading.add": ("add_heading", "add-heading"),
    "writer.list.add": ("add_list", "add-list"),
    "writer.page_break.add": ("add_page_break", "add-page-break"),
    "writer.paragraph.add": ("add_paragraph", "add-paragraph"),
    "writer.table.add": ("add_table", "add-table"),
}


def load_generic_task_spec(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    validate_task_spec(value)
    return value


def deterministic_capability_precheck(
    task_spec: dict[str, Any], cli_catalog: dict[str, Any]
) -> dict[str, Any]:
    known_commands = set(cli_catalog["groups"]["writer"]["commands"])
    operation_registry = default_operation_registry()
    actions = []
    for action in task_spec["actions"]:
        capability = action["capability"]
        baseline_contract = BASELINE_WRITER_CAPABILITY_COMMANDS.get(capability)
        baseline_operation = (
            baseline_contract[0] if baseline_contract is not None else None
        )
        baseline_command = (
            baseline_contract[1] if baseline_contract is not None else None
        )
        support_mode = None
        reason = None
        if (
            baseline_command in known_commands
            and action["operation_type"] == baseline_operation
        ):
            support_mode = "existing_baseline_command"
            reason = f"catalog contains writer {baseline_command}"
        else:
            try:
                operation_registry.require_action(action)
            except PipelineRuntimeError as error:
                reason = str(error)
            else:
                support_mode = "safe_operation_mapping"
                reason = "action matches the registered generic operation contract"
        actions.append(
            {
                "action_id": action["action_id"],
                "capability": capability,
                "operation_type": action["operation_type"],
                "supported": support_mode is not None,
                "support_mode": support_mode,
                "baseline_command": (
                    baseline_command
                    if baseline_command in known_commands
                    else None
                ),
                "reason": reason,
            }
        )
    supported = sum(item["supported"] for item in actions)
    return {
        "schema_version": 1,
        "task_id": task_spec["task_id"],
        "actions": actions,
        "metrics": {
            "actions": len(actions),
            "supported": supported,
            "unsupported": len(actions) - supported,
            "coverage_rate": supported / len(actions) if actions else None,
        },
        "passed": bool(actions) and supported == len(actions),
    }


def build_phase_d_gate_summary(
    *,
    phase_b_summary: dict[str, Any],
    phase_c_summary: dict[str, Any],
    cli_catalog: dict[str, Any],
) -> dict[str, Any]:
    phase_b_by_id = {case["case_id"]: case for case in phase_b_summary["cases"]}
    results = []
    for gui_case in phase_c_summary["cases"]:
        case_id = gui_case["case_id"]
        if gui_case["status"] != "passed":
            results.append(
                {
                    "case_id": case_id,
                    "status": "not_evaluated",
                    "earliest_failure_step": gui_case["earliest_failure_step"],
                    "capability_precheck": None,
                    "capability_matching": "not_evaluated_gui_failed",
                    "command_generation": "not_evaluated_gui_failed",
                    "command_validation": "not_evaluated_gui_failed",
                    "action_equivalence": "not_evaluated_gui_failed",
                }
            )
            continue

        task_spec_path = (
            Path(phase_b_by_id[case_id]["run_directory"])
            / "01_generated_task_spec.json"
        )
        task_spec = load_generic_task_spec(task_spec_path)
        precheck = deterministic_capability_precheck(task_spec, cli_catalog)
        if not precheck["passed"]:
            results.append(
                {
                    "case_id": case_id,
                    "status": "failed",
                    "earliest_failure_step": "command_unsupported",
                    "task_spec": str(task_spec_path.resolve()),
                    "capability_precheck": precheck,
                    "capability_matching": "not_evaluated_precheck_failed",
                    "command_generation": "not_evaluated_precheck_failed",
                    "command_validation": "not_evaluated_precheck_failed",
                    "action_equivalence": "not_evaluated_precheck_failed",
                }
            )
            continue

        gui_run = Path(gui_case["run_directory"])
        has_action_observation = (
            (gui_run / "gui_artifact_manifest.json").is_file()
            and (gui_run / "probe_result.json").is_file()
        )
        results.append(
            {
                "case_id": case_id,
                "status": "failed",
                "earliest_failure_step": (
                    "not_evaluated_missing_action_observation"
                    if not has_action_observation
                    else "phase_d_runner_required"
                ),
                "task_spec": str(task_spec_path.resolve()),
                "capability_precheck": precheck,
                "capability_matching": "not_evaluated_missing_action_observation",
                "command_generation": "not_evaluated_missing_action_observation",
                "command_validation": "not_evaluated_missing_action_observation",
                "action_equivalence": "not_evaluated_missing_action_observation",
            }
        )

    gui_passed = sum(case["status"] == "passed" for case in phase_c_summary["cases"])
    precheck_passed = sum(
        isinstance(case["capability_precheck"], dict)
        and case["capability_precheck"]["passed"]
        for case in results
    )
    return {
        "schema_version": 1,
        "phase": "cli_command_and_action_gate",
        "cases": results,
        "metrics": {
            "cohort_size": len(results),
            "gui_passed": gui_passed,
            "capability_precheck_attempted": sum(
                case["capability_precheck"] is not None for case in results
            ),
            "capability_precheck_passed": precheck_passed,
            "command_unsupported": sum(
                case["earliest_failure_step"] == "command_unsupported"
                for case in results
            ),
            "missing_action_observation": sum(
                case["earliest_failure_step"]
                == "not_evaluated_missing_action_observation"
                for case in results
            ),
            "llm_invocations": 0,
            "command_validated": 0,
            "action_equivalent": 0,
        },
    }


def _write_json(path: Path, value: Any) -> None:
    path.write_text(
        json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def run_phase_d_generation_summary(
    *,
    phase_b_summary: dict[str, Any],
    phase_c_summary: dict[str, Any],
    cli_catalog: dict[str, Any],
    provider: LLMProvider,
    config: PipelineConfig,
    output_directory: Path,
    synthetic_fixture: Path,
) -> dict[str, Any]:
    phase_b_by_id = {case["case_id"]: case for case in phase_b_summary["cases"]}
    results = []
    llm_invocations = 0
    generated_capabilities = 0
    unrepresentable_capabilities = 0
    validated_commands = 0
    for gui_case in phase_c_summary["cases"]:
        case_id = gui_case["case_id"]
        if gui_case["status"] != "passed":
            results.append(
                {
                    "case_id": case_id,
                    "status": "not_evaluated",
                    "earliest_failure_step": gui_case["earliest_failure_step"],
                    "capability_precheck": None,
                    "capability_matching": "not_evaluated_gui_failed",
                    "command_generation": "not_evaluated_gui_failed",
                    "command_validation": "not_evaluated_gui_failed",
                    "action_equivalence": "not_evaluated_gui_failed",
                }
            )
            continue

        task_spec_path = (
            Path(phase_b_by_id[case_id]["run_directory"])
            / "01_generated_task_spec.json"
        )
        task_spec = load_generic_task_spec(task_spec_path)
        precheck = deterministic_capability_precheck(task_spec, cli_catalog)
        case_directory = output_directory / case_id
        case_directory.mkdir(parents=True, exist_ok=False)
        _write_json(case_directory / "00_capability_precheck.json", precheck)
        base = {
            "case_id": case_id,
            "task_spec": str(task_spec_path.resolve()),
            "run_directory": str(case_directory.resolve()),
            "capability_precheck": precheck,
        }

        try:
            capability = CapabilityMatchingAgent(provider).run(task_spec, cli_catalog)
            llm_invocations += 1
            _write_json(
                case_directory / "01_capability_decision.json", capability.value
            )
            _write_json(
                case_directory / "01_capability_trace.json", capability.trace
            )
            validate_capability_decision(
                capability.value, task_spec, cli_catalog
            )
        except ProviderError as error:
            results.append(
                {
                    **base,
                    "status": "failed",
                    "earliest_failure_step": "capability_provider_failed",
                    "capability_matching": "provider_failed",
                    "command_generation": "not_evaluated",
                    "command_validation": "not_evaluated",
                    "action_equivalence": "not_evaluated",
                    "error": str(error),
                }
            )
            continue
        except (ContractError, KeyError, TypeError, ValueError) as error:
            results.append(
                {
                    **base,
                    "status": "failed",
                    "earliest_failure_step": "capability_contract_failed",
                    "capability_matching": "contract_failed",
                    "command_generation": "not_evaluated",
                    "command_validation": "not_evaluated",
                    "action_equivalence": "not_evaluated",
                    "error": str(error),
                }
            )
            continue

        try:
            extension_result = CommandGenerationAgent(provider).run(
                task_spec, capability.value
            )
            llm_invocations += 1
            _write_json(
                case_directory / "02_command_extension_spec.json",
                extension_result.value,
            )
            _write_json(
                case_directory / "02_command_extension_trace.json",
                extension_result.trace,
            )
            validate_command_extension_spec(
                extension_result.value, capability.value, task_spec
            )
        except ProviderError as error:
            results.append(
                {
                    **base,
                    "status": "failed",
                    "earliest_failure_step": "command_generation_provider_failed",
                    "capability_matching": "passed",
                    "command_generation": "provider_failed",
                    "command_validation": "not_evaluated",
                    "action_equivalence": "not_evaluated",
                    "error": str(error),
                }
            )
            continue
        except (ContractError, KeyError, TypeError, ValueError) as error:
            results.append(
                {
                    **base,
                    "status": "failed",
                    "earliest_failure_step": "command_generation_contract_failed",
                    "capability_matching": "passed",
                    "command_generation": "contract_failed",
                    "command_validation": "not_evaluated",
                    "action_equivalence": "not_evaluated",
                    "error": str(error),
                }
            )
            continue

        operations = extension_result.value["operations"]
        generated = [
            operation
            for operation in operations
            if operation.get("status", "generated") == "generated"
        ]
        unrepresentable = [
            operation
            for operation in operations
            if operation.get("status") == "unrepresentable"
        ]
        generated_capabilities += len(generated)
        unrepresentable_capabilities += len(unrepresentable)
        if unrepresentable:
            results.append(
                {
                    **base,
                    "status": "pending_manual_validation",
                    "earliest_failure_step": "command_generation_unrepresentable",
                    "capability_matching": "passed",
                    "command_generation": (
                        "partially_generated"
                        if generated
                        else "unrepresentable"
                    ),
                    "generated_capabilities": [
                        item["capability"] for item in generated
                    ],
                    "unrepresentable_capabilities": [
                        {
                            "capability": item["capability"],
                            "rationale": item["rationale"],
                        }
                        for item in unrepresentable
                    ],
                    "command_validation": "not_evaluated_incomplete_command_set",
                    "action_equivalence": "requires_manual_validation",
                }
            )
            continue

        extension_path = SafeCommandExtensionRenderer().write(
            extension_result.value, case_directory / "generated_writer_cli.py"
        )
        validation = CommandValidationAgent(
            config.python_executable, config.timeout_seconds
        ).run(extension_path, synthetic_fixture, task_spec)
        _write_json(case_directory / "03_command_validation.json", validation)
        if validation.get("passed") is not True:
            results.append(
                {
                    **base,
                    "status": "failed",
                    "earliest_failure_step": "command_validation_failed",
                    "capability_matching": "passed",
                    "command_generation": "generated",
                    "command_validation": "failed",
                    "action_equivalence": "not_evaluated",
                }
            )
            continue
        validated_commands += len(generated)
        gui_run = Path(gui_case["run_directory"])
        has_action_observation = (
            (gui_run / "gui_artifact_manifest.json").is_file()
            and (gui_run / "probe_result.json").is_file()
        )
        results.append(
            {
                **base,
                "status": (
                    "pending_manual_validation"
                    if not has_action_observation
                    else "phase_d_runner_required"
                ),
                "earliest_failure_step": (
                    "requires_manual_validation"
                    if not has_action_observation
                    else "phase_d_runner_required"
                ),
                "capability_matching": "passed",
                "command_generation": "generated",
                "command_validation": "passed",
                "action_equivalence": (
                    "requires_manual_validation_missing_action_observation"
                    if not has_action_observation
                    else "not_evaluated_phase_d_runner_required"
                ),
            }
        )

    attempted = sum(case["capability_precheck"] is not None for case in results)
    return {
        "schema_version": 2,
        "phase": "cli_command_generation_and_action_gate",
        "cases": results,
        "metrics": {
            "cohort_size": len(results),
            "gui_passed": sum(
                case["status"] == "passed" for case in phase_c_summary["cases"]
            ),
            "capability_precheck_attempted": attempted,
            "capability_precheck_passed": sum(
                isinstance(case["capability_precheck"], dict)
                and case["capability_precheck"]["passed"]
                for case in results
            ),
            "command_unsupported": 0,
            "command_generation_attempted": sum(
                case.get("command_generation")
                not in {None, "not_evaluated", "not_evaluated_gui_failed"}
                for case in results
            ),
            "generated_capabilities": generated_capabilities,
            "unrepresentable_capabilities": unrepresentable_capabilities,
            "missing_action_observation": sum(
                case.get("earliest_failure_step")
                == "requires_manual_validation"
                for case in results
            ),
            "llm_invocations": llm_invocations,
            "command_validated": validated_commands,
            "action_equivalent": 0,
        },
    }


def _slice_task_spec_by_obligations(
    task_spec: dict[str, Any],
    analysis: dict[str, Any],
    checkpoint_ids: set[str],
) -> dict[str, Any]:
    records = [
        record
        for record in analysis["obligations"]
        if record["checkpoint_id"] in checkpoint_ids
    ]
    action_ids = {
        action_id for record in records for action_id in record["action_ids"]
    }
    sliced = deepcopy(task_spec)
    sliced["actions"] = [
        action
        for action in sliced["actions"]
        if action["action_id"] in action_ids
    ]
    sliced["checkpoints"] = [
        checkpoint
        for checkpoint in sliced["checkpoints"]
        if checkpoint["checkpoint_id"] in checkpoint_ids
    ]
    validate_task_spec(sliced)
    return sliced


def run_obligation_routed_generation_summary(
    *,
    phase_b_summary: dict[str, Any],
    phase_c_summary: dict[str, Any],
    cli_catalog: dict[str, Any],
    provider: LLMProvider,
    config: PipelineConfig,
    output_directory: Path,
    synthetic_fixture: Path,
) -> dict[str, Any]:
    phase_b_by_id = {case["case_id"]: case for case in phase_b_summary["cases"]}
    results: list[dict[str, Any]] = []
    llm_invocations = 0
    obligation_invocations = 0
    semantic_obligations = 0
    gui_specific_obligations = 0
    generated_capabilities = 0
    unrepresentable_capabilities = 0
    invalid_operations = 0
    validated_commands = 0

    for gui_case in phase_c_summary["cases"]:
        case_id = gui_case["case_id"]
        if gui_case["status"] != "passed":
            results.append(
                {
                    "case_id": case_id,
                    "status": "not_evaluated",
                    "case_classification": "blocked_environment",
                    "earliest_failure_step": gui_case["earliest_failure_step"],
                    "obligation_analysis": "not_evaluated_gui_failed",
                    "capability_precheck": None,
                    "capability_matching": "not_evaluated_gui_failed",
                    "command_generation": "not_evaluated_gui_failed",
                    "command_validation": "not_evaluated_gui_failed",
                    "action_equivalence": "not_evaluated_gui_failed",
                }
            )
            continue

        task_spec_path = (
            Path(phase_b_by_id[case_id]["run_directory"])
            / "01_generated_task_spec.json"
        )
        task_spec = load_generic_task_spec(task_spec_path)
        case_directory = output_directory / case_id
        case_directory.mkdir(parents=True, exist_ok=False)
        base: dict[str, Any] = {
            "case_id": case_id,
            "task_spec": str(task_spec_path.resolve()),
            "run_directory": str(case_directory.resolve()),
        }

        try:
            obligation_result = ObligationAnalysisAgent(provider).run(task_spec)
            llm_invocations += 1
            obligation_invocations += 1
            _write_json(
                case_directory / "00_obligation_analysis_raw.json",
                obligation_result.value,
            )
            _write_json(
                case_directory / "00_obligation_analysis_trace.json",
                obligation_result.trace,
            )
            validate_obligation_analysis(obligation_result.value, task_spec)
        except ProviderError as error:
            results.append(
                {
                    **base,
                    "status": "failed",
                    "case_classification": "classification_failed",
                    "earliest_failure_step": "obligation_provider_failed",
                    "obligation_analysis": "provider_failed",
                    "capability_precheck": None,
                    "capability_matching": "not_evaluated",
                    "command_generation": "not_evaluated",
                    "command_validation": "not_evaluated",
                    "action_equivalence": "not_evaluated",
                    "error": str(error),
                }
            )
            continue
        except (ContractError, KeyError, TypeError, ValueError) as error:
            results.append(
                {
                    **base,
                    "status": "failed",
                    "case_classification": "classification_failed",
                    "earliest_failure_step": "obligation_contract_failed",
                    "obligation_analysis": "contract_failed",
                    "capability_precheck": None,
                    "capability_matching": "not_evaluated",
                    "command_generation": "not_evaluated",
                    "command_validation": "not_evaluated",
                    "action_equivalence": "not_evaluated",
                    "error": str(error),
                }
            )
            continue

        if obligation_result.value["status"] == "classification_failed":
            results.append(
                {
                    **base,
                    "status": "failed",
                    "case_classification": "classification_failed",
                    "earliest_failure_step": "obligation_classification_failed",
                    "obligation_analysis": "classification_failed",
                    "capability_precheck": None,
                    "capability_matching": "not_evaluated",
                    "command_generation": "not_evaluated",
                    "command_validation": "not_evaluated",
                    "action_equivalence": "not_evaluated",
                    "error": obligation_result.value["failure_reason"],
                }
            )
            continue

        materialized = materialize_obligation_analysis(
            obligation_result.value, task_spec
        )
        _write_json(
            case_directory / "00_obligation_analysis.json", materialized
        )
        semantic_obligations += materialized["metrics"]["semantic_obligations"]
        gui_specific_obligations += materialized["metrics"][
            "gui_specific_obligations"
        ]
        semantic_spec = semantic_task_spec(task_spec, obligation_result.value)
        base.update(
            {
                "case_classification": materialized["case_classification"],
                "obligation_analysis": "passed",
                "obligation_metrics": materialized["metrics"],
            }
        )
        if semantic_spec is None:
            results.append(
                {
                    **base,
                    "status": "not_applicable",
                    "earliest_failure_step": "gui_only",
                    "capability_precheck": None,
                    "capability_matching": "not_evaluated_gui_only",
                    "command_generation": "not_evaluated_gui_only",
                    "command_validation": "not_evaluated_gui_only",
                    "action_equivalence": "not_evaluated_gui_only",
                }
            )
            continue

        _write_json(case_directory / "01_semantic_task_spec.json", semantic_spec)
        precheck = deterministic_capability_precheck(semantic_spec, cli_catalog)
        _write_json(case_directory / "01_capability_precheck.json", precheck)
        base["capability_precheck"] = precheck

        try:
            capability = CapabilityMatchingAgent(provider).run(
                semantic_spec, cli_catalog
            )
            llm_invocations += 1
            _write_json(
                case_directory / "02_capability_decision.json", capability.value
            )
            _write_json(
                case_directory / "02_capability_trace.json", capability.trace
            )
            validate_capability_decision(
                capability.value, semantic_spec, cli_catalog
            )
        except ProviderError as error:
            results.append(
                {
                    **base,
                    "status": "failed",
                    "earliest_failure_step": "capability_provider_failed",
                    "capability_matching": "provider_failed",
                    "command_generation": "not_evaluated",
                    "command_validation": "not_evaluated",
                    "action_equivalence": "not_evaluated",
                    "error": str(error),
                }
            )
            continue
        except (ContractError, KeyError, TypeError, ValueError) as error:
            results.append(
                {
                    **base,
                    "status": "failed",
                    "earliest_failure_step": "capability_contract_failed",
                    "capability_matching": "contract_failed",
                    "command_generation": "not_evaluated",
                    "command_validation": "not_evaluated",
                    "action_equivalence": "not_evaluated",
                    "error": str(error),
                }
            )
            continue

        missing = missing_capabilities(capability.value, semantic_spec)
        extension_value: dict[str, Any] | None = None
        blocked_capabilities: set[str] = set()
        valid_generated_capabilities: set[str] = set()
        case_invalid_operations = 0
        operation_report = None
        if missing:
            try:
                extension_result = CommandGenerationAgent(provider).run(
                    semantic_spec, capability.value
                )
                llm_invocations += 1
                extension_value = extension_result.value
                _write_json(
                    case_directory / "03_command_extension_spec.json",
                    extension_value,
                )
                _write_json(
                    case_directory / "03_command_extension_trace.json",
                    extension_result.trace,
                )
                if extension_value.get("schema_version") == 2:
                    operation_report = validate_command_extension_operations_v2(
                        extension_value, capability.value, semantic_spec
                    )
                    _write_json(
                        case_directory / "03_operation_validation.json",
                        operation_report,
                    )
                    invalid = {
                        record["capability"]
                        for record in operation_report["operations"]
                        if not record["passed"]
                    }
                    invalid_operations += len(invalid)
                    case_invalid_operations = len(invalid)
                    blocked_capabilities.update(invalid)
                    operations = extension_value["operations"]
                    unrepresentable = {
                        operation["capability"]
                        for operation in operations
                        if operation["status"] == "unrepresentable"
                    }
                    blocked_capabilities.update(unrepresentable)
                    unrepresentable_capabilities += len(unrepresentable)
                    valid_generated_capabilities = {
                        operation["capability"]
                        for operation in operations
                        if operation["status"] == "generated"
                        and operation["capability"] not in invalid
                    }
                    generated_capabilities += len(valid_generated_capabilities)
                else:
                    validate_command_extension_spec(
                        extension_value, capability.value, semantic_spec
                    )
                    valid_generated_capabilities = set(missing)
                    generated_capabilities += len(missing)
            except ProviderError as error:
                results.append(
                    {
                        **base,
                        "status": "failed",
                        "earliest_failure_step": "command_generation_provider_failed",
                        "capability_matching": "passed",
                        "command_generation": "provider_failed",
                        "command_validation": "not_evaluated",
                        "action_equivalence": "not_evaluated",
                        "error": str(error),
                    }
                )
                continue
            except (ContractError, KeyError, TypeError, ValueError) as error:
                results.append(
                    {
                        **base,
                        "status": "failed",
                        "earliest_failure_step": "command_generation_contract_failed",
                        "capability_matching": "passed",
                        "command_generation": "contract_failed",
                        "command_validation": "not_evaluated",
                        "action_equivalence": "not_evaluated",
                        "error": str(error),
                    }
                )
                continue

        action_capability = {
            action["action_id"]: action["capability"]
            for action in semantic_spec["actions"]
        }
        eligible_records = [
            record
            for record in obligation_result.value["obligations"]
            if record["kind"] == "semantic_obligation"
            and all(
                action_capability[action_id] not in blocked_capabilities
                for action_id in record["action_ids"]
            )
        ]
        eligible_checkpoint_ids = {
            record["checkpoint_id"] for record in eligible_records
        }
        if not eligible_checkpoint_ids:
            failure = (
                "command_generation_contract_failed"
                if case_invalid_operations
                else "command_generation_unrepresentable"
            )
            results.append(
                {
                    **base,
                    "status": "failed",
                    "earliest_failure_step": failure,
                    "capability_matching": "passed",
                    "command_generation": "no_eligible_semantic_obligation",
                    "blocked_capabilities": sorted(blocked_capabilities),
                    "command_validation": "not_evaluated",
                    "action_equivalence": "not_evaluated",
                }
            )
            continue

        eligible_spec = _slice_task_spec_by_obligations(
            semantic_spec,
            {"obligations": eligible_records},
            eligible_checkpoint_ids,
        )
        _write_json(
            case_directory / "04_eligible_semantic_task_spec.json", eligible_spec
        )
        eligible_action_ids = {
            action["action_id"] for action in eligible_spec["actions"]
        }
        eligible_decision = deepcopy(capability.value)
        eligible_decision["actions"] = [
            record
            for record in eligible_decision["actions"]
            if record["action_id"] in eligible_action_ids
        ]
        validate_capability_decision(
            eligible_decision, eligible_spec, cli_catalog
        )

        extension_path = None
        if extension_value is not None:
            eligible_missing = set(
                missing_capabilities(eligible_decision, eligible_spec)
            )
            eligible_extension = deepcopy(extension_value)
            eligible_extension["operations"] = [
                operation
                for operation in eligible_extension["operations"]
                if operation["capability"] in eligible_missing
                and operation["capability"] in valid_generated_capabilities
            ]
            validate_command_extension_spec(
                eligible_extension, eligible_decision, eligible_spec
            )
            _write_json(
                case_directory / "04_eligible_command_extension.json",
                eligible_extension,
            )
            extension_path = SafeCommandExtensionRenderer().write(
                eligible_extension,
                case_directory / "generated_writer_cli.py",
            )
            validation = CommandValidationAgent(
                config.python_executable, config.timeout_seconds
            ).run(extension_path, synthetic_fixture, eligible_spec)
            _write_json(
                case_directory / "05_command_validation.json", validation
            )
            if validation.get("passed") is not True:
                results.append(
                    {
                        **base,
                        "status": "failed",
                        "earliest_failure_step": "command_validation_failed",
                        "capability_matching": "passed",
                        "command_generation": "generated",
                        "command_validation": "failed",
                        "action_equivalence": "not_evaluated",
                    }
                )
                continue
            validated_commands += len(eligible_extension["operations"])

        gui_run = Path(gui_case["run_directory"])
        has_action_observation = (
            (gui_run / "gui_artifact_manifest.json").is_file()
            and (gui_run / "probe_result.json").is_file()
        )
        results.append(
            {
                **base,
                "status": "phase_d_runner_required" if has_action_observation else "not_evaluated",
                "earliest_failure_step": (
                    "phase_d_runner_required"
                    if has_action_observation
                    else "not_evaluated_missing_action_observation"
                ),
                "capability_matching": "passed",
                "command_generation": "generated" if missing else "not_required",
                "command_validation": "passed" if extension_path else "not_required",
                "eligible_semantic_obligations": len(eligible_records),
                "blocked_semantic_obligations": (
                    materialized["metrics"]["semantic_obligations"]
                    - len(eligible_records)
                ),
                "action_equivalence": (
                    "not_evaluated_phase_d_runner_required"
                    if has_action_observation
                    else "not_evaluated_missing_action_observation"
                ),
            }
        )

    attempted = sum(
        case.get("obligation_analysis") not in {"not_evaluated_gui_failed", None}
        for case in results
    )
    return {
        "schema_version": 3,
        "phase": "atomic_obligation_cli_command_and_action_gate",
        "cases": results,
        "metrics": {
            "cohort_size": len(results),
            "gui_passed": sum(
                case["status"] == "passed" for case in phase_c_summary["cases"]
            ),
            "obligation_analysis_attempted": attempted,
            "obligation_analysis_passed": sum(
                case.get("obligation_analysis") == "passed" for case in results
            ),
            "classification_failed": sum(
                case.get("case_classification") == "classification_failed"
                for case in results
            ),
            "semantic_obligations": semantic_obligations,
            "gui_specific_obligations": gui_specific_obligations,
            "fully_migratable_cases": sum(
                case.get("case_classification") == "fully_migratable"
                for case in results
            ),
            "partially_migratable_cases": sum(
                case.get("case_classification") == "partially_migratable"
                for case in results
            ),
            "gui_only_cases": sum(
                case.get("case_classification") == "gui_only" for case in results
            ),
            "blocked_environment_cases": sum(
                case.get("case_classification") == "blocked_environment"
                for case in results
            ),
            "capability_precheck_attempted": sum(
                isinstance(case.get("capability_precheck"), dict)
                for case in results
            ),
            "capability_precheck_passed": sum(
                isinstance(case.get("capability_precheck"), dict)
                and case["capability_precheck"]["passed"]
                for case in results
            ),
            "command_unsupported": 0,
            "command_generation_attempted": sum(
                case.get("command_generation")
                not in {
                    None,
                    "not_evaluated",
                    "not_evaluated_gui_failed",
                    "not_evaluated_gui_only",
                    "not_required",
                }
                for case in results
            ),
            "generated_capabilities": generated_capabilities,
            "unrepresentable_capabilities": unrepresentable_capabilities,
            "invalid_operations": invalid_operations,
            "obligation_llm_invocations": obligation_invocations,
            "llm_invocations": llm_invocations,
            "command_validated": validated_commands,
            "action_equivalent": 0,
        },
    }


def build_phase_e_summary(phase_d_summary: dict[str, Any]) -> dict[str, Any]:
    if any(case.get("status") == "passed" for case in phase_d_summary["cases"]):
        raise ValueError(
            "Phase D passed cases require real CLI-test execution before Phase E summary"
        )

    cases = [
        {
            "case_id": case["case_id"],
            "status": "not_evaluated",
            "earliest_failure_step": case["earliest_failure_step"],
            "cli_test_generation": "not_evaluated_phase_d_not_passed",
            "cli_test_execution": "not_evaluated_phase_d_not_passed",
            "test_equivalence": "not_evaluated_phase_d_not_passed",
            "behavior_mutation": "not_evaluated_no_baseline_cli_test",
            "oracle_mutation": "not_evaluated_no_baseline_cli_test",
        }
        for case in phase_d_summary["cases"]
    ]
    return {
        "schema_version": 1,
        "phase": "cli_test_equivalence_and_mutation",
        "cases": cases,
        "metrics": {
            "cohort_size": len(cases),
            "eligible": 0,
            "cli_tests_generated": 0,
            "cli_tests_passed": 0,
            "test_equivalent": 0,
            "behavior_mutation_score": None,
            "oracle_mutation_score": None,
            "llm_invocations": 0,
        },
    }


def build_end_to_end_funnel(
    *,
    phase_b: dict[str, Any],
    phase_c: dict[str, Any],
    phase_d: dict[str, Any],
    phase_e: dict[str, Any],
) -> dict[str, Any]:
    b = {case["case_id"]: case for case in phase_b["cases"]}
    c = {case["case_id"]: case for case in phase_c["cases"]}
    d = {case["case_id"]: case for case in phase_d["cases"]}
    e = {case["case_id"]: case for case in phase_e["cases"]}
    if not (set(b) == set(c) == set(d) == set(e)):
        raise ValueError("phase summaries do not contain the same cohort")

    cases = []
    for case_id in b:
        earliest = None
        for record in (b[case_id], c[case_id], d[case_id], e[case_id]):
            if record.get("earliest_failure_step"):
                earliest = record["earliest_failure_step"]
                break
        cases.append(
            {
                "case_id": case_id,
                "task_spec": b[case_id]["status"],
                "gui": c[case_id]["status"],
                "case_classification": d[case_id].get("case_classification"),
                "obligation_analysis": d[case_id].get("obligation_analysis"),
                "command_and_action_gate": d[case_id]["status"],
                "cli_test_and_mutation": e[case_id]["status"],
                "earliest_failure_step": earliest,
            }
        )
    gui_attempted = phase_c["metrics"]["attempted"]
    gui_passed = phase_c["metrics"]["passed"]
    return {
        "schema_version": 1,
        "cases": cases,
        "metrics": {
            "cohort_size": len(cases),
            "task_specs_passed": phase_b["metrics"]["passed"],
            "task_specs_pending_manual_validation": phase_b["metrics"][
                "passed_pending_manual_validation"
            ],
            "manual_checkpoint_count": phase_c["metrics"][
                "pending_manual_checkpoint_count"
            ],
            "gui_attempted": gui_attempted,
            "gui_passed": gui_passed,
            "gui_executability_rate": (
                gui_passed / gui_attempted if gui_attempted else None
            ),
            "command_precheck_attempted": phase_d["metrics"][
                "capability_precheck_attempted"
            ],
            "command_precheck_passed": phase_d["metrics"][
                "capability_precheck_passed"
            ],
            "obligation_analysis_attempted": phase_d["metrics"].get(
                "obligation_analysis_attempted", 0
            ),
            "obligation_analysis_passed": phase_d["metrics"].get(
                "obligation_analysis_passed", 0
            ),
            "classification_failed": phase_d["metrics"].get(
                "classification_failed", 0
            ),
            "semantic_obligations": phase_d["metrics"].get(
                "semantic_obligations", 0
            ),
            "gui_specific_obligations": phase_d["metrics"].get(
                "gui_specific_obligations", 0
            ),
            "fully_migratable_cases": phase_d["metrics"].get(
                "fully_migratable_cases", 0
            ),
            "partially_migratable_cases": phase_d["metrics"].get(
                "partially_migratable_cases", 0
            ),
            "gui_only_cases": phase_d["metrics"].get("gui_only_cases", 0),
            "blocked_environment_cases": phase_d["metrics"].get(
                "blocked_environment_cases", 0
            ),
            "command_unsupported": phase_d["metrics"][
                "command_unsupported"
            ],
            "command_generation_attempted": phase_d["metrics"].get(
                "command_generation_attempted", 0
            ),
            "generated_capabilities": phase_d["metrics"].get(
                "generated_capabilities", 0
            ),
            "unrepresentable_capabilities": phase_d["metrics"].get(
                "unrepresentable_capabilities", 0
            ),
            "invalid_operations": phase_d["metrics"].get(
                "invalid_operations", 0
            ),
            "obligation_llm_invocations": phase_d["metrics"].get(
                "obligation_llm_invocations", 0
            ),
            "command_validated": phase_d["metrics"].get(
                "command_validated", 0
            ),
            "phase_d_llm_invocations": phase_d["metrics"].get(
                "llm_invocations", 0
            ),
            "action_equivalent": phase_d["metrics"]["action_equivalent"],
            "cli_tests_generated": phase_e["metrics"][
                "cli_tests_generated"
            ],
            "cli_tests_passed": phase_e["metrics"]["cli_tests_passed"],
            "test_equivalent": phase_e["metrics"]["test_equivalent"],
            "behavior_mutation_score": phase_e["metrics"][
                "behavior_mutation_score"
            ],
            "oracle_mutation_score": phase_e["metrics"][
                "oracle_mutation_score"
            ],
            "phase_e_llm_invocations": phase_e["metrics"].get(
                "llm_invocations", 0
            ),
        },
    }
