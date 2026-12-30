from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from typing import Any, Iterable, Mapping

from writer_harness.task_spec_generator import (
    V3_SYSTEM_PROMPT,
)

from generation_pipeline.content_cache import ContentAddressedJSONCache, canonical_json, content_key
from generation_pipeline.evidence_cache import task_spec_cache_key
from generation_pipeline.providers import LLMProvider
from generation_pipeline.task_spec import (
    normalize_source_grounded_oracles,
    provider_schema_with_source_locations,
    validate_task_spec,
)
from generation_pipeline.runtime import (
    SOURCE_RESOLUTION_CONTRACT_SHA256,
    PipelineRuntimeError,
    resolve_task_spec_source_locations,
    select_test_method,
)


BATCH_SCHEMA_VERSION = 1
BATCH_SYSTEM_PROMPT = f"""\
{V3_SYSTEM_PROMPT}

This request contains one or more independent cases. Return one task_specs
entry for every supplied source_id, in the same order. Copy source_id exactly
into both the wrapper source_id and task_spec.task_id. Never mix actions,
assertions, helpers, seed assets, or identity fields between cases.
"""


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def batch_provider_schema(canonical_schema: dict[str, Any]) -> dict[str, Any]:
    provider_spec = provider_schema_with_source_locations(canonical_schema)
    task_spec = deepcopy(provider_spec)
    definitions = task_spec.pop("$defs")
    task_spec.pop("$schema", None)
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["schema_version", "task_specs"],
        "properties": {
            "schema_version": {"type": "integer", "const": BATCH_SCHEMA_VERSION},
            "task_specs": {
                "type": "array",
                "minItems": 1,
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["source_id", "task_spec"],
                    "properties": {
                        "source_id": {
                            "type": "string",
                            "pattern": "^[a-z0-9_]+$",
                        },
                        "task_spec": {"$ref": "#/$defs/task_spec"},
                    },
                },
            },
        },
        "$defs": {**definitions, "task_spec": task_spec},
    }


def _prompt_case(
    record: Mapping[str, Any], *, app_id: str = "libreoffice_writer"
) -> dict[str, Any]:
    source = record["source"]
    identity = {
        "task_id": record["source_id"],
        "app": app_id,
        "source_test": (
            f"{source['absolute_path']}#{source['test_symbol']}"
        ),
        "seed_assets": list(record["literal_seed_assets"]),
    }
    return {
        "source_id": record["source_id"],
        "selected_test_symbol": source["test_symbol"],
        "immutable_task_identity": identity,
        "source_evidence_catalog": record["source_evidence_catalog"],
        "deterministic_ast_evidence": {
            "actions": record["actions"],
            "assertions": record["assertions"],
            "fixtures": record["fixtures"],
            "helper_calls": record["helper_calls"],
            "literal_seed_assets": record["literal_seed_assets"],
            "semantics_inferred": False,
        },
    }


def prompt_payload(
    records: Iterable[Mapping[str, Any]], *, app_id: str = "libreoffice_writer"
) -> dict[str, Any]:
    return {
        "schema_version": BATCH_SCHEMA_VERSION,
        "cases": [_prompt_case(record, app_id=app_id) for record in records],
    }


def make_batches(
    records: list[dict[str, Any]],
    *,
    maximum_cases: int,
    maximum_prompt_characters: int,
    app_id: str = "libreoffice_writer",
) -> list[list[dict[str, Any]]]:
    if maximum_cases < 1 or maximum_prompt_characters < 1:
        raise ValueError("batch limits must be positive")
    batches: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    for record in records:
        proposed = [*current, record]
        size = len(canonical_json(prompt_payload(proposed, app_id=app_id)))
        if current and (
            len(proposed) > maximum_cases
            or size > maximum_prompt_characters
        ):
            batches.append(current)
            current = [record]
        else:
            current = proposed
    if current:
        batches.append(current)
    return batches


