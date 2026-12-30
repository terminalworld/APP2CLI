from __future__ import annotations

from collections import Counter
from typing import Any, Iterable, Mapping


def build_static_census_result(
    *,
    ast_summary: Mapping[str, Any],
    task_spec_summary: Mapping[str, Any],
    obligation_records: Iterable[Mapping[str, Any]],
) -> dict[str, Any]:
    obligation_records = list(obligation_records)
    obligation_statuses = Counter(
        str(item["status"]) for item in obligation_records
    )
    semantic = 0
    gui_specific = 0
    atomic = 0
    for record in obligation_records:
        analysis = record.get("obligation_analysis")
        if not isinstance(analysis, Mapping):
            continue
        metrics = analysis.get("metrics", {})
        record_semantic = int(metrics.get("semantic_obligations", 0))
        record_gui_specific = int(metrics.get("gui_specific_obligations", 0))
        semantic += record_semantic
        gui_specific += record_gui_specific
        atomic += record_semantic + record_gui_specific
    methods = int(ast_summary["metrics"]["test_methods"])
    task_metrics = task_spec_summary["metrics"]
    return {
        "schema_version": 1,
        "passed": (
            ast_summary.get("passed") is True
            and task_spec_summary.get("passed") is True
            and len(obligation_records) == methods
        ),
        "metrics": {
            **dict(ast_summary["metrics"]),
            "task_specs_valid": int(task_metrics["valid"]),
            "task_specs_invalid": int(task_metrics["task_spec_invalid"]),
            "task_spec_validity": (
                int(task_metrics["valid"]) / methods if methods else None
            ),
            "atomic_obligations": atomic,
            "semantic_obligations": semantic,
            "gui_specific_obligations": gui_specific,
            "obligation_statuses": dict(sorted(obligation_statuses.items())),
        },
        "controls": {
            "source_gui_tests_modified": 0,
            "gui_runs": 0,
            "case_specific_repairs": 0,
            "silent_method_loss": len(obligation_records) != methods,
        },
    }


def render_static_census_markdown(result: Mapping[str, Any]) -> str:
    metrics = result["metrics"]
    return "\n".join(
        [
            "# Writer Static Census Results",
            "",
            f"- Test methods: {metrics['test_methods']}; AST terminal records: "
            f"{metrics['raw_ast_terminal_records']}.",
            f"- Task specs: {metrics['task_specs_valid']} valid, "
            f"{metrics['task_specs_invalid']} invalid, validity="
            f"{metrics['task_spec_validity']:.2%}.",
            f"- Atomic obligations: {metrics['atomic_obligations']}; of which "
            f"semantic={metrics['semantic_obligations']}, "
            f"GUI-specific={metrics['gui_specific_obligations']}.",
            f"- Source files that failed to parse: {metrics['source_parse_failed_files']}; "
            f"silently lost methods: {result['controls']['silent_method_loss']}.",
            "- This stage runs no GUI, modifies no original test, and applies no case-specific patch.",
            "",
        ]
    )


def build_capability_census_result(
    *,
    phase_c_summary: Mapping[str, Any],
    capability_families: Mapping[str, Any],
) -> dict[str, Any]:
    metrics = dict(phase_c_summary["metrics"])
    dispositions = Counter(
        str(item["disposition"])
        for item in capability_families["families"]
    )
    intents = int(metrics["semantic_intents"])
    families = int(metrics["capability_families"])
    return {
        "schema_version": 1,
        "passed": phase_c_summary.get("passed") is True,
        "metrics": {
            **metrics,
            "intent_to_family_ratio": intents / families if families else None,
            "dedup_fraction": (
                (intents - families) / intents if intents else None
            ),
            "family_dispositions": dict(sorted(dispositions.items())),
        },
        "controls": dict(phase_c_summary["contract"]),
    }


def render_capability_census_markdown(result: Mapping[str, Any]) -> str:
    metrics = result["metrics"]
    return "\n".join(
        [
            "# Writer Capability Census Results",
            "",
            f"- Semantic obligations: {metrics['semantic_obligations']}; "
            f"semantic intents: {metrics['semantic_intents']}.",
            f"- Capability families: {metrics['capability_families']}; "
            f"intent/family={metrics['intent_to_family_ratio']:.2f}.",
            f"- Command-generation calls avoided by deduplication: "
            f"{metrics['avoided_command_generation_calls']}.",
            f"- Prior-based dispositions: {metrics['family_dispositions']}.",
            "- GUI-specific obligations do not enter command generation; concrete target values are not written into clustering keys.",
            "",
        ]
    )
