from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from generation_pipeline.config import PipelineConfig
from generation_pipeline.providers import build_provider
from generation_pipeline.task_spec import (
    canonical_named_values,
    parse_named_values,
    parse_typed_value,
    provider_schema_with_source_locations,
    validate_task_spec,
)
from generation_pipeline.runtime import (
    PipelineRuntimeError,
    bind_task_spec_to_context,
    immutable_task_identity,
    load_execution_context,
    resolve_task_spec_source_locations,
    select_test_method,
    source_evidence_catalog,
)


HERE = Path(__file__).resolve().parent
V2_SCHEMA_PATH = HERE / "task_spec_schema_v2.json"
V3_SCHEMA_PATH = HERE / "task_spec_schema_v3.json"
DEFAULT_SCHEMA_PATH = V3_SCHEMA_PATH
CONFIG_PATH = PROJECT_ROOT.parent / "configs" / "pipeline_config.json"
RUN_ROOT = PROJECT_ROOT / "task_spec_generation_runs"

V2_SYSTEM_PROMPT = """\
You extract one semantic Task Spec from one supplied GUI test source file.
Return only the JSON object required by the output schema. Use only evidence
present in the supplied source. Treat table coordinates as one-based. Extract
the primary full end-to-end test flow; if the file also creates independent
per-action evidence artifacts, do not duplicate actions already present in the
full flow. Use capability writer.table.set_cell only with operation type
writer_table_set_cell, and writer.table.append_row only with operation type
writer_table_append_row. For task_id, prefer the directory name between
task_generator/tasks/ and /env in a seed path when present. Preserve each
separate explicit final assertion as one separate checkpoint; do not merge
different assertions. A single assertion may map to multiple cells. Copy a
short source snippet and its containing symbol as evidence for every action
and checkpoint. Record cleanup behavior in teardown and put genuine ambiguity
in unresolved instead of guessing. Do not read files, call tools, or use
outside knowledge.
"""

V3_SYSTEM_PROMPT = """\
You extract one application-independent Semantic Task Spec from one supplied
GUI test source file. Return only the JSON object required by Schema V3 and use
only evidence present in the source. Describe semantic behavior, not mouse
coordinates or widget implementation details.

The payload contains immutable_task_identity and selected_test_symbol. Copy all
identity fields exactly and extract only that selected test method plus helpers
it calls. Do not include sibling test methods in actions, checkpoints, or
unresolved.

Operation types and oracle kinds are extensible identifiers: use a stable
snake_case operation_type/kind and a dotted capability such as
writer.paragraph.insert_text. Do not mark an operation unresolved merely
because it is new. Represent every argument as name, value_type and value;
value is always a string. Use value_type json with compact valid JSON for
arrays or objects, integer/number/boolean/null for those scalar types, and
string otherwise. Oracle arguments use the same representation. Each oracle
must name an observer, projection, comparison and typed expected value.

For table_cells_equal, use observer parse_tables, a table argument, projection
cells, comparison equals, and a JSON expected list of row/column/value objects.
Preserve each separate explicit test assertion as a separate checkpoint. Only
assert/verify calls are checkpoints; logging, print, trace and observation-
recording calls are evidence, not additional checkpoints. Use descriptive
semantic IDs rather than numbered IDs. Extract the primary full end-to-end
flow without duplicating independent evidence-only actions. For every action
and checkpoint, cite one exact continuous source range from the supplied
source_evidence_catalog using symbol, start_line and end_line. The range must
stay inside that symbol's advertised bounds; do not return copied snippets.
Record setup and cleanup, and put genuine source ambiguity in unresolved
instead of guessing. Do not read files, call tools, or use outside knowledge.
"""


def prompt_for_schema(output_schema: dict[str, Any]) -> str:
    version = (
        output_schema.get("properties", {})
        .get("schema_version", {})
        .get("const")
    )
    return V3_SYSTEM_PROMPT if version == 3 else V2_SYSTEM_PROMPT


