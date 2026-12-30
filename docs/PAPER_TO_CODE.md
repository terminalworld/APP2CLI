# Paper-to-Code Map

This document maps the concepts of the paper (Section 2, Figure 2, and
Algorithm 1) to the implementation. Paths are relative to `src/`. The paper
describes roles; the implementation realizes some roles with several classes
and with deterministic validators, so a role does not always correspond to a
single class of the same name.

## Phase I: GUI Semantic Specification Construction

| Paper concept | Module | Entry point |
|---|---|---|
| GUI entry-point identification | `generation_pipeline/apps/godot/gui_trigger_inventory.py` | `scan_gui_triggers` |
| Trigger-handler-effect paths | `generation_pipeline/apps/godot/lightweight_reverse_binding.py` | `bind_triggers_to_commits` |
| Functionality-level semantics | `generation_pipeline/apps/godot/action_card_generator.py` | `generate_action_cards` |
| GUI intent extraction | `generation_pipeline/adaptive_agents.py` | `ObligationAnalysisAgent`, `SemanticIntentAgent` |
| Semantic specification | `generation_pipeline/task_spec.py`, `generation_pipeline/semantic_intents.py` | `validate_task_spec`, `validate_semantic_intents` |
| Task specification extraction (LibreOffice) | `writer_harness/task_spec_generator.py`, `generation_pipeline/apps/libreoffice/task_specs.py` | `main`, `WriterTaskSpecBatchRunner` |

Godot is shown as a representative application. Each application has its own
trigger inventory and source analysis under `generation_pipeline/apps/<app>/`.

## Phase II: Skill-Guided CLI Template Construction

| Paper concept | Module | Entry point |
|---|---|---|
| Skill guidance | `../skills/command-generation/SKILL.md` | construction rules |
| Public-interface matching | `generation_pipeline/adaptive_agents.py` | `CapabilityMatchingAgent` |
| UNO interface planning | `generation_pipeline/adaptive_agents.py` | `UNOPropertyPlanAgent` |
| Template construction context | `generation_pipeline/synthesis_context.py` | `build_command_synthesis_context` |
| Outcome-blind construction context | `generation_pipeline/synthesis_context.py` | `build_outcome_blind_command_synthesis_context` |
| Parameter and template contracts | `generation_pipeline/adaptive_contracts.py` | capability and command-specification contracts |
| Public-interface bindings | `generation_pipeline/apps/libreoffice/app_registry.py` | UNO capability implementations |

The skill refers to a semantic specification as a UIR operation. In the
experiments, the skill was supplied to the Codex CLI agent by pointing the
task prompt to `skills/command-generation/SKILL.md`.

## Phase III: Cooperating Agent Command Generation

| Paper concept | Module | Entry point |
|---|---|---|
| Generation task specification | `generation_pipeline/synthesis_context.py` | `build_command_synthesis_context` |
| Gener role | `generation_pipeline/adaptive_agents.py` | `CommandImplementationAgent`, `CommandGenerationAgent` |
| Valid role | `generation_pipeline/generated_implementation.py`, `generation_pipeline/command_extension.py` | `GeneratedImplementationValidationAgent`, `CommandValidationAgent` |
| Command rendering | `generation_pipeline/generated_implementation.py` | `GeneratedImplementationRenderer` |
| Command execution | `generation_pipeline/generated_implementation.py` | `GeneratedImplementationExecutor` |
| Generation-validation scheduling | `generation_pipeline/upstream_gates.py` | `run_obligation_routed_generation_summary` |

## Worked example: cell merging (Figure 2)

The cell-merging example is implemented in
`generation_pipeline/apps/libreoffice/app_registry.py`:

- `LibreOfficeCalcUNOConnector.capability_catalog` declares the
  `spreadsheet.range.merge_cells` capability and its `content_handling`
  argument (`move_to_first_cell`, `keep_contents`).
- `LibreOfficeCalcUNOConnector.execute` implements the capability; the
  `move_to_first_cell` branch reads the non-empty values, clears the other
  cells, writes the combined content to the first cell, and merges the range.

## Entry points

- `scripts/run_single_intent.py` runs the three phases for one task
  specification with exactly one semantic intent.
- `scripts/run_phase_b_task_specs.py` extracts task specifications for a
  cohort of source GUI tests.
- `scripts/run_phase_c_gui.py` executes the source GUI tests and records GUI
  evidence.
- `scripts/run_batch_generation.py` runs capability resolution, command
  generation, and validation for the batch through
  `run_obligation_routed_generation_summary`.
