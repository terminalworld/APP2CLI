from __future__ import annotations

from typing import Any

from generation_pipeline.apps.musescore.selector_contract import validate_musescore_selector


ALLOWED_OPERATIONS = {
    "wait_selector", "activate", "focus", "normalized_click", "key_sequence", "sleep",
    "menu_path", "text_input",
}
FORBIDDEN_KEYS = {
    "expected", "expected_command", "cli_request", "cli_result", "verifier",
    "mutation_result", "certificate_result", "gui_post_state", "source_assertions",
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


def validate_musescore_gui_plan(plan: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(plan, dict):
        raise ValueError("MuseScore GUI plan must be an object")
    forbidden = _forbidden_paths(plan)
    if forbidden:
        raise ValueError(f"forbidden MuseScore GUI plan fields: {forbidden}")
    if not isinstance(plan.get("action_id"), str) or not plan["action_id"]:
        raise ValueError("MuseScore GUI plan requires action_id")
    if int(plan.get("attempt_index", 0)) < 1:
        raise ValueError("MuseScore attempt_index must be positive")
    valid_ordinal = plan.get("valid_attempt_ordinal")
    if valid_ordinal is not None and int(valid_ordinal) not in {1, 2, 3}:
        raise ValueError("valid_attempt_ordinal must be 1, 2, or 3")
    steps = plan.get("steps")
    if not isinstance(steps, list) or not steps:
        raise ValueError("MuseScore GUI plan requires non-empty steps")
    for index, step in enumerate(steps, start=1):
        if not isinstance(step, dict):
            raise ValueError(f"MuseScore GUI step {index} must be an object")
        operation = step.get("operation")
        if operation not in ALLOWED_OPERATIONS:
            raise ValueError(f"unsupported MuseScore GUI operation at step {index}: {operation}")
        if operation not in {"key_sequence", "sleep", "menu_path", "text_input"}:
            validate_musescore_selector(step.get("selector"))
        if operation == "key_sequence" and not isinstance(step.get("sequence"), str):
            raise ValueError("key_sequence requires a string sequence")
        if operation == "normalized_click" and "normalized_point" not in step:
            raise ValueError("normalized_click requires normalized_point")
        if operation == "normalized_click":
            modifiers = step.get("modifiers", [])
            if (
                not isinstance(modifiers, list)
                or len(modifiers) != len(set(modifiers))
                or set(modifiers) - {"shift", "ctrl", "alt"}
            ):
                raise ValueError("normalized_click modifiers must be unique shift/ctrl/alt values")
        if operation == "menu_path" and (
            not isinstance(step.get("path"), list)
            or len(step["path"]) < 2
            or not all(isinstance(value, str) and value for value in step["path"])
        ):
            raise ValueError("menu_path requires at least two non-empty labels")
        if operation == "text_input" and not isinstance(step.get("value"), str):
            raise ValueError("text_input requires a string value")
    if int(plan.get("case_specific_rules", 0)) != 0:
        raise ValueError("case-specific MuseScore GUI rules are forbidden")
    bindings = plan.get("shortcut_bindings", [])
    if not isinstance(bindings, list):
        raise ValueError("shortcut_bindings must be a list")
    for binding in bindings:
        if not isinstance(binding, dict) or set(binding) != {"action_code", "sequence"}:
            raise ValueError("each shortcut binding requires action_code and sequence")
        if binding["action_code"] != plan.get("source_trigger_code"):
            raise ValueError("shortcut binding must target the fixed source trigger")
        if not isinstance(binding["sequence"], str) or not binding["sequence"]:
            raise ValueError("shortcut binding sequence must be non-empty")
    return plan
