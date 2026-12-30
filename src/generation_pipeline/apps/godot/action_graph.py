from __future__ import annotations

from collections import defaultdict
from typing import Any


CORE_RULES: dict[str, tuple[str, str, str]] = {
    "editor/toggle_selected_nodes_visibility": ("scene_tree.node.visibility", "toggle", "scene_tree"),
    "scene_tree/add_child_node": ("scene_tree.node.create", "class", "scene_tree"),
    "scene_tree/instantiate_scene": ("scene_tree.node.create", "packed_scene", "scene_tree"),
    "scene_tree/rename": ("scene_tree.node.rename", "single", "scene_tree"),
    "scene_tree/batch_rename": ("scene_tree.node.rename", "batch", "scene_tree"),
    "scene_tree/delete": ("scene_tree.node.delete", "confirmed", "scene_tree"),
    "scene_tree/delete_no_confirm": ("scene_tree.node.delete", "no_confirm", "scene_tree"),
    "scene_tree/duplicate": ("scene_tree.node.duplicate", "default", "scene_tree"),
    "scene_tree/move_up": ("scene_tree.node.reorder", "up", "scene_tree"),
    "scene_tree/move_down": ("scene_tree.node.reorder", "down", "scene_tree"),
    "scene_tree/reparent": ("scene_tree.node.reparent", "existing_parent", "scene_tree"),
    "scene_tree/reparent_to_new_node": ("scene_tree.node.reparent", "new_parent", "scene_tree"),
    "scene_tree/paste_node": ("scene_tree.node.paste", "child", "scene_tree"),
    "scene_tree/paste_node_as_sibling": ("scene_tree.node.paste", "sibling", "scene_tree"),
    "scene_tree/paste_node_as_replacement": ("scene_tree.node.paste", "replacement", "scene_tree"),
    "scene_tree/change_node_type": ("scene_tree.node.change_type", "default", "scene_tree"),
    "scene_tree/attach_script": ("scene_tree.node.script_binding", "attach", "scene_tree"),
    "scene_tree/detach_script": ("scene_tree.node.script_binding", "detach", "scene_tree"),
    "scene_tree/extend_script": ("scene_tree.node.script_binding", "extend", "scene_tree"),
    "scene_tree/make_root": ("scene_tree.node.make_root", "default", "scene_tree"),
    "scene_tree/save_branch_as_scene": ("scene_tree.branch.save", "default", "scene_tree"),
    "scene_tree/toggle_unique_name": ("scene_tree.node.unique_name", "toggle", "scene_tree"),
    "scene_tree/toggle_editable_children": ("scene_tree.node.editable_children", "toggle", "scene_tree"),
    "property_editor/make_subresources_unique": ("inspector.resource.make_unique", "default", "inspector"),
    "property_editor/paste_params": ("inspector.properties.paste", "all", "inspector"),
    "property_editor/paste_value": ("inspector.properties.paste", "value", "inspector"),
    "property_editor/paste_resource": ("inspector.properties.paste", "resource", "inspector"),
    "property_editor/unref_resource": ("inspector.resource.make_builtin", "default", "inspector"),
    "editor/save_scene": ("scene.lifecycle.save", "current", "scene_lifecycle"),
    "editor/save_scene_as": ("scene.lifecycle.save", "as", "scene_lifecycle"),
    "editor/save_all_scenes": ("scene.lifecycle.save", "all", "scene_lifecycle"),
}

CORE_EXCLUSIONS: dict[str, tuple[str, str]] = {
    "scene_tree/copy_node": ("clipboard_setup", "copy alone has no artifact delta"),
    "scene_tree/copy_node_path": ("clipboard_setup", "path copy has no artifact delta"),
    "scene_tree/cut_node": ("atomicity_ambiguous", "clipboard and deletion effects are composite"),
    "scene_tree/expand_collapse_all": ("view_only", "tree expansion is editor view state"),
    "scene_tree/open_scene_in_editor": ("editor_session", "opens an editor scene without artifact mutation"),
    "scene_tree/show_in_file_system": ("editor_session", "navigation-only action"),
    "property_editor/collapse_all": ("view_only", "Inspector expansion state only"),
    "property_editor/copy_params": ("clipboard_setup", "copy alone has no artifact delta"),
    "property_editor/copy_property_path": ("clipboard_setup", "copy alone has no artifact delta"),
    "property_editor/copy_resource": ("clipboard_setup", "copy alone has no artifact delta"),
    "property_editor/copy_value": ("clipboard_setup", "copy alone has no artifact delta"),
    "property_editor/expand_all": ("view_only", "Inspector expansion state only"),
    "property_editor/expand_revertable": ("view_only", "Inspector expansion state only"),
    "property_editor/open_help": ("editor_session", "documentation navigation only"),
    "property_editor/show_in_filesystem": ("editor_session", "navigation-only action"),
    "editor/close_scene": ("editor_session", "scene tab lifecycle without artifact delta"),
    "editor/new_inherited_scene": ("editor_session", "unsaved scene creation is not persistent"),
    "editor/new_scene": ("editor_session", "unsaved scene creation is not persistent"),
    "editor/open_scene": ("editor_session", "loads an existing scene without mutation"),
    "editor/quick_open_scene": ("editor_session", "loads an existing scene without mutation"),
    "editor/reload_saved_scene": ("editor_session", "reload discards live state without artifact mutation"),
    "filesystem_dock/new_scene": ("editor_session", "unsaved scene creation is not persistent"),
    "docks/open_scene": ("editor_session", "dock navigation only"),
}

