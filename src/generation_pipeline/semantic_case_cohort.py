from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Mapping


class SemanticCaseCohortError(RuntimeError):
    pass


def _load_object(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise SemanticCaseCohortError(f"expected JSON object: {path}")
    return value


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _relative(path: Path, project_root: Path) -> str:
    try:
        return str(path.resolve().relative_to(project_root.resolve()))
    except ValueError as error:
        raise SemanticCaseCohortError(
            f"cohort input is outside the project: {path}"
        ) from error


def build_semantic_case_cohort(
    *,
    project_root: Path,
    upstream_cohort_path: Path,
    semantic_intent_root: Path,
    semantic_task_root: Path,
    requested_cases: int,
    fixed_at: str,
) -> dict[str, Any]:
    if requested_cases <= 0:
        raise SemanticCaseCohortError("requested_cases must be positive")
    upstream = _load_object(upstream_cohort_path)
    selected: list[dict[str, Any]] = []
    for source_case in upstream.get("cases", []):
        case_id = source_case.get("case_id")
        if not isinstance(case_id, str) or not case_id:
            raise SemanticCaseCohortError("upstream cohort has an invalid case_id")
        intent_path = semantic_intent_root / case_id / "01_semantic_intents.json"
        if not intent_path.is_file():
            continue
        intents_artifact = _load_object(intent_path)
        intents = intents_artifact.get("intents")
        if intents_artifact.get("status") != "derived" or not isinstance(intents, list):
            raise SemanticCaseCohortError(
                f"invalid validated Semantic Intent artifact: {intent_path}"
            )
        if not intents:
            continue
        task_path = semantic_task_root / case_id / "01_semantic_task_spec.json"
        if not task_path.is_file():
            raise SemanticCaseCohortError(
                f"missing semantic Task Spec for selected case: {case_id}"
            )
        obligation_ids = [
            obligation["obligation_id"]
            for intent in intents
            for obligation in intent.get("source_obligations", [])
        ]
        if len(obligation_ids) != len(set(obligation_ids)):
            raise SemanticCaseCohortError(
                f"duplicate semantic obligation in case: {case_id}"
            )
        selected.append(
            {
                "case_id": case_id,
                "class_name": source_case["class_name"],
                "method_name": source_case["method_name"],
                "operation_family": source_case["operation_family"],
                "source_path": str(Path(upstream["source_root"]) / source_case["path"]),
                "source_sha256": source_case["source_sha256"],
                "semantic_task_spec": _relative(task_path, project_root),
                "semantic_task_spec_sha256": _sha256(task_path),
                "semantic_intents": _relative(intent_path, project_root),
                "semantic_intents_sha256": _sha256(intent_path),
                "semantic_intent_count": len(intents),
                "semantic_obligation_count": len(obligation_ids),
                "semantic_obligation_ids": obligation_ids,
            }
        )
    if len(selected) != requested_cases:
        raise SemanticCaseCohortError(
            "result-blind semantic selection expected "
            f"{requested_cases} cases, found {len(selected)}"
        )
    return {
        "schema_version": 1,
        "fixed_at": fixed_at,
        "cohort_role": "same_app_semantic_development_3",
        "selection_policy": (
            "preserve fixed Dev-5 order and include every case with a validated, "
            "non-empty Semantic Intent artifact; do not read GUI, CLI, connector, "
            "equivalence, mutation, or migration outcomes"
        ),
        "requested_cases": requested_cases,
        "upstream_cohort": _relative(upstream_cohort_path, project_root),
        "upstream_cohort_sha256": _sha256(upstream_cohort_path),
        "cases": selected,
        "metrics": {
            "cases": len(selected),
            "semantic_intents": sum(item["semantic_intent_count"] for item in selected),
            "semantic_obligations": sum(
                item["semantic_obligation_count"] for item in selected
            ),
            "selection_llm_calls": 0,
            "selection_gui_runs": 0,
            "selection_outcome_fields_read": 0,
        },
    }


def assess_semantic_case_readiness(
    *,
    project_root: Path,
    cohort: Mapping[str, Any],
    evidence_manifest_path: Path,
    connector_catalog: Mapping[str, Any],
    assessed_at: str,
) -> dict[str, Any]:
    evidence_manifest = _load_object(evidence_manifest_path)
    evidence_paths = {
        item["case_id"]: project_root / item["probe_result"]
        for item in evidence_manifest.get("cases", [])
    }
    cases: list[dict[str, Any]] = []
    all_intents: list[dict[str, Any]] = []
    for case in cohort.get("cases", []):
        case_id = case["case_id"]
        intents_artifact = _load_object(project_root / case["semantic_intents"])
        probe_path = evidence_paths.get(case_id)
        probe = _load_object(probe_path) if probe_path and probe_path.is_file() else {}
        observation = probe.get("intent_observation", {}).get("evidence", {})
        observed_by_id = {
            item["intent_id"]: item
            for item in observation.get("intents", [])
            if isinstance(item, dict) and "intent_id" in item
        }
        intent_rows = []
        for intent in intents_artifact["intents"]:
            intent_id = intent["intent_id"]
            capability = intent["capability"]
            evidence = observed_by_id.get(intent_id)
            evidence_complete = bool(
                isinstance(evidence, dict)
                and evidence.get("status") == "evidence_complete"
            )
            identity = bool(
                evidence_complete
                and evidence.get("delta", {}).get("identity_transition") is True
            )
            connector_supported = capability in connector_catalog
            if not evidence_complete:
                status = "blocked_incomplete_gui_evidence"
                reason = (
                    evidence.get("failure_reason", "missing GUI intent evidence")
                    if isinstance(evidence, dict)
                    else "missing GUI intent evidence"
                )
            elif identity:
                status = "ready_identity_cli_test"
                reason = "complete GUI evidence proves a semantic identity transition"
            elif connector_supported:
                status = "ready_same_app_command"
                reason = "complete GUI evidence and a matching same-app connector capability exist"
            else:
                status = "blocked_connector_capability_missing"
                reason = "complete GUI evidence exists but the connector lacks this capability"
            row = {
                "intent_id": intent_id,
                "capability": capability,
                "semantic_obligation_ids": list(intent["obligation_ids"]),
                "gui_evidence_complete": evidence_complete,
                "identity_transition": identity,
                "connector_supported": connector_supported,
                "status": status,
                "reason": reason,
            }
            intent_rows.append(row)
            all_intents.append(row)
        cases.append(
            {
                "case_id": case_id,
                "semantic_intents": len(intent_rows),
                "intents": intent_rows,
            }
        )
    statuses = {
        name: sum(item["status"] == name for item in all_intents)
        for name in (
            "ready_identity_cli_test",
            "ready_same_app_command",
            "blocked_incomplete_gui_evidence",
            "blocked_connector_capability_missing",
        )
    }
    return {
        "schema_version": 1,
        "assessed_at": assessed_at,
        "cohort_role": cohort.get("cohort_role"),
        "evidence_manifest": _relative(evidence_manifest_path, project_root),
        "connector_backend": "libreoffice_uno_v1",
        "cases": cases,
        "metrics": {
            "cases": len(cases),
            "semantic_intents": len(all_intents),
            "semantic_obligations": sum(
                len(item["semantic_obligation_ids"]) for item in all_intents
            ),
            **statuses,
            "ready_intents": (
                statuses["ready_identity_cli_test"]
                + statuses["ready_same_app_command"]
            ),
            "gui_repeats": 0,
            "llm_calls": 0,
            "manual_artifact_edits": 0,
            "case_specific_repairs": 0,
        },
    }


__all__ = [
    "SemanticCaseCohortError",
    "assess_semantic_case_readiness",
    "build_semantic_case_cohort",
]
