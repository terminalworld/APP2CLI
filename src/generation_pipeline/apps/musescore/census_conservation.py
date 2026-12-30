from __future__ import annotations

from collections import Counter
from typing import Any


def audit_musescore_census(
    triggers: dict[str, Any],
    canonical: dict[str, Any],
    reviewed: dict[str, Any] | None = None,
    commits: dict[str, Any] | None = None,
) -> dict[str, Any]:
    accepted_actions = (
        [record for record in reviewed["records"] if record["migration_eligible"]]
        if reviewed is not None
        else canonical["actions"]
    )
    accepted_codes = {
        code for action in accepted_actions for code in action["action_codes"]
    }
    dispositions = []
    for record in canonical["trigger_dispositions"]:
        if record["disposition"] == "canonical_action" and record["action_code"] not in accepted_codes:
            dispositions.append(
                {
                    **record,
                    "disposition": "unresolved",
                    "reason": "deterministic_semantic_review_rejected",
                }
            )
        else:
            dispositions.append(record)
    counts = Counter(record["disposition"] for record in dispositions)
    trigger_ids = [record["trigger_id"] for record in dispositions]
    exact = (
        len(dispositions) == triggers["trigger_count"]
        and len(trigger_ids) == len(set(trigger_ids))
        and set(trigger_ids) == {record["trigger_id"] for record in triggers["records"]}
    )
    commit_dispositions = []
    commit_exact = True
    if commits is not None:
        accepted_anchor_ids = {
            anchor["anchor_id"]
            for action in accepted_actions
            for binding in action["binding_evidence"]
            for anchor in binding["commit_evidence"]
        }
        for anchor in commits["records"]:
            if anchor["anchor_id"] in accepted_anchor_ids:
                disposition = "accepted_binding_evidence"
            elif anchor["control_role"] != "primary_mutation":
                disposition = "explicit_exclusion"
            else:
                disposition = "unresolved"
            commit_dispositions.append(
                {"anchor_id": anchor["anchor_id"], "disposition": disposition}
            )
        anchor_ids = [record["anchor_id"] for record in commit_dispositions]
        commit_exact = (
            len(anchor_ids) == commits["anchor_count"]
            and len(anchor_ids) == len(set(anchor_ids))
        )
    checks = {
        "trigger_conservation_exact": exact,
        "commit_anchor_conservation_exact": commit_exact,
        "accepted_codes_match_trigger_dispositions": accepted_codes
        == {record["action_code"] for record in dispositions if record["disposition"] == "canonical_action"},
        "all_actions_have_triggers": all(action["trigger_evidence"] for action in accepted_actions),
        "all_actions_have_commits": all(
            binding["commit_evidence"]
            for action in accepted_actions
            for binding in action["binding_evidence"]
        ),
        "all_actions_pass_semantic_compatibility": all(
            action.get("review_checks", {}).get("trigger_commit_semantic_compatibility", True)
            for action in accepted_actions
        ),
        "target_inputs_zero": canonical["controls"]["target_inputs"] == 0,
        "case_specific_rules_zero": canonical["controls"]["case_specific_rules"] == 0,
    }
    return {
        "schema_version": "musescore_census_conservation_gate_v1",
        "status": "pass" if all(checks.values()) else "fail",
        "raw_trigger_count": triggers["trigger_count"],
        "disposition_counts": dict(sorted(counts.items())),
        "commit_anchor_count": commits["anchor_count"] if commits is not None else None,
        "commit_disposition_counts": dict(
            sorted(Counter(record["disposition"] for record in commit_dispositions).items())
        ),
        "migration_denominator_count": len(accepted_actions),
        "trigger_dispositions": dispositions,
        "checks": checks,
    }
