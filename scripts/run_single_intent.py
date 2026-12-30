from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from generation_pipeline.adaptive_agents import (
    CommandImplementationAgent,
    ObligationAnalysisAgent,
    SemanticCLITestGenerationAgent,
    SemanticIntentAgent,
)
from generation_pipeline.adaptive_test_execution import (
    AdaptiveCLITestRenderer,
)
from generation_pipeline.catalog import CLICatalogAgent
from generation_pipeline.config import PipelineConfig
from generation_pipeline.generated_implementation import (
    GeneratedImplementationRenderer,
    GeneratedImplementationValidationAgent,
    materialize_command_arguments,
    validate_command_implementation,
)
from generation_pipeline.obligations import (
    materialize_obligation_analysis,
    validate_obligation_analysis,
)
from generation_pipeline.providers import ReplayProvider, build_provider
from generation_pipeline.semantic_cli_test import (
    validate_semantic_cli_test,
)
from generation_pipeline.semantic_intents import (
    materialize_semantic_intents,
    validate_semantic_intents,
)
from generation_pipeline.synthesis_context import (
    build_command_synthesis_context,
    implementation_forbidden_literals,
)
from generation_pipeline.task_spec import validate_task_spec
from generation_pipeline.test_level_equivalence import (
    run_test_level_equivalence,
)


RUN_ROOT = PROJECT_ROOT / "runs" / "single_intent"
CONFIG = PROJECT_ROOT / "configs" / "pipeline_config.json"