def _assert_source_coverage(
    *,
    raw_record: Mapping[str, Any],
    evidence_audit: Mapping[str, Any],
) -> dict[str, Any]:
    audit = evidence_audit.get("records")
    if not isinstance(audit, list):
        raise PipelineRuntimeError("evidence audit has no records")
    metrics = {}
    for kind, source_items, target_type, required in (
        ("action", raw_record["actions"], "action", False),
        ("assertion", raw_record["assertions"], "checkpoint", True),
    ):
        covered_count = 0
        missing = []
        for item in source_items:
            line = item["line"]
            symbol = (
                f"{raw_record['source']['class_name']}."
                f"{item['origin_method']}"
            )
            covered = any(
                record.get("target_type") == target_type
                and record.get("symbol") == symbol
                and record.get("start_line", line + 1) <= line
                <= record.get("end_line", line - 1)
                for record in audit
            )
            if not covered:
                missing.append(f"{symbol}:{line}")
                if required:
                    raise PipelineRuntimeError(
                        f"task spec omitted deterministic {kind} evidence at "
                        f"{symbol}:{line}"
                    )
            else:
                covered_count += 1
        metrics[kind] = {
            "deterministic_records": len(source_items),
            "source_anchored_in_task_spec": covered_count,
            "unmapped": missing,
            "required_complete": required,
        }
    return {
        "schema_version": 1,
        "policy": (
            "Every source assertion must be checkpoint-covered. Low-level AST "
            "GUI actions are diagnostic only because V3 actions are semantic."
        ),
        "coverage": metrics,
    }


