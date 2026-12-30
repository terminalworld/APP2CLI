from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
from typing import Any, Iterable, Mapping

from generation_pipeline.content_cache import ContentAddressedJSONCache, canonical_json, content_key
from generation_pipeline.obligations import (
    OBLIGATION_ANALYSIS_SCHEMA_V2,
    build_temporal_evidence,
    materialize_obligation_analysis,
    normalize_obligation_analysis,
    normalize_transient_ui_obligations,
    validate_obligation_analysis,
)
from generation_pipeline.prior_qualification import qualify_prior_candidate
from generation_pipeline.prior_retrieval import retrieve_prior_capabilities, select_verified_candidate
from generation_pipeline.providers import LLMProvider
from generation_pipeline.semantic_intents import (
    SEMANTIC_INTENT_SCHEMA_V2,
    materialize_semantic_intents,
    normalize_semantic_intents_for_obligations,
    validate_semantic_intents,
)
from generation_pipeline.task_spec import parse_typed_value


SEMANTIC_BATCH_SYSTEM_PROMPT = """\
For each independent case, first create one obligation for every source
checkpoint, preserving checkpoint order and using exactly one of two kinds:
semantic_obligation or gui_specific_obligation. Also assign the orthogonal
temporal_role before_action or after_action. A before_action checkpoint records
source state before a tested transition and therefore has empty action_ids; an
after_action checkpoint must link the source actions that precede and establish
it. Exact duplicate action IDs are unnecessary. Put actions that establish no
checkpoint in setup_action_ids. The supplied temporal_evidence is trusted Python
source-location evidence: use it, but never copy or modify its line numbers.

Then derive state-changing Semantic Intents from semantic after_action
obligations only. Preserve semantic before_action obligation IDs exactly in
semantic_before_action_obligation_ids; these are executable starting-state
assertions and are not command-generation targets. Preserve every GUI-specific
obligation ID in gui_specific_obligation_ids. It is valid to return derived with
zero intents when a test has only before_action semantic obligations. Group
after_action obligations only when they share source actions and one persistent
state-changing purpose. Bind arguments by source action and argument name; never
copy expected values into command arguments.

Return exactly one result per source_id in input order. The semantic_intents
object must be derived from the obligation_analysis in the same result. Never
mix cases, invent a third obligation kind, invent source IDs, omit checkpoints,
or reinterpret a source assertion as an external environment assumption.
"""


SEMANTIC_VALIDATION_CONTRACT = {
    "schema_version": 1,
    "obligation_schema_version": 2,
    "semantic_intent_schema_version": 2,
    "classification_policy": "model_primary_static_audit",
    "semantic_source_order": "blocking",
    "gui_specific_source_order": "advisory",
    "exact_duplicate_action_ids": "normalize_with_audit",
    "before_action_command_generation": False,
    "transient_ui_observers_are_gui_specific": True,
    "materialization_revision": "model_primary_transient_ui_scope_v2",
}


def semantic_batch_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["schema_version", "results"],
        "properties": {
            "schema_version": {"type": "integer", "const": 2},
            "results": {
                "type": "array",
                "minItems": 1,
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": [
                        "source_id",
                        "obligation_analysis",
                        "semantic_intents",
                    ],
                    "properties": {
                        "source_id": {"type": "string"},
                        "obligation_analysis": deepcopy(
                            OBLIGATION_ANALYSIS_SCHEMA_V2
                        ),
                        "semantic_intents": deepcopy(SEMANTIC_INTENT_SCHEMA_V2),
                    },
                },
            },
        },
    }


def semantic_cache_key(
    record: Mapping[str, Any], *, provider_name: str, model: str
) -> dict[str, Any]:
    return {
        "source_id": record["source_id"],
        "task_spec_sha256": content_key(record["task_spec"]),
        "temporal_evidence_sha256": content_key(record["temporal_evidence"]),
        "prompt_sha256": hashlib.sha256(
            SEMANTIC_BATCH_SYSTEM_PROMPT.encode("utf-8")
        ).hexdigest(),
        "schema_sha256": content_key(semantic_batch_schema()),
        "validation_contract_sha256": content_key(
            SEMANTIC_VALIDATION_CONTRACT
        ),
        "provider": provider_name,
        "model": model,
    }