def write_json(path: Path, value: Any) -> None:
    path.write_text(
        json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def require_run_id(value: str) -> str:
    if not value.replace("_", "").isalnum():
        raise argparse.ArgumentTypeError(
            "run id must contain only letters, numbers, and underscores"
        )
    return value


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run-id", required=True, type=require_run_id)
    parser.add_argument(
        "--provider",
        choices=("codex_cli", "openai_compatible", "replay"),
    )
    parser.add_argument("--model")
    parser.add_argument("--config", type=Path, default=CONFIG)
    parser.add_argument("--task-spec", type=Path, required=True)
    parser.add_argument("--gui-observations", type=Path, required=True)
    parser.add_argument("--verifier", type=Path, required=True)
    parser.add_argument("--replay-dir", type=Path)
    args = parser.parse_args()
    config = PipelineConfig.load(
        args.config, provider=args.provider, model=args.model
    )
    if config.provider == "replay" and args.replay_dir is None:
        parser.error("the replay provider requires --replay-dir")

    run_dir = RUN_ROOT / args.run_id
    run_dir.mkdir(parents=True, exist_ok=False)
    task_spec_path = args.task_spec.resolve()
    gui_observations_path = args.gui_observations.resolve()
    verifier = args.verifier.resolve()
    task_spec = json.loads(task_spec_path.read_text(encoding="utf-8"))
    gui_observations = json.loads(
        gui_observations_path.read_text(encoding="utf-8")
    )
    validate_task_spec(task_spec)

    provider = (
        ReplayProvider(args.replay_dir.resolve())
        if config.provider == "replay"
        else build_provider(config, PROJECT_ROOT)
    )
    write_json(
        run_dir / "00_config.json",
        {
            "schema_version": 1,
            "started_at": datetime.now(timezone.utc).isoformat(),
            "provider": config.provider,
            "model": config.model,
            "replay_is_empirical_llm_evidence": (
                False if config.provider == "replay" else None
            ),
            "task_spec": str(task_spec_path),
            "task_spec_sha256": sha256(task_spec_path),
            "gui_observations": str(gui_observations_path),
            "gui_observations_sha256": sha256(gui_observations_path),
            "verifier": str(verifier),
        },
    )

    catalog = CLICatalogAgent(
        python_executable=config.python_executable,
        harness_root=config.harness_root,
        working_directory=PROJECT_ROOT,
        timeout_seconds=config.timeout_seconds,
    ).run()
    write_json(run_dir / "01_cli_catalog.json", catalog)

    obligation_result = ObligationAnalysisAgent(provider).run(task_spec)
    write_json(run_dir / "02_obligation_analysis_raw.json", obligation_result.value)
    write_json(run_dir / "02_obligation_analysis_trace.json", obligation_result.trace)
    validate_obligation_analysis(obligation_result.value, task_spec)
    obligations = materialize_obligation_analysis(
        obligation_result.value, task_spec
    )
    write_json(run_dir / "02_obligation_analysis.json", obligations)
    if obligations["status"] != "classified":
        raise RuntimeError("source obligations could not be classified")

    intent_result = SemanticIntentAgent(provider).run(
        task_spec, obligation_result.value
    )
    write_json(run_dir / "03_semantic_intents_raw.json", intent_result.value)
    write_json(run_dir / "03_semantic_intents_trace.json", intent_result.trace)
    validate_semantic_intents(
        intent_result.value, task_spec, obligation_result.value
    )
    intents = materialize_semantic_intents(
        intent_result.value, task_spec, obligation_result.value
    )
    write_json(run_dir / "03_semantic_intents.json", intents)
    if intents["status"] != "derived" or len(intents["intents"]) != 1:
        raise RuntimeError("this entry point requires exactly one semantic intent")
    intent = intents["intents"][0]

    context_bundle = build_command_synthesis_context(
        task_spec=task_spec,
        obligation_analysis=obligation_result.value,
        semantic_intents=intent_result.value,
        cli_catalog=catalog,
        gui_observations=gui_observations,
    )
    write_json(run_dir / "04_command_synthesis_context.json", context_bundle)
    context = context_bundle["intents"][0]
    if context["gui_evidence"]["complete"] is not True:
        raise RuntimeError("the supplied GUI observations lack live GUI action evidence")

    implementation_result = CommandImplementationAgent(provider).run(
        task_id=task_spec["task_id"],
        intent=intent,
        context=context,
        forbidden_literals=implementation_forbidden_literals(task_spec),
    )
    write_json(
        run_dir / "05_command_implementation.json", implementation_result.value
    )
    write_json(
        run_dir / "05_command_implementation_trace.json",
        implementation_result.trace,
    )
    validate_command_implementation(
        implementation_result.value,
        task_spec=task_spec,
        intent=intent,
        context=context,
    )
    if implementation_result.value["status"] != "generated":
        raise RuntimeError(
            "model reported that the semantic intent cannot be implemented"
        )
    extension = GeneratedImplementationRenderer().write(
        implementation_result.value, run_dir / "06_generated_cli.py"
    )

    command_validation = GeneratedImplementationValidationAgent(
        config.python_executable,
        verifier,
        timeout_seconds=config.timeout_seconds,
    ).run(
        spec=implementation_result.value,
        task_spec=task_spec,
        intent=intent,
        context=context,
        extension=extension,
        output_directory=run_dir / "07_command_validation",
    )
    write_json(run_dir / "07_command_validation.json", command_validation)
    if command_validation["passed"] is not True:
        raise RuntimeError("generated CLI command failed independent validation")

    approved_action = {
        "action_id": intent["intent_id"],
        "runner": "generated_implementation",
        "argv": materialize_command_arguments(
            implementation_result.value, intent
        ),
    }
    cli_test_result = SemanticCLITestGenerationAgent(provider).run(
        task_id=task_spec["task_id"],
        approved_action=approved_action,
        source_checkpoints=intent["source_checkpoints"],
        action_equivalence=command_validation["action_equivalence"],
    )
    write_json(run_dir / "08_cli_test_spec.json", cli_test_result.value)
    write_json(run_dir / "08_cli_test_trace.json", cli_test_result.trace)
    validate_semantic_cli_test(
        cli_test_result.value,
        task_spec=task_spec,
        intent=intent,
        implementation_spec=implementation_result.value,
        action_equivalence=command_validation["action_equivalence"],
    )

    execution_result_path = run_dir / "09_cli_test_execution.json"
    generated_test = AdaptiveCLITestRenderer().write(
        run_dir / "09_generated_cli_test.py",
        project_root=PROJECT_ROOT,
        python_executable=config.python_executable,
        harness_root=config.harness_root,
        extension=extension,
        seed_artifact=Path(context["gui_evidence"]["records"][0]["seed_artifact"]),
        verifier=verifier,
        task_spec=task_spec,
        cli_test_spec=cli_test_result.value,
        output_directory=run_dir / "09_cli_test_output",
        result_path=execution_result_path,
        timeout_seconds=config.timeout_seconds,
    )
    completed = subprocess.run(
        [
            str(config.python_executable),
            "-m",
            "pytest",
            "-q",
            str(generated_test),
        ],
        cwd=PROJECT_ROOT,
        text=True,
        capture_output=True,
        timeout=config.timeout_seconds,
        check=False,
    )
    write_json(
        run_dir / "09_pytest_execution.json",
        {
            "argv": [
                str(config.python_executable),
                "-m",
                "pytest",
                "-q",
                str(generated_test),
            ],
            "returncode": completed.returncode,
            "stdout": completed.stdout,
            "stderr": completed.stderr,
        },
    )
    if completed.returncode != 0 or not execution_result_path.is_file():
        raise RuntimeError("generated CLI test did not pass")
    cli_execution = json.loads(
        execution_result_path.read_text(encoding="utf-8")
    )

    equivalence = run_test_level_equivalence(
        task_spec=task_spec,
        cli_test_spec=cli_test_result.value,
        gui_artifact=Path(context["gui_evidence"]["records"][-1]["artifact"]),
        cli_artifact=Path(cli_execution["artifact"]),
        verifier=verifier,
        python_executable=config.python_executable,
        harness_root=config.harness_root,
        mutant_directory=run_dir / "10_mutants",
    )
    write_json(run_dir / "10_test_equivalence_and_mutation.json", equivalence)

    summary = {
        "schema_version": 1,
        "task_id": task_spec["task_id"],
        "provider": config.provider,
        "passed": equivalence["passed"],
        "metrics": {
            "source_actions": len(task_spec["actions"]),
            "source_checkpoints": len(task_spec["checkpoints"]),
            "semantic_obligations": obligations["metrics"][
                "semantic_obligations"
            ],
            "gui_specific_obligations": obligations["metrics"][
                "gui_specific_obligations"
            ],
            "semantic_intents": intents["metrics"]["semantic_intents"],
            "command_validation": command_validation["metrics"],
            "cli_test_checkpoints": cli_execution["metrics"],
            "behavior_mutation": equivalence["mutation"]["metrics"],
            "oracle_mutation": equivalence["oracle_weakening"]["metrics"],
            "llm_invocations": 4,
            "manual_artifact_edits": 0,
        },
    }
    write_json(run_dir / "summary.json", summary)
    print(json.dumps(summary, indent=2, sort_keys=True))
    if summary["passed"] is not True:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
