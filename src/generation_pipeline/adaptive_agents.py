from __future__ import annotations

from typing import Any

from generation_pipeline.adaptive_contracts import (
    ADAPTIVE_CLI_TEST_SPEC_SCHEMA,
    ADAPTIVE_CLI_TEST_SPEC_SCHEMA_V2,
    CAPABILITY_DECISION_SCHEMA,
    COMMAND_EXTENSION_SPEC_SCHEMA,
    COMMAND_EXTENSION_SPEC_SCHEMA_V2,
    expected_extension_argv,
    missing_capabilities,
    task_target_literals,
)
from generation_pipeline.agents import AgentResult, run_agent
from generation_pipeline.generated_implementation import COMMAND_IMPLEMENTATION_SCHEMA
from generation_pipeline.uno_property_plan import UNO_PROPERTY_PLAN_SCHEMA
from generation_pipeline.obligations import OBLIGATION_ANALYSIS_SCHEMA
from generation_pipeline.observation_plans import OBSERVATION_PLAN_SCHEMA
from generation_pipeline.providers import LLMProvider
from generation_pipeline.semantic_intents import SEMANTIC_INTENT_SCHEMA
from .semantic_cli_test import SEMANTIC_CLI_TEST_SCHEMA
from generation_pipeline.runtime import default_operation_registry


class CapabilityMatchingAgent:
    SYSTEM_PROMPT = """\
For every source action, decide whether the supplied CLI catalog already has a
semantically equivalent Writer command. Preserve task_id, action order,
action_id, and capability exactly. Use status 'existing' only when a concrete
catalog command can perform the complete action; then existing_argv must start
with ["--project", "{project}", "writer", "<known-command>"]. Otherwise use
status 'missing' and existing_argv null. Do not treat blank table creation as
cell editing. Return only the structured decision."""

    def __init__(self, provider: LLMProvider):
        self.provider = provider

    def run(
        self, task_spec: dict[str, Any], cli_catalog: dict[str, Any]
    ) -> AgentResult:
        return run_agent(
            self.provider,
            agent_name="capability_matching",
            system_prompt=self.SYSTEM_PROMPT,
            payload={"task_spec": task_spec, "cli_catalog": cli_catalog},
            output_schema=CAPABILITY_DECISION_SCHEMA,
        )


class ObligationAnalysisAgent:
    SYSTEM_PROMPT = """\
Create checkpoint-centered test obligations from the complete source Task Spec.
Return every source checkpoint exactly once and in source order. Link each
checkpoint to the source actions required to establish the state it asserts;
preserve action order and never invent an action ID. Actions that establish no
checkpoint may appear only in setup_action_ids. Classify each obligation using
exactly one of two labels: semantic_obligation when the checkpoint observes
persistent document or application semantics, or gui_specific_obligation when
it observes a window, dialog, control, widget, tab, button, or other presentation
state. Classify by the checkpoint being asserted, not by whether a preceding
gesture happens to change a document. If the source does not support a complete
binary classification, return status classification_failed, a concise reason,
and empty obligations/setup_action_ids. Do not omit checkpoints, create a third
label, rewrite expected values, or propose manual verification."""

    def __init__(self, provider: LLMProvider):
        self.provider = provider

    def run(self, task_spec: dict[str, Any]) -> AgentResult:
        return run_agent(
            self.provider,
            agent_name="obligation_analysis",
            system_prompt=self.SYSTEM_PROMPT,
            payload={"task_spec": task_spec},
            output_schema=OBLIGATION_ANALYSIS_SCHEMA,
        )


class SemanticIntentAgent:
    SYSTEM_PROMPT = """\
Derive semantic intents from checkpoint-centered obligations. An intent describes
the persistent application or document state transition implemented by one or
more GUI gestures; it is not a sequence of clicks. Preserve every semantic
obligation exactly once and in order, and list every GUI-specific obligation in
gui_specific_obligation_ids. Group semantic obligations only when they share the
same source actions and state-changing purpose. source_action_ids must retain all
actions linked to the grouped obligations, including GUI gestures as provenance.
Bind only semantically meaningful parameters by referencing an existing source
action and argument name; do not copy or invent argument values. checkpoint_ids
must exactly match the grouped obligations. Do not include expected values,
implementation code, CLI argv, a third obligation type, or manual validation.
If the evidence cannot support a complete derivation, return derivation_failed
with one concise reason and no intents."""

    def __init__(self, provider: LLMProvider):
        self.provider = provider

    def run(
        self,
        task_spec: dict[str, Any],
        obligation_analysis: dict[str, Any],
    ) -> AgentResult:
        return run_agent(
            self.provider,
            agent_name="semantic_intent",
            system_prompt=self.SYSTEM_PROMPT,
            payload={
                "task_spec": task_spec,
                "obligation_analysis": obligation_analysis,
            },
            output_schema=SEMANTIC_INTENT_SCHEMA,
        )


