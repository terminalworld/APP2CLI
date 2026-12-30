from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from generation_pipeline.apps.godot.lane_isolation import SOURCE_FORBIDDEN_KEYS, walk_keys
from generation_pipeline.apps.godot.selector_contract import validate_plan_selectors


class GodotFamilyBatchCompilerError(ValueError):
    pass


DESCRIPTOR_KEYS = {
    "schema_version",
    "family",
    "source_revision",
    "attempt_index",
    "line_coverage_threshold",
    "max_attempts",
    "target_lane_opened",
    "forbidden_input_count",
    "members",
}
MEMBER_KEYS = {"action_id", "recipe", "plan"}
PLAN_KEYS = {
    "seed_overlay",
    "observer_scene_path",
    "startup_frames",
    "setup_steps",
    "steps",
    "source_assertions",
}


@dataclass(frozen=True)
class CompiledFamilyArtifact:
    relative_path: str
    payload: dict[str, Any]


def _require_exact_keys(value: Mapping[str, Any], expected: set[str], label: str) -> None:
    if set(value) != expected:
        raise GodotFamilyBatchCompilerError(f"{label} contract is not exact")


def _validate_source_only(value: Mapping[str, Any], label: str) -> None:
    forbidden = SOURCE_FORBIDDEN_KEYS & set(walk_keys(value))
    if forbidden:
        raise GodotFamilyBatchCompilerError(
            f"{label} contains Target-lane keys: {sorted(forbidden)}"
        )


def _validate_assertions(assertions: Any) -> None:
    if not isinstance(assertions, list) or not assertions:
        raise GodotFamilyBatchCompilerError("family member assertions are empty")
    for assertion in assertions:
        if not isinstance(assertion, dict) or not isinstance(assertion.get("json_path"), str):
            raise GodotFamilyBatchCompilerError("family assertion contract is invalid")
        operators = sum(key in assertion for key in ("equals", "approximately", "absent"))
        if operators != 1:
            raise GodotFamilyBatchCompilerError("family assertion operator is not unique")


