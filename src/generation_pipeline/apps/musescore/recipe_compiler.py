from __future__ import annotations

from typing import Any

from generation_pipeline.apps.musescore.gui_plan_contract import validate_musescore_gui_plan


def compile_musescore_gui_recipe(
    action: dict[str, Any],
    harness_profile: dict[str, Any],
    *,
    attempt_index: int = 1,
) -> dict[str, Any]:
    sequences = sorted(
        {
            sequence
            for trigger in action.get("trigger_evidence", [])
            for sequence in trigger.get("default_shortcuts", [])
        }
    )
    if not sequences:
        raise ValueError("source action has no default keyboard shortcut")
    main_selector = harness_profile["main_window_selector"]
    canvas_selector = harness_profile["score_canvas_selector"]
    selection_point = harness_profile["score_selection_normalized_point"]
    plan = {
        "schema_version": "musescore_source_gui_plan_v1",
        "action_id": action["action_id"],
        "family": action["family"],
        "attempt_index": attempt_index,
        "valid_attempt_ordinal": attempt_index,
        "source_trigger_code": action["action_codes"][0],
        "source_shortcut_sequence": sequences[0],
        "steps": [
            {"operation": "wait_selector", "selector": main_selector},
            {"operation": "activate", "selector": main_selector},
            {"operation": "wait_selector", "selector": canvas_selector},
            {"operation": "focus", "selector": canvas_selector},
            {
                "operation": "normalized_click",
                "selector": canvas_selector,
                "normalized_point": selection_point,
            },
            {"operation": "key_sequence", "sequence": sequences[0]},
            {"operation": "key_sequence", "sequence": "Ctrl+S"},
            {"operation": "sleep", "seconds": 1.0},
        ],
        "observer_plan": {
            "mode": "fresh_process_canonical_export",
            "format": "musicxml",
            "projection": action["observer_class"],
            "expected_values": 0,
        },
        "case_specific_rules": 0,
        "controls": {
            "target_inputs": 0,
            "expected_values": 0,
            "dynamic_results": 0,
            "case_specific_rules": 0,
        },
    }
    return validate_musescore_gui_plan(plan)