DYNAMIC_PROPERTY_ACTION = {
    "canonical_action_id": "inspector.property.set_typed",
    "family": "inspector",
    "modes": ["bool", "number", "string", "vector_or_struct", "resource"],
    "source_triggers": ["EditorProperty.property_changed"],
    "source_anchors": [
        {"path": "editor/inspector/editor_inspector.cpp", "line": 4055, "kind": "signal_binding"},
        {"path": "editor/inspector/editor_inspector.cpp", "line": 5533, "kind": "undo_redo_commit"},
        {"path": "editor/inspector/editor_inspector.cpp", "line": 5639, "kind": "handler"},
    ],
    "semantic_delta_schema": "set one typed storage property on the inspected object",
}

EXTENDED_RULES: dict[str, tuple[str, str]] = {
    "canvas_item_editor/reset_transform_position": ("canvas_2d.transform.reset_position", "canvas_2d"),
    "spatial_editor/reset_transform_position": ("canvas_3d.transform.reset_position", "canvas_3d"),
    "script_editor/save": ("script.text.save", "script"),
    "animation_player_editor/rename_animation": ("animation.library.rename", "animation"),
}

EXTENDED_MANUAL_ANCHORS: dict[str, list[dict[str, Any]]] = {
    "canvas_item_editor/reset_transform_position": [
        {"path":"editor/scene/canvas_item_editor_plugin.cpp","line":547,"kind":"shortcut_dispatch"},
        {"path":"editor/scene/canvas_item_editor_plugin.cpp","line":1130,"kind":"undo_redo_commit"},
    ],
    "spatial_editor/reset_transform_position": [
        {"path":"editor/scene/3d/node_3d_editor_plugin.cpp","line":2954,"kind":"shortcut_dispatch"},
        {"path":"editor/scene/3d/node_3d_editor_plugin.cpp","line":1879,"kind":"undo_redo_commit"},
    ],
    "script_editor/save": [
        {"path":"editor/script/script_editor_plugin.cpp","line":1161,"kind":"menu_dispatch"},
        {"path":"editor/script/script_editor_plugin.cpp","line":2417,"kind":"resource_persistence"},
    ],
    "animation_player_editor/rename_animation": [
        {"path":"editor/animation/animation_player_editor_plugin.cpp","line":673,"kind":"undo_redo_commit"},
    ],
}

EXTENDED_IMPORT_ACTION = {
    "canonical_action_id": "import.settings.reimport",
    "family": "import",
    "source_triggers": ["ImportDock.Reimport.pressed"],
    "source_anchors": [
        {"path":"editor/docks/import_dock.cpp","line":806,"kind":"signal_binding"},
        {"path":"editor/docks/import_dock.cpp","line":533,"kind":"handler"},
        {"path":"editor/docks/import_dock.cpp","line":638,"kind":"config_persistence"},
        {"path":"editor/docks/import_dock.cpp","line":693,"kind":"reimport_commit"},
    ],
    "persistence_class": "project_config_and_imported_artifact",
    "source_eligible": True,
}