def compile_family_batch(
    descriptor: dict[str, Any],
    *,
    source_packet_loader: Callable[[str], dict[str, Any]],
) -> list[CompiledFamilyArtifact]:
    _require_exact_keys(descriptor, DESCRIPTOR_KEYS, "family descriptor")
    if descriptor["schema_version"] != "godot_declarative_family_batch_v1":
        raise GodotFamilyBatchCompilerError("unknown family descriptor schema")
    if descriptor["target_lane_opened"] is not False or descriptor["forbidden_input_count"] != 0:
        raise GodotFamilyBatchCompilerError("family descriptor does not close Target Lane")
    if not isinstance(descriptor["family"], str) or not descriptor["family"]:
        raise GodotFamilyBatchCompilerError("family name is empty")
    if not isinstance(descriptor["source_revision"], str) or not descriptor["source_revision"]:
        raise GodotFamilyBatchCompilerError("source revision is empty")
    attempt = descriptor["attempt_index"]
    if not isinstance(attempt, int) or isinstance(attempt, bool) or attempt not in {1, 2, 3}:
        raise GodotFamilyBatchCompilerError("attempt index must be 1, 2, or 3")
    threshold = descriptor["line_coverage_threshold"]
    if not isinstance(threshold, (int, float)) or isinstance(threshold, bool) or not 0 < float(threshold) <= 1:
        raise GodotFamilyBatchCompilerError("line coverage threshold is invalid")
    if descriptor["max_attempts"] != 3:
        raise GodotFamilyBatchCompilerError("family attempt budget must remain fixed at three")
    members = descriptor["members"]
    if not isinstance(members, list) or not members:
        raise GodotFamilyBatchCompilerError("family descriptor has no members")
    _validate_source_only(descriptor, "family descriptor")

    action_ids: list[str] = []
    plans: list[tuple[str, dict[str, Any]]] = []
    slices: list[dict[str, Any]] = []
    cohort_records: list[dict[str, str]] = []
    overlays: list[str] = []
    packet_artifacts: list[CompiledFamilyArtifact] = []
    for position, member in enumerate(members, 1):
        if not isinstance(member, dict):
            raise GodotFamilyBatchCompilerError("family member must be an object")
        _require_exact_keys(member, MEMBER_KEYS, "family member")
        action_id = member["action_id"]
        recipe = member["recipe"]
        if not all(isinstance(value, str) and value for value in (action_id, recipe)):
            raise GodotFamilyBatchCompilerError("family member identity is incomplete")
        if action_id in action_ids:
            raise GodotFamilyBatchCompilerError("family action IDs are not unique")
        plan_input = member["plan"]
        if not isinstance(plan_input, dict):
            raise GodotFamilyBatchCompilerError("family plan must be an object")
        _require_exact_keys(plan_input, PLAN_KEYS, "family plan")
        if not isinstance(plan_input["seed_overlay"], str) or not plan_input["seed_overlay"]:
            raise GodotFamilyBatchCompilerError("family seed overlay is empty")
        if not isinstance(plan_input["observer_scene_path"], str) or not plan_input["observer_scene_path"].startswith("res://"):
            raise GodotFamilyBatchCompilerError("family observer path is not project-scoped")
        if not isinstance(plan_input["startup_frames"], int) or isinstance(plan_input["startup_frames"], bool) or plan_input["startup_frames"] < 0:
            raise GodotFamilyBatchCompilerError("family startup frame budget is invalid")
        if not isinstance(plan_input["setup_steps"], list) or not isinstance(plan_input["steps"], list) or not plan_input["steps"]:
            raise GodotFamilyBatchCompilerError("family GUI interaction plan is empty")
        _validate_assertions(plan_input["source_assertions"])
        plan = {
            "schema_version": "godot_source_lane_plan_v2",
            "action_id": action_id,
            "canonical_action_id": action_id,
            "mode": f"declarative_family:{descriptor['family']}",
            "seed_overlay": plan_input["seed_overlay"],
            "observer_scene_path": plan_input["observer_scene_path"],
            "startup_frames": plan_input["startup_frames"],
            "target_lane_opened": False,
            "setup_steps": deepcopy(plan_input["setup_steps"]),
            "steps": deepcopy(plan_input["steps"]),
            "source_assertions": deepcopy(plan_input["source_assertions"]),
        }
        _validate_source_only(plan, "compiled family plan")
        validate_plan_selectors(plan)
        packet = source_packet_loader(action_id)
        if packet.get("action_id") != action_id or not isinstance(packet.get("action_slice"), dict):
            raise GodotFamilyBatchCompilerError("source packet does not match family action")
        _validate_source_only(packet, "family source packet")
        slug = action_id.replace("/", "_").replace(".", "_").lower()
        plans.append((f"attempts/attempt_{attempt:02d}/plans/{position:02d}_{slug}.json", plan))
        packet_artifacts.append(CompiledFamilyArtifact(f"source_packets/{slug}.json", deepcopy(packet)))
        slices.append(deepcopy(packet["action_slice"]))
        action_ids.append(action_id)
        cohort_records.append({"action_id": action_id, "recipe": recipe})
        overlays.append(plan_input["seed_overlay"])

    common_gate = {
        "status": "pass",
        "action_count": len(action_ids),
        "line_coverage_threshold": float(threshold),
        "max_attempts": descriptor["max_attempts"],
        "target_lane_input_count": 0,
        "case_specific_rule_count": 0,
    }
    artifacts = [CompiledFamilyArtifact(path, payload) for path, payload in plans]
    artifacts.extend(packet_artifacts)
    artifacts.extend(
        [
            CompiledFamilyArtifact(
                "TRIAL_COHORT.json",
                {
                    "schema_version": "godot_declarative_family_cohort_v1",
                    "status": "fixed",
                    "source_revision": descriptor["source_revision"],
                    "family": descriptor["family"],
                    "action_count": len(action_ids),
                    "records": cohort_records,
                    "target_lane_opened": False,
                    "forbidden_input_count": 0,
                    "case_specific_rule_count": 0,
                },
            ),
            CompiledFamilyArtifact(
                "ACTION_SLICES.json",
                {
                    "schema_version": "godot_family_action_slices_v1",
                    "source_revision": descriptor["source_revision"],
                    "records": slices,
                },
            ),
            CompiledFamilyArtifact(
                f"ATTEMPT_{attempt:02d}_STATIC_GATE.json",
                {**common_gate, "schema_version": "godot_declarative_family_static_gate_v1"},
            ),
            CompiledFamilyArtifact(
                "IMPLEMENTATION_REVIEW_GATE.json",
                {
                    **common_gate,
                    "schema_version": "godot_declarative_family_review_gate_v1",
                    "review_basis": "declarative source-only family recipe",
                },
            ),
            CompiledFamilyArtifact(
                "SEED_FACTORY_GATE.json",
                {
                    **common_gate,
                    "schema_version": "godot_declarative_family_seed_gate_v1",
                    "overlays": sorted(set(overlays)),
                },
            ),
        ]
    )
    return artifacts
