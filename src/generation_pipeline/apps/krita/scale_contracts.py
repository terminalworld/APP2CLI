from __future__ import annotations

from collections.abc import Mapping
from typing import Any


SOURCE_COMMIT = "9069dbc0a2702d366ebd966ad6ccca812b0ed8d7"

FORBIDDEN_TARGET_KEYS = {
    "expected",
    "gui_plan",
    "gui_post_state",
    "source_assertions",
    "coverage",
    "verifier",
    "mutation",
    "certificate",
}

NODE_BOOLEAN_PROPERTIES = {
    "alphaLocked": {
        "property": "alpha_locked",
        "getter_token": "bool alphaLocked() const",
        "setter_token": "void setAlphaLocked(bool value)",
        "context_parent_mnemonic": "t",
        "context_action_mnemonic": "a",
        "seed_node_path": ["Group A", "Paint B"],
        "mutation_alternate_node_path": ["Group A", "Paint A"],
    },
}


def _contains_forbidden(value: Any) -> bool:
    if isinstance(value, Mapping):
        return any(
            str(key).casefold() in FORBIDDEN_TARGET_KEYS or _contains_forbidden(child)
            for key, child in value.items()
        )
    if isinstance(value, list):
        return any(_contains_forbidden(child) for child in value)
    return False


def _source_action(action: Mapping[str, Any]) -> str:
    names = [name for name in action.get("source_action_names", []) if name != "triggered"]
    if len(names) == 1:
        return names[0]
    if not names and isinstance(action.get("handler"), str) and action["handler"]:
        return action["handler"]
    raise ValueError(f"action has no unique semantic source action: {action.get('action_id')}")


def _boolean_property(action: Mapping[str, Any]) -> tuple[str, dict[str, Any]] | None:
    if action.get("family") != "layer_tree" or action.get("commit", {}).get("kind") != "undo_command_push":
        return None
    commit_text = "\n".join(
        str(anchor.get("text", ""))
        for anchor in action.get("source_slice", {}).get("anchors", [])
        if anchor.get("role") == "commit"
    )
    matches = [(token, spec) for token, spec in NODE_BOOLEAN_PROPERTIES.items() if token in commit_text]
    if len(matches) != 1:
        return None
    return matches[0]


def compile_gui_plan(action: Mapping[str, Any]) -> dict[str, Any] | None:
    match = _boolean_property(action)
    if match is None:
        return None
    _token, specification = match
    source_action = _source_action(action)
    return {
        "schema_version": "krita_gui_plan_v1",
        "plan_id": f"scale_{source_action}_node_boolean_context",
        "action_id": action["action_id"],
        "source_action": source_action,
        "primitive": "node_boolean_context_toggle",
        "steps": [
            {
                "op": "pointer_click",
                "selector": {
                    "role": "table cell",
                    "name": specification["seed_node_path"][-1],
                    "search_scope": "visible_application",
                    "required_states": ["focusable", "showing", "visible"],
                    "min_width": 100,
                },
                "coordinate_basis": "selector_extents",
                "pointer_backend": "xdotool",
                "button": 1,
                "ratios": [0.5, 0.5],
            },
            {"op": "key", "sequence": "Menu"},
            {"op": "key", "sequence": specification["context_parent_mnemonic"]},
            {"op": "key", "sequence": specification["context_action_mnemonic"]},
            {"op": "sleep", "seconds": 1},
        ],
    }


def compile_target_binding(action: Mapping[str, Any]) -> dict[str, Any] | None:
    match = _boolean_property(action)
    if match is None:
        return None
    token, specification = match
    binding = {
        "schema_version": "krita_sanitized_target_binding_v1",
        "capability": action["action_id"],
        "surface": "official_pykrita_api",
        "operation": "toggle_node_boolean_property",
        "arguments": {"node_path": specification["seed_node_path"]},
        "fixed_parameters": {"property": specification["property"]},
        "required_official_tokens": [
            specification["getter_token"],
            specification["setter_token"],
        ],
        "source_identity": {
            "commit": SOURCE_COMMIT,
            "source_slice_sha256": action["source_slice"]["sha256"],
            "property_anchor": token,
        },
        "input_separation": {
            "gui_plan_inputs_used": 0,
            "gui_post_state_inputs_used": 0,
            "expected_inputs_used": 0,
            "verifier_inputs_used": 0,
        },
        "mutation_domain": {
            "valid_alternate_node_path": specification["mutation_alternate_node_path"],
            "gui_post_state_inputs_used": 0,
            "expected_inputs_used": 0,
        },
    }
    if _contains_forbidden(binding):
        raise ValueError("sanitized Target binding contains forbidden Evaluation data")
    return binding


def source_terminal_reason(action: Mapping[str, Any]) -> str:
    if action.get("stratum") == "safe_live_canvas_semantic":
        return "live_state_observer_contract_unavailable"
    if action.get("family") == "local_artifact":
        return "typed_artifact_gui_contract_unavailable"
    if action.get("family") == "animation":
        return "animation_seed_and_persisted_observer_contract_unavailable"
    if action.get("family") == "selection_mask":
        return "typed_mask_seed_and_observer_contract_unavailable"
    if action.get("family") == "image_pixel":
        return "typed_tool_seed_and_persisted_observer_contract_unavailable"
    if action.get("family") == "layer_tree":
        return "public_semantic_primitive_unavailable"
    return "source_recipe_or_observer_contract_unavailable"


def compile_scale_record(action: Mapping[str, Any], scale_order: int) -> dict[str, Any]:
    plan = compile_gui_plan(action)
    binding = compile_target_binding(action)
    executable = plan is not None and binding is not None
    return {
        "scale_order": scale_order,
        "action_id": action["action_id"],
        "family": action["family"],
        "stratum": action["stratum"],
        "source_action": _source_action(action),
        "source_slice_sha256": action["source_slice"]["sha256"],
        "compile_status": "executable" if executable else "source_terminal",
        "terminal_reason": None if executable else source_terminal_reason(action),
        "gui_plan": plan,
        "sanitized_target_binding": binding,
        "case_specific_rules": 0,
        "target_inputs_used": 0,
    }
