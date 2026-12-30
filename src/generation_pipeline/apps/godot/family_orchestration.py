from __future__ import annotations

from collections import Counter
import json
from pathlib import Path
from typing import Any, Iterable

from generation_pipeline.apps.godot.lane_isolation import SOURCE_FORBIDDEN_KEYS, walk_keys


class GodotFamilyOrchestrationError(ValueError):
    pass


DESCRIPTOR_KEYS = {
    "schema_version",
    "batch_id",
    "source_revision",
    "family",
    "action_ids",
    "selection_basis",
    "queue_path",
    "registry_path",
    "source_root",
    "output_root",
    "contracts",
    "policy",
    "target_lane_opened",
    "forbidden_input_count",
}


def _records(index: dict[str, Any]) -> list[dict[str, Any]]:
    records = index.get("records", index.get("certificates", []))
    return records if isinstance(records, list) else []


def collect_certified_actions(
    evidence_root: str | Path,
    *,
    action_ids: Iterable[str],
) -> dict[str, list[str]]:
    allowed = set(action_ids)
    authorized: set[str] = set()
    for gate_name in ("TRIAL_GATE.json", "SCALE_BATCH_GATE.json", "FAMILY_BATCH_GATE.json"):
        for gate_path in sorted(Path(evidence_root).rglob(gate_name)):
            if "invalid_runs" in gate_path.parts:
                continue
            gate = json.loads(gate_path.read_text(encoding="utf-8"))
            if gate.get("status") == "pass":
                authorized.update(gate.get("trial_success_action_ids", []))
    for gate_path in sorted(Path(evidence_root).rglob("MEMBER_OUTCOME_GATE.json")):
        if "invalid_runs" in gate_path.parts:
            continue
        gate = json.loads(gate_path.read_text(encoding="utf-8"))
        if gate.get("status") == "complete":
            authorized.update(
                record["action_id"]
                for record in gate.get("records", [])
                if record.get("status") == "pass"
            )
    evidence: dict[str, list[str]] = {}
    for path in sorted(Path(evidence_root).rglob("CERTIFICATE_INDEX.json")):
        if "invalid_runs" in path.parts:
            continue
        index = json.loads(path.read_text(encoding="utf-8"))
        if index.get("status") != "pass":
            continue
        for record in _records(index):
            action_id = record.get("action_id")
            if (
                action_id in allowed
                and action_id in authorized
                and record.get("verified") is True
                and record.get("tamper_rejected") is True
            ):
                evidence.setdefault(action_id, []).append(str(path))
    return evidence


def collect_explicit_terminals(
    evidence_root: str | Path,
    *,
    action_ids: Iterable[str],
) -> dict[str, list[dict[str, str]]]:
    allowed = set(action_ids)
    terminals: dict[str, list[dict[str, str]]] = {}
    for path in sorted(Path(evidence_root).rglob("TERMINAL_LEDGER.json")):
        if "invalid_runs" in path.parts:
            continue
        ledger = json.loads(path.read_text(encoding="utf-8"))
        if ledger.get("status") != "complete":
            continue
        for record in ledger.get("records", []):
            action_id = record.get("action_id")
            terminal = record.get("terminal")
            if action_id not in allowed or not isinstance(terminal, str):
                continue
            if terminal.endswith("e2e_certified"):
                continue
            terminals.setdefault(action_id, []).append(
                {"terminal": terminal, "path": str(path)}
            )
    return terminals


def collect_repair_supersessions(
    evidence_root: str | Path,
    *,
    action_ids: Iterable[str],
    certified: dict[str, list[str]],
) -> set[str]:
    allowed = set(action_ids)
    superseded: set[str] = set()
    for path in sorted(Path(evidence_root).rglob("REPAIR_SUPERSESSION_GATE.json")):
        if "invalid_runs" in path.parts:
            continue
        gate = json.loads(path.read_text(encoding="utf-8"))
        if gate.get("status") != "pass":
            continue
        for record in gate.get("records", []):
            action_id = record.get("action_id")
            certificate_path = record.get("repair_certificate_path")
            if (
                action_id in allowed
                and action_id in certified
                and isinstance(certificate_path, str)
                and bool(certificate_path)
                and record.get("repair_certificate_verified") is True
                and record.get("prior_terminal_preserved") is True
            ):
                superseded.add(action_id)
    return superseded


