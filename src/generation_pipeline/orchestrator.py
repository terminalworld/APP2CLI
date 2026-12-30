from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any, Callable

from generation_pipeline.agents import (
    CLITestGenerationAgent,
    RepairAgent,
    SemanticAlignmentAgent,
)
from generation_pipeline.analysis import StaticAnalysisAgent
from generation_pipeline.catalog import CLICatalogAgent
from generation_pipeline.config import PROJECT_ROOT, PipelineConfig
from generation_pipeline.contracts import CLI_TEST_SPEC_SCHEMA, SEMANTIC_IR_SCHEMA, ContractError
from generation_pipeline.execution import (
    EquivalenceAgent,
    ExecutionAgent,
    SpecValidationAgent,
    TestRenderingAgent,
)
from generation_pipeline.providers import build_provider


def write_json(path: Path, value: Any) -> None:
    path.write_text(
        json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


class MigrationPipeline:
    def __init__(self, config: PipelineConfig):
        self.config = config
        self.provider = build_provider(config, PROJECT_ROOT)
        self.static_agent = StaticAnalysisAgent()
        self.catalog_agent = CLICatalogAgent(
            python_executable=config.python_executable,
            harness_root=config.harness_root,
            working_directory=PROJECT_ROOT,
            timeout_seconds=config.timeout_seconds,
        )
        self.alignment_agent = SemanticAlignmentAgent(self.provider)
        self.generation_agent = CLITestGenerationAgent(self.provider)
        self.repair_agent = RepairAgent(self.provider)
        self.validation_agent = SpecValidationAgent()
        self.rendering_agent = TestRenderingAgent()
        self.execution_agent = ExecutionAgent(config)
        self.equivalence_agent = EquivalenceAgent()

    def create_run_directory(self, run_id: str | None) -> Path:
        if run_id is None:
            timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            run_id = f"{timestamp}_{self.config.provider}"
        if not run_id or any(part in run_id for part in ("/", "\\", "..")):
            raise ValueError("run_id must be a simple directory name")
        run_directory = self.config.output_root / run_id
        run_directory.mkdir(parents=True, exist_ok=False)
        return run_directory

    def validate_with_repair(
        self,
        *,
        artifact_name: str,
        value: dict[str, Any],
        validator: Callable[[dict[str, Any]], None],
        schema: dict[str, Any],
        context: dict[str, Any],
        traces: list[dict[str, Any]],
    ) -> dict[str, Any]:
        for repair_round in range(self.config.max_repair_rounds + 1):
            try:
                validator(value)
                return value
            except ContractError as error:
                if repair_round >= self.config.max_repair_rounds:
                    raise
                repaired = self.repair_agent.run(
                    artifact_name=artifact_name,
                    previous=value,
                    error=str(error),
                    context=context,
                    output_schema=schema,
                )
                traces.append(repaired.trace)
                value = repaired.value
        raise AssertionError("unreachable")

    def run(self, run_id: str | None = None) -> dict[str, Any]:
        run_directory = self.create_run_directory(run_id)
        traces: list[dict[str, Any]] = []
        write_json(run_directory / "00_config.json", self.config.public_dict())
        try:
            static_report = self.static_agent.run(
                self.config.source_gui_test, self.config.gui_observations
            )
            write_json(run_directory / "01_static_report.json", static_report)

            cli_catalog = self.catalog_agent.run()
            write_json(run_directory / "02_cli_catalog.json", cli_catalog)

            alignment = self.alignment_agent.run(static_report, cli_catalog)
            traces.append(alignment.trace)
            semantic_ir = self.validate_with_repair(
                artifact_name="semantic_ir",
                value=alignment.value,
                validator=lambda value: self.validation_agent.validate_semantic(
                    value, static_report, cli_catalog
                ),
                schema=SEMANTIC_IR_SCHEMA,
                context={
                    "static_report": static_report,
                    "cli_catalog": cli_catalog,
                },
                traces=traces,
            )
            write_json(run_directory / "03_semantic_ir.json", semantic_ir)

            generation = self.generation_agent.run(semantic_ir)
            traces.append(generation.trace)
            test_spec = self.validate_with_repair(
                artifact_name="cli_test_spec",
                value=generation.value,
                validator=lambda value: self.validation_agent.validate_test_spec(
                    value, static_report, semantic_ir
                ),
                schema=CLI_TEST_SPEC_SCHEMA,
                context={
                    "static_report": static_report,
                    "semantic_ir": semantic_ir,
                    "cli_catalog": cli_catalog,
                },
                traces=traces,
            )

            execution_result: dict[str, Any] | None = None
            for repair_round in range(self.config.max_repair_rounds + 1):
                write_json(run_directory / "04_cli_test_spec.json", test_spec)
                generated_path = run_directory / "test_generated_cli_migration.py"
                generated_path.write_text(
                    self.rendering_agent.render(test_spec), encoding="utf-8"
                )
                execution_result = self.execution_agent.run(
                    generated_path, run_directory
                )
                write_json(run_directory / "05_execution.json", execution_result)
                if execution_result["passed"]:
                    break
                if repair_round >= self.config.max_repair_rounds:
                    raise RuntimeError(
                        "Generated tests failed after repair budget:\n"
                        + execution_result["stdout"]
                        + execution_result["stderr"]
                    )
                repaired = self.repair_agent.run(
                    artifact_name="cli_test_spec",
                    previous=test_spec,
                    error=execution_result["stdout"]
                    + "\n"
                    + execution_result["stderr"],
                    context={
                        "static_report": static_report,
                        "semantic_ir": semantic_ir,
                        "cli_catalog": cli_catalog,
                    },
                    output_schema=CLI_TEST_SPEC_SCHEMA,
                )
                traces.append(repaired.trace)
                test_spec = repaired.value
                self.validation_agent.validate_test_spec(
                    test_spec, static_report, semantic_ir
                )
            assert execution_result is not None

            equivalence = self.equivalence_agent.run(
                static_report=static_report,
                execution_result=execution_result,
            )
            write_json(run_directory / "06_equivalence.json", equivalence)

            write_json(run_directory / "llm_traces.json", traces)
            summary = {
                "status": "passed",
                "provider": self.config.provider,
                "model": self.config.model,
                "run_directory": str(run_directory),
                "static_metrics": static_report["metrics"],
                "equivalence_metrics": equivalence["metrics"],
                "llm_calls": len(traces),
            }
            write_json(run_directory / "summary.json", summary)
            return summary
        except Exception as error:
            write_json(
                run_directory / "failure.json",
                {"type": type(error).__name__, "message": str(error)},
            )
            if traces:
                write_json(run_directory / "llm_traces.json", traces)
            raise
