from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
from typing import Any

from generation_pipeline.apps.obs_studio.source_model import extract_functions, function_calls, stable_id


@dataclass(frozen=True)
class AnchorRule:
    pattern: re.Pattern[str]
    target_domain: str
    mutation_verb: str
    persistence_class: str
    observer_class: str


RULES = (
    AnchorRule(re.compile(r"^obs_scene_add$"), "scene", "create_item", "scene_collection_persistent", "scene_graph"),
    AnchorRule(re.compile(r"^obs_scene_create$"), "scene", "create", "scene_collection_persistent", "scene_graph"),
    AnchorRule(re.compile(r"^obs_scene_duplicate$"), "scene", "duplicate", "scene_collection_persistent", "scene_graph"),
    AnchorRule(re.compile(r"^obs_sceneitem_remove$"), "scene_item", "remove", "scene_collection_persistent", "scene_graph"),
    AnchorRule(re.compile(r"^obs_sceneitem_set_(?P<property>[a-z0-9_]+)$"), "scene_item", "set_property", "scene_collection_persistent", "scene_item_state"),
    AnchorRule(re.compile(r"^obs_sceneitem_group_(?P<operation>add_item|remove_item)$"), "scene_item", "change_group_membership", "scene_collection_persistent", "scene_graph"),
    AnchorRule(re.compile(r"^obs_source_create(?:_private)?$"), "source", "create", "scene_collection_persistent", "source_registry"),
    AnchorRule(re.compile(r"^obs_source_remove$"), "source", "remove", "scene_collection_persistent", "source_registry"),
    AnchorRule(re.compile(r"^obs_source_set_name$"), "source", "rename", "scene_collection_persistent", "source_registry"),
    AnchorRule(re.compile(r"^obs_source_update$"), "source", "update_settings", "scene_collection_persistent", "source_settings"),
    AnchorRule(re.compile(r"^obs_source_filter_(?P<operation>add|remove|set_order)$"), "source_filter", "change_membership", "scene_collection_persistent", "source_filter_list"),
    AnchorRule(re.compile(r"^obs_source_set_(?P<property>volume|muted|monitoring_type|sync_offset|balance|enabled)$"), "source", "set_live_property", "live_frontend_semantic", "source_live_state"),
    AnchorRule(re.compile(r"^obs_frontend_set_current_(?P<property>scene|preview_scene|scene_collection|profile)$"), "frontend", "set_current", "live_frontend_semantic", "frontend_state"),
    AnchorRule(re.compile(r"^obs_frontend_set_preview_program_mode$"), "frontend", "set_studio_mode", "live_frontend_semantic", "frontend_state"),
    AnchorRule(re.compile(r"^obs_frontend_preview_program_trigger_transition$"), "frontend", "trigger_transition", "live_frontend_semantic", "frontend_state"),
    AnchorRule(re.compile(r"^obs_frontend_(?P<feature>streaming|recording|replay_buffer|virtualcam)_(?P<operation>start|stop|pause|unpause)$"), "output_lifecycle", "change_state", "external_or_local_output", "output_state"),
    AnchorRule(re.compile(r"^obs_output_(?P<operation>start|stop|pause)$"), "output_lifecycle", "change_state", "external_or_local_output", "output_state"),
    AnchorRule(re.compile(r"^config_set_(?P<type>string|bool|int|uint|double)$"), "profile_config", "set_value", "profile_config_persistent", "config_value"),
    AnchorRule(re.compile(r"^config_save(?:_safe)?$"), "profile_config", "save", "profile_config_persistent", "config_file"),
    AnchorRule(re.compile(r"^(?:SaveProject|SaveProjectNow|SaveProjectDeferred|saveAll)$"), "scene_collection", "save", "scene_collection_persistent", "scene_collection_file"),
    AnchorRule(re.compile(r"^obs_save_sources$"), "scene_collection", "save_sources", "scene_collection_persistent", "scene_collection_file"),
)