class ObservationPlanningAgent:
    SYSTEM_PROMPT = """\
Plan where to observe each Semantic Intent in the unchanged source GUI test.
For every intent, partition its source_action_ids into prerequisite actions and
transition actions. Transition actions are the smallest ordered subset that
actually causes the intent's persistent semantic state change; prerequisites
only establish context. Bind pre_anchor_action_id to the first transition
action and post_anchor_checkpoint_id to an original semantic checkpoint reached
after that transition. Preserve every intent and checkpoint exactly in order.
Do not return source lines, Python expressions, code, expected values, GUI-
specific checkpoints, sleeps, or a third obligation category. If no trustworthy
boundary exists, return observation_plan_unsupported for that intent with a
concise reason and empty action/anchor fields."""

    def __init__(self, provider: LLMProvider):
        self.provider = provider

    def run(
        self,
        *,
        task_spec: dict[str, Any],
        obligation_analysis: dict[str, Any],
        semantic_intents: dict[str, Any],
        evidence_resolution: dict[str, Any],
    ) -> AgentResult:
        return run_agent(
            self.provider,
            agent_name="observation_planning",
            system_prompt=self.SYSTEM_PROMPT,
            payload={
                "task_spec": task_spec,
                "obligation_analysis": obligation_analysis,
                "semantic_intents": semantic_intents,
                "source_locations": evidence_resolution,
            },
            output_schema=OBSERVATION_PLAN_SCHEMA,
        )


class CommandImplementationAgent:
    SYSTEM_PROMPT = """\
Generate one generic CLI implementation for the supplied semantic intent, not
one command per GUI click. When generation_evidence_policy is
outcome_blind_external_knowledge_v1, use only source actions, bound arguments,
the declared project model, and supplied official command/interface knowledge.
GUI pre/post states and checkpoint expected values are intentionally withheld;
do not request, infer, or reconstruct them. Return unsupported when those
outcome-blind inputs do not establish a complete implementation.

For generated output, preserve parameter names/types from bound_arguments and
provide canonical string choices that include the source value; add a genuine
alternate choice when meaningful. Cite every required source-action/interface
evidence ID and any official command evidence actually used.
implementation_source must contain exactly one pure
function named apply(project, arguments). It may mutate the in-memory project
and return a JSON result object. It must not import modules, access files or
network, start processes, use dunder attributes, call eval/exec, embed source
argument values or expected checkpoint values, or reproduce GUI dialogs.
Follow the supplied project_model_schema exactly; do not invent root fields or
element locations that are not present in that schema.
Read every declared parameter through arguments["name"]. Do not emit shell or
Markdown. If application APIs, scripts, dialogs, or unavailable interfaces are
required, return unsupported honestly. An unsupported result must use exactly
status="unsupported", a non-empty failure_reason, command_name="", parameters=[],
implementation_source="", and genericity.parameterized_behavior=false; never
attach suggested or partial executable content to an unsupported result."""

    def __init__(self, provider: LLMProvider):
        self.provider = provider

    def run(
        self,
        *,
        task_id: str,
        intent: dict[str, Any],
        context: dict[str, Any],
        forbidden_literals: list[str],
    ) -> AgentResult:
        sanitized_intent = {
            key: intent[key]
            for key in (
                "intent_id",
                "capability",
                "operation",
                "bound_arguments",
                "source_actions",
            )
            if key in intent
        }
        return run_agent(
            self.provider,
            agent_name="command_implementation",
            system_prompt=self.SYSTEM_PROMPT,
            payload={
                "task_id": task_id,
                "semantic_intent_without_expected_values": sanitized_intent,
                "synthesis_context": context,
            },
            output_schema=COMMAND_IMPLEMENTATION_SCHEMA,
        )


