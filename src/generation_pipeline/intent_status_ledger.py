from __future__ import annotations

from collections import Counter
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re
from typing import Any, Iterable, Mapping


class IntentLedgerError(ValueError):
    pass


_RUNTIME_HISTORY_TOKENS = {"undo", "redo"}
_RUNTIME_COMMAND_TOKENS = {"recalculate", "refresh", "update"}
_PHASE4_WAVE_ORDER = (
    "observer_adapter_required",
    "application_runtime_command_candidate",
    "application_history_candidate",
    "uno_property_candidate",
    "uno_collection_candidate",
    "uno_structured_object_candidate",
)
_FORBIDDEN_SYNTHESIS_KEYS = {
    "expected",
    "actual",
    "checkpoint_expected",
    "gui_post_state",
    "post_artifact",
    "source_assertion",
    "source_evidence",
    "source_snippet",
}


def _read_object(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise IntentLedgerError(f"expected JSON object: {path}")
    return value


def _canonical_sha256(value: object) -> str:
    payload = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _nested_keys(value: object) -> set[str]:
    if isinstance(value, Mapping):
        return set(value) | set().union(*(_nested_keys(item) for item in value.values()))
    if isinstance(value, list):
        return set().union(*(_nested_keys(item) for item in value))
    return set()


def _unit_id(case: Mapping[str, Any]) -> str:
    value = case.get("unit_id")
    if not isinstance(value, str) or not value:
        raise IntentLedgerError("fixed cohort case has no unit_id")
    return value


def _verified_certificate_record(path: Path) -> dict[str, Any] | None:
    certificate_dir = path.parent
    required = {
        "certificate_verification": certificate_dir / "certificate_verification.json",
        "obligation_certificate": certificate_dir / "obligation_certificate.json",
        "result": certificate_dir / "result.json",
        "summary": certificate_dir / "summary.json",
    }
    if not all(item.is_file() for item in required.values()):
        return None
    verification = _read_object(required["certificate_verification"])
    certificate = _read_object(required["obligation_certificate"])
    result = _read_object(required["result"])
    summary = _read_object(required["summary"])
    embedded = certificate.get("verification")
    if not isinstance(embedded, Mapping):
        return None
    controls_pass = (
        summary.get("case_specific_repairs") == 0
        and summary.get("manual_generated_artifact_edits") == 0
        and summary.get("source_gui_test_unchanged") is True
    )
    passed = (
        verification.get("passed") is True
        and verification.get("rejections") == []
        and embedded.get("passed") is True
        and result.get("status") == "passed"
        and summary.get("passed") is True
        and controls_pass
    )
    if not passed:
        return None
    unit_id = summary.get("run_id")
    intent_id = summary.get("intent_id")
    task_id = summary.get("task_id") or certificate.get("task_id")
    if (
        not isinstance(unit_id, str)
        or not unit_id
        or certificate.get("intent_id") != intent_id
        or certificate.get("task_id") != task_id
    ):
        return None
    try:
        run_id = certificate_dir.parents[2].name
    except IndexError:
        return None
    return {
        "unit_id": unit_id,
        "run_id": run_id,
        "certificate_id": certificate.get("certificate_id"),
        "certificate_verification": str(required["certificate_verification"].resolve()),
        "certificate_sha256": _canonical_sha256(certificate),
        "controls": {
            "case_specific_repairs": 0,
            "manual_generated_artifact_edits": 0,
            "source_gui_test_unchanged": True,
        },
    }


def discover_verified_certificates(
    run_roots: Iterable[Path],
) -> dict[str, list[dict[str, Any]]]:
    records: dict[str, list[dict[str, Any]]] = {}
    seen_paths: set[Path] = set()
    for root in run_roots:
        if not root.exists():
            raise IntentLedgerError(f"certificate run root does not exist: {root}")
        candidates = (
            [root]
            if root.name == "certificate_verification.json"
            else root.rglob("certificate_verification.json")
        )
        for candidate in candidates:
            resolved = candidate.resolve()
            if resolved in seen_paths:
                continue
            seen_paths.add(resolved)
            record = _verified_certificate_record(resolved)
            if record is not None:
                records.setdefault(record["unit_id"], []).append(record)
    for values in records.values():
        values.sort(key=lambda item: (item["run_id"], item["certificate_sha256"]))
    return records


def reconcile_intent_statuses(
    *,
    cohort: Mapping[str, Any],
    baseline_audit: Mapping[str, Any],
    certificate_run_roots: Iterable[Path],
) -> dict[str, Any]:
    cases = list(cohort.get("cases", []))
    if not cases:
        raise IntentLedgerError("fixed cohort has no execution units")
    case_by_id = {_unit_id(case): case for case in cases}
    if len(case_by_id) != len(cases):
        raise IntentLedgerError("fixed cohort has duplicate execution units")
    baseline_results = baseline_audit.get("results")
    if not isinstance(baseline_results, list):
        raise IntentLedgerError("baseline audit has no results array")
    baseline_by_id = {
        item.get("unit_id"): item
        for item in baseline_results
        if isinstance(item, Mapping) and isinstance(item.get("unit_id"), str)
    }
    if set(baseline_by_id) != set(case_by_id):
        missing = sorted(set(case_by_id) - set(baseline_by_id))
        extra = sorted(set(baseline_by_id) - set(case_by_id))
        raise IntentLedgerError(
            f"baseline/cohort unit mismatch: missing={missing}, extra={extra}"
        )
    certificates = discover_verified_certificates(certificate_run_roots)
    unknown = sorted(set(certificates) - set(case_by_id))
    if unknown:
        raise IntentLedgerError(f"certificate evidence is outside the cohort: {unknown}")
    records = []
    for unit_id, case in sorted(
        case_by_id.items(), key=lambda item: int(item[1]["selection_order"])
    ):
        baseline = baseline_by_id[unit_id]
        verified = certificates.get(unit_id, [])
        if baseline.get("normalized_status") == "certified_pass" and not verified:
            raise IntentLedgerError(
                f"baseline pass lacks independently verified certificate: {unit_id}"
            )
        if verified:
            chosen = verified[-1]
            record = {
                "selection_order": case["selection_order"],
                "unit_id": unit_id,
                "source_id": case["source_id"],
                "intent_id": case["intent_id"],
                "capability_contract_sha256": case["capability_contract_sha256"],
                "normalized_status": "certified_pass",
                "run_id": chosen["run_id"],
                "certificate_id": chosen["certificate_id"],
                "certificate_verification": chosen["certificate_verification"],
                "certificate_sha256": chosen["certificate_sha256"],
            }
        else:
            record = {
                "selection_order": case["selection_order"],
                "unit_id": unit_id,
                "source_id": case["source_id"],
                "intent_id": case["intent_id"],
                "capability_contract_sha256": case["capability_contract_sha256"],
                "normalized_status": baseline["normalized_status"],
                "run_id": baseline.get("run_id"),
                "earliest_stop": baseline.get("earliest_stop"),
                "failure_code": baseline.get("failure_code"),
                "unsupported_reason_kind": baseline.get("unsupported_reason_kind"),
                "reason": baseline.get("reason", ""),
            }
        records.append(record)
    counts = Counter(item["normalized_status"] for item in records)
    return {
        "schema_version": 1,
        "scope": "fixed_intent_status_reconciliation",
        "metrics": {
            "execution_units": len(records),
            "certified_pass": counts["certified_pass"],
            "remaining": len(records) - counts["certified_pass"],
            "status_counts": dict(sorted(counts.items())),
        },
        "controls": {
            "certificate_pass_requires_independent_verification": True,
            "baseline_failures_may_not_replace_verified_passes": True,
            "checkpoint_expected_values_copied": False,
            "gui_post_state_copied": False,
        },
        "records": records,
    }


def _tokens(value: str) -> set[str]:
    return {
        token
        for token in re.split(r"[^a-z0-9]+", value.lower())
        if token
    }


def _gap_route(case: Mapping[str, Any], status: Mapping[str, Any]) -> str:
    if status.get("unsupported_reason_kind") == "unregistered_observer_adapter":
        return "observer_adapter_required"
    contract = case.get("capability_contract", {})
    operation = " ".join(
        str(contract.get(name, ""))
        for name in ("canonical_operation", "operation_type")
    )
    operation_tokens = _tokens(operation)
    if operation_tokens & _RUNTIME_HISTORY_TOKENS:
        return "application_history_candidate"
    if operation_tokens & _RUNTIME_COMMAND_TOKENS:
        return "application_runtime_command_candidate"
    deltas = contract.get("target_delta_signature", [])
    oracle_kinds = {
        str(item.get("oracle_kind"))
        for item in deltas
        if isinstance(item, Mapping)
    }
    if oracle_kinds == {"property_equals"}:
        return "uno_property_candidate"
    if any("count" in item for item in oracle_kinds):
        return "uno_collection_candidate"
    return "uno_structured_object_candidate"


def classify_remaining_capability_gaps(
    *, cohort: Mapping[str, Any], ledger: Mapping[str, Any]
) -> dict[str, Any]:
    case_by_id = {_unit_id(case): case for case in cohort.get("cases", [])}
    records = ledger.get("records")
    if not isinstance(records, list) or set(case_by_id) != {
        item.get("unit_id") for item in records if isinstance(item, Mapping)
    }:
        raise IntentLedgerError("ledger does not cover the fixed cohort exactly")
    members = []
    for status in records:
        if status["normalized_status"] == "certified_pass":
            continue
        case = case_by_id[status["unit_id"]]
        contract = deepcopy(case["capability_contract"])
        family_signature = {
            "capability_contract_sha256": case["capability_contract_sha256"],
            "canonical_operation": contract.get("canonical_operation"),
            "operation_type": contract.get("operation_type"),
            "argument_schema": contract.get("argument_schema", []),
            "observer_projection_contract": contract.get(
                "observer_projection_contract", []
            ),
            "target_delta_signature": contract.get("target_delta_signature", []),
            "verification_contract": contract.get("verification_contract"),
        }
        members.append(
            {
                "selection_order": status["selection_order"],
                "unit_id": status["unit_id"],
                "source_id": status["source_id"],
                "intent_id": status["intent_id"],
                "family_id": "capability_" + _canonical_sha256(family_signature)[:12],
                "recommended_route": _gap_route(case, status),
                "family_signature": family_signature,
                "failure_evidence": {
                    "earliest_stop": status.get("earliest_stop"),
                    "failure_code": status.get("failure_code"),
                    "unsupported_reason_kind": status.get(
                        "unsupported_reason_kind"
                    ),
                },
            }
        )
    grouped: dict[str, dict[str, Any]] = {}
    for member in members:
        family = grouped.setdefault(
            member["family_id"],
            {
                "family_id": member["family_id"],
                "recommended_route": member["recommended_route"],
                "family_signature": member["family_signature"],
                "members": [],
            },
        )
        if family["recommended_route"] != member["recommended_route"]:
            raise IntentLedgerError("one capability family received conflicting routes")
        family["members"].append(
            {
                key: member[key]
                for key in ("selection_order", "unit_id", "source_id", "intent_id")
            }
        )
    families = sorted(
        grouped.values(),
        key=lambda item: min(member["selection_order"] for member in item["members"]),
    )
    route_counts = Counter(member["recommended_route"] for member in members)
    return {
        "schema_version": 1,
        "scope": "remaining_fixed_intent_capability_gaps",
        "metrics": {
            "remaining_intents": len(members),
            "capability_families": len(families),
            "route_counts": dict(sorted(route_counts.items())),
        },
        "input_policy": {
            "allowed": [
                "capability_contract",
                "certificate_status",
                "earliest_failure_step",
                "failure_code",
                "unsupported_reason_kind",
            ],
            "checkpoint_expected_values": False,
            "gui_post_state": False,
            "source_assertions": False,
            "source_snippets": False,
        },
        "families": families,
        "members": members,
    }


def build_phase4_capability_plan(gaps: Mapping[str, Any]) -> dict[str, Any]:
    families = gaps.get("families")
    if not isinstance(families, list):
        raise IntentLedgerError("capability gaps have no families array")
    forbidden = _FORBIDDEN_SYNTHESIS_KEYS & _nested_keys(families)
    if forbidden:
        raise IntentLedgerError(
            f"capability gaps contain forbidden synthesis keys: {sorted(forbidden)}"
        )
    route_rank = {route: index for index, route in enumerate(_PHASE4_WAVE_ORDER)}
    unknown_routes = sorted(
        {
            str(item.get("recommended_route"))
            for item in families
            if item.get("recommended_route") not in route_rank
        }
    )
    if unknown_routes:
        raise IntentLedgerError(f"capability gaps have unknown routes: {unknown_routes}")
    waves = []
    for route in _PHASE4_WAVE_ORDER:
        route_families = []
        for family in families:
            if family.get("recommended_route") != route:
                continue
            members = family.get("members")
            if not isinstance(members, list) or not members:
                raise IntentLedgerError("capability family has no members")
            ordered_members = sorted(
                deepcopy(members), key=lambda item: int(item["selection_order"])
            )
            signature = deepcopy(family.get("family_signature"))
            if not isinstance(signature, dict):
                raise IntentLedgerError("capability family has no signature")
            cluster_signature = {
                "route": route,
                "canonical_operation": signature.get("canonical_operation"),
            }
            route_families.append(
                {
                    "family_id": family["family_id"],
                    "implementation_cluster_id": (
                        "implementation_" + _canonical_sha256(cluster_signature)[:12]
                    ),
                    "family_signature": signature,
                    "canary": ordered_members[0],
                    "members": ordered_members,
                    "execution_policy": {
                        "canary_first": True,
                        "reuse_only_after_certificate": True,
                        "unexpected_failure_requires_human_checkpoint": True,
                    },
                }
            )
        route_families.sort(
            key=lambda item: int(item["canary"]["selection_order"])
        )
        if route_families:
            waves.append(
                {
                    "wave": len(waves) + 1,
                    "route": route,
                    "families": route_families,
                    "metrics": {
                        "capability_families": len(route_families),
                        "intents": sum(
                            len(item["members"]) for item in route_families
                        ),
                        "implementation_clusters": len(
                            {
                                item["implementation_cluster_id"]
                                for item in route_families
                            }
                        ),
                    },
                }
            )
    planned_family_ids = {
        family["family_id"] for wave in waves for family in wave["families"]
    }
    input_family_ids = {str(family.get("family_id")) for family in families}
    if planned_family_ids != input_family_ids:
        raise IntentLedgerError("Phase 4 plan does not cover every capability family")
    return {
        "schema_version": 1,
        "scope": "phase4_pre_203_capability_implementation",
        "metrics": {
            "capability_families": len(families),
            "remaining_intents": sum(
                len(family["members"]) for family in families
            ),
            "waves": len(waves),
            "implementation_clusters": len(
                {
                    family["implementation_cluster_id"]
                    for wave in waves
                    for family in wave["families"]
                }
            ),
        },
        "synthesis_boundary": {
            "allowed": [
                "semantic_intent",
                "capability_contract",
                "bound_arguments",
                "official_source_and_uno_idl",
                "linux_runtime_reflection",
                "independently_certified_capabilities",
            ],
            "forbidden_before_command_selection": sorted(
                _FORBIDDEN_SYNTHESIS_KEYS
            ),
        },
        "controls": {
            "case_specific_production_branches": False,
            "source_gui_test_modifications": False,
            "canary_first": True,
            "certificate_required_before_reuse": True,
            "stop_before_203_case_execution": True,
        },
        "terminal_statuses": [
            "certified_pass",
            "grounded_unsupported",
            "blocked_ambiguous",
        ],
        "waves": waves,
    }


__all__ = [
    "IntentLedgerError",
    "classify_remaining_capability_gaps",
    "build_phase4_capability_plan",
    "discover_verified_certificates",
    "reconcile_intent_statuses",
]
