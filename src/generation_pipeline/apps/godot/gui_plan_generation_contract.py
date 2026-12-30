from __future__ import annotations

from typing import Any

from generation_pipeline.apps.godot.lane_isolation import validate_source_packet_payload
from generation_pipeline.apps.godot.selector_contract import validate_plan_selectors


class GodotGuiPlanGenerationError(ValueError):
    pass


REVISION_MODES = {"standalone_revision", "atomic_suite_member"}


def validate_gui_plan_revision(
    revision: dict[str, Any],
    *,
    source_packet: dict[str, Any],
    base_plan: dict[str, Any],
) -> dict[str, Any]:
    common_required = {
        "schema_version",
        "action_id",
        "canonical_action_id",
        "attempt_index",
        "base_attempt_index",
        "revision_mode",
        "coverage_objectives",
        "source_rationale",
        "mutually_exclusive_branch_evidence",
        "target_lane_opened",
        "forbidden_input_count",
        "plan",
    }
    schema = revision.get("schema_version")
    if schema == "godot_gui_plan_revision_v1":
        required = common_required
    elif schema == "godot_gui_plan_revision_v2":
        required = common_required | {
            "semantic_commit_evidence",
            "oracle_policy",
            "seed_precondition_evidence",
            "source_derived_assertion_evidence",
        }
    else:
        raise GodotGuiPlanGenerationError("unknown GUI plan revision schema")
    if set(revision) != required:
        raise GodotGuiPlanGenerationError("GUI plan revision top-level contract is not exact")
    if revision["action_id"] != source_packet["action_id"]:
        raise GodotGuiPlanGenerationError("revision action differs from source packet")
    if revision["canonical_action_id"] != source_packet["canonical_action_id"]:
        raise GodotGuiPlanGenerationError("revision canonical action differs from source packet")
    attempt = revision["attempt_index"]
    base_attempt = revision["base_attempt_index"]
    if not isinstance(attempt, int) or not isinstance(base_attempt, int):
        raise GodotGuiPlanGenerationError("attempt indexes must be integers")
    if attempt not in {2, 3} or base_attempt != attempt - 1:
        raise GodotGuiPlanGenerationError("repair revisions must be contiguous attempts 2 or 3")
    if revision["revision_mode"] not in REVISION_MODES:
        raise GodotGuiPlanGenerationError("unknown GUI plan revision mode")
    if revision["target_lane_opened"] is not False or revision["forbidden_input_count"] != 0:
        raise GodotGuiPlanGenerationError("GUI plan revision opens or declares Target inputs")

    known_holes = {
        item["hole_id"]
        for item in source_packet["coverage_holes"]["line_holes"]
        + source_packet["coverage_holes"]["branch_holes"]
    }
    objectives = revision["coverage_objectives"]
    if not isinstance(objectives, list) or not objectives:
        raise GodotGuiPlanGenerationError("coverage objectives are empty")
    if len(objectives) != len(set(objectives)) or not set(objectives) <= known_holes:
        raise GodotGuiPlanGenerationError("coverage objectives are unknown or duplicated")

    rationale = revision["source_rationale"]
    if not isinstance(rationale, list) or not rationale:
        raise GodotGuiPlanGenerationError("source rationale is empty")
    for anchor in rationale:
        if set(anchor) != {"path", "line", "role", "reason"}:
            raise GodotGuiPlanGenerationError("source rationale anchor is not exact")
        if not isinstance(anchor["line"], int) or anchor["line"] <= 0:
            raise GodotGuiPlanGenerationError("source rationale line is invalid")
        if not all(isinstance(anchor[key], str) and anchor[key] for key in ("path", "role", "reason")):
            raise GodotGuiPlanGenerationError("source rationale fields are invalid")

    mutual = revision["mutually_exclusive_branch_evidence"]
    if revision["revision_mode"] == "standalone_revision":
        if mutual != []:
            raise GodotGuiPlanGenerationError("standalone revision cannot claim suite evidence")
    else:
        if not isinstance(mutual, list) or len(mutual) < 2:
            raise GodotGuiPlanGenerationError("atomic suite requires at least two branch predicates")
        for record in mutual:
            if set(record) != {"path", "line", "predicate", "commit_boundary"}:
                raise GodotGuiPlanGenerationError("suite branch evidence is not exact")

    plan = revision["plan"]
    if plan.get("action_id") != revision["action_id"]:
        raise GodotGuiPlanGenerationError("embedded plan action differs from revision")
    if plan.get("target_lane_opened") is not False:
        raise GodotGuiPlanGenerationError("embedded plan opens Target Lane")
    if not isinstance(plan.get("steps"), list) or not plan["steps"]:
        raise GodotGuiPlanGenerationError("embedded plan steps are empty")
    if schema == "godot_gui_plan_revision_v1":
        if plan.get("source_assertions") != base_plan.get("source_assertions"):
            raise GodotGuiPlanGenerationError("repair revision changed the fixed GUI oracle")
    else:
        commit_evidence = revision["semantic_commit_evidence"]
        if not isinstance(commit_evidence, list) or len(commit_evidence) != 1:
            raise GodotGuiPlanGenerationError("each atomic plan requires exactly one commit evidence record")
        commit = commit_evidence[0]
        if set(commit) != {
            "path",
            "line",
            "commit_boundary",
            "semantic_delta",
            "trigger_step_indexes",
        }:
            raise GodotGuiPlanGenerationError("semantic commit evidence is not exact")
        if not isinstance(commit["line"], int) or commit["line"] <= 0:
            raise GodotGuiPlanGenerationError("semantic commit source line is invalid")
        indexes = commit["trigger_step_indexes"]
        if (
            not isinstance(indexes, list)
            or not indexes
            or len(indexes) != len(set(indexes))
            or not all(isinstance(index, int) and 0 <= index < len(plan["steps"]) for index in indexes)
        ):
            raise GodotGuiPlanGenerationError("semantic trigger step indexes are invalid")
        oracle_policy = revision["oracle_policy"]
        assertion_evidence = revision["source_derived_assertion_evidence"]
        seed_evidence = revision["seed_precondition_evidence"]
        seed_overlay = plan.get("seed_overlay")
        if seed_overlay:
            if not isinstance(seed_evidence, list) or not seed_evidence:
                raise GodotGuiPlanGenerationError("generated seed overlay lacks source evidence")
            for evidence in seed_evidence:
                if set(evidence) != {
                    "overlay_path",
                    "property",
                    "value",
                    "source_path",
                    "source_line",
                    "rationale",
                }:
                    raise GodotGuiPlanGenerationError("seed precondition evidence is not exact")
                if evidence["overlay_path"] != seed_overlay:
                    raise GodotGuiPlanGenerationError("seed evidence names a different overlay")
                if not isinstance(evidence["source_line"], int) or evidence["source_line"] <= 0:
                    raise GodotGuiPlanGenerationError("seed evidence source line is invalid")
        elif seed_evidence != []:
            raise GodotGuiPlanGenerationError("revision without overlay cannot claim seed evidence")
        if revision["revision_mode"] == "standalone_revision":
            if oracle_policy == "fixed_base_oracle":
                if plan.get("source_assertions") != base_plan.get("source_assertions"):
                    raise GodotGuiPlanGenerationError("standalone revision changed the fixed GUI oracle")
                if assertion_evidence != []:
                    raise GodotGuiPlanGenerationError("fixed standalone oracle cannot add derivations")
            elif oracle_policy == "source_derived_oracle_strengthening":
                base_assertions = base_plan.get("source_assertions", [])
                assertions = plan.get("source_assertions", [])
                if assertions[: len(base_assertions)] != base_assertions or len(assertions) <= len(base_assertions):
                    raise GodotGuiPlanGenerationError("oracle strengthening must preserve and extend base assertions")
                added_paths = {
                    item["json_path"] for item in assertions[len(base_assertions) :]
                }
                evidence_paths = {
                    item.get("json_path") for item in assertion_evidence
                }
                if added_paths != evidence_paths:
                    raise GodotGuiPlanGenerationError("strengthened assertions lack exact source evidence")
            else:
                raise GodotGuiPlanGenerationError("unknown standalone oracle policy")
        else:
            if oracle_policy != "source_derived_atomic_suite_oracle":
                raise GodotGuiPlanGenerationError("atomic suite member requires a source-derived oracle")
            if not isinstance(plan.get("source_assertions"), list) or not plan["source_assertions"]:
                raise GodotGuiPlanGenerationError("atomic suite member assertions are empty")
            if not isinstance(assertion_evidence, list) or not assertion_evidence:
                raise GodotGuiPlanGenerationError("atomic suite assertion evidence is empty")
            asserted_paths = {item["json_path"] for item in plan["source_assertions"]}
            evidenced_paths = set()
            for evidence in assertion_evidence:
                if set(evidence) != {
                    "json_path",
                    "source_path",
                    "source_line",
                    "rationale",
                }:
                    raise GodotGuiPlanGenerationError("source-derived assertion evidence is not exact")
                if not isinstance(evidence["source_line"], int) or evidence["source_line"] <= 0:
                    raise GodotGuiPlanGenerationError("assertion evidence line is invalid")
                evidenced_paths.add(evidence["json_path"])
            if asserted_paths != evidenced_paths:
                raise GodotGuiPlanGenerationError("suite assertions and source evidence differ")
    validate_plan_selectors(plan)
    validate_source_packet_payload(revision)
    return revision
