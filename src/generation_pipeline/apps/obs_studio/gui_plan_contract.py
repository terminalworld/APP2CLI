from __future__ import annotations

from typing import Any

from generation_pipeline.apps.obs_studio.selector_contract import validate_obs_selector


ALLOWED_OPERATIONS = {
    "wait_selector", "wait_selector_any", "activate", "focus", "replace_text", "key",
    "wait_selector_absent", "set_accessible_text", "type_accessible_text", "type_x11_text",
    "set_accessible_value", "select_option", "normalized_click", "sleep",
    "type_focused_text", "key_focused", "type_focused_search",
    "select_menu_path_by_prefix",
    "select_menu_path_by_ordinal",
}
FORBIDDEN_KEYS = {
    "expected", "expected_command", "cli_request", "cli_result", "verifier",
    "mutation_result", "certificate_result", "gui_post_state",
}


def _forbidden_paths(value: Any, path: str = "$") -> list[str]:
    result = []
    if isinstance(value, dict):
        for key, item in value.items():
            child = f"{path}.{key}"
            if str(key).lower() in FORBIDDEN_KEYS:
                result.append(child)
            result.extend(_forbidden_paths(item, child))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            result.extend(_forbidden_paths(item, f"{path}[{index}]"))
    return result


def validate_obs_gui_plan(plan: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(plan, dict):
        raise ValueError("OBS GUI plan must be an object")
    forbidden = _forbidden_paths(plan)
    if forbidden:
        raise ValueError(f"forbidden OBS GUI plan fields: {forbidden}")
    if not isinstance(plan.get("action_id"), str) or not plan["action_id"]:
        raise ValueError("OBS GUI plan requires action_id")
    attempt = int(plan.get("attempt_index", 0))
    if attempt < 1:
        raise ValueError("OBS GUI attempt_index must be positive")
    valid_ordinal = plan.get("valid_attempt_ordinal")
    if valid_ordinal is not None and int(valid_ordinal) not in {1, 2, 3}:
        raise ValueError("OBS GUI valid_attempt_ordinal must be 1, 2, or 3")
    steps = plan.get("steps")
    if not isinstance(steps, list) or not steps:
        raise ValueError("OBS GUI plan requires non-empty steps")
    for index, step in enumerate(steps, start=1):
        if not isinstance(step, dict):
            raise ValueError(f"OBS GUI step {index} must be an object")
        operation = step.get("operation")
        if operation not in ALLOWED_OPERATIONS:
            raise ValueError(f"unsupported OBS GUI operation at step {index}: {operation}")
        if operation not in {
            "sleep", "type_focused_text", "key_focused", "type_focused_search",
            "select_menu_path_by_prefix",
            "select_menu_path_by_ordinal",
        }:
            validate_obs_selector(step.get("selector"))
        if operation == "select_menu_path_by_prefix":
            levels = step.get("levels")
            if not isinstance(levels, list) or not levels:
                raise ValueError("select_menu_path_by_prefix requires non-empty levels")
            if any(
                not isinstance(level, dict)
                or not isinstance(level.get("key"), str)
                or int(level.get("presses", 1)) < 1
                for level in levels
            ):
                raise ValueError("invalid select_menu_path_by_prefix level")
        if operation == "select_menu_path_by_ordinal":
            levels = step.get("levels")
            if not isinstance(levels, list) or not levels:
                raise ValueError("select_menu_path_by_ordinal requires non-empty levels")
            if any(
                not isinstance(level, dict)
                or level.get("anchor") not in {"home", "end"}
                or level.get("direction") not in {"up", "down"}
                or not isinstance(level.get("offset"), int)
                or isinstance(level.get("offset"), bool)
                or level["offset"] < 0
                for level in levels
            ):
                raise ValueError("invalid select_menu_path_by_ordinal level")
        if operation == "normalized_click" and "normalized_point" not in step:
            raise ValueError("normalized_click requires normalized_point")
    if int(plan.get("case_specific_rules", 0)) != 0:
        raise ValueError("case-specific OBS GUI rules are forbidden")
    return plan
