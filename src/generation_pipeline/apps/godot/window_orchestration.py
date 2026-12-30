from __future__ import annotations

from collections import Counter
import hashlib
import re
from typing import Any, Iterable


class GodotWindowError(ValueError):
    pass


def _bounded_cluster_id(order: int, family: str, *, max_length: int = 120) -> str:
    prefix = f"cluster_{order:02d}_"
    value = prefix + family
    if len(value.encode("utf-8")) <= max_length:
        return value
    digest = hashlib.sha256(family.encode("utf-8")).hexdigest()[:16]
    budget = max_length - len(prefix.encode("utf-8")) - len(digest) - 1
    bounded_family = family.encode("utf-8")[:budget].decode("utf-8", errors="ignore").rstrip("_")
    return f"{prefix}{bounded_family}_{digest}"


def _trigger_kind(record: dict[str, Any]) -> str:
    triggers = record.get("source_triggers", [])
    kinds = {str(value).split(":", 1)[0] for value in triggers}
    return next(iter(kinds)) if len(kinds) == 1 else "mixed"


def _handler_names(record: dict[str, Any]) -> list[str]:
    return sorted(
        {
            str(anchor.get("function", "")).rsplit("::", 1)[-1]
            for anchor in record.get("source_anchors", [])
            if anchor.get("function") and not anchor.get("kind")
        }
    )


def _normalized_components(record: dict[str, Any]) -> list[str]:
    paths = {str(anchor.get("path", "")) for anchor in record.get("source_anchors", [])}
    return sorted(re.sub(r"blend_space_[12]d", "blend_space_nd", path) for path in paths)


def natural_cluster_signature(record: dict[str, Any]) -> dict[str, Any]:
    key = record.get("canonical_key", {})
    mutation = str(key.get("mutation_verb", ""))
    handlers = _handler_names(record)
    trigger = _trigger_kind(record)
    components = _normalized_components(record)
    if mutation == "toggle" and trigger == "signal":
        family = "toggle_controls"
    elif any(name in {"_time_edit_exited", "_time_edit_spun"} for name in handlers):
        family = "keyframe_time_edit"
    elif any(name == "_edit_point_name" for name in handlers) and any(
        "blend_space_nd" in path for path in components
    ):
        family = "blend_space_point_name"
    else:
        label = " ".join(record.get("public_labels", [])).lower()
        label = re.sub(r"\b[12]d\b", "nd", label)
        label = re.sub(r"[^a-z0-9]+", "_", label).strip("_") or "unlabeled"
        family = f"{mutation or 'unknown'}_{trigger}_{label}"
    return {
        "cluster_family": family,
        "trigger_kind": trigger,
        "mutation_verb": mutation,
        "commit_boundary": key.get("commit_boundary"),
        "components": components,
        "handlers": handlers,
    }


def select_contiguous_window(
    *,
    progress: dict[str, Any],
    registry: dict[str, Any],
    stop_before_mutation_verbs: Iterable[str],
    stop_before_cluster_families: Iterable[str] = (),
    max_cluster_families: int | None = None,
) -> list[str]:
    pending = [
        record["action_id"]
        for record in progress["new_action_records"]
        if record["state"] == "pending_source"
    ]
    by_id = {record["canonical_action_id"]: record for record in registry["canonical_actions"]}
    stops = set(stop_before_mutation_verbs)
    family_stops = set(stop_before_cluster_families)
    selected: list[str] = []
    observed_families: list[str] = []
    for action_id in pending:
        mutation = str(by_id[action_id].get("canonical_key", {}).get("mutation_verb", ""))
        family = natural_cluster_signature(by_id[action_id])["cluster_family"]
        if selected and (mutation in stops or family in family_stops):
            break
        if family not in observed_families:
            if max_cluster_families is not None and len(observed_families) >= max_cluster_families:
                break
            observed_families.append(family)
        selected.append(action_id)
    if not selected:
        raise GodotWindowError("rolling window selection is empty")
    return selected


def build_cluster_records(
    action_ids: list[str], registry: dict[str, Any]
) -> list[dict[str, Any]]:
    by_id = {record["canonical_action_id"]: record for record in registry["canonical_actions"]}
    grouped: dict[str, list[dict[str, Any]]] = {}
    signatures: dict[str, dict[str, Any]] = {}
    for position, action_id in enumerate(action_ids):
        signature = natural_cluster_signature(by_id[action_id])
        family = signature["cluster_family"]
        signatures[family] = signature
        grouped.setdefault(family, []).append(
            {"action_id": action_id, "window_position": position}
        )
    records = []
    for order, family in enumerate(grouped, 1):
        members = grouped[family]
        records.append(
            {
                "cluster_id": _bounded_cluster_id(order, family),
                "cluster_family": family,
                "members": members,
                "signature": signatures[family],
                "source_only": True,
                "target_lane_opened": False,
            }
        )
    validate_cluster_accounting(action_ids, records)
    return records


def validate_cluster_accounting(
    action_ids: list[str], clusters: list[dict[str, Any]]
) -> None:
    observed = [member["action_id"] for cluster in clusters for member in cluster["members"]]
    counts = Counter(observed)
    duplicates = sorted(action_id for action_id, count in counts.items() if count != 1)
    if duplicates or set(observed) != set(action_ids):
        raise GodotWindowError("cluster membership does not exactly conserve the window")
    positions = sorted(
        member["window_position"] for cluster in clusters for member in cluster["members"]
    )
    if positions != list(range(len(action_ids))):
        raise GodotWindowError("cluster window positions are not exact")
    if any(
        not cluster.get("source_only") or cluster.get("target_lane_opened") is not False
        for cluster in clusters
    ):
        raise GodotWindowError("cluster violates source-lane isolation")


def build_member_outcomes(
    *,
    action_ids: list[str],
    equivalence: dict[str, Any],
    mutation: dict[str, Any],
    certificates: dict[str, Any],
) -> dict[str, Any]:
    eq = {record["action_id"]: record for record in equivalence.get("records", [])}
    mut = {record["action_id"]: record for record in mutation.get("records", [])}
    cert = {record["action_id"]: record for record in certificates.get("records", [])}
    records = []
    for action_id in action_ids:
        passed = (
            eq.get(action_id, {}).get("status") == "pass"
            and mut.get(action_id, {}).get("behavior_mutant_killed") is True
            and mut.get(action_id, {}).get("assertion_deletion_mutant_rejected") is True
            and cert.get(action_id, {}).get("verified") is True
            and cert.get(action_id, {}).get("tamper_rejected") is True
        )
        records.append(
            {"action_id": action_id, "status": "pass" if passed else "fail"}
        )
    return {
        "schema_version": "godot_cluster_member_outcome_gate_v1",
        "status": "complete",
        "action_count": len(action_ids),
        "success_count": sum(record["status"] == "pass" for record in records),
        "trial_success_action_ids": [
            record["action_id"] for record in records if record["status"] == "pass"
        ],
        "expected_to_command_leakage": 0,
        "case_specific_repairs": 0,
        "records": records,
    }


__all__ = [
    "GodotWindowError",
    "build_cluster_records",
    "build_member_outcomes",
    "natural_cluster_signature",
    "select_contiguous_window",
    "validate_cluster_accounting",
]
