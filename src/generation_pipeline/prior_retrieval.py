from __future__ import annotations

from collections import Counter
import re
from typing import Any, Mapping


TIER_SCORE = {"T1": 400, "T2": 300, "T3": 200, "T4": 100}


def _tokens(value: str) -> set[str]:
    return {
        token
        for token in re.split(r"[^a-z0-9]+", value.lower())
        if len(token) >= 2
    }


def _argument_names(record: Mapping[str, Any]) -> tuple[set[str], set[str]]:
    required: set[str] = set()
    accepted: set[str] = set()
    for item in record.get("argument_schema", []):
        if not isinstance(item, Mapping):
            continue
        name = item.get("name")
        if not isinstance(name, str):
            continue
        accepted.add(name)
        if item.get("required") and item.get("default") is None:
            required.add(name)
    return required, accepted


def _effect_check(
    query: Mapping[str, Any], record: Mapping[str, Any]
) -> dict[str, Any]:
    effect = record.get("effect_contract")
    if not isinstance(effect, Mapping):
        return {
            "passed": False,
            "reasons": ["candidate_has_no_effect_contract"],
        }
    reasons: list[str] = []
    operation = query.get("semantic_operation")
    candidate_operation = effect.get("semantic_operation")
    if operation != candidate_operation:
        reasons.append(
            "semantic_operation_mismatch:"
            f"{candidate_operation!r}!={operation!r}"
        )
    required_projections = set(query.get("target_projections", []))
    available_projections = set(effect.get("target_projections", []))
    missing = sorted(required_projections - available_projections)
    if missing:
        reasons.append(f"missing_target_projections:{missing}")
    if effect.get("atomicity") not in {
        "single_semantic_operation",
        "minimal_command_composition",
    }:
        reasons.append(f"unsupported_atomicity:{effect.get('atomicity')!r}")
    forbidden = set(query.get("forbidden_side_effects", []))
    candidate_effects = set(effect.get("allowed_side_effects", []))
    conflicts = sorted(forbidden & candidate_effects)
    if conflicts:
        reasons.append(f"forbidden_side_effects:{conflicts}")
    scope = query.get(
        "required_execution_scope", "artifact_or_same_application"
    )
    candidate_scope = effect.get("execution_scope")
    if scope == "same_application" and candidate_scope != "same_application":
        reasons.append(
            f"execution_scope_mismatch:{candidate_scope!r}!='same_application'"
        )
    query_arguments = set(query.get("arguments", {}))
    required_arguments, accepted_arguments = _argument_names(record)
    missing_arguments = sorted(required_arguments - query_arguments)
    if missing_arguments:
        reasons.append(f"missing_required_arguments:{missing_arguments}")
    unused_arguments = sorted(
        query_arguments - accepted_arguments
        if accepted_arguments
        else query_arguments
    )
    if unused_arguments:
        reasons.append(f"unsupported_arguments:{unused_arguments}")
    return {"passed": not reasons, "reasons": reasons}


def _candidate_score(
    query: Mapping[str, Any], record: Mapping[str, Any]
) -> tuple[int, list[str]]:
    score = TIER_SCORE.get(str(record.get("confidence_tier")), 0)
    reasons = [f"confidence_tier:{record.get('confidence_tier')}"]
    operation = str(query.get("semantic_operation", ""))
    candidate_operation = str(record.get("capability_id", ""))
    if operation == candidate_operation:
        score += 200
        reasons.append("exact_semantic_operation")
    query_aliases = [operation, *query.get("semantic_aliases", [])]
    query_tokens = set().union(*(_tokens(value) for value in query_aliases))
    candidate_aliases = [
        candidate_operation,
        *record.get("semantic_aliases", []),
    ]
    candidate_tokens = set().union(
        *(_tokens(str(value)) for value in candidate_aliases)
    )
    alias_overlap = query_tokens & candidate_tokens
    score += 10 * len(alias_overlap)
    if alias_overlap:
        reasons.append(f"alias_tokens:{sorted(alias_overlap)}")
    query_projections = set(query.get("target_projections", []))
    candidate_projections = set(
        record.get("effect_contract", {}).get("target_projections", [])
    )
    projection_overlap = query_projections & candidate_projections
    score += 30 * len(projection_overlap)
    if projection_overlap:
        reasons.append(f"projection_overlap:{sorted(projection_overlap)}")
    return score, reasons