def write_json(path: Path, value: Any) -> None:
    path.write_text(
        json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def action_signature(action: dict[str, Any]) -> tuple[Any, ...]:
    arguments = action["arguments"]
    if isinstance(arguments, list):
        normalized = canonical_named_values(arguments)
    else:
        normalized = tuple(
            (name, json.dumps(value, sort_keys=True, separators=(",", ":")))
            for name, value in sorted(arguments.items())
        )
    return (
        action["capability"],
        action["operation_type"],
        normalized,
    )


def reference_action_signature(action: dict[str, Any]) -> tuple[Any, ...]:
    return action_signature(action)


def atomic_oracles(spec: dict[str, Any]) -> set[tuple[Any, ...]]:
    atoms: set[tuple[Any, ...]] = set()
    for checkpoint in spec["checkpoints"]:
        oracle = checkpoint["oracle"]
        if "table" in oracle and "cells" in oracle:
            table = oracle["table"]
            cells = oracle["cells"]
        elif oracle.get("kind") == "table_cells_equal":
            arguments = parse_named_values(oracle["arguments"])
            table = arguments["table"]
            cells = parse_typed_value(oracle["expected"])
        else:
            atoms.add(
                (
                    "generic_oracle",
                    oracle["kind"],
                    oracle["observer"],
                    canonical_named_values(oracle["arguments"]),
                    oracle["projection"],
                    oracle["comparison"],
                    json.dumps(
                        parse_typed_value(oracle["expected"]),
                        sort_keys=True,
                        separators=(",", ":"),
                    ),
                )
            )
            continue
        for cell in cells:
            atoms.add(
                (
                    "table_cell",
                    table,
                    cell["row"],
                    cell["column"],
                    str(cell["value"]),
                )
            )
    return atoms


def seed_filenames(spec: dict[str, Any]) -> set[str]:
    seeds = list(spec.get("seed_assets", []))
    if not seeds and spec.get("seed"):
        seeds = [spec["seed"]]
    return {Path(value).name for value in seeds}


def compare_with_reference(
    generated: dict[str, Any], reference: dict[str, Any]
) -> dict[str, Any]:
    generated_actions = [action_signature(action) for action in generated["actions"]]
    reference_actions = [
        reference_action_signature(action) for action in reference["actions"]
    ]
    generated_oracles = atomic_oracles(generated)
    reference_oracles = atomic_oracles(reference)
    true_positive = len(generated_oracles & reference_oracles)
    precision = true_positive / len(generated_oracles) if generated_oracles else 0.0
    recall = true_positive / len(reference_oracles) if reference_oracles else 0.0
    f1 = (
        2 * precision * recall / (precision + recall)
        if precision + recall
        else 0.0
    )
    return {
        "schema_version": 1,
        "actions": {
            "generated": len(generated_actions),
            "expected": len(reference_actions),
            "exact_ordered_match": generated_actions == reference_actions,
            "generated_signatures": generated_actions,
            "expected_signatures": reference_actions,
        },
        "atomic_oracles": {
            "generated": len(generated_oracles),
            "expected": len(reference_oracles),
            "true_positive": true_positive,
            "precision": precision,
            "recall": recall,
            "f1": f1,
            "missing": sorted(reference_oracles - generated_oracles),
            "extra": sorted(generated_oracles - reference_oracles),
        },
        "identity": {
            "task_id_match": generated.get("task_id") == reference.get("task_id"),
            "app_match": generated.get("app") == reference.get("app"),
            "seed_filenames_match": seed_filenames(generated)
            == seed_filenames(reference),
        },
        "exact_semantic_match": (
            generated_actions == reference_actions
            and generated_oracles == reference_oracles
            and generated.get("task_id") == reference.get("task_id")
            and generated.get("app") == reference.get("app")
        ),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--gui-test", type=Path, required=True)
    parser.add_argument("--test-symbol")
    parser.add_argument("--execution-context", type=Path)
    parser.add_argument("--run-id", required=True)
    parser.add_argument(
        "--provider",
        choices=("codex_cli", "openai_compatible"),
    )
    parser.add_argument("--model")
    parser.add_argument("--schema", type=Path, default=DEFAULT_SCHEMA_PATH)
    parser.add_argument("--reference", type=Path)
    args = parser.parse_args()
    if not args.run_id.replace("_", "").isalnum():
        parser.error("--run-id must contain only letters, numbers, underscores")

    gui_test = args.gui_test.resolve()
    source = gui_test.read_text(encoding="utf-8")
    schema_path = args.schema.resolve()
    output_schema = json.loads(schema_path.read_text(encoding="utf-8"))
    provider_schema = provider_schema_with_source_locations(output_schema)
    system_prompt = prompt_for_schema(output_schema)
    schema_version = (
        output_schema.get("properties", {})
        .get("schema_version", {})
        .get("const")
    )
    context = None
    selected = None
    identity = None
    if schema_version == 3:
        if not args.test_symbol or args.execution_context is None:
            parser.error(
                "Schema V3 requires --test-symbol and --execution-context"
            )
        context = load_execution_context(args.execution_context)
        selected = select_test_method(gui_test, args.test_symbol)
        if selected.source_path != Path(context["source_test"]["path"]):
            raise PipelineRuntimeError(
                "--gui-test does not match execution context source path"
            )
        if selected.symbol != context["source_test"]["test_symbol"]:
            raise PipelineRuntimeError(
                "--test-symbol does not match execution context test symbol"
            )
        identity = immutable_task_identity(context)
    config = PipelineConfig.load(
        CONFIG_PATH, provider=args.provider, model=args.model
    )
    provider = build_provider(config, PROJECT_ROOT)
    run_dir = RUN_ROOT / args.run_id
    run_dir.mkdir(parents=True, exist_ok=False)
    write_json(
        run_dir / "00_config.json",
        {
            "schema_version": 1,
            "started_at": datetime.now(timezone.utc).isoformat(),
            "provider": config.provider,
            "model": config.model,
            "gui_test": str(gui_test),
            "test_symbol": selected.symbol if selected else None,
            "execution_context": (
                str(args.execution_context.resolve())
                if args.execution_context is not None
                else None
            ),
            "schema": str(schema_path),
            "uses_ast_for_semantics": False,
            "uses_ast_for_test_selection": selected is not None,
            "source_evidence_mode": (
                "python_resolved_source_locations"
                if schema_version == 3
                else "provider_copied_snippets"
            ),
            "llm_calls": 1,
        },
    )
    prompt_payload = {
        "source_test_path": str(gui_test),
        "selected_test_symbol": selected.symbol if selected else None,
        "immutable_task_identity": identity,
    }
    if selected is not None:
        prompt_payload["source_evidence_catalog"] = source_evidence_catalog(
            selected
        )
    else:
        prompt_payload["gui_test_source"] = source
    user_prompt = json.dumps(prompt_payload, indent=2)
    raw_generated = provider.complete_json(
        agent_name="direct_task_spec_generation",
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        output_schema=provider_schema,
    )
    write_json(run_dir / "01_raw_task_spec.json", raw_generated)
    if schema_version == 3:
        assert selected is not None
        generated, evidence_audit = resolve_task_spec_source_locations(
            raw_generated, selected
        )
        write_json(run_dir / "01_evidence_resolution.json", evidence_audit)
    else:
        generated = raw_generated
    write_json(run_dir / "01_generated_task_spec.json", generated)
    write_json(
        run_dir / "01_generation_trace.json",
        {
            "system_prompt": system_prompt,
            "input": {
                "source_test_path": str(gui_test),
                "prompt_payload": prompt_payload,
                "selected_test_symbol": selected.symbol if selected else None,
                "immutable_task_identity": identity,
            },
            "raw_response": raw_generated,
            "canonical_response": generated,
        },
    )
    if generated.get("schema_version") == 3:
        validate_task_spec(generated)
        assert context is not None and selected is not None
        try:
            binding = bind_task_spec_to_context(generated, context, selected)
        except PipelineRuntimeError as error:
            write_json(
                run_dir / "02_context_binding_failure.json",
                {
                    "schema_version": 1,
                    "passed": False,
                    "error": str(error),
                },
            )
            raise
        write_json(run_dir / "02_context_binding.json", binding)
    else:
        binding = None
    result = {
        "schema_version": 1,
        "generated": True,
        "provider": config.provider,
        "task_spec_schema_version": generated.get("schema_version"),
        "actions": len(generated.get("actions", [])),
        "checkpoints": len(generated.get("checkpoints", [])),
        "unresolved": generated.get("unresolved", []),
        "context_binding_passed": (
            binding.get("passed") if binding is not None else None
        ),
        "requires_manual_validation": (
            binding.get("requires_manual_validation")
            if binding is not None
            else None
        ),
        "manual_validation_checkpoint_count": (
            len(binding.get("manual_validation_requirements", []))
            if binding is not None
            else None
        ),
    }
    if args.reference:
        reference = json.loads(args.reference.read_text(encoding="utf-8"))
        comparison = compare_with_reference(generated, reference)
        write_json(
            run_dir
            / (
                "03_reference_comparison.json"
                if binding is not None
                else "02_reference_comparison.json"
            ),
            comparison,
        )
        result["reference_comparison"] = comparison
    write_json(run_dir / "summary.json", result)
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
