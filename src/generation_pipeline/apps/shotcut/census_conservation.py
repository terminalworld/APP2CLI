from __future__ import annotations

from collections import Counter
from typing import Any


def audit_shotcut_census(
    triggers: dict[str, Any],
    commits: dict[str, Any],
    canonical: dict[str, Any],
    reviewed: dict[str, Any],
) -> dict[str, Any]:
    accepted = [record for record in reviewed["records"] if record["migration_eligible"]]
    accepted_action_ids = {record["action_id"] for record in accepted}
    dispositions = []
    for record in canonical["trigger_dispositions"]:
        if record["disposition"] == "canonical_action" and record["action_id"] not in accepted_action_ids:
            dispositions.append({**record, "disposition": "unresolved", "reason": "deterministic_review_rejected"})
        else:
            dispositions.append(record)
    trigger_ids = [record["trigger_id"] for record in dispositions]
    accepted_anchor_ids = {
        anchor["anchor_id"]
        for action in accepted
        for binding in action["binding_evidence"]
        for anchor in binding["commit_evidence"]
    }
    commit_dispositions = [
        {
            "anchor_id": anchor["anchor_id"],
            "disposition": "accepted_binding_evidence"
            if anchor["anchor_id"] in accepted_anchor_ids
            else ("explicit_exclusion" if anchor["control_role"] != "primary_mutation" else "unresolved"),
        }
        for anchor in commits["records"]
    ]
    commit_ids = [record["anchor_id"] for record in commit_dispositions]
    checks = {
        "trigger_conservation_exact": len(trigger_ids) == triggers["trigger_count"]
        and len(trigger_ids) == len(set(trigger_ids))
        and set(trigger_ids) == {record["trigger_id"] for record in triggers["records"]},
        "commit_conservation_exact": len(commit_ids) == commits["anchor_count"]
        and len(commit_ids) == len(set(commit_ids)),
        "all_accepted_have_trigger_commit_observer": all(
            action["trigger_evidence"]
            and action["observer_class"]
            and all(binding["commit_evidence"] for binding in action["binding_evidence"])
            for action in accepted
        ),
        "target_inputs_zero": canonical["controls"]["target_inputs"] == 0,
        "expected_values_zero": canonical["controls"]["expected_values"] == 0,
        "case_specific_rules_zero": canonical["controls"]["case_specific_rules"] == 0,
    }
    return {
        "schema_version": "shotcut_census_conservation_gate_v1",
        "status": "pass" if all(checks.values()) else "fail",
        "raw_trigger_count": triggers["trigger_count"],
        "trigger_disposition_counts": dict(sorted(Counter(record["disposition"] for record in dispositions).items())),
        "commit_anchor_count": commits["anchor_count"],
        "commit_disposition_counts": dict(sorted(Counter(record["disposition"] for record in commit_dispositions).items())),
        "migration_denominator_count": len(accepted),
        "trigger_dispositions": dispositions,
        "checks": checks,
    }