class UNOPropertyPlanAgent:
    SYSTEM_PROMPT = """\
Generate one generic declarative LibreOffice UNO property plan from the supplied
intent contract, same-version source/IDL knowledge, and runtime reflection.
Use only these primitives: property, get_by_name, get_by_argument,
set_property, condition, get_property, and swap_properties. Preserve the
declared intent parameters and make every state-changing value depend on a
runtime parameter. Use a lowercase kebab-case command_name. A string parameter
used only by get_by_argument may have empty choices to represent an open target
selector; a parameter used by set_property must enumerate and map every supported
choice. Ground every path, name, and property in the supplied
knowledge and runtime reflection; do not emit Python, shell, UNO method calls,
dispatch commands, GUI actions, or unknown fields.

The schema represents a parameter mapping as an array such as
[{"choice": "choice_a", "value": true}, {"choice": "choice_b", "value": false}].
It represents a conditional coupled update as
{"operation": "condition", "predicate": {"any": [{"all": [atoms]}]},
 "then": [{"operation": "swap_properties",
            "properties": ["PropertyA", "PropertyB"]}], "else": []}.
These are shape examples only: replace every choice and property with grounded
symbols from the supplied evidence, and use no literal from the examples.

The payload intentionally omits checkpoint expected values and GUI post-state.
Do not infer or reproduce those hidden validation values. A mapped semantic
choice may use literal values only when the same-version IDL/source semantics
support the complete mapping, including a genuine alternate choice. Cite
runtime_reflection and the relevant supplied evidence IDs. If the complete
source operation cannot be represented by the allowed primitives, return an
unsupported result with no executable target, operations, observer, or
parameters."""

    def __init__(self, provider: LLMProvider):
        self.provider = provider

    def run(
        self,
        *,
        task_id: str,
        intent: dict[str, Any],
        knowledge: dict[str, Any],
        runtime_reflection: dict[str, Any],
    ) -> AgentResult:
        sanitized_intent = {
            key: intent[key]
            for key in (
                "intent_id",
                "capability",
                "operation",
                "bound_arguments",
                "source_actions",
            )
            if key in intent
        }
        return run_agent(
            self.provider,
            agent_name="uno_property_plan",
            system_prompt=self.SYSTEM_PROMPT,
            payload={
                "task_id": task_id,
                "semantic_intent_without_expected_values": sanitized_intent,
                "external_knowledge": knowledge,
                "runtime_reflection": runtime_reflection,
            },
            output_schema=UNO_PROPERTY_PLAN_SCHEMA,
        )


class SemanticCLITestGenerationAgent:
    SYSTEM_PROMPT = """\
Generate a declarative CLI test only from the supplied intent command that has
already passed live GUI/CLI semantic equivalence. Copy the approved action_id,
runner, and argv exactly. Preserve every supplied source checkpoint exactly once
and in order with expected true. Do not emit code, shell, setup, additional
assertions, GUI-specific obligations, or weakened expectations."""

    def __init__(self, provider: LLMProvider):
        self.provider = provider

    def run(
        self,
        *,
        task_id: str,
        approved_action: dict[str, Any],
        source_checkpoints: list[dict[str, Any]],
        action_equivalence: dict[str, Any],
    ) -> AgentResult:
        return run_agent(
            self.provider,
            agent_name="semantic_cli_test",
            system_prompt=self.SYSTEM_PROMPT,
            payload={
                "task_id": task_id,
                "approved_action": approved_action,
                "source_checkpoints": source_checkpoints,
                "action_equivalence": action_equivalence,
            },
            output_schema=SEMANTIC_CLI_TEST_SCHEMA,
        )


