from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping

from generation_pipeline.prior_knowledge import sha256_file


REQUIRED_DYNAMIC_CHECKS = (
    "structural_tests",
    "non_target_probe",
    "real_application_validation",
    "independent_observer",
    "cleanup_complete",
)


def _certificate_passed(
    path: Path, candidate: Mapping[str, Any]
) -> bool:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    verification = value.get("verification")
    binding = value.get("qualified_prior")
    return (
        isinstance(verification, Mapping)
        and verification.get("passed") is True
        and not verification.get("rejections")
        and isinstance(binding, Mapping)
        and binding.get("prior_id") == candidate.get("prior_id")
        and binding.get("implementation_sha256")
        == candidate.get("source_sha256")
        and binding.get("source_revision")
        == candidate.get("source_revision")
    )


def _source_integrity(candidate: Mapping[str, Any]) -> dict[str, Any]:
    implementation = candidate.get("implementation_ref")
    if not isinstance(implementation, str):
        return {
            "passed": False,
            "reason": "candidate_has_no_implementation_ref",
        }
    path = Path(implementation)
    if not path.is_file():
        return {
            "passed": False,
            "reason": f"implementation_missing:{path}",
        }
    observed = sha256_file(path)
    expected = candidate.get("source_sha256")
    return {
        "passed": observed == expected,
        "path": str(path),
        "expected_sha256": expected,
        "observed_sha256": observed,
        "reason": None if observed == expected else "implementation_hash_drift",
    }


def _test_refs(candidate: Mapping[str, Any]) -> dict[str, Any]:
    refs = [
        Path(value)
        for value in candidate.get("test_refs", [])
        if isinstance(value, str)
    ]
    missing = [str(path) for path in refs if not path.exists()]
    return {
        "passed": bool(refs) and not missing,
        "refs": [str(path) for path in refs],
        "missing": missing,
        "reason": (
            None
            if refs and not missing
            else "candidate_test_evidence_missing"
        ),
    }


def _t1_certificate_check(candidate: Mapping[str, Any]) -> dict[str, Any]:
    refs = [
        Path(value)
        for value in candidate.get("test_refs", [])
        if isinstance(value, str) and value.endswith(".json")
    ]
    passed = [
        str(path)
        for path in refs
        if _certificate_passed(path, candidate)
    ]
    return {
        "passed": bool(passed),
        "certificate_refs": [str(path) for path in refs],
        "passing_certificates": passed,
        "reason": (
            None
            if passed
            else "no_certificate_bound_to_current_implementation"
        ),
    }


def validate_dynamic_probe(report: Mapping[str, Any]) -> dict[str, Any]:
    checks: dict[str, bool] = {}
    missing: list[str] = []
    for name in REQUIRED_DYNAMIC_CHECKS:
        value = report.get(name)
        passed = (
            value is True
            or isinstance(value, Mapping)
            and value.get("passed") is True
        )
        checks[name] = bool(passed)
        if not passed:
            missing.append(name)
    return {
        "passed": not missing,
        "checks": checks,
        "failed_checks": missing,
    }


def qualify_prior_candidate(
    candidate: Mapping[str, Any],
    *,
    dynamic_probe: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    effect_check = candidate.get("effect_check")
    if not isinstance(effect_check, Mapping) or not effect_check.get("passed"):
        return {
            "schema_version": 1,
            "prior_id": candidate.get("prior_id"),
            "status": "effect_contract_rejected",
            "passed": False,
            "effect_check": effect_check,
        }
    integrity = _source_integrity(candidate)
    tests = _test_refs(candidate)
    if not integrity["passed"] or not tests["passed"]:
        return {
            "schema_version": 1,
            "prior_id": candidate.get("prior_id"),
            "status": "static_qualification_rejected",
            "passed": False,
            "source_integrity": integrity,
            "test_evidence": tests,
        }
    tier = candidate.get("confidence_tier")
    if tier == "T1":
        certificate = _t1_certificate_check(candidate)
        return {
            "schema_version": 1,
            "prior_id": candidate.get("prior_id"),
            "status": (
                "reused_verified"
                if certificate["passed"]
                else "certificate_refresh_required"
            ),
            "passed": certificate["passed"],
            "source_integrity": integrity,
            "test_evidence": tests,
            "certificate": certificate,
        }
    if dynamic_probe is None:
        return {
            "schema_version": 1,
            "prior_id": candidate.get("prior_id"),
            "status": "dynamic_probe_required",
            "passed": False,
            "source_integrity": integrity,
            "test_evidence": tests,
        }
    dynamic = validate_dynamic_probe(dynamic_probe)
    return {
        "schema_version": 1,
        "prior_id": candidate.get("prior_id"),
        "status": (
            "reused_verified"
            if dynamic["passed"]
            else "retrieved_but_rejected"
        ),
        "passed": dynamic["passed"],
        "source_integrity": integrity,
        "test_evidence": tests,
        "dynamic_probe": dict(dynamic_probe),
        "dynamic_validation": dynamic,
    }


__all__ = [
    "REQUIRED_DYNAMIC_CHECKS",
    "qualify_prior_candidate",
    "validate_dynamic_probe",
]
