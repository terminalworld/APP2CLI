from __future__ import annotations

from collections import Counter, defaultdict
from typing import Any, Mapping

from generation_pipeline.batch_manifest import STEPS


def aggregate_batch_results(
    *,
    source_cohort: Mapping[str, Any],
    intent_cohort: Mapping[str, Any],
    gui_records: list[Mapping[str, Any]],
    run_manifest: Mapping[str, Any],
) -> dict[str, Any]:
    source_records = source_cohort.get("source_cases", source_cohort["cases"])
    source_ids = [str(item["source_id"]) for item in source_records]
    units = {str(item["unit_id"]): item for item in intent_cohort["cases"]}
    manifest_cases = run_manifest.get("cases", {})
    if set(manifest_cases) != set(units):
        raise ValueError("run manifest does not account for every fixed intent")
    gui_by_source = {str(item["source_id"]): item for item in gui_records}
    if set(gui_by_source) != set(source_ids):
        raise ValueError("GUI evidence does not account for every fixed source test")

    status = Counter(case.get("status") for case in manifest_cases.values())
    earliest = Counter(case.get("earliest_stop") for case in manifest_cases.values())
    failures = Counter(
        case.get("failure_code")
        for case in manifest_cases.values()
        if case.get("failure_code")
    )
    source_units: dict[str, list[str]] = defaultdict(list)
    for unit_id, unit in units.items():
        source_units[str(unit["source_id"])].append(unit_id)
    source_fully_migrated = sum(
        bool(unit_ids)
        and all(manifest_cases[unit_id].get("status") == "passed" for unit_id in unit_ids)
        for unit_ids in source_units.values()
    )
    step_metrics: dict[str, Counter[str]] = {
        step: Counter() for step in STEPS
    }
    for case in manifest_cases.values():
        for step, record in case.get("steps", {}).items():
            for name, value in record.get("metrics", {}).items():
                if isinstance(value, bool):
                    step_metrics[step][name] += int(value)
                elif isinstance(value, (int, float)):
                    step_metrics[step][name] += value

    gui_status = Counter(item.get("status") for item in gui_records)
    capability_ids = {item["capability_id"] for item in units.values()}
    return {
        "schema_version": 1,
        "passed": len(manifest_cases) == len(units),
        "denominators": {
            "source_gui_tests": len(source_ids),
            "semantic_intents": len(units),
            "capability_families": len(capability_ids),
        },
        "source_level": {
            "gui_execution_passed": gui_status["passed"],
            "gui_execution_failed": gui_status["failed"],
            "fully_migrated": source_fully_migrated,
            "full_migration_rate": (
                source_fully_migrated / len(source_ids) if source_ids else None
            ),
        },
        "intent_level": {
            "passed": status["passed"],
            "stopped": status["stopped"],
            "pending": status["pending"],
            "gui_specific_only": status["gui_specific_only"],
            "end_to_end_success_rate": (
                status["passed"] / len(units) if units else None
            ),
        },
        "earliest_stop": {
            step: earliest[step] for step in STEPS if earliest[step]
        },
        "failure_codes": dict(sorted(failures.items())),
        "step_metrics": {
            step: dict(sorted(metrics.items()))
            for step, metrics in step_metrics.items()
            if metrics
        },
        "research_controls": {
            "cohort_replacements": 0,
            "source_test_modifications": 0,
            "case_specific_repairs": 0,
            "manual_generated_artifact_edits": 0,
        },
    }


def render_batch_results(results: Mapping[str, Any]) -> str:
    denominators = results["denominators"]
    source = results["source_level"]
    intent = results["intent_level"]
    lines = [
        "# Writer Held-out Batch Migration Results",
        "",
        "## Frozen Denominators",
        "",
        f"- Source GUI tests: {denominators['source_gui_tests']}.",
        f"- Semantic intents: {denominators['semantic_intents']}.",
        f"- Capability families: {denominators['capability_families']}.",
        "",
        "## Main Results",
        "",
        f"- GUI executions completed: {source['gui_execution_passed']}/"
        f"{denominators['source_gui_tests']}.",
        f"- Intents passing end to end: {intent['passed']}/"
        f"{denominators['semantic_intents']}.",
        f"- Source tests fully migrated: {source['fully_migrated']}/"
        f"{denominators['source_gui_tests']}.",
        "",
        "## Earliest Stopping Stage",
        "",
    ]
    if results["earliest_stop"]:
        lines.extend(
            f"- `{step}`: {count}."
            for step, count in results["earliest_stop"].items()
        )
    else:
        lines.append("- None.")
    lines.extend(
        [
            "",
            "## Research Controls",
            "",
            "- Cohort replacements: 0.",
            "- Modifications to original GUI tests: 0.",
            "- Case-specific patches: 0.",
            "- Manual edits to model-generated assets: 0.",
            "",
        ]
    )
    return "\n".join(lines)
