---
name: command-generation
description: Generate a general executable CLI command artifact from a frozen GUI semantic operation or its permitted raw source evidence. Use only for APP2CLI command generation, not test generation, evaluation, repair from outcomes, or case-specific scripting.
---

# APP2CLI Command Generation

Produce one schema-conforming generation artifact from the supplied frozen input. Read [references/output-contract.md](references/output-contract.md) before generating.

## Input gate

Use only the material mounted in the current generation workspace:

- application/runtime identity;
- either a frozen UIR operation or the permitted pre-UIR source-evidence unit;
- supplied same-version source, official interface documentation, runtime reflection, or capability catalog;
- the generic output schema.

Do not search for or read hidden intent ledgers, expected GUI post-state, source assertion values, checkpoints, verifier outcomes, mutations, certificates, historical commands / CLI Tests, or another treatment's output. If a required semantic fact is absent, return a structured terminal instead of reconstructing it from forbidden evidence.

## Workflow

1. Identify each persistent state-changing operation supported by the allowed input. Treat a sequence of GUI gestures with one persistent purpose as one operation; do not emit one command per click.
2. Preserve source-backed preconditions, target object semantics, parameter names and parameter types. For pre-UIR input, derive only what the supplied source/interface evidence establishes; one input may yield multiple command entries.
3. Resolve the operation against the supplied existing capability catalog. Reuse a command only when it implements the complete operation.
4. Otherwise, use a documented public interface available to the application, such as an official CLI, public automation API, UNO, scripting endpoint, or supported project/model API. Do not edit opaque artifacts, automate GUI controls, or depend on private implementation hooks.
5. Emit a parameterized CLI template, typed parameter contract, concrete instantiation manifest, and executable implementation. Every target-dependent value must flow from a declared parameter; do not hard-code the frozen source instance as a special branch.
6. Keep implementation routing general: dispatch by application substrate, capability, data shape, or lifecycle only. Never branch on source ID, intent ID, case ID, expected result, or observed outcome.
7. Cite the supplied source/interface evidence used. If the evidence cannot justify a complete public-interface implementation, emit `unsupported` or another schema-defined terminal with no partial executable payload.

## Completion boundary

Return exactly one JSON object and do not edit unrelated files. Generation ends after the first schema-conforming artifact; do not execute evaluation, inspect outcomes, revise the artifact, or start a second generation round.