class CommandGenerationAgent:
    SYSTEM_PROMPT = """\
Design a generic declarative CLI extension for every unique missing capability
in first-occurrence order. You may choose only the safe operation mappings in
the supplied safe_operation_mappings object and must copy operation_type,
command_name, argument_names, and coordinate_base exactly. The spec must not include any
task-specific document name, entity, or concrete action value supplied in the
target_specific_literals list. Set task_specific_literals_embedded to false and
give genericity evidence. extension_id must use lowercase letters, digits, and
underscores only, starting with a letter. Do not emit source code or shell."""

    GENERIC_SYSTEM_PROMPT = """\
For every unique missing capability in first-occurrence order, decide whether
it can be expressed by the supplied cli_anything_document_patch_v1 backend.
This backend selects one item from the Writer document model content array and
sets one or more nested fields from runtime command parameters. It cannot open
or inspect dialogs, click controls, run scripts, wait for asynchronous UI
events, or represent transient controller state. Return status unrepresentable
honestly for such capabilities, with null command_name/selector and empty
parameters/mutations. For a generated operation, preserve every action
argument in its original order, infer its JSON value type, use a safe generic
command name, select content items with field filters, and make every
non-index parameter drive a mutation through value_argument. Concrete source
action values must remain runtime parameters; choices may enumerate at least
two genuinely general allowed values. Never emit source code, shell, setup,
expected test values, or task-specific document text. Return only the
structured command extension."""

    GENERIC_BACKEND_CONTRACT = {
        "backend": "cli_anything_document_patch_v1",
        "document_model": {
            "root_type": "writer",
            "selectable_collection": ["content"],
            "common_item_shapes": [
                {
                    "type": "paragraph",
                    "fields": ["text", "style"],
                    "style_fields": ["alignment"],
                },
                {
                    "type": "heading",
                    "fields": ["text", "style", "style_name", "level"],
                    "style_fields": ["alignment"],
                },
                {
                    "type": "table",
                    "fields": ["rows", "cols", "data", "style"],
                },
            ],
        },
        "selector": {
            "collection_path": ["content"],
            "filters": "one or more field_path + allowed_values records",
            "index_argument": "an integer action argument",
            "coordinate_base": [0, 1],
        },
        "mutation": {
            "operation": "set",
            "form": "field_path receives the runtime value_argument",
            "forbidden": ["entity type replacement", "literal values"],
        },
    }

    def __init__(self, provider: LLMProvider):
        self.provider = provider

    def run(
        self,
        task_spec: dict[str, Any],
        capability_decision: dict[str, Any],
    ) -> AgentResult:
        missing = missing_capabilities(capability_decision, task_spec)
        registered = default_operation_registry().safe_mappings()
        use_generic_backend = any(capability not in registered for capability in missing)
        if use_generic_backend:
            return run_agent(
                self.provider,
                agent_name="generic_command_generation",
                system_prompt=self.GENERIC_SYSTEM_PROMPT,
                payload={
                    "task_id": task_spec["task_id"],
                    "actions": [
                        action
                        for action in task_spec["actions"]
                        if action["capability"] in missing
                    ],
                    "missing_capabilities": missing,
                    "target_specific_literals": task_target_literals(task_spec),
                    "backend_contract": self.GENERIC_BACKEND_CONTRACT,
                },
                output_schema=COMMAND_EXTENSION_SPEC_SCHEMA_V2,
            )
        return run_agent(
            self.provider,
            agent_name="command_generation",
            system_prompt=self.SYSTEM_PROMPT,
            payload={
                "task_id": task_spec["task_id"],
                "target_specific_literals": task_target_literals(task_spec),
                "capability_decision": capability_decision,
                "safe_operation_mappings": (
                    default_operation_registry().safe_mappings()
                ),
            },
            output_schema=COMMAND_EXTENSION_SPEC_SCHEMA,
        )


class AdaptiveCLITestGenerationAgent:
    SYSTEM_PROMPT = """\
Generate a declarative CLI test only from commands that passed the supplied
live action-equivalence report. Preserve every source action in exact order and
copy every approved runner and argv field exactly (legacy inputs may instead
use extension_argv). Preserve every source checkpoint in
exact order with expected true. Do not emit Python, shell, setup, export, new
assertions, or weakened expectations."""

    def __init__(self, provider: LLMProvider):
        self.provider = provider

    def run(
        self,
        task_spec: dict[str, Any],
        action_equivalence: dict[str, Any],
        capability_decision: dict[str, Any] | None = None,
        extension_spec: dict[str, Any] | None = None,
    ) -> AgentResult:
        if capability_decision is None:
            approved_actions = [
                {
                    "action_id": action["action_id"],
                    "extension_argv": expected_extension_argv(action),
                }
                for action in task_spec["actions"]
            ]
            output_schema = ADAPTIVE_CLI_TEST_SPEC_SCHEMA
        else:
            decisions = {
                record["action_id"]: record
                for record in capability_decision["actions"]
            }
            approved_actions = []
            for action in task_spec["actions"]:
                decision = decisions[action["action_id"]]
                approved_actions.append(
                    {
                        "action_id": action["action_id"],
                        "runner": (
                            "baseline_cli"
                            if decision["status"] == "existing"
                            else "generated_extension"
                        ),
                        "argv": (
                            decision["existing_argv"]
                            if decision["status"] == "existing"
                            else expected_extension_argv(action, extension_spec)
                        ),
                    }
                )
            output_schema = ADAPTIVE_CLI_TEST_SPEC_SCHEMA_V2
        return run_agent(
            self.provider,
            agent_name="adaptive_cli_test_generation",
            system_prompt=self.SYSTEM_PROMPT,
            payload={
                "task_id": task_spec["task_id"],
                "approved_actions": approved_actions,
                "source_checkpoints": task_spec["checkpoints"],
                "action_equivalence": action_equivalence,
            },
            output_schema=output_schema,
        )