def retrieve_prior_capabilities(
    query: Mapping[str, Any],
    index: Mapping[str, Any],
    *,
    limit: int = 5,
) -> dict[str, Any]:
    obligation_type = query.get("obligation_type")
    if obligation_type != "semantic_obligation":
        return {
            "schema_version": 1,
            "query_id": query.get("obligation_id"),
            "status": "not_applicable",
            "candidates": [],
            "observer_hints": [],
            "reason": "only semantic obligations are eligible for CLI retrieval",
        }
    ranked: list[dict[str, Any]] = []
    hints: list[dict[str, Any]] = []
    query_projections = set(query.get("target_projections", []))
    for record in index.get("records", []):
        if (
            not isinstance(record, Mapping)
            or record.get("app") != query.get("app")
        ):
            continue
        if not record.get("executable"):
            hint_projections = set(
                record.get("effect_contract", {}).get(
                    "target_projections", []
                )
            )
            if query_projections & hint_projections:
                hints.append(
                    {
                        "prior_id": record.get("prior_id"),
                        "observer_hints": record.get("observer_hints", []),
                        "source_revision": record.get("source_revision"),
                    }
                )
            continue
        score, reasons = _candidate_score(query, record)
        candidate_projections = set(
            record.get("effect_contract", {}).get(
                "target_projections", []
            )
        )
        if (
            query.get("semantic_operation") != record.get("capability_id")
            and not (query_projections & candidate_projections)
        ):
            continue
        effect = _effect_check(query, record)
        ranked.append(
            {
                "prior_id": record.get("prior_id"),
                "capability_id": record.get("capability_id"),
                "confidence_tier": record.get("confidence_tier"),
                "source_kind": record.get("source_kind"),
                "source_revision": record.get("source_revision"),
                "source_sha256": record.get("source_sha256"),
                "implementation_ref": record.get("implementation_ref"),
                "argument_schema": record.get("argument_schema", []),
                "effect_contract": record.get("effect_contract", {}),
                "test_refs": record.get("test_refs", []),
                "known_limitations": record.get("known_limitations", []),
                "score": score,
                "matching_reasons": reasons,
                "effect_check": effect,
            }
        )
    ranked.sort(
        key=lambda item: (
            item["effect_check"]["passed"],
            item["score"],
            item["prior_id"],
        ),
        reverse=True,
    )
    selected = ranked[:limit]
    if not selected:
        status = "retrieval_empty"
    elif any(item["effect_check"]["passed"] for item in selected):
        status = "candidate_found"
    else:
        status = "candidate_effect_rejected"
    return {
        "schema_version": 1,
        "query_id": query.get("obligation_id"),
        "status": status,
        "candidates": selected,
        "observer_hints": hints,
        "metrics": {
            "retrieved": len(selected),
            "effect_contract_passed": sum(
                item["effect_check"]["passed"] for item in selected
            ),
            "by_tier": dict(
                Counter(item["confidence_tier"] for item in selected)
            ),
        },
    }


def select_verified_candidate(
    retrieval: Mapping[str, Any],
) -> Mapping[str, Any] | None:
    passing = [
        candidate
        for candidate in retrieval.get("candidates", [])
        if candidate.get("effect_check", {}).get("passed")
    ]
    if not passing:
        return None
    top_score = max(int(candidate.get("score", 0)) for candidate in passing)
    top = [
        candidate
        for candidate in passing
        if int(candidate.get("score", 0)) == top_score
    ]
    return top[0] if len(top) == 1 else None


__all__ = [
    "retrieve_prior_capabilities",
    "select_verified_candidate",
]
