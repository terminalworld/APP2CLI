from __future__ import annotations

from dataclasses import dataclass
import json
from typing import Any

from generation_pipeline.contracts import CLI_TEST_SPEC_SCHEMA, SEMANTIC_IR_SCHEMA
from generation_pipeline.providers import LLMProvider


@dataclass
class AgentResult:
    value: dict[str, Any]
    trace: dict[str, Any]


def run_agent(
    provider: LLMProvider,
    *,
    agent_name: str,
    system_prompt: str,
    payload: dict[str, Any],
    output_schema: dict[str, Any],
) -> AgentResult:
    user_prompt = json.dumps(payload, indent=2, sort_keys=True)
    value = provider.complete_json(
        agent_name=agent_name,
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        output_schema=output_schema,
    )
    return AgentResult(
        value=value,
        trace={
            "agent": agent_name,
            "system_prompt": system_prompt,
            "input": payload,
            "response": value,
        },
    )


class SemanticAlignmentAgent:
    SYSTEM_PROMPT = """\
Map each GUI test to one semantic domain operation and one CLI action command.
Treat the supplied obligations and expected values as immutable ground truth.
Use only commands and flags visible in the CLI catalog. The command argv must
start exactly with ["--project", "{project}", "writer", "<command>"]. The
runtime already supplies Python, -m, the CLI module, and --json: never include
those tokens. The command must contain no setup or export command. Preserve
every case and obligation; report unsupported obligations honestly. Confidence
is a number from 0 to 1. Source fields should cite the supplied GUI assertion
or record expression."""

    def __init__(self, provider: LLMProvider):
        self.provider = provider

    def run(
        self, static_report: dict[str, Any], cli_catalog: dict[str, Any]
    ) -> AgentResult:
        return run_agent(
            self.provider,
            agent_name="semantic_alignment",
            system_prompt=self.SYSTEM_PROMPT,
            payload={
                "static_report": static_report,
                "cli_catalog": cli_catalog,
            },
            output_schema=SEMANTIC_IR_SCHEMA,
        )


class CLITestGenerationAgent:
    SYSTEM_PROMPT = """\
Generate a declarative CLI test specification from the approved Semantic IR.
Do not emit Python or shell. Use argument arrays only. Setup must create a
Writer project at {project} and start with ["document", "new"], without
--project. action_argv must exactly copy the aligned command. export_argv must
start with ["--project", "{project}", "export", "render", "{artifact}"] and
select preset odt with overwrite. The runtime supplies Python, module, and
--json; never include them. Emit one CLI JSON assertion and one ODT artifact
assertion for every obligation, with the exact expected value. CLI JSON uses
path 'type' for semantic_type; artifact state uses path 'semantic_type'. Use
the remaining obligation names as their paths."""

    def __init__(self, provider: LLMProvider):
        self.provider = provider

    def run(self, semantic_ir: dict[str, Any]) -> AgentResult:
        return run_agent(
            self.provider,
            agent_name="cli_test_generation",
            system_prompt=self.SYSTEM_PROMPT,
            payload={"semantic_ir": semantic_ir},
            output_schema=CLI_TEST_SPEC_SCHEMA,
        )


class RepairAgent:
    SYSTEM_PROMPT = """\
Repair the supplied structured response using the deterministic validation or
execution error. Preserve all immutable source obligations and use only the
provided CLI catalog. Return a complete replacement object matching the output
schema, not a patch or explanation."""

    def __init__(self, provider: LLMProvider):
        self.provider = provider

    def run(
        self,
        *,
        artifact_name: str,
        previous: dict[str, Any],
        error: str,
        context: dict[str, Any],
        output_schema: dict[str, Any],
    ) -> AgentResult:
        return run_agent(
            self.provider,
            agent_name=f"repair_{artifact_name}",
            system_prompt=self.SYSTEM_PROMPT,
            payload={
                "artifact": artifact_name,
                "previous_response": previous,
                "error": error,
                "context": context,
            },
            output_schema=output_schema,
        )
