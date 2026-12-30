from __future__ import annotations

from pathlib import Path
from typing import Any

from generation_pipeline.apps.obs_studio.source_model import extract_functions


def build_obs_source_packet(
    *,
    source_root: str | Path,
    source_revision: str,
    action: dict[str, Any],
    triggers: dict[str, dict[str, Any]],
    anchors: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    functions, _ = extract_functions(source_root)
    function_by_symbol = {function.symbol: function for function in functions}
    anchor_records = [
        anchors[anchor_id]
        for anchor_id in action["primary_anchor_ids"] + action["support_anchor_ids"]
    ]
    source_functions = []
    for symbol in sorted({record["function"] for record in anchor_records}):
        function = function_by_symbol.get(symbol)
        if function is None:
            continue
        source_functions.append(
            {
                **function.public(),
                "source": function.text[
                    function.start_offset : function.end_offset + 1
                ],
            }
        )
    return {
        "schema_version": "obs_source_lane_packet_v1",
        "source_revision": source_revision,
        "action_id": action["action_id"],
        "family": action["family"],
        "controlled_nl": action["controlled_nl"],
        "typed_inputs": action["typed_inputs"],
        "semantic_delta_schema": action["semantic_delta_schema"],
        "persistence_class": action["persistence_class"],
        "observer_class": action["observer_class"],
        "trigger_evidence": [triggers[trigger_id] for trigger_id in action["trigger_ids"]],
        "primary_commit_evidence": [
            anchors[anchor_id] for anchor_id in action["primary_anchor_ids"]
        ],
        "support_commit_evidence": [
            anchors[anchor_id] for anchor_id in action["support_anchor_ids"]
        ],
        "source_bindings": action["source_bindings"],
        "source_functions": source_functions,
        "required_outputs": [
            "seed_schema",
            "gui_interaction_plan",
            "expected_free_observer_schema",
            "action_slice",
        ],
        "lane_contract": {
            "allowed": [
                "official_source",
                "public_ui_metadata",
                "source_typed_inputs",
                "source_observer_class",
            ],
            "forbidden": [
                "obs_websocket_capability_result",
                "cli_request",
                "cli_result",
                "gui_post_state_literal",
                "source_assertion_expected",
                "verifier",
                "mutation_result",
                "certificate_result",
            ],
        },
        "controls": {
            "target_inputs": 0,
            "expected_values": 0,
            "dynamic_results": 0,
            "case_specific_rules": 0,
        },
    }