def materialize_semantic_values(
    record: Mapping[str, Any],
    *,
    raw_analysis: Mapping[str, Any],
    raw_intents: Mapping[str, Any],
) -> dict[str, Any]:
    task_spec = record["task_spec"]
    temporal_evidence = record["temporal_evidence"]
    analysis, normalization = normalize_obligation_analysis(raw_analysis)
    analysis, ui_normalization = normalize_transient_ui_obligations(
        analysis, task_spec
    )
    normalization = {
        **normalization,
        "changed": normalization["changed"] or ui_normalization["changed"],
        "transient_ui_classification": ui_normalization,
    }
    intents, intent_normalization = normalize_semantic_intents_for_obligations(
        dict(raw_intents), task_spec, analysis
    )
    validate_obligation_analysis(
        analysis,
        task_spec,
        temporal_evidence=temporal_evidence,
    )
    validate_semantic_intents(
        intents,
        task_spec,
        analysis,
        temporal_evidence=temporal_evidence,
    )
    return {
        "raw_obligation_analysis": deepcopy(raw_analysis),
        "normalized_obligation_analysis": deepcopy(analysis),
        "obligation_normalization": deepcopy(normalization),
        "raw_semantic_intents": deepcopy(raw_intents),
        "normalized_semantic_intents": deepcopy(intents),
        "semantic_intent_normalization": deepcopy(intent_normalization),
        "temporal_evidence": deepcopy(temporal_evidence),
        "obligation_analysis": materialize_obligation_analysis(
            analysis,
            task_spec,
            temporal_evidence=temporal_evidence,
            normalization_audit=normalization,
        ),
        "semantic_intents": materialize_semantic_intents(
            intents,
            task_spec,
            analysis,
            temporal_evidence=temporal_evidence,
        ),
    }


def _make_batches(
    records: list[dict[str, Any]],
    *,
    maximum_cases: int,
    maximum_prompt_characters: int,
) -> list[list[dict[str, Any]]]:
    batches: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    for record in records:
        proposed = [*current, record]
        payload = {
            "schema_version": 2,
            "cases": [
                {
                    "source_id": item["source_id"],
                    "task_spec": item["task_spec"],
                    "temporal_evidence": item["temporal_evidence"],
                }
                for item in proposed
            ],
        }
        if current and (
            len(proposed) > maximum_cases
            or len(canonical_json(payload)) > maximum_prompt_characters
        ):
            batches.append(current)
            current = [record]
        else:
            current = proposed
    if current:
        batches.append(current)
    return batches