def build_progress_ledger(
    *,
    queue: dict[str, Any],
    registry: dict[str, Any],
    evidence_root: str | Path,
) -> dict[str, Any]:
    new_ids = list(queue["new_action_queue"])
    existing_ids = list(queue["existing_canonical_action_ids"])
    if len(new_ids) != len(set(new_ids)) or len(existing_ids) != len(set(existing_ids)):
        raise GodotFamilyOrchestrationError("fixed action IDs are not unique")
    if set(new_ids) & set(existing_ids):
        raise GodotFamilyOrchestrationError("existing and new action namespaces overlap")

    by_id = {
        record["canonical_action_id"]: record
        for record in registry["canonical_actions"]
    }
    denominator = set(existing_ids) | set(new_ids)
    if not denominator <= set(by_id):
        raise GodotFamilyOrchestrationError("fixed denominator is missing registry records")

    certified = collect_certified_actions(evidence_root, action_ids=new_ids)
    terminals = collect_explicit_terminals(evidence_root, action_ids=new_ids)
    superseded = collect_repair_supersessions(
        evidence_root,
        action_ids=new_ids,
        certified=certified,
    )
    for action_id in superseded:
        terminals.pop(action_id, None)
    conflicts = sorted(set(certified) & set(terminals))
    if conflicts:
        raise GodotFamilyOrchestrationError(
            f"actions have both certified and terminal outcomes: {conflicts}"
        )

    new_records = []
    for position, action_id in enumerate(new_ids):
        if action_id in certified:
            state = "certified"
            evidence = certified[action_id]
        elif action_id in terminals:
            state = "terminal"
            evidence = terminals[action_id]
        else:
            state = "pending_source"
            evidence = []
        new_records.append(
            {
                "queue_position": position,
                "action_id": action_id,
                "family": by_id[action_id]["family"],
                "state": state,
                "evidence": evidence,
            }
        )

    pending = [record for record in new_records if record["state"] == "pending_source"]
    family_counts: dict[str, dict[str, int]] = {}
    for family in sorted({record["family"] for record in new_records}):
        states = Counter(
            record["state"] for record in new_records if record["family"] == family
        )
        family_counts[family] = {
            "denominator": sum(states.values()),
            "certified": states["certified"],
            "terminal": states["terminal"],
            "remaining": states["pending_source"],
        }

    return {
        "schema_version": "godot_global_migration_progress_v1",
        "source_revision": queue["source_revision"],
        "status": "complete" if not pending else "in_progress",
        "denominator": len(existing_ids) + len(new_ids),
        "existing_baseline_count": len(existing_ids),
        "existing_baseline_state": "fixed_prior_pipeline_scope",
        "new_action_count": len(new_ids),
        "new_certified_count": len(certified),
        "new_terminal_count": len(terminals),
        "new_remaining_count": len(pending),
        "next_pending_action_id": pending[0]["action_id"] if pending else None,
        "next_pending_queue_position": pending[0]["queue_position"] if pending else None,
        "family_counts": family_counts,
        "existing_action_ids": existing_ids,
        "new_action_records": new_records,
    }


def validate_family_descriptor(
    descriptor: dict[str, Any],
    *,
    queue: dict[str, Any],
    registry: dict[str, Any],
    progress: dict[str, Any],
) -> dict[str, Any]:
    if set(descriptor) != DESCRIPTOR_KEYS:
        raise GodotFamilyOrchestrationError("family descriptor top-level contract is not exact")
    if descriptor["schema_version"] != "godot_family_run_v1":
        raise GodotFamilyOrchestrationError("unknown family descriptor schema")
    if descriptor["source_revision"] != queue["source_revision"]:
        raise GodotFamilyOrchestrationError("descriptor source revision mismatch")
    if descriptor["target_lane_opened"] is not False:
        raise GodotFamilyOrchestrationError("Target Lane is open in family descriptor")
    if descriptor["forbidden_input_count"] != 0:
        raise GodotFamilyOrchestrationError("descriptor declares forbidden inputs")
    forbidden = SOURCE_FORBIDDEN_KEYS & set(walk_keys(descriptor))
    if forbidden:
        raise GodotFamilyOrchestrationError(
            f"family descriptor contains Target keys: {sorted(forbidden)}"
        )

    action_ids = descriptor["action_ids"]
    if not isinstance(action_ids, list) or not action_ids:
        raise GodotFamilyOrchestrationError("family descriptor action list is empty")
    if len(action_ids) != len(set(action_ids)):
        raise GodotFamilyOrchestrationError("family descriptor action IDs are not unique")
    pending = [
        record["action_id"]
        for record in progress["new_action_records"]
        if record["state"] == "pending_source"
    ]
    if action_ids != pending[: len(action_ids)]:
        raise GodotFamilyOrchestrationError("descriptor is not the next fixed queue prefix")

    by_id = {
        record["canonical_action_id"]: record
        for record in registry["canonical_actions"]
    }
    families = {by_id[action_id]["family"] for action_id in action_ids}
    if families != {descriptor["family"]}:
        raise GodotFamilyOrchestrationError("descriptor crosses top-level families")
    policy = descriptor["policy"]
    if set(policy) != {"line_threshold", "max_attempts", "formal_repetitions"}:
        raise GodotFamilyOrchestrationError("family policy contract is not exact")
    if policy != {
        "line_threshold": 0.5,
        "max_attempts": 3,
        "formal_repetitions": 1,
    }:
        raise GodotFamilyOrchestrationError("descriptor does not use fixed Policy V2")
    if not isinstance(descriptor["contracts"], dict) or not descriptor["contracts"]:
        raise GodotFamilyOrchestrationError("family descriptor contracts are empty")
    return descriptor


__all__ = [
    "GodotFamilyOrchestrationError",
    "build_progress_ledger",
    "collect_certified_actions",
    "collect_explicit_terminals",
    "collect_repair_supersessions",
    "validate_family_descriptor",
]