def build_core_action_graph(base_inventory: dict[str, Any]) -> dict[str, Any]:
    by_id = {item["action_id"]: item for item in base_inventory["actions"]}
    canonical: dict[str, dict[str, Any]] = {}
    raw_accounting = []
    grouped: dict[str, list[tuple[str, str, str]]] = defaultdict(list)
    for action_id, (canonical_id, mode, family) in CORE_RULES.items():
        if action_id not in by_id:
            raise ValueError(f"Census V2 required source action is missing: {action_id}")
        grouped[canonical_id].append((action_id, mode, family))
        raw_accounting.append({"action_id": action_id, "disposition": "core", "canonical_action_id": canonical_id, "mode": mode})
    for canonical_id, entries in sorted(grouped.items()):
        families = {entry[2] for entry in entries}
        if len(families) != 1:
            raise ValueError(f"canonical action spans families: {canonical_id}")
        triggers = []
        modes = []
        anchors = []
        for action_id, mode, _family in entries:
            action = by_id[action_id]
            triggers.append(action_id)
            modes.append(mode)
            anchors.extend(action["registrations"] + action["dispatches"] + action["bindings"])
        canonical[canonical_id] = {
            "canonical_action_id": canonical_id,
            "family": next(iter(families)),
            "modes": sorted(set(modes)),
            "source_triggers": sorted(triggers),
            "source_anchors": anchors,
            "persistence_class": "artifact_or_project_config",
            "source_eligible": True,
        }
    dynamic_action = dict(
        DYNAMIC_PROPERTY_ACTION,
        persistence_class="artifact_or_project_config",
        source_eligible=True,
    )
    dynamic_action["modes"] = sorted(dynamic_action["modes"])
    canonical[DYNAMIC_PROPERTY_ACTION["canonical_action_id"]] = dynamic_action
    raw_accounting.append({"action_id": "dynamic:EditorProperty.property_changed", "disposition": "core", "canonical_action_id": DYNAMIC_PROPERTY_ACTION["canonical_action_id"], "mode": "typed"})
    for action_id, (kind, rationale) in sorted(CORE_EXCLUSIONS.items()):
        if action_id not in by_id:
            raise ValueError(f"Census V2 exclusion source action is missing: {action_id}")
        raw_accounting.append({"action_id": action_id, "disposition": "excluded", "exclusion_kind": kind, "rationale": rationale})
    if len({item["action_id"] for item in raw_accounting}) != len(raw_accounting):
        raise ValueError("Census V2 raw accounting is not unique")
    family_counts: dict[str, int] = defaultdict(int)
    for action in canonical.values():
        family_counts[action["family"]] += 1
    return {
        "schema_version": "godot_core_action_graph_v2",
        "source_revision": base_inventory["source_revision"],
        "target_lane_opened": False,
        "canonical_actions": [canonical[key] for key in sorted(canonical)],
        "raw_accounting": sorted(raw_accounting, key=lambda item: item["action_id"]),
        "counts": {
            "canonical_core_actions": len(canonical),
            "raw_core_inputs": sum(item["disposition"] == "core" for item in raw_accounting),
            "explicit_exclusions": sum(item["disposition"] == "excluded" for item in raw_accounting),
            "family_counts": dict(sorted(family_counts.items())),
        },
    }


def build_extended_action_graph(base_inventory: dict[str, Any]) -> dict[str, Any]:
    by_id = {item["action_id"]: item for item in base_inventory["actions"]}
    actions = []
    accounting = []
    for action_id, (canonical_id, family) in EXTENDED_RULES.items():
        if action_id not in by_id:
            raise ValueError(f"extended source action is missing: {action_id}")
        raw = by_id[action_id]
        anchors = raw["registrations"] + raw["dispatches"] + raw["bindings"] + EXTENDED_MANUAL_ANCHORS[action_id]
        kinds = {anchor["kind"] for anchor in anchors}
        if not kinds.intersection({"undo_redo_commit", "resource_persistence"}):
            raise ValueError(f"extended action has no persistent commit: {action_id}")
        actions.append({"canonical_action_id":canonical_id,"family":family,"source_triggers":[action_id],"source_anchors":anchors,"persistence_class":"artifact_or_project_config","source_eligible":True})
        accounting.append({"action_id":action_id,"disposition":"extended","canonical_action_id":canonical_id})
    actions.append(dict(EXTENDED_IMPORT_ACTION))
    accounting.append({"action_id":"dynamic:ImportDock.Reimport.pressed","disposition":"extended","canonical_action_id":"import.settings.reimport"})
    family_counts = defaultdict(int)
    for action in actions:
        family_counts[action["family"]] += 1
    if set(family_counts) != {"canvas_2d", "canvas_3d", "script", "animation", "import"} or any(value != 1 for value in family_counts.values()):
        raise ValueError("extended family conservation failed")
    return {"schema_version":"godot_extended_action_graph_v1","source_revision":base_inventory["source_revision"],"target_lane_opened":False,"canonical_actions":sorted(actions,key=lambda item:item["canonical_action_id"]),"raw_accounting":sorted(accounting,key=lambda item:item["action_id"]),"counts":{"canonical_extended_actions":len(actions),"raw_extended_inputs":len(accounting),"family_counts":dict(sorted(family_counts.items()))}}