class WriterSemanticBatchRunner:
    def __init__(
        self,
        *,
        provider: LLMProvider,
        provider_name: str,
        model: str,
        cache_root: Path,
        maximum_cases: int = 4,
        maximum_prompt_characters: int = 70_000,
        concurrency: int = 4,
        app_id: str = "libreoffice_writer",
    ):
        self.provider = provider
        self.provider_name = provider_name
        self.model = model
        self.app_id = app_id
        self.cache = ContentAddressedJSONCache(
            cache_root,
            (
                "writer_semantics_v2"
                if app_id == "libreoffice_writer"
                else f"semantics_v2_{app_id}"
            ),
            audit_log=cache_root / "cache_events.jsonl",
            identity_fields=("source_id",),
        )
        self.maximum_cases = maximum_cases
        self.maximum_prompt_characters = maximum_prompt_characters
        self.concurrency = concurrency
        self.output_schema = semantic_batch_schema()
        self.prompt_sha256 = hashlib.sha256(
            SEMANTIC_BATCH_SYSTEM_PROMPT.encode("utf-8")
        ).hexdigest()
        self.schema_sha256 = content_key(self.output_schema)
        self.validation_contract_sha256 = content_key(
            SEMANTIC_VALIDATION_CONTRACT
        )

    def _key(self, record: Mapping[str, Any]) -> dict[str, Any]:
        return semantic_cache_key(
            record,
            provider_name=self.provider_name,
            model=self.model,
        )

    def _call(
        self, records: list[dict[str, Any]], *, retry_mode: str
    ) -> tuple[
        list[dict[str, Any]], list[dict[str, str]], dict[str, Any]
    ]:
        payload = {
            "schema_version": 2,
            "cases": [
                {
                    "source_id": record["source_id"],
                    "task_spec": record["task_spec"],
                    "temporal_evidence": record["temporal_evidence"],
                }
                for record in records
            ],
        }
        response = self.provider.complete_json(
            agent_name=f"{self.app_id}_obligation_intent_batch",
            system_prompt=SEMANTIC_BATCH_SYSTEM_PROMPT,
            user_prompt=json.dumps(payload, ensure_ascii=False, indent=2),
            output_schema=self.output_schema,
        )
        if set(response) != {"schema_version", "results"}:
            raise ValueError("semantic batch response keys mismatch")
        if response["schema_version"] != 2:
            raise ValueError("semantic batch schema_version must equal 2")
        items = response["results"]
        expected = [record["source_id"] for record in records]
        actual = [
            item.get("source_id") if isinstance(item, dict) else None
            for item in items
        ]
        if actual != expected:
            raise ValueError(
                f"semantic batch source IDs mismatch: {actual} != {expected}"
            )
        validated = []
        item_failures = []
        for item, record in zip(items, records, strict=True):
            try:
                if set(item) != {
                    "source_id",
                    "obligation_analysis",
                    "semantic_intents",
                }:
                    raise ValueError("semantic batch item keys mismatch")
                raw_analysis = item["obligation_analysis"]
                intents = item["semantic_intents"]
                value = materialize_semantic_values(
                    record,
                    raw_analysis=raw_analysis,
                    raw_intents=intents,
                )
                self.cache.store(self._key(record), value)
                validated.append(
                    {
                        "source_id": record["source_id"],
                        "status": "derived",
                        "failure_reason": "",
                        **value,
                    }
                )
            except Exception as error:
                item_failures.append(
                    {
                        "source_id": record["source_id"],
                        "error_type": type(error).__name__,
                        "error": str(error),
                    }
                )
        return validated, item_failures, {
            "schema_version": 2,
            "started_at": datetime.now(timezone.utc).isoformat(),
            "source_ids": expected,
            "retry_mode": retry_mode,
            "prompt_payload_sha256": content_key(payload),
            "raw_response": response,
            "item_failures": item_failures,
        }

    def _process(
        self, records: list[dict[str, Any]]
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        try:
            results, item_failures, trace = self._call(
                records, retry_mode="initial_batch"
            )
            traces = [trace]
            if not item_failures:
                return results, traces
            failed_ids = {item["source_id"] for item in item_failures}
            for record in records:
                if record["source_id"] not in failed_ids:
                    continue
                valid, failures, retry_trace = self._call(
                    [record], retry_mode="split_single_retry"
                )
                traces.append(retry_trace)
                results.extend(valid)
                if failures:
                    failure = failures[0]
                    results.append(
                        {
                            "source_id": record["source_id"],
                            "status": "semantic_derivation_failed",
                            "failure_reason": (
                                f"{failure['error_type']}: "
                                f"{failure['error']}"
                            ),
                        }
                    )
            return results, traces
        except Exception as error:
            traces = [
                {
                    "schema_version": 2,
                    "source_ids": [record["source_id"] for record in records],
                    "retry_mode": "initial_batch",
                    "error_type": type(error).__name__,
                    "error": str(error),
                }
            ]
            if len(records) == 1:
                return [
                    {
                        "source_id": records[0]["source_id"],
                        "status": "semantic_derivation_failed",
                        "failure_reason": f"{type(error).__name__}: {error}",
                    }
                ], traces
            results = []
            for record in records:
                try:
                    valid, failures, trace = self._call(
                        [record], retry_mode="split_single_retry"
                    )
                    results.extend(valid)
                    traces.append(trace)
                    if failures:
                        failure = failures[0]
                        results.append(
                            {
                                "source_id": record["source_id"],
                                "status": "semantic_derivation_failed",
                                "failure_reason": (
                                    f"{failure['error_type']}: "
                                    f"{failure['error']}"
                                ),
                            }
                        )
                except Exception as retry_error:
                    results.append(
                        {
                            "source_id": record["source_id"],
                            "status": "semantic_derivation_failed",
                            "failure_reason": (
                                f"{type(retry_error).__name__}: {retry_error}"
                            ),
                        }
                    )
                    traces.append(
                        {
                            "schema_version": 2,
                            "source_ids": [record["source_id"]],
                            "retry_mode": "split_single_retry",
                            "error_type": type(retry_error).__name__,
                            "error": str(retry_error),
                        }
                    )
            return results, traces

    def run(
        self, task_spec_records: list[dict[str, Any]]
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
        output: dict[str, dict[str, Any]] = {}
        valid_inputs = []
        misses = []
        cache_hits = 0
        temporal_evidence_failures = 0
        valid_task_specs = sum(
            record["status"] == "valid" for record in task_spec_records
        )
        for record in task_spec_records:
            if record["status"] != "valid":
                output[record["source_id"]] = {
                    "source_id": record["source_id"],
                    "status": "not_applicable",
                    "failure_reason": record["failure_reason"],
                    "upstream_status": record["status"],
                }
                continue
            try:
                prepared = deepcopy(record)
                prepared["temporal_evidence"] = build_temporal_evidence(
                    prepared["task_spec"], prepared["evidence_audit"]
                )
            except Exception as error:
                temporal_evidence_failures += 1
                output[record["source_id"]] = {
                    "source_id": record["source_id"],
                    "status": "semantic_derivation_failed",
                    "failure_reason": (
                        f"{type(error).__name__}: {error}"
                    ),
                }
                continue
            valid_inputs.append(prepared)
            cached = self.cache.load(self._key(prepared))
            if cached is None:
                misses.append(prepared)
                continue
            output[record["source_id"]] = {
                "source_id": record["source_id"],
                "status": "derived",
                "failure_reason": "",
                **cached["value"],
                "cache": "hit",
            }
            cache_hits += 1
        batches = _make_batches(
            misses,
            maximum_cases=self.maximum_cases,
            maximum_prompt_characters=self.maximum_prompt_characters,
        )
        traces: list[dict[str, Any]] = []
        if batches:
            with ThreadPoolExecutor(max_workers=self.concurrency) as executor:
                futures = {
                    executor.submit(self._process, batch): index
                    for index, batch in enumerate(batches)
                }
                ordered = {}
                for future in as_completed(futures):
                    ordered[futures[future]] = future.result()
            for index in sorted(ordered):
                results, batch_traces = ordered[index]
                traces.extend(batch_traces)
                for result in results:
                    output[result["source_id"]] = result
        ordered_output = [
            output[record["source_id"]] for record in task_spec_records
        ]
        metrics = {
            "source_methods": len(task_spec_records),
            "valid_task_specs": valid_task_specs,
            "not_applicable": len(task_spec_records) - valid_task_specs,
            "temporal_evidence_invalid": temporal_evidence_failures,
            "cache_hits": cache_hits,
            "cache_misses": len(misses),
            "initial_batches": len(batches),
            "provider_calls": len(traces),
            "derived": sum(
                item["status"] == "derived" for item in ordered_output
            ),
            "semantic_derivation_failed": sum(
                item["status"] == "semantic_derivation_failed"
                for item in ordered_output
            ),
        }
        return ordered_output, traces, metrics


_SAFE = re.compile(r"[^a-z0-9]+")


def _verification_contract(checkpoints: list[Mapping[str, Any]]) -> str:
    observers = [
        str(checkpoint["oracle"]["observer"]).lower()
        for checkpoint in checkpoints
    ]
    if any("result" in observer or "return" in observer for observer in observers):
        return "operation_result"
    return "state_transition"


def _family_contract(
    intent: Mapping[str, Any], *, app_id: str = "libreoffice_writer"
) -> dict[str, Any]:
    checkpoints = intent["source_checkpoints"]
    arguments = [
        {
            "name": item["name"],
            "value_type": item["value_type"],
        }
        for item in intent["bound_arguments"]
    ]
    observers = sorted(
        {
            (
                checkpoint["oracle"]["observer"],
                checkpoint["oracle"]["projection"],
                checkpoint["oracle"]["comparison"],
                checkpoint["oracle"]["kind"],
                checkpoint["oracle"]["expected"]["value_type"],
            )
            for checkpoint in checkpoints
        }
    )
    return {
        "app": app_id,
        "canonical_operation": intent["capability"],
        "operation_type": intent["operation"],
        "argument_schema": arguments,
        "precondition_signature": ["not_explicit_in_task_spec"],
        "target_delta_signature": [
            {
                "observer": observer,
                "projection": projection,
                "comparison": comparison,
                "oracle_kind": kind,
                "expected_value_type": value_type,
            }
            for observer, projection, comparison, kind, value_type in observers
        ],
        "forbidden_side_effects": [],
        "observer_projection_contract": [
            {"observer": observer, "projection": projection}
            for observer, projection, _, _, _ in observers
        ],
        "verification_contract": _verification_contract(checkpoints),
    }


def _prior_query(
    *,
    family_id: str,
    contract: Mapping[str, Any],
    representative: Mapping[str, Any],
    app_id: str = "libreoffice_writer",
) -> dict[str, Any]:
    arguments = {
        item["name"]: parse_typed_value(
            {"value_type": item["value_type"], "value": item["value"]}
        )
        for item in representative["bound_arguments"]
    }
    return {
        "obligation_id": family_id,
        "obligation_type": "semantic_obligation",
        "app": app_id,
        "semantic_operation": contract["canonical_operation"],
        "semantic_aliases": [
            contract["canonical_operation"],
            contract["operation_type"],
        ],
        "target_projections": sorted(
            {
                item["projection"]
                for item in contract["target_delta_signature"]
            }
        ),
        "forbidden_side_effects": contract["forbidden_side_effects"],
        "required_execution_scope": "artifact_or_same_application",
        "arguments": arguments,
    }


def _source_hash_valid(candidate: Mapping[str, Any]) -> bool:
    implementation = candidate.get("implementation_ref")
    expected = candidate.get("source_sha256")
    if not isinstance(implementation, str) or not isinstance(expected, str):
        return False
    path = Path(implementation)
    return path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == expected


def cluster_capability_families(
    semantic_records: Iterable[Mapping[str, Any]],
    prior_index: Mapping[str, Any],
    *,
    app_id: str = "libreoffice_writer",
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    grouped: dict[str, dict[str, Any]] = {}
    membership: list[dict[str, Any]] = []
    semantic_obligations = 0
    gui_obligations = 0
    for record in semantic_records:
        if record.get("status") != "derived":
            continue
        analysis = record["obligation_analysis"]
        semantic_obligations += analysis["metrics"]["semantic_obligations"]
        gui_obligations += analysis["metrics"]["gui_specific_obligations"]
        for intent in record["semantic_intents"]["intents"]:
            contract = _family_contract(intent, app_id=app_id)
            contract_hash = content_key(contract)
            slug = _SAFE.sub("_", intent["capability"].lower()).strip("_")
            family_id = f"cap_{slug}_{contract_hash[:10]}"
            member_id = f"{record['source_id']}:{intent['intent_id']}"
            family = grouped.setdefault(
                family_id,
                {
                    "capability_id": family_id,
                    "contract_sha256": contract_hash,
                    "contract": contract,
                    "members": [],
                    "_representative": intent,
                },
            )
            family["members"].append(
                {
                    "member_id": member_id,
                    "source_id": record["source_id"],
                    "intent_id": intent["intent_id"],
                    "semantic_obligation_ids": intent["obligation_ids"],
                }
            )
            membership.append(
                {
                    "member_id": member_id,
                    "source_id": record["source_id"],
                    "intent_id": intent["intent_id"],
                    "capability_id": family_id,
                    "contract_sha256": contract_hash,
                }
            )
    families = []
    for family_id in sorted(grouped):
        family = grouped[family_id]
        representative = family.pop("_representative")
        query = _prior_query(
            family_id=family_id,
            contract=family["contract"],
            representative=representative,
            app_id=app_id,
        )
        retrieval = retrieve_prior_capabilities(query, prior_index)
        selected = select_verified_candidate(retrieval)
        if selected is None:
            disposition = "llm_fallback_required"
        elif (
            selected.get("confidence_tier") == "T1"
            and _source_hash_valid(selected)
            and qualify_prior_candidate(selected).get("passed") is True
        ):
            disposition = "qualified_prior_reuse"
        else:
            disposition = "qualification_required"
        family["prior_retrieval"] = retrieval
        family["selected_prior_id"] = (
            selected.get("prior_id") if selected is not None else None
        )
        family["disposition"] = disposition
        family["metrics"] = {
            "members": len(family["members"]),
            "avoided_command_generation_calls": max(
                0, len(family["members"]) - 1
            ),
        }
        families.append(family)
    result = {
        "schema_version": 1,
        "clustering_policy": (
            "exact normalized capability/effect/observer/verification contract; "
            "concrete target values excluded"
        ),
        "families": families,
        "metrics": {
            "semantic_obligations": semantic_obligations,
            "gui_specific_obligations": gui_obligations,
            "semantic_intents": len(membership),
            "capability_families": len(families),
            "avoided_command_generation_calls": sum(
                family["metrics"]["avoided_command_generation_calls"]
                for family in families
            ),
            "qualified_prior_reuse": sum(
                family["disposition"] == "qualified_prior_reuse"
                for family in families
            ),
            "qualification_required": sum(
                family["disposition"] == "qualification_required"
                for family in families
            ),
            "llm_fallback_required": sum(
                family["disposition"] == "llm_fallback_required"
                for family in families
            ),
        },
    }
    return result, membership
