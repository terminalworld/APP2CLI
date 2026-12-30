from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import hashlib
from pathlib import Path
from typing import Any, Mapping

from generation_pipeline.adaptive_agents import ObservationPlanningAgent
from generation_pipeline.content_cache import ContentAddressedJSONCache, content_key
from generation_pipeline.observation_plans import (
    OBSERVATION_PLAN_SCHEMA,
    materialize_observation_plan,
)
from generation_pipeline.providers import LLMProvider


class WriterObservationPlanRunner:
    def __init__(
        self,
        *,
        provider: LLMProvider,
        provider_name: str,
        model: str,
        cache_root: Path,
        concurrency: int = 4,
        app_id: str = "libreoffice_writer",
    ):
        self.provider = provider
        self.provider_name = provider_name
        self.model = model
        self.app_id = app_id
        self.concurrency = concurrency
        self.cache = ContentAddressedJSONCache(
            cache_root,
            (
                "writer_observation_plans_v1"
                if app_id == "libreoffice_writer"
                else f"observation_plans_v1_{app_id}"
            ),
            audit_log=cache_root / "cache_events.jsonl",
            identity_fields=("source_id",),
        )
        self.prompt_sha256 = hashlib.sha256(
            ObservationPlanningAgent.SYSTEM_PROMPT.encode("utf-8")
        ).hexdigest()
        self.schema_sha256 = content_key(OBSERVATION_PLAN_SCHEMA)

    def _key(self, record: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "source_id": record["source_id"],
            "task_spec_sha256": content_key(record["task_spec"]),
            "obligation_analysis_sha256": content_key(
                record["raw_obligation_analysis"]
            ),
            "semantic_intents_sha256": content_key(
                record["raw_semantic_intents"]
            ),
            "evidence_resolution_sha256": content_key(
                record["evidence_audit"]
            ),
            "prompt_sha256": self.prompt_sha256,
            "schema_sha256": self.schema_sha256,
            "provider": self.provider_name,
            "model": self.model,
        }

    def _one(
        self, record: dict[str, Any]
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        started_at = datetime.now(timezone.utc).isoformat()
        result = ObservationPlanningAgent(self.provider).run(
            task_spec=record["task_spec"],
            obligation_analysis=record["raw_obligation_analysis"],
            semantic_intents=record["raw_semantic_intents"],
            evidence_resolution=record["evidence_audit"],
        )
        materialized = materialize_observation_plan(
            result.value,
            task_spec=record["task_spec"],
            obligation_analysis=record["raw_obligation_analysis"],
            semantic_intents=record["raw_semantic_intents"],
            evidence_resolution=record["evidence_audit"],
        )
        value = {
            "raw_observation_plan": result.value,
            "observation_plan": materialized,
        }
        self.cache.store(self._key(record), value)
        return (
            {
                "source_id": record["source_id"],
                "status": "planned",
                "failure_reason": "",
                **value,
            },
            {
                "schema_version": 1,
                "source_id": record["source_id"],
                "started_at": started_at,
                "finished_at": datetime.now(timezone.utc).isoformat(),
                "provider_trace": result.trace,
            },
        )

    def run(
        self, records: list[dict[str, Any]]
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
        output: dict[str, dict[str, Any]] = {}
        traces: list[dict[str, Any]] = []
        misses = []
        cache_hits = 0
        for record in records:
            if not record["raw_semantic_intents"]["intents"]:
                output[record["source_id"]] = {
                    "source_id": record["source_id"],
                    "status": "not_applicable",
                    "failure_reason": "source test has no semantic intents",
                }
                continue
            cached = self.cache.load(self._key(record))
            if cached is None:
                misses.append(record)
                continue
            output[record["source_id"]] = {
                "source_id": record["source_id"],
                "status": "planned",
                "failure_reason": "",
                **cached["value"],
                "cache": "hit",
            }
            cache_hits += 1
        if misses:
            with ThreadPoolExecutor(max_workers=self.concurrency) as executor:
                futures = {
                    executor.submit(self._one, record): record["source_id"]
                    for record in misses
                }
                for future in as_completed(futures):
                    source_id = futures[future]
                    try:
                        result, trace = future.result()
                    except Exception as error:
                        result = {
                            "source_id": source_id,
                            "status": "observation_plan_invalid",
                            "failure_reason": (
                                f"{type(error).__name__}: {error}"
                            ),
                        }
                        trace = {
                            "schema_version": 1,
                            "source_id": source_id,
                            "error_type": type(error).__name__,
                            "error": str(error),
                        }
                    output[source_id] = result
                    traces.append(trace)
        ordered = [output[record["source_id"]] for record in records]
        return ordered, traces, {
            "source_tests": len(records),
            "planned": sum(item["status"] == "planned" for item in ordered),
            "not_applicable": sum(
                item["status"] == "not_applicable" for item in ordered
            ),
            "observation_plan_invalid": sum(
                item["status"] == "observation_plan_invalid"
                for item in ordered
            ),
            "cache_hits": cache_hits,
            "cache_misses": len(misses),
            "provider_calls": len(traces),
        }