def _validate_batch_response(
    *,
    response: Mapping[str, Any],
    records: list[dict[str, Any]],
    app_id: str = "libreoffice_writer",
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    if set(response) != {"schema_version", "task_specs"}:
        raise PipelineRuntimeError("batch response keys mismatch")
    if response["schema_version"] != BATCH_SCHEMA_VERSION:
        raise PipelineRuntimeError("batch response schema_version must equal 1")
    raw_items = response["task_specs"]
    if not isinstance(raw_items, list):
        raise PipelineRuntimeError("batch task_specs must be an array")
    expected = [record["source_id"] for record in records]
    actual = [
        item.get("source_id") if isinstance(item, dict) else None
        for item in raw_items
    ]
    if actual != expected:
        raise PipelineRuntimeError(
            f"batch source IDs mismatch: expected={expected}, actual={actual}"
        )
    results = []
    failures = []
    for item, raw_record in zip(raw_items, records, strict=True):
        try:
            if set(item) != {"source_id", "task_spec"}:
                raise PipelineRuntimeError("batch item keys mismatch")
            spec = item["task_spec"]
            source = raw_record["source"]
            selected = select_test_method(
                Path(source["absolute_path"]), source["test_symbol"]
            )
            canonical, audit = resolve_task_spec_source_locations(spec, selected)
            canonical, oracle_audit = normalize_source_grounded_oracles(
                canonical
            )
            validate_task_spec(canonical)
            expected_identity = _prompt_case(raw_record, app_id=app_id)[
                "immutable_task_identity"
            ]
            for field, expected_value in expected_identity.items():
                if canonical.get(field) != expected_value:
                    raise PipelineRuntimeError(
                        f"{raw_record['source_id']}: identity mismatch for "
                        f"{field}"
                    )
            completeness_audit = _assert_source_coverage(
                raw_record=raw_record,
                evidence_audit=audit,
            )
            completeness_audit["oracle_normalization"] = oracle_audit
            results.append(
                {
                    "source_id": raw_record["source_id"],
                    "status": "valid",
                    "failure_reason": "",
                    "task_spec": canonical,
                    "evidence_audit": audit,
                    "completeness_audit": completeness_audit,
                }
            )
        except Exception as error:
            failures.append(
                {
                    "source_id": raw_record["source_id"],
                    "error_type": type(error).__name__,
                    "error": str(error),
                }
            )
    return results, failures


class WriterTaskSpecBatchRunner:
    def __init__(
        self,
        *,
        provider: LLMProvider,
        provider_name: str,
        model: str,
        canonical_schema_path: Path,
        cache_root: Path,
        maximum_cases: int = 4,
        maximum_prompt_characters: int = 70_000,
        concurrency: int = 5,
        app_id: str = "libreoffice_writer",
    ):
        self.provider = provider
        self.provider_name = provider_name
        self.model = model
        if not app_id or not all(
            part.replace("_", "").isalnum() for part in app_id.split(".")
        ):
            raise ValueError(f"invalid app_id: {app_id}")
        self.app_id = app_id
        self.schema_path = canonical_schema_path.resolve()
        self.canonical_schema = json.loads(
            self.schema_path.read_text(encoding="utf-8")
        )
        self.output_schema = batch_provider_schema(self.canonical_schema)
        self.cache = ContentAddressedJSONCache(
            cache_root,
            (
                "task_spec"
                if app_id == "libreoffice_writer"
                else f"task_spec_{app_id}"
            ),
            audit_log=cache_root / "cache_events.jsonl",
            identity_fields=("source_id",),
        )
        self.maximum_cases = maximum_cases
        self.maximum_prompt_characters = maximum_prompt_characters
        self.concurrency = concurrency
        self.prompt_sha256 = hashlib.sha256(
            BATCH_SYSTEM_PROMPT.encode("utf-8")
        ).hexdigest()
        self.schema_sha256 = sha256_file(self.schema_path)

    def _key(self, record: Mapping[str, Any]) -> dict[str, Any]:
        return task_spec_cache_key(
            source_id=record["source_id"],
            source_method_sha256=record["source"]["source_method_sha256"],
            prompt_sha256=self.prompt_sha256,
            schema_sha256=self.schema_sha256,
            resolution_contract_sha256=SOURCE_RESOLUTION_CONTRACT_SHA256,
            provider=self.provider_name,
            model=self.model,
        )

    def _preterminal(self, record: Mapping[str, Any]) -> dict[str, Any] | None:
        if not record["actions"]:
            return {
                "source_id": record["source_id"],
                "status": "task_spec_invalid",
                "failure_reason": "deterministic_ast_found_no_actions",
            }
        if not record["assertions"]:
            return {
                "source_id": record["source_id"],
                "status": "task_spec_invalid",
                "failure_reason": "deterministic_ast_found_no_assertions",
            }
        return None

    def _call(
        self, records: list[dict[str, Any]], *, retry_mode: str
    ) -> tuple[
        list[dict[str, Any]], list[dict[str, str]], dict[str, Any]
    ]:
        payload = prompt_payload(records, app_id=self.app_id)
        started = datetime.now(timezone.utc).isoformat()
        response = self.provider.complete_json(
            agent_name=f"{self.app_id}_task_spec_batch_generation",
            system_prompt=BATCH_SYSTEM_PROMPT,
            user_prompt=json.dumps(payload, ensure_ascii=False, indent=2),
            output_schema=self.output_schema,
        )
        validated, item_failures = _validate_batch_response(
            response=response, records=records, app_id=self.app_id
        )
        trace = {
            "schema_version": 1,
            "started_at": started,
            "finished_at": datetime.now(timezone.utc).isoformat(),
            "source_ids": [record["source_id"] for record in records],
            "retry_mode": retry_mode,
            "prompt_payload_sha256": content_key(payload),
            "raw_response": response,
            "item_failures": item_failures,
        }
        records_by_id = {
            record["source_id"]: record for record in records
        }
        for result in validated:
            record = records_by_id[result["source_id"]]
            self.cache.store(
                self._key(record),
                {
                    "task_spec": result["task_spec"],
                    "evidence_audit": result["evidence_audit"],
                    "completeness_audit": result["completeness_audit"],
                },
            )
        return validated, item_failures, trace

    def _process_batch(
        self, records: list[dict[str, Any]]
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        try:
            valid, item_failures, trace = self._call(
                records, retry_mode="initial_batch"
            )
            results = list(valid)
            traces = [trace]
            if not item_failures:
                return results, traces
            failed_ids = {item["source_id"] for item in item_failures}
            retry_records = [
                record
                for record in records
                if record["source_id"] in failed_ids
            ]
            for record in retry_records:
                single_valid, single_failures, single_trace = self._call(
                    [record], retry_mode="split_single_retry"
                )
                results.extend(single_valid)
                traces.append(single_trace)
                if single_failures:
                    error = single_failures[0]
                    results.append(
                        {
                            "source_id": record["source_id"],
                            "status": "task_spec_invalid",
                            "failure_reason": (
                                f"{error['error_type']}: {error['error']}"
                            ),
                        }
                    )
            return results, traces
        except Exception as batch_error:
            failure_trace = {
                "schema_version": 1,
                "source_ids": [record["source_id"] for record in records],
                "retry_mode": "initial_batch",
                "error_type": type(batch_error).__name__,
                "error": str(batch_error),
            }
            if len(records) == 1:
                return [
                    {
                        "source_id": records[0]["source_id"],
                        "status": "task_spec_invalid",
                        "failure_reason": (
                            f"{type(batch_error).__name__}: {batch_error}"
                        ),
                    }
                ], [failure_trace]
            results: list[dict[str, Any]] = []
            traces = [failure_trace]
            for record in records:
                try:
                    valid, failures, trace = self._call(
                        [record], retry_mode="split_single_retry"
                    )
                    traces.append(trace)
                    results.extend(valid)
                    if failures:
                        failure = failures[0]
                        results.append(
                            {
                                "source_id": record["source_id"],
                                "status": "task_spec_invalid",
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
                            "status": "task_spec_invalid",
                            "failure_reason": (
                                f"{type(retry_error).__name__}: {retry_error}"
                            ),
                        }
                    )
                    traces.append(
                        {
                            "schema_version": 1,
                            "source_ids": [record["source_id"]],
                            "retry_mode": "split_single_retry",
                            "error_type": type(retry_error).__name__,
                            "error": str(retry_error),
                        }
                    )
            return results, traces

    def run(
        self, records: list[dict[str, Any]]
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
        results: dict[str, dict[str, Any]] = {}
        traces: list[dict[str, Any]] = []
        misses: list[dict[str, Any]] = []
        cache_hits = 0
        preterminal = 0
        for record in records:
            terminal = self._preterminal(record)
            if terminal is not None:
                results[record["source_id"]] = terminal
                preterminal += 1
                continue
            cached = self.cache.load(self._key(record))
            if cached is None:
                misses.append(record)
                continue
            value = cached["value"]
            completeness_audit = value.get("completeness_audit")
            if completeness_audit is None:
                completeness_audit = _assert_source_coverage(
                    raw_record=record,
                    evidence_audit=value["evidence_audit"],
                )
                value = {**value, "completeness_audit": completeness_audit}
                self.cache.store(self._key(record), value)
            results[record["source_id"]] = {
                "source_id": record["source_id"],
                "status": "valid",
                "failure_reason": "",
                "task_spec": value["task_spec"],
                "evidence_audit": value["evidence_audit"],
                "completeness_audit": completeness_audit,
                "cache": "hit",
            }
            cache_hits += 1
        batches = make_batches(
            misses,
            maximum_cases=self.maximum_cases,
            maximum_prompt_characters=self.maximum_prompt_characters,
            app_id=self.app_id,
        )
        if batches:
            with ThreadPoolExecutor(max_workers=self.concurrency) as executor:
                pending = {
                    executor.submit(self._process_batch, batch): index
                    for index, batch in enumerate(batches)
                }
                ordered: dict[
                    int, tuple[list[dict[str, Any]], list[dict[str, Any]]]
                ] = {}
                for future in as_completed(pending):
                    ordered[pending[future]] = future.result()
            for index in sorted(ordered):
                batch_results, batch_traces = ordered[index]
                for result in batch_results:
                    results[result["source_id"]] = result
                traces.extend(batch_traces)
        ordered_results = [results[record["source_id"]] for record in records]
        metrics = {
            "source_methods": len(records),
            "preterminal_without_llm": preterminal,
            "cache_hits": cache_hits,
            "cache_misses": len(misses),
            "initial_batches": len(batches),
            "valid": sum(item["status"] == "valid" for item in ordered_results),
            "task_spec_invalid": sum(
                item["status"] == "task_spec_invalid"
                for item in ordered_results
            ),
            "provider_calls": len(traces),
        }
        return ordered_results, traces, metrics

    def plan(self, records: list[dict[str, Any]]) -> dict[str, Any]:
        preterminal = 0
        cache_hits = 0
        misses = []
        for record in records:
            if self._preterminal(record) is not None:
                preterminal += 1
            elif self.cache.load(self._key(record)) is not None:
                cache_hits += 1
            else:
                misses.append(record)
        batches = make_batches(
            misses,
            maximum_cases=self.maximum_cases,
            maximum_prompt_characters=self.maximum_prompt_characters,
            app_id=self.app_id,
        )
        return {
            "source_methods": len(records),
            "preterminal_without_llm": preterminal,
            "cache_hits": cache_hits,
            "cache_misses": len(misses),
            "initial_batches": len(batches),
            "batch_sizes": [len(batch) for batch in batches],
            "maximum_prompt_characters": self.maximum_prompt_characters,
        }