_SESSION_CONFIG_KEY_RE = re.compile(
    r"(?:geometry|dock|gridmode|previewenabled|sceneduplicationmode|swapscenesmode|"
    r"snapping|spacing|systray|multiview|studiomodelabels|sourceicons)", re.I
)
_STRING_LITERAL_RE = re.compile(r'"([^"\\]*(?:\\.[^"\\]*)*)"')


def _match_rule(method: str) -> tuple[AnchorRule, dict[str, str]] | None:
    for rule in RULES:
        match = rule.pattern.fullmatch(method)
        if match:
            return rule, {key: value for key, value in match.groupdict().items() if value is not None}
    return None


def inventory_obs_commit_anchors(source_root: str | Path) -> dict[str, Any]:
    functions, _ = extract_functions(source_root)
    records: list[dict[str, Any]] = []
    for function in functions:
        setup_function = bool(
            re.search(r"(?:Default|Init|Initialize|Load|Reset)", function.method)
        )
        for call in function_calls(function):
            matched = _match_rule(str(call["method"]))
            if matched is None:
                continue
            rule, qualifiers = matched
            target_domain = rule.target_domain
            persistence_class = rule.persistence_class
            observer_class = rule.observer_class
            context = f"{function.path} {function.symbol}".lower()
            if target_domain == "source" and "filter" in context:
                target_domain = "source_filter"
                observer_class = "source_filter_list"
            elif (
                target_domain == "source"
                and call["method"] in {"obs_source_remove", "obs_source_set_name"}
                and "scene" in context
            ):
                target_domain = "scene"
                observer_class = "scene_graph"
            if target_domain in {"source", "source_filter"}:
                subtype = None
                for token, value in (
                    ("colorsourcetoolbar", "color_source"),
                    ("imagesourcetoolbar", "image_source"),
                    ("textsourcetoolbar", "text_source"),
                    ("obsaudio", "audio_source"),
                    ("obsadvaudioctrl", "audio_source"),
                    ("volumecontrol", "audio_source"),
                    ("filter", "source_filter"),
                ):
                    if token in context:
                        subtype = value
                        break
                if subtype:
                    qualifiers = {**qualifiers, "source_subtype": subtype}
            if target_domain == "profile_config":
                literals = _STRING_LITERAL_RE.findall(str(call["expression"]))
                if len(literals) >= 2 and _SESSION_CONFIG_KEY_RE.search(literals[1]):
                    target_domain = "frontend_session"
                    persistence_class = "frontend_session"
                    observer_class = "config_value"
            if (
                call["method"] == "obs_scene_duplicate"
                and "OBS_SCENE_DUP_PRIVATE" in str(call["expression"])
            ):
                target_domain = "frontend_session"
                persistence_class = "frontend_session"
                observer_class = "frontend_state"
                qualifiers = {**qualifiers, "purpose": "preview_program_private_copy"}
            records.append(
                {
                    "anchor_id": stable_id(
                        "obs_commit",
                        function.path,
                        call["line"],
                        function.symbol,
                        call["expression"],
                    ),
                    "path": function.path,
                    "line": call["line"],
                    "function": function.symbol,
                    "function_start_line": function.start_line,
                    "function_end_line": function.end_line,
                    "call": call["method"],
                    "qualified_call": call["token"],
                    "expression": call["expression"],
                    "target_domain": target_domain,
                    "mutation_verb": rule.mutation_verb,
                    "persistence_class": persistence_class,
                    "observer_class": observer_class,
                    "qualifiers": qualifiers,
                    "setup_function": setup_function,
                    "control_role": (
                        "undo"
                        if str(call.get("lambda_name") or "").lower().startswith("undo")
                        else "redo"
                        if str(call.get("lambda_name") or "").lower().startswith("redo")
                        else "callback_lambda"
                        if call.get("inside_lambda")
                        else "primary"
                    ),
                }
            )
    records.sort(key=lambda item: (item["path"], item["line"], item["anchor_id"]))
    return {
        "schema_version": "obs_commit_anchor_inventory_v1",
        "source_root": ".",
        "anchor_count": len(records),
        "records": records,
        "controls": {
            "target_inputs": 0,
            "dynamic_results": 0,
            "case_specific_rules": 0,
        },
    }
