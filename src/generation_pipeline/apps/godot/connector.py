from __future__ import annotations

import json
import math
from typing import Any, Callable


class GodotRequestError(ValueError):
    pass


FAMILY_SCHEMAS: dict[str, dict[str, dict[str, type]]] = {
    "godot.import.extract_materials": {"required": {"source_scene_path": str, "output_dir": str}, "optional": {}},
    "godot.particles.generate_visibility_aabb": {"required": {"node_path": str}, "optional": {}},
    "godot.particles.generate_visibility_rect": {"required": {"node_path": str}, "optional": {}},
    "godot.voxel_gi.bake": {"required": {"node_path": str, "output_path": str}, "optional": {}},
    "godot.mesh_library.import_scene": {"required": {"resource_path": str, "source_scene_path": str}, "optional": {"apply_transforms": bool}},
    "godot.mesh_instance.create_outline": {"required": {"node_path": str, "size": float}, "optional": {}},
    "godot.mesh_instance.create_navigation_mesh": {"required": {"node_path": str}, "optional": {}},
    "godot.skeleton.bone.set_metadata": {"required": {"node_path": str, "bone_name": str, "metadata_name": str, "typed_value": dict}, "optional": {}},
    "godot.skeleton.bone.remove_metadata": {"required": {"node_path": str, "bone_name": str, "metadata_name": str}, "optional": {}},
    "godot.skeleton.bone.set_property": {"required": {"node_path": str, "bone_name": str, "property_name": str, "typed_value": dict}, "optional": {}},
    "godot.skeleton.bone.revert_pose": {"required": {"node_path": str, "bone_name": str}, "optional": {}},
    "godot.skeleton.create_physical": {"required": {"node_path": str}, "optional": {}},
    "godot.skeleton.export_profile": {"required": {"node_path": str, "output_path": str}, "optional": {}},
    "godot.audio_buses.add": {"required": {"resource_path": str, "bus_names": list}, "optional": {}},
    "godot.audio_buses.rename": {"required": {"resource_path": str, "old_name": str, "new_name": str}, "optional": {}},
    "godot.audio_buses.set_flag": {"required": {"resource_path": str, "bus_name": str, "flag": str, "enabled": bool}, "optional": {}},
    "godot.audio_buses.remove": {"required": {"resource_path": str, "bus_name": str}, "optional": {}},
    "godot.audio_buses.duplicate": {"required": {"resource_path": str, "bus_name": str}, "optional": {}},
    "godot.audio_buses.set_volume": {"required": {"resource_path": str, "bus_name": str, "volume_db": float}, "optional": {}},
    "godot.audio_buses.set_send": {"required": {"resource_path": str, "bus_name": str, "send_name": str}, "optional": {}},
    "godot.audio_buses.effects.remove": {"required": {"resource_path": str, "bus_name": str, "effect_index": int}, "optional": {}},
    "godot.audio_buses.effects.set_enabled": {"required": {"resource_path": str, "bus_name": str, "effect_index": int, "enabled": bool}, "optional": {}},
    "godot.audio_buses.move_before": {"required": {"resource_path": str, "bus_name": str, "before_bus_name": str}, "optional": {}},
    "godot.audio_buses.save_as": {"required": {"resource_path": str, "destination_path": str}, "optional": {}},
    "godot.audio_stream_playlist.clear": {
        "required": {"resource_path": str},
        "optional": {},
    },
    "godot.audio_stream_playlist.resize": {
        "required": {"resource_path": str, "size": int},
        "optional": {},
    },
    "godot.audio_stream_interactive.transition.set": {
        "required": {
            "resource_path": str,
            "from_clip": int,
            "to_clip": int,
            "from_time": int,
            "to_time": int,
            "fade_mode": int,
            "fade_beats": float,
            "use_filler_clip": bool,
            "filler_clip": int,
            "hold_previous": bool,
            "enabled": bool,
        },
        "optional": {},
    },
    "godot.sprite_frames.animation.add": {
        "required": {"resource_path": str, "animation_name": str},
        "optional": {},
    },
    "godot.sprite_frames.animation.rename": {
        "required": {"resource_path": str, "old_name": str, "new_name": str},
        "optional": {},
    },
    "godot.sprite_frames.animation.remove": {
        "required": {"resource_path": str, "animation_name": str},
        "optional": {},
    },
    "godot.sprite_frames.frames.add_empty": {
        "required": {"resource_path": str, "animation_name": str, "position": int, "duration": float},
        "optional": {},
    },
    "godot.sprite_frames.frames.remove": {
        "required": {"resource_path": str, "animation_name": str, "frame_indices": list},
        "optional": {},
    },
    "godot.sprite_frames.frame.move": {
        "required": {"resource_path": str, "animation_name": str, "from_index": int, "to_index": int},
        "optional": {},
    },
    "godot.sprite_frames.frame.set_duration": {
        "required": {"resource_path": str, "animation_name": str, "frame_index": int, "duration": float},
        "optional": {},
    },
    "godot.sprite_frames.animation.duplicate": {
        "required": {"resource_path": str, "animation_name": str, "new_name": str},
        "optional": {},
    },
    "godot.sprite_frames.frames.add_texture": {
        "required": {"resource_path": str, "animation_name": str, "texture_path": str, "position": int},
        "optional": {},
    },
    "godot.sprite_frames.frames.add_sheet_regions": {
        "required": {"resource_path": str, "animation_name": str, "texture_path": str, "regions": list},
        "optional": {},
    },
    "godot.sprite_frames.node.set_autoplay": {
        "required": {"node_path": str, "animation_name": str},
        "optional": {},
    },
    "godot.sprite_frames.node.duplicate_animation": {
        "required": {"node_path": str, "animation_name": str, "new_name": str},
        "optional": {},
    },
    "godot.project.global_group.add": {"required": {"group_name": str, "description": str}, "optional": {}},
    "godot.project.global_group.set_description": {"required": {"group_name": str, "description": str}, "optional": {}},
    "godot.project.global_group.rename": {"required": {"old_name": str, "new_name": str}, "optional": {}},
    "godot.project.global_group.remove": {"required": {"group_name": str}, "optional": {}},
    "godot.scene.node.group.add": {"required": {"node_paths": list, "group_name": str}, "optional": {}},
    "godot.scene.node.group.rename": {"required": {"node_paths": list, "old_name": str, "new_name": str}, "optional": {}},
    "godot.scene.node.group.remove": {"required": {"node_paths": list, "group_name": str}, "optional": {}},
    "godot.control.set_anchors_to_current_ratio": {"required": {"node_path": str}, "optional": {}},
    "godot.control.set_size_flags": {"required": {"node_path": str, "axis": str, "flags": int}, "optional": {}},
    "godot.control.set_expand_flag": {"required": {"node_path": str, "axis": str, "enabled": bool}, "optional": {}},
    "godot.project.setting.add": {"required": {"setting_name": str, "typed_value": dict}, "optional": {}},
    "godot.project.setting.set": {"required": {"setting_name": str, "typed_value": dict}, "optional": {}},
    "godot.project.setting.remove": {"required": {"setting_name": str}, "optional": {}},
    "godot.project.input_action.add": {"required": {"action_name": str, "deadzone": float}, "optional": {}},
    "godot.project.input_action.remove": {"required": {"action_name": str}, "optional": {}},
    "godot.project.input_action.rename": {"required": {"old_name": str, "new_name": str}, "optional": {}},
    "godot.project.input_action.reorder": {"required": {"action_name": str, "relative_to": str, "before": bool}, "optional": {}},
    "godot.resource_preloader.add": {"required": {"node_path": str, "resource_name": str, "resource_path": str}, "optional": {}},
    "godot.resource_preloader.remove": {"required": {"node_path": str, "resource_name": str}, "optional": {}},
    "godot.resource_preloader.rename": {"required": {"node_path": str, "old_name": str, "new_name": str}, "optional": {}},
    "godot.project.autoload.add": {"required": {"autoload_name": str, "source_path": str, "singleton": bool}, "optional": {}},
    "godot.project.autoload.create_scene": {"required": {"autoload_name": str, "scene_path": str, "root_type": str, "singleton": bool}, "optional": {}},
    "godot.project.shader_global.add": {"required": {"parameter_name": str, "parameter_type": str, "typed_value": dict}, "optional": {}},
    "godot.gradient.reverse": {"required": {"resource_path": str}, "optional": {}},
    "godot.gradient_texture_2d.swap_fill_points": {"required": {"resource_path": str}, "optional": {}},
    "godot.navigation_obstacle_3d.clear_vertices": {"required": {"node_path": str}, "optional": {}},
    "godot.curve.load_preset": {"required": {"resource_path": str, "preset": str}, "optional": {}},
    "godot.replication.add_property": {"required": {"node_path": str, "property_path": str}, "optional": {}},
    "godot.polygon2d.sync_bones": {"required": {"node_path": str}, "optional": {}},
    "godot.tileset.sources.remove": {
        "required": {"resource_path": str, "source_ids": list},
        "optional": {},
    },
    "godot.tileset.sources.add_atlas": {
        "required": {"resource_path": str, "texture_path": str},
        "optional": {},
    },
    "godot.tileset.sources.merge_atlases": {
        "required": {"resource_path": str, "source_ids": list, "output_texture_path": str, "delete_originals": bool, "max_columns": int},
        "optional": {},
    },
    "godot.tileset.scene_tiles.add": {
        "required": {"resource_path": str, "source_id": int, "scene_path": str},
        "optional": {},
    },
    "godot.tileset.atlas.create_tile": {
        "required": {"resource_path": str, "source_id": int, "coordinates": list},
        "optional": {},
    },
    "godot.tileset.atlas.create_alternative": {
        "required": {"resource_path": str, "source_id": int, "coordinates": list},
        "optional": {},
    },
    "godot.tileset.atlas.auto_create_opaque": {
        "required": {"resource_path": str, "source_id": int},
        "optional": {},
    },
    "godot.tileset.atlas.remove_tile": {
        "required": {"resource_path": str, "source_id": int, "coordinates": list},
        "optional": {},
    },
    "godot.tileset.scene_tiles.remove": {
        "required": {"resource_path": str, "source_id": int, "scene_tile_ids": list},
        "optional": {},
    },
    "godot.tileset.proxies.cleanup_invalid": {
        "required": {"resource_path": str},
        "optional": {},
    },
    "godot.tileset.proxies.clear_all": {
        "required": {"resource_path": str},
        "optional": {},
    },
    "godot.tileset.proxies.remove": {
        "required": {"resource_path": str, "source_ids": list, "coords": list, "alternatives": list},
        "optional": {},
    },
    "godot.tileset.patterns.remove": {
        "required": {"resource_path": str, "pattern_indices": list},
        "optional": {},
    },
    "godot.theme.color.set": {
        "required": {"resource_path": str, "theme_type": str, "item_name": str, "color": list},
        "optional": {},
    },
    "godot.theme.numeric.set": {
        "required": {"resource_path": str, "theme_type": str, "item_name": str, "item_kind": str, "value": int},
        "optional": {},
    },
    "godot.theme.items.remove": {
        "required": {"resource_path": str, "theme_type": str, "items": list},
        "optional": {},
    },
    "godot.theme.type.remove": {
        "required": {"resource_path": str, "theme_type": str},
        "optional": {},
    },
    "godot.theme.type.rename": {
        "required": {"resource_path": str, "old_type": str, "new_type": str},
        "optional": {},
    },
    "godot.theme.resource.set": {
        "required": {"resource_path": str, "theme_type": str, "item_name": str, "item_kind": str, "value_resource_path": str},
        "optional": {},
    },
    "godot.theme.defaults.override_items": {
        "required": {"resource_path": str, "theme_type": str, "items": list},
        "optional": {},
    },
    "godot.theme.defaults.override_all": {
        "required": {"resource_path": str, "theme_type": str},
        "optional": {},
    },
    "godot.theme.items.remove_by_scope": {
        "required": {"resource_path": str, "theme_type": str, "scope": str},
        "optional": {},
    },
    "godot.theme.save_as": {
        "required": {"resource_path": str, "destination_path": str},
        "optional": {},
    },
    "godot.visual_shader.group_port.rename": {
        "required": {"resource_path": str, "graph_type": int, "node_id": int, "direction": str, "port_id": int, "new_name": str},
        "optional": {},
    },
    "godot.visual_shader.group_port.set_type": {
        "required": {"resource_path": str, "graph_type": int, "node_id": int, "direction": str, "port_id": int, "port_type": int},
        "optional": {},
    },
    "godot.visual_shader.group_port.add": {
        "required": {"resource_path": str, "graph_type": int, "node_id": int, "direction": str, "port_id": int, "port_type": int, "port_name": str},
        "optional": {},
    },
    "godot.visual_shader.group_port.remove": {
        "required": {"resource_path": str, "graph_type": int, "node_id": int, "direction": str, "port_id": int},
        "optional": {},
    },
    "godot.visual_shader.connect_nodes": {
        "required": {"resource_path": str, "graph_type": int, "from_node_id": int, "from_port": int, "to_node_id": int, "to_port": int},
        "optional": {},
    },
    "godot.visual_shader.disconnect_nodes": {
        "required": {"resource_path": str, "graph_type": int, "from_node_id": int, "from_port": int, "to_node_id": int, "to_port": int},
        "optional": {},
    },
    "godot.visual_shader.nodes.remove": {
        "required": {"resource_path": str, "graph_type": int, "node_ids": list},
        "optional": {},
    },
    "godot.visual_shader.nodes.duplicate": {
        "required": {"resource_path": str, "graph_type": int, "node_ids": list, "destination_node_ids": list, "offset": list},
        "optional": {},
    },
    "godot.visual_shader.node.set_size": {
        "required": {"resource_path": str, "graph_type": int, "node_id": int, "size": list},
        "optional": {},
    },
    "godot.visual_shader.set_mode": {
        "required": {"resource_path": str, "mode": int},
        "optional": {},
    },
    "godot.visual_shader.varying.add": {
        "required": {"resource_path": str, "varying_name": str, "varying_mode": int, "varying_type": int},
        "optional": {},
    },
    "godot.visual_shader.varying.remove": {
        "required": {"resource_path": str, "varying_name": str},
        "optional": {},
    },
    "godot.visual_shader.node.set_preview_port": {
        "required": {"resource_path": str, "graph_type": int, "node_id": int, "preview_port": int},
        "optional": {},
    },
    "godot.visual_shader.frame.set_title": {
        "required": {"resource_path": str, "graph_type": int, "node_id": int, "title": str},
        "optional": {},
    },
    "godot.visual_shader.frame.set_color": {
        "required": {"resource_path": str, "graph_type": int, "node_id": int, "color": list},
        "optional": {},
    },
    "godot.visual_shader.node.set_input_default": {
        "required": {"resource_path": str, "graph_type": int, "node_id": int, "port_id": int, "typed_value": dict},
        "optional": {},
    },
    "godot.visual_shader.custom_node.set_option": {
        "required": {"resource_path": str, "graph_type": int, "node_id": int, "option_index": int, "selected_index": int},
        "optional": {},
    },
    "godot.visual_shader.node.set_parameter_name": {
        "required": {"resource_path": str, "graph_type": int, "node_id": int, "parameter_name": str},
        "optional": {},
    },
    "godot.visual_shader.node.set_expression": {
        "required": {"resource_path": str, "graph_type": int, "node_id": int, "expression": str},
        "optional": {},
    },
    "godot.scene.node.set_visibility": {
        "required": {"node_path": str, "visible": bool},
        "optional": {},
    },
    "godot.scene.node.rename": {
        "required": {"node_path": str, "new_name": str},
        "optional": {},
    },
    "godot.scene.node.add": {
        "required": {
            "parent_path": str,
            "node_type": str,
            "node_name": str,
        },
        "optional": {},
    },
    "godot.scene.node.delete": {
        "required": {"node_path": str},
        "optional": {},
    },
    "godot.scene.node.duplicate": {
        "required": {"node_path": str},
        "optional": {},
    },
    "godot.scene.node.reorder": {
        "required": {"node_path": str, "direction": str},
        "optional": {},
    },
    "godot.scene.node.set_unique_name": {
        "required": {"node_path": str, "enabled": bool},
        "optional": {},
    },
    "godot.scene.instance.set_placeholder": {"required": {"node_path": str, "enabled": bool}, "optional": {}},
    "godot.scene.instance.make_local": {"required": {"node_path": str}, "optional": {}},
    "godot.scene.node.detach_script": {
        "required": {"node_path": str},
        "optional": {},
    },
    "godot.scene.node.attach_script": {
        "required": {"node_path": str, "script_path": str},
        "optional": {},
    },
    "godot.scene.node.set_editable_children": {
        "required": {"node_path": str, "enabled": bool},
        "optional": {},
    },
    "godot.scene.node.set_property": {
        "required": {"node_path": str, "property_name": str, "typed_value": dict},
        "optional": {},
    },
    "godot.scene.node.copy_storage_properties": {
        "required": {"source_path": str, "target_path": str},
        "optional": {},
    },
    "godot.scene.node.clear_metadata": {
        "required": {"node_path": str, "metadata_names": list},
        "optional": {},
    },
    "godot.scene.node.set_property_pinned": {
        "required": {"node_path": str, "property_name": str, "pinned": bool},
        "optional": {},
    },
    "godot.scene.node.set_metadata": {
        "required": {"node_path": str, "metadata_name": str, "typed_value": dict},
        "optional": {},
    },
    "godot.path2d.create_curve": {
        "required": {"node_path": str},
        "optional": {},
    },
    "godot.path2d.clear_points": {
        "required": {"node_path": str},
        "optional": {},
    },
    "godot.path3d.create_curve": {
        "required": {"node_path": str},
        "optional": {},
    },
    "godot.path3d.set_closed": {
        "required": {"node_path": str, "closed": bool},
        "optional": {},
    },
    "godot.path3d.clear_points": {
        "required": {"node_path": str},
        "optional": {},
    },
    "godot.canvas.node.make_bone_wrapper": {
        "required": {"node_path": str},
        "optional": {},
    },
    "godot.scene.branch.save": {
        "required": {"node_path": str, "output_path": str},
        "optional": {},
    },
    "godot.script.set_source": {
        "required": {"resource_path": str, "source_code": str},
        "optional": {},
    },
    "godot.animation.rename": {
        "required": {"node_path": str, "library_name": str, "old_name": str, "new_name": str},
        "optional": {},
    },
    "godot.animation.library.rename": {
        "required": {"node_path": str, "old_name": str, "new_name": str},
        "optional": {},
    },
    "godot.animation.library.save": {
        "required": {"node_path": str, "library_name": str},
        "optional": {},
    },
    "godot.animation.library.save_as": {
        "required": {"node_path": str, "library_name": str, "destination_path": str},
        "optional": {},
    },
    "godot.animation.save_as": {
        "required": {"node_path": str, "library_name": str, "animation_name": str, "destination_path": str},
        "optional": {},
    },
    "godot.animation.library.make_unique": {
        "required": {"node_path": str, "library_name": str},
        "optional": {},
    },
    "godot.animation.library.add_animation": {
        "required": {"node_path": str, "library_name": str, "animation_name": str},
        "optional": {},
    },
    "godot.animation.make_unique": {
        "required": {"node_path": str, "library_name": str, "animation_name": str},
        "optional": {},
    },
    "godot.animation.remove": {
        "required": {"node_path": str, "library_name": str, "animation_name": str},
        "optional": {},
    },
    "godot.animation.duplicate": {
        "required": {"node_path": str, "library_name": str, "source_name": str, "new_name": str},
        "optional": {},
    },
    "godot.animation.marker.set_time": {
        "required": {"node_path": str, "animation_name": str, "marker_name": str, "time": (int, float)},
        "optional": {},
    },
    "godot.animation.marker.delete": {
        "required": {"node_path": str, "animation_name": str, "marker_name": str},
        "optional": {},
    },
    "godot.animation.set_loop_mode": {
        "required": {"node_path": str, "animation_name": str, "loop_mode": int},
        "optional": {},
    },
    "godot.animation.set_blend_time": {
        "required": {"node_path": str, "from_animation": str, "to_animation": str, "blend_time": (int, float)},
        "optional": {},
    },
    "godot.animation.filter.set_path": {
        "required": {"node_path": str, "blend_node_name": str, "filter_path": str, "enabled": bool},
        "optional": {},
    },
    "godot.animation.filter.clear": {
        "required": {"node_path": str, "blend_node_name": str},
        "optional": {},
    },
    "godot.animation.filter.set_enabled": {
        "required": {"node_path": str, "blend_node_name": str, "enabled": bool},
        "optional": {},
    },
    "godot.animation.filter.fill_children": {
        "required": {"node_path": str, "blend_node_name": str},
        "optional": {},
    },
    "godot.animation.filter.invert": {
        "required": {"node_path": str, "blend_node_name": str},
        "optional": {},
    },
    "godot.animation.blend_tree.connect_nodes": {
        "required": {"node_path": str, "input_node": str, "input_index": int, "output_node": str},
        "optional": {},
    },
    "godot.animation.blend_tree.disconnect_nodes": {
        "required": {"node_path": str, "input_node": str, "input_index": int, "output_node": str},
        "optional": {},
    },
    "godot.animation.blend_tree.rename_node": {
        "required": {"node_path": str, "old_name": str, "new_name": str},
        "optional": {},
    },
    "godot.animation.state_machine.rename_node": {
        "required": {"node_path": str, "blend_node_name": str, "old_name": str, "new_name": str},
        "optional": {},
    },
    "godot.animation.parameter.set": {
        "required": {"node_path": str, "parameter_path": str, "typed_value": dict},
        "optional": {},
    },
    "godot.animation.set_length": {
        "required": {"node_path": str, "animation_name": str, "length": (int, float)},
        "optional": {},
    },
    "godot.animation.set_step": {
        "required": {"node_path": str, "animation_name": str, "step": (int, float)},
        "optional": {},
    },
    "godot.animation.track.set_interpolation": {
        "required": {"node_path": str, "animation_name": str, "track_index": int, "interpolation_type": int},
        "optional": {},
    },
    "godot.animation.track.set_loop_wrap": {
        "required": {"node_path": str, "animation_name": str, "track_index": int, "loop_wrap": bool},
        "optional": {},
    },
    "godot.animation.track.set_update_mode": {
        "required": {"node_path": str, "animation_name": str, "track_index": int, "update_mode": int},
        "optional": {},
    },
    "godot.animation.track.set_use_blend": {
        "required": {"node_path": str, "animation_name": str, "track_index": int, "use_blend": bool},
        "optional": {},
    },
    "godot.animation.track.set_path": {
        "required": {"node_path": str, "animation_name": str, "track_index": int, "track_path": str},
        "optional": {},
    },
    "godot.animation.track.move": {
        "required": {"node_path": str, "animation_name": str, "track_index": int, "to_track": int},
        "optional": {},
    },
    "godot.animation.bezier.insert_key": {
        "required": {
            "node_path": str,
            "animation_name": str,
            "track_index": int,
            "time": (int, float),
            "value": (int, float),
        },
        "optional": {},
    },
    "godot.animation.method.insert_key": {
        "required": {
            "node_path": str,
            "animation_name": str,
            "track_index": int,
            "time": (int, float),
            "method_name": str,
            "method_arguments": list,
        },
        "optional": {},
    },
    "godot.animation.track.add": {
        "required": {
            "node_path": str,
            "animation_name": str,
            "track_type": int,
            "track_path": str,
            "interpolation_type": int,
            "loop_wrap": bool,
        },
        "optional": {"update_mode": int},
    },
    "godot.animation.reset.add_keys": {
        "required": {
            "node_path": str,
            "source_animation_name": str,
            "reset_animation_name": str,
            "selections": list,
        },
        "optional": {},
    },
    "godot.animation.track.delete_keys": {
        "required": {"node_path": str, "animation_name": str, "selections": list},
        "optional": {},
    },
    "godot.animation.track.duplicate_keys": {
        "required": {"node_path": str, "animation_name": str, "selections": list, "insert_time": (int, float)},
        "optional": {},
    },
    "godot.animation.properties.insert_keys": {
        "required": {"node_path": str, "animation_name": str, "time": (int, float), "properties": list},
        "optional": {},
    },
    "godot.animation.set_next": {
        "required": {"node_path": str, "animation_name": str, "next_animation": str},
        "optional": {},
    },
    "godot.animation.set_autoplay": {
        "required": {"node_path": str, "animation_name": str},
        "optional": {},
    },
    "godot.animation.track.set_key_time": {
        "required": {"node_path": str, "animation_name": str, "track_index": int, "key_index": int, "time": (int, float)},
        "optional": {},
    },
    "godot.animation.blend_space.set_point_name": {
        "required": {"node_path": str, "blend_node_name": str, "point_index": int, "point_name": str},
        "optional": {},
    },
    "godot.animation.blend_space.add_point": {
        "required": {"node_path": str, "blend_node_name": str, "node_type": str, "point_name": str, "position": list},
        "optional": {},
    },
    "godot.animation.blend_space.remove_point": {
        "required": {"node_path": str, "blend_node_name": str, "point_index": int},
        "optional": {},
    },
    "godot.animation.blend_tree.add_node": {
        "required": {"node_path": str, "node_type": str, "node_name": str, "position": list},
        "optional": {},
    },
    "godot.animation.state_machine.add_node_transition": {
        "required": {"node_path": str, "blend_node_name": str, "from_node": str, "node_type": str, "node_name": str, "position": list},
        "optional": {},
    },
    "godot.animation.blend_space_1d.set_property": {
        "required": {
            "node_path": str,
            "blend_node_name": str,
            "property_name": str,
            "typed_value": dict,
        },
        "optional": {},
    },
    "godot.animation.blend_space_2d.set_property": {
        "required": {
            "node_path": str,
            "blend_node_name": str,
            "property_name": str,
            "typed_value": dict,
        },
        "optional": {},
    },
    "godot.animation.blend_space.reorder_point": {
        "required": {"node_path": str, "blend_node_name": str, "from_index": int, "to_index": int},
        "optional": {},
    },
    "godot.animation.blend_space.set_point_position": {
        "required": {"node_path": str, "blend_node_name": str, "point_index": int, "typed_value": dict},
        "optional": {},
    },
    "godot.import.set_option": {
        "required": {"resource_path": str, "option_name": str, "typed_value": dict},
        "optional": {},
    },
    "godot.scene.node.reparent": {
        "required": {"node_path": str, "new_parent_path": str},
        "optional": {},
    },
    "godot.scene.node.paste_copy": {
        "required": {"source_path": str, "parent_path": str},
        "optional": {"mode": str, "target_path": str},
    },
    "godot.scene.instantiate": {
        "required": {"scene_paths": list, "parent_path": str},
        "optional": {"position": int},
    },
    "godot.scene.node.change_type": {
        "required": {"node_path": str, "new_type": str},
        "optional": {},
    },
    "godot.scene.node.apply_transform": {
        "required": {"node_paths": list, "translate": list, "rotate_degrees": list, "scale": list, "post": bool},
        "optional": {},
    },
    "godot.scene.root.promote": {
        "required": {"node_path": str},
        "optional": {},
    },
    "godot.scene.resources.make_unique": {
        "required": {"node_path": str, "property_names": list},
        "optional": {},
    },
    "godot.scene.save": {"required": {}, "optional": {}},
}

_FORBIDDEN_KEYS = {
    "expected",
    "expected_command",
    "gui_post_state",
    "gui_result",
    "verifier",
    "verifier_payload",
    "cli_result",
    "target_outcome",
}


def _walk_keys(value: Any) -> list[str]:
    keys: list[str] = []
    if isinstance(value, dict):
        for key, child in value.items():
            keys.append(str(key))
            keys.extend(_walk_keys(child))
    elif isinstance(value, list):
        for child in value:
            keys.extend(_walk_keys(child))
    return keys


def _safe_res_path(value: str, suffixes: tuple[str, ...] = ()) -> bool:
    return (
        value.startswith("res://")
        and ".." not in value.replace("\\", "/").split("/")
        and (not suffixes or value.lower().endswith(suffixes))
    )


def _safe_relative_path(value: str, suffixes: tuple[str, ...]) -> bool:
    return (
        not value.startswith(("/", "res://", "user://"))
        and ".." not in value.replace("\\", "/").split("/")
        and value.lower().endswith(suffixes)
    )


def _validate_mesh_library_import(arguments: dict[str, Any]) -> None:
    if not _safe_res_path(arguments["resource_path"], (".tres", ".res")):
        raise GodotRequestError("MeshLibrary resource_path must be a safe Godot resource")
    if not _safe_res_path(arguments["source_scene_path"], (".tscn", ".scn")):
        raise GodotRequestError("source_scene_path must be a safe project scene path")


def _validate_import_extract_materials(arguments: dict[str, Any]) -> None:
    imported_suffixes = (".gltf", ".glb", ".fbx", ".dae", ".obj", ".blend")
    if not _safe_res_path(arguments["source_scene_path"], imported_suffixes):
        raise GodotRequestError("source_scene_path must be a safe imported 3D scene path")
    if not _safe_res_path(arguments["output_dir"]):
        raise GodotRequestError("output_dir must be a safe project directory")


def _validate_resource_output(arguments: dict[str, Any]) -> None:
    if not _safe_relative_path(arguments["output_path"], (".tres", ".res")):
        raise GodotRequestError("output_path must be a safe relative Godot resource path")


def _validate_scene_branch_save(arguments: dict[str, Any]) -> None:
    if not _safe_relative_path(arguments["output_path"], (".tscn",)):
        raise GodotRequestError("output_path must be a relative tscn path")


def _validate_attach_script(arguments: dict[str, Any]) -> None:
    if not _safe_res_path(arguments["script_path"], (".gd",)):
        raise GodotRequestError("script_path must identify a project-scoped GDScript")


def _validate_scene_instantiate(arguments: dict[str, Any]) -> None:
    paths = arguments["scene_paths"]
    if not paths or len(paths) != len(set(paths)) or any(
        not isinstance(path, str) or not _safe_res_path(path, (".tscn", ".scn"))
        for path in paths
    ):
        raise GodotRequestError("scene_paths must contain unique project-scoped scenes")
    if "position" in arguments and arguments["position"] < -1:
        raise GodotRequestError("instantiate position must be -1 or non-negative")


def _validate_scene_transform(arguments: dict[str, Any]) -> None:
    if not arguments["node_paths"] or len(arguments["node_paths"]) != len(set(arguments["node_paths"])) or any(
        not isinstance(path, str) or not path for path in arguments["node_paths"]
    ):
        raise GodotRequestError("node_paths must contain unique semantic paths")
    for name in ("translate", "rotate_degrees", "scale"):
        vector = arguments[name]
        if len(vector) != 3 or any(
            not isinstance(value, (int, float))
            or isinstance(value, bool)
            or not math.isfinite(float(value))
            for value in vector
        ):
            raise GodotRequestError(f"{name} must contain three finite numbers")


def _validate_outline(arguments: dict[str, Any]) -> None:
    if not math.isfinite(arguments["size"]) or arguments["size"] <= 0:
        raise GodotRequestError("outline size must be positive and finite")


def _validate_tileset_add_atlas(arguments: dict[str, Any]) -> None:
    if not _safe_res_path(arguments["texture_path"], (".png", ".svg", ".webp", ".jpg", ".jpeg")):
        raise GodotRequestError("texture_path must identify a project-scoped texture")


def _validate_tileset_add_scene(arguments: dict[str, Any]) -> None:
    if not _safe_res_path(arguments["scene_path"], (".tscn", ".scn")):
        raise GodotRequestError("scene_path must identify a project-scoped scene")


def _validate_audio_stream_interactive_transition(arguments: dict[str, Any]) -> None:
    if any(
        not isinstance(arguments[name], int)
        or isinstance(arguments[name], bool)
        or arguments[name] < -1
        for name in ("from_clip", "to_clip", "filler_clip")
    ):
        raise GodotRequestError("interactive-stream clip bindings must be integers greater than or equal to -1")
    for name, maximum in (("from_time", 3), ("to_time", 2), ("fade_mode", 4)):
        value = arguments[name]
        if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= maximum:
            raise GodotRequestError(f"interactive-stream {name} is outside the official enum range")
    if not math.isfinite(arguments["fade_beats"]) or not 0.0 <= arguments["fade_beats"] <= 16.0:
        raise GodotRequestError("interactive-stream fade_beats must be finite and in [0, 16]")
    if arguments["use_filler_clip"] and arguments["filler_clip"] < 0:
        raise GodotRequestError("interactive-stream filler_clip must identify a clip when enabled")


CAPABILITY_VALIDATORS: dict[str, Callable[[dict[str, Any]], None]] = {
    "godot.audio_stream_interactive.transition.set": _validate_audio_stream_interactive_transition,
    "godot.import.extract_materials": _validate_import_extract_materials,
    "godot.mesh_library.import_scene": _validate_mesh_library_import,
    "godot.mesh_instance.create_outline": _validate_outline,
    "godot.scene.branch.save": _validate_scene_branch_save,
    "godot.scene.instantiate": _validate_scene_instantiate,
    "godot.scene.node.apply_transform": _validate_scene_transform,
    "godot.scene.node.attach_script": _validate_attach_script,
    "godot.skeleton.export_profile": _validate_resource_output,
    "godot.tileset.scene_tiles.add": _validate_tileset_add_scene,
    "godot.tileset.sources.add_atlas": _validate_tileset_add_atlas,
    "godot.voxel_gi.bake": _validate_resource_output,
}


def validate_godot_request(request: dict[str, Any]) -> dict[str, Any]:
    if set(request) != {
        "schema_version",
        "capability_id",
        "arguments",
        "fixture_setup",
    }:
        raise GodotRequestError("Godot request top-level keys are not exact")
    if request["schema_version"] != "godot_semantic_request_v1":
        raise GodotRequestError("unsupported Godot request schema")
    forbidden = _FORBIDDEN_KEYS & set(_walk_keys(request))
    if forbidden:
        raise GodotRequestError(f"forbidden command-facing keys: {sorted(forbidden)}")
    capability_id = request["capability_id"]
    if capability_id not in FAMILY_SCHEMAS:
        raise GodotRequestError(f"unknown Godot capability: {capability_id}")
    arguments = request["arguments"]
    if not isinstance(arguments, dict):
        raise GodotRequestError("Godot request arguments must be an object")
    schema = FAMILY_SCHEMAS[capability_id]
    allowed = set(schema["required"]) | set(schema["optional"])
    if set(arguments) - allowed:
        raise GodotRequestError("Godot request contains unknown arguments")
    missing = set(schema["required"]) - set(arguments)
    if missing:
        raise GodotRequestError(f"Godot request missing arguments: {sorted(missing)}")
    for name, expected_type in {**schema["required"], **schema["optional"]}.items():
        if name in arguments and not isinstance(arguments[name], expected_type):
            raise GodotRequestError(f"Godot argument {name} has the wrong type")
    for name in ("node_path", "parent_path", "new_parent_path", "source_path", "source_scene_path", "scene_path", "texture_path", "target_path", "node_type", "node_name", "new_name", "new_type", "property_name", "output_path", "output_dir", "resource_path", "old_name", "option_name", "animation_name", "next_animation", "source_animation_name", "reset_animation_name", "marker_name", "from_animation", "to_animation", "blend_node_name", "filter_path", "track_path", "method_name", "input_node", "output_node", "parameter_path", "point_name", "from_node", "theme_type", "item_name", "group_name", "setting_name", "action_name", "relative_to", "resource_name"):
        if name in arguments and not arguments[name]:
            raise GodotRequestError(f"Godot argument {name} must not be empty")
    if "resource_path" in arguments:
        resource_path = arguments["resource_path"]
        if not resource_path.startswith("res://") or ".." in resource_path.replace("\\", "/").split("/"):
            raise GodotRequestError("resource_path must be a safe res path")
    capability_validator = CAPABILITY_VALIDATORS.get(capability_id)
    if capability_validator is not None:
        capability_validator(arguments)
    if "source_code" in arguments and not arguments["source_code"]:
        raise GodotRequestError("source_code must not be empty")
    if "option_name" in arguments:
        option_name = arguments["option_name"]
        if option_name.startswith("/") or ".." in option_name.split("/") or any(char in option_name for char in "\r\n[]"):
            raise GodotRequestError("option_name is not a safe import parameter")
    if "property_names" in arguments:
        names = arguments["property_names"]
        if not names or not all(isinstance(item, str) and item for item in names):
            raise GodotRequestError("property_names must contain non-empty strings")
        if len(names) != len(set(names)):
            raise GodotRequestError("property_names must be unique")
    if request["capability_id"] == "godot.scene.node.paste_copy":
        mode=arguments.get("mode","child")
        if mode not in {"child","sibling","replacement"}:
            raise GodotRequestError("paste_copy mode is not allowlisted")
        if mode!="child" and not arguments.get("target_path"):
            raise GodotRequestError("paste_copy sibling/replacement requires target_path")
    if request["capability_id"].startswith("godot.skeleton.bone."):
        if not arguments["bone_name"] or any(char in arguments["bone_name"] for char in "/\r\n"):
            raise GodotRequestError("bone_name must be safe and non-empty")
        if "metadata_name" in arguments and (not arguments["metadata_name"] or any(char in arguments["metadata_name"] for char in "/\r\n")):
            raise GodotRequestError("bone metadata_name must be safe and non-empty")
        if request["capability_id"]=="godot.skeleton.bone.set_property" and arguments["property_name"] not in {"position","rotation","scale","enabled"}:
            raise GodotRequestError("bone property_name is not allowlisted")
    if "metadata_names" in arguments:
        names = arguments["metadata_names"]
        if not names or not all(isinstance(item, str) and item and not any(char in item for char in "\r\n") for item in names) or len(names) != len(set(names)):
            raise GodotRequestError("metadata_names must contain unique safe names")
    if "metadata_name" in arguments and (not arguments["metadata_name"] or any(char in arguments["metadata_name"] for char in "/\r\n")):
        raise GodotRequestError("metadata_name must be safe and non-empty")
    if "direction" in arguments:
        allowed_directions = {"input", "output"} if request["capability_id"].startswith("godot.visual_shader.group_port.") else {"up", "down"}
        if arguments["direction"] not in allowed_directions:
            raise GodotRequestError(f"direction must be one of {sorted(allowed_directions)}")
    if "loop_mode" in arguments and (
        isinstance(arguments["loop_mode"], bool)
        or arguments["loop_mode"] not in {0, 1, 2}
    ):
        raise GodotRequestError("loop_mode must be 0, 1, or 2")
    if "time" in arguments and (
        isinstance(arguments["time"], bool)
        or not math.isfinite(float(arguments["time"]))
    ):
        raise GodotRequestError("animation marker time must be finite")
    if request["capability_id"] == "godot.animation.bezier.insert_key" and (
        isinstance(arguments["value"], bool)
        or not math.isfinite(float(arguments["value"]))
    ):
        raise GodotRequestError("animation Bezier value must be finite")
    if request["capability_id"] == "godot.animation.method.insert_key":
        if any(char in arguments["method_name"] for char in "\r\n"):
            raise GodotRequestError("animation method name is invalid")
        if any(isinstance(value, (dict, list)) for value in arguments["method_arguments"]):
            raise GodotRequestError("nested animation method arguments are unsupported")
    if "blend_time" in arguments and (
        isinstance(arguments["blend_time"], bool)
        or not math.isfinite(float(arguments["blend_time"]))
        or not 0 <= float(arguments["blend_time"]) <= 3600
    ):
        raise GodotRequestError("animation blend time must be in [0, 3600]")
    if "filter_path" in arguments and any(
        char in arguments["filter_path"] for char in "\r\n"
    ):
        raise GodotRequestError("animation filter path is invalid")
    if "track_path" in arguments and any(
        char in arguments["track_path"] for char in "\r\n"
    ):
        raise GodotRequestError("animation track path is invalid")
    if request["capability_id"] in {"godot.animation.blend_tree.rename_node", "godot.animation.state_machine.rename_node"}:
        if arguments["old_name"] == arguments["new_name"] or any(char in arguments["new_name"] for char in "./\r\n"):
            raise GodotRequestError("animation node rename is invalid")
    if "parameter_path" in arguments and (
        not arguments["parameter_path"].startswith("parameters/")
        or ".." in arguments["parameter_path"].split("/")
        or any(char in arguments["parameter_path"] for char in "\r\n")
    ):
        raise GodotRequestError("animation parameter path is invalid")
    for name in ("track_index", "track_type", "interpolation_type", "update_mode", "input_index", "to_track", "from_index", "to_index", "point_index", "key_index", "graph_type", "node_id", "port_id", "from_node_id", "from_port", "to_node_id", "to_port"):
        if name in arguments and (not isinstance(arguments[name], int) or isinstance(arguments[name], bool)):
            raise GodotRequestError(f"{name} must be an integer")
    if "track_index" in arguments and arguments["track_index"] < 0:
        raise GodotRequestError("track_index must be non-negative")
    if "input_index" in arguments and arguments["input_index"] < 0:
        raise GodotRequestError("input_index must be non-negative")
    if "to_track" in arguments and arguments["to_track"] < 0:
        raise GodotRequestError("to_track must be non-negative")
    for name in ("from_index", "to_index"):
        if name in arguments and arguments[name] < 0:
            raise GodotRequestError(f"{name} must be non-negative")
    if "point_index" in arguments and arguments["point_index"] < 0:
        raise GodotRequestError("point_index must be non-negative")
    if "key_index" in arguments and arguments["key_index"] < 0:
        raise GodotRequestError("key_index must be non-negative")
    for name in ("graph_type", "node_id", "port_id", "from_node_id", "from_port", "to_node_id", "to_port"):
        if name in arguments and arguments[name] < 0:
            raise GodotRequestError(f"{name} must be non-negative")
    if "graph_type" in arguments and arguments["graph_type"] not in set(range(11)):
        raise GodotRequestError("graph_type is outside the official VisualShader enum")
    if request["capability_id"].startswith("godot.visual_shader."):
        if not arguments["resource_path"].endswith(".tres"):
            raise GodotRequestError("VisualShader resource_path must end with .tres")
        if "parameter_name" in arguments and (not arguments["parameter_name"] or any(char in arguments["parameter_name"] for char in "\r\n")):
            raise GodotRequestError("VisualShader parameter_name is invalid")
        if "port_type" in arguments and arguments["port_type"] not in set(range(9)):
            raise GodotRequestError("port_type is outside the official VisualShaderNode enum")
        if "port_name" in arguments and (not arguments["port_name"] or any(char in arguments["port_name"] for char in ",;\r\n")):
            raise GodotRequestError("VisualShader port_name is invalid")
        if "node_ids" in arguments:
            node_ids = arguments["node_ids"]
            if not node_ids or len(node_ids) != len(set(node_ids)) or any(not isinstance(value, int) or isinstance(value, bool) or value <= 0 for value in node_ids):
                raise GodotRequestError("VisualShader node_ids must be unique positive integers")
        if "destination_node_ids" in arguments:
            destination_ids = arguments["destination_node_ids"]
            if len(destination_ids) != len(arguments["node_ids"]) or len(destination_ids) != len(set(destination_ids)) or any(not isinstance(value, int) or isinstance(value, bool) or value <= 0 for value in destination_ids) or set(destination_ids) & set(arguments["node_ids"]):
                raise GodotRequestError("VisualShader destination_node_ids must be unique, positive, disjoint, and paired")
        for name in ("offset", "size"):
            if name in arguments and (len(arguments[name]) != 2 or any(not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(float(value)) for value in arguments[name])):
                raise GodotRequestError(f"VisualShader {name} must contain two finite numbers")
        if "size" in arguments and any(float(value) <= 0 for value in arguments["size"]):
            raise GodotRequestError("VisualShader size must be positive")
        if request["capability_id"] == "godot.visual_shader.set_mode" and arguments["mode"] not in set(range(5)):
            raise GodotRequestError("mode is outside the official Shader enum")
        if "varying_name" in arguments and (not arguments["varying_name"] or any(char in arguments["varying_name"] for char in "/,;\r\n")):
            raise GodotRequestError("VisualShader varying_name is invalid")
        if "varying_mode" in arguments and arguments["varying_mode"] not in {0, 1}:
            raise GodotRequestError("varying_mode is outside the official VisualShader enum")
        if "varying_type" in arguments and arguments["varying_type"] not in set(range(8)):
            raise GodotRequestError("varying_type is outside the official VisualShader enum")
        if "preview_port" in arguments and arguments["preview_port"] < -1:
            raise GodotRequestError("preview_port must be -1 or non-negative")
        for name in ("option_index", "selected_index"):
            if name in arguments and arguments[name] < 0:
                raise GodotRequestError(f"{name} must be non-negative")
        if "title" in arguments and (not arguments["title"] or any(char in arguments["title"] for char in "\r\n")):
            raise GodotRequestError("VisualShader frame title is invalid")
        if "color" in arguments and (len(arguments["color"]) != 4 or any(not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(float(value)) or not 0 <= float(value) <= 1 for value in arguments["color"])):
            raise GodotRequestError("VisualShader frame color must contain four finite unit components")
    if request["capability_id"].startswith("godot.theme."):
        if not arguments["resource_path"].endswith((".tres", ".res")):
            raise GodotRequestError("Theme resource_path must identify a Godot resource")
        for name in ("theme_type", "item_name", "old_type", "new_type"):
            if name in arguments and any(char in arguments[name] for char in "/\r\n"):
                raise GodotRequestError(f"Theme {name} is invalid")
        if "item_kind" in arguments and arguments["item_kind"] not in {"constant","font_size","font","icon","stylebox"}:
            raise GodotRequestError("Theme item_kind is not allowlisted")
        if "value_resource_path" in arguments and (not arguments["value_resource_path"].startswith("res://") or not arguments["value_resource_path"].endswith((".tres",".res"))):
            raise GodotRequestError("Theme value_resource_path must identify a project-scoped Godot resource")
        if request["capability_id"] == "godot.theme.items.remove_by_scope" and arguments["scope"] not in {"all","class","custom"}:
            raise GodotRequestError("Theme removal scope is not allowlisted")
        if "destination_path" in arguments and (not arguments["destination_path"].startswith("res://") or not arguments["destination_path"].endswith((".tres",".res"))):
            raise GodotRequestError("Theme destination_path must identify a project-scoped Godot resource")
        if "old_type" in arguments and arguments["old_type"] == arguments["new_type"]:
            raise GodotRequestError("Theme type rename requires distinct names")
        if "color" in arguments and (
            len(arguments["color"]) != 4
            or any(
                not isinstance(value, (int, float))
                or isinstance(value, bool)
                or not math.isfinite(float(value))
                or not 0 <= float(value) <= 1
                for value in arguments["color"]
            )
        ):
            raise GodotRequestError("Theme color must contain four finite unit components")
        if request["capability_id"] == "godot.theme.numeric.set" and arguments["item_kind"] not in {"constant", "font_size"}:
            raise GodotRequestError("Theme numeric item_kind must be constant or font_size")
        if "value" in arguments and (
            not isinstance(arguments["value"], int)
            or isinstance(arguments["value"], bool)
            or not -100000 <= arguments["value"] <= 100000
        ):
            raise GodotRequestError("Theme numeric value must be an integer in the editor-supported range")
        if "items" in arguments:
            items = arguments["items"]
            valid_kinds = {"color", "constant", "font", "font_size", "icon", "stylebox"}
            if (
                not items
                or any(not isinstance(item, dict) or set(item) != {"item_kind", "item_name"} for item in items)
                or any(item["item_kind"] not in valid_kinds for item in items)
                or any(not isinstance(item["item_name"], str) or not item["item_name"] or any(char in item["item_name"] for char in "/\r\n") for item in items)
                or len({(item["item_kind"], item["item_name"]) for item in items}) != len(items)
            ):
                raise GodotRequestError("Theme items must contain unique typed item bindings")
    if request["capability_id"].startswith("godot.tileset."):
        if not arguments["resource_path"].endswith((".tres", ".res")):
            raise GodotRequestError("TileSet resource_path must identify a Godot resource")
        for name in ("source_ids", "scene_tile_ids"):
            if name in arguments:
                values = arguments[name]
                allow_empty = request["capability_id"] == "godot.tileset.proxies.remove" and name == "source_ids"
                if (not values and not allow_empty) or len(values) != len(set(values)) or any(not isinstance(value, int) or isinstance(value, bool) or value < 0 for value in values):
                    raise GodotRequestError(f"TileSet {name} must contain unique non-negative integers")
        if "pattern_indices" in arguments:
            values = arguments["pattern_indices"]
            if not values or len(values) != len(set(values)) or any(not isinstance(value, int) or isinstance(value, bool) or value < 0 for value in values):
                raise GodotRequestError("TileSet pattern_indices must contain unique non-negative integers")
        for name, keys in (("coords", {"source_id", "coordinates"}), ("alternatives", {"source_id", "coordinates", "alternative_id"})):
            if name not in arguments:
                continue
            records = arguments[name]
            if any(not isinstance(record, dict) or set(record) != keys for record in records):
                raise GodotRequestError(f"TileSet {name} records have an invalid schema")
            for record in records:
                coordinates = record.get("coordinates")
                if not isinstance(record.get("source_id"), int) or isinstance(record.get("source_id"), bool) or record["source_id"] < 0 or not isinstance(coordinates, list) or len(coordinates) != 2 or any(not isinstance(value, int) or isinstance(value, bool) or value < 0 for value in coordinates):
                    raise GodotRequestError(f"TileSet {name} records require non-negative typed bindings")
                if name == "alternatives" and (not isinstance(record.get("alternative_id"), int) or isinstance(record.get("alternative_id"), bool) or record["alternative_id"] < 0):
                    raise GodotRequestError("TileSet alternatives require a non-negative alternative_id")
        if request["capability_id"] == "godot.tileset.proxies.remove" and not (arguments["source_ids"] or arguments["coords"] or arguments["alternatives"]):
            raise GodotRequestError("TileSet proxy removal selection must not be empty")
        if "source_id" in arguments and (not isinstance(arguments["source_id"], int) or isinstance(arguments["source_id"], bool) or arguments["source_id"] < 0):
            raise GodotRequestError("TileSet source_id must be a non-negative integer")
        if "coordinates" in arguments and (not isinstance(arguments["coordinates"], list) or len(arguments["coordinates"]) != 2 or any(not isinstance(value, int) or isinstance(value, bool) or value < 0 for value in arguments["coordinates"])):
            raise GodotRequestError("TileSet coordinates must contain two non-negative integers")
        if request["capability_id"] == "godot.tileset.sources.merge_atlases":
            if len(arguments["source_ids"]) < 2:
                raise GodotRequestError("TileSet atlas merge requires at least two source_ids")
            if not _safe_res_path(arguments["output_texture_path"], (".png",)):
                raise GodotRequestError("TileSet merged texture must be a project-scoped PNG")
            if isinstance(arguments["max_columns"], bool) or arguments["max_columns"] <= 0:
                raise GodotRequestError("TileSet atlas merge max_columns must be positive")
    if request["capability_id"] in {"godot.animation.library.save_as", "godot.animation.save_as"}:
        if not _safe_res_path(arguments["destination_path"], (".tres", ".res")):
            raise GodotRequestError("animation destination_path must be a project-scoped resource")
    if request["capability_id"].startswith("godot.sprite_frames."):
        if "resource_path" in arguments and not arguments["resource_path"].endswith((".tres", ".res")):
            raise GodotRequestError("SpriteFrames resource_path must identify a Godot resource")
        for name in ("animation_name", "old_name", "new_name"):
            if name in arguments and (not arguments[name] or any(char in arguments[name] for char in "/,\r\n")):
                raise GodotRequestError(f"SpriteFrames {name} is invalid")
        if "old_name" in arguments and arguments["old_name"] == arguments["new_name"]:
            raise GodotRequestError("SpriteFrames rename requires distinct names")
        for name in ("position", "frame_index", "from_index", "to_index"):
            if name in arguments and (not isinstance(arguments[name], int) or isinstance(arguments[name], bool) or arguments[name] < 0):
                raise GodotRequestError(f"SpriteFrames {name} must be a non-negative integer")
        if "frame_indices" in arguments:
            values=arguments["frame_indices"]
            if not values or len(values)!=len(set(values)) or any(not isinstance(value,int) or isinstance(value,bool) or value<0 for value in values):
                raise GodotRequestError("SpriteFrames frame_indices must contain unique non-negative integers")
        if "duration" in arguments and (not isinstance(arguments["duration"], (int, float)) or isinstance(arguments["duration"], bool) or not math.isfinite(float(arguments["duration"])) or arguments["duration"] <= 0):
            raise GodotRequestError("SpriteFrames duration must be positive and finite")
        if "texture_path" in arguments and not _safe_res_path(arguments["texture_path"], (".png", ".svg", ".webp", ".jpg", ".jpeg", ".tres", ".res")):
            raise GodotRequestError("SpriteFrames texture_path must identify a project-scoped texture")
        if "regions" in arguments:
            regions=arguments["regions"]
            if not regions or any(not isinstance(region,list) or len(region)!=4 or any(not isinstance(value,int) or isinstance(value,bool) or value<0 for value in region) or region[2]<=0 or region[3]<=0 for region in regions):
                raise GodotRequestError("SpriteFrames regions must contain positive project-texture rectangles")
    if request["capability_id"].startswith("godot.audio_stream_playlist."):
        if not arguments["resource_path"].endswith((".tres", ".res")):
            raise GodotRequestError("AudioStreamPlaylist resource_path must identify a Godot resource")
        if "size" in arguments and (not isinstance(arguments["size"],int) or isinstance(arguments["size"],bool) or not 0<=arguments["size"]<=64):
            raise GodotRequestError("AudioStreamPlaylist size must be an integer in [0, 64]")
    if request["capability_id"].startswith("godot.audio_stream_interactive."):
        if not arguments["resource_path"].endswith((".tres", ".res")):
            raise GodotRequestError("AudioStreamInteractive resource_path must identify a Godot resource")
    if request["capability_id"].startswith("godot.audio_buses."):
        if not arguments["resource_path"].endswith((".tres", ".res")):
            raise GodotRequestError("AudioBusLayout resource_path must identify a Godot resource")
        if "destination_path" in arguments and (not arguments["destination_path"].startswith("res://") or not arguments["destination_path"].endswith((".tres",".res"))):
            raise GodotRequestError("AudioBusLayout destination_path must identify a project-scoped Godot resource")
        for name in ("bus_name", "old_name", "new_name", "send_name", "before_bus_name"):
            if name in arguments and (not arguments[name] or any(char in arguments[name] for char in "/\r\n")):
                raise GodotRequestError(f"Audio bus {name} is invalid")
        if "bus_names" in arguments:
            names=arguments["bus_names"]
            if not names or len(names)!=len(set(names)) or any(not isinstance(name,str) or not name or any(char in name for char in "/\r\n") for name in names):
                raise GodotRequestError("bus_names must contain unique safe names")
        if "old_name" in arguments and arguments["old_name"]==arguments["new_name"]:
            raise GodotRequestError("Audio bus rename requires distinct names")
        if "flag" in arguments and arguments["flag"] not in {"solo","mute","bypass_effects"}:
            raise GodotRequestError("Audio bus flag is not allowlisted")
        if "volume_db" in arguments and (not isinstance(arguments["volume_db"],(int,float)) or isinstance(arguments["volume_db"],bool) or not math.isfinite(float(arguments["volume_db"])) or not -80<=float(arguments["volume_db"])<=24):
            raise GodotRequestError("Audio bus volume_db must be finite and in [-80, 24]")
        if "effect_index" in arguments and (not isinstance(arguments["effect_index"],int) or isinstance(arguments["effect_index"],bool) or arguments["effect_index"]<0):
            raise GodotRequestError("Audio bus effect_index must be a non-negative integer")
    if request["capability_id"].startswith("godot.project.global_group."):
        for name in ("group_name", "old_name", "new_name"):
            if name in arguments and (not arguments[name].strip() or any(char in arguments[name] for char in "/\r\n")):
                raise GodotRequestError(f"global group {name} is invalid")
        if "old_name" in arguments and arguments["old_name"] == arguments["new_name"]:
            raise GodotRequestError("global group rename requires distinct names")
    if request["capability_id"].startswith("godot.scene.node.group."):
        paths=arguments["node_paths"]
        if not paths or len(paths)!=len(set(paths)) or any(not isinstance(path,str) or not path for path in paths):
            raise GodotRequestError("node group paths must contain unique semantic paths")
        for name in ("group_name","old_name","new_name"):
            if name in arguments and (not arguments[name].strip() or any(char in arguments[name] for char in "/\r\n")):
                raise GodotRequestError(f"node group {name} is invalid")
    if request["capability_id"].startswith("godot.control."):
        if "axis" in arguments and arguments["axis"] not in {"horizontal","vertical"}:
            raise GodotRequestError("control axis must be horizontal or vertical")
        if "flags" in arguments and (not isinstance(arguments["flags"],int) or isinstance(arguments["flags"],bool) or arguments["flags"]<0 or arguments["flags"]>15):
            raise GodotRequestError("control size flags must be an integer in [0, 15]")
    if request["capability_id"].startswith("godot.project.setting."):
        name=arguments["setting_name"]
        if name.startswith("/") or ".." in name.split("/") or any(char in name for char in "\r\n[]"):
            raise GodotRequestError("project setting name is unsafe")
    if request["capability_id"].startswith("godot.project.input_action."):
        for name in ("action_name","old_name","new_name","relative_to"):
            if name in arguments and (not arguments[name] or any(char in arguments[name] for char in "/:=\\\"\r\n")):
                raise GodotRequestError(f"input action {name} is invalid")
        if "deadzone" in arguments and (not math.isfinite(arguments["deadzone"]) or not 0<=arguments["deadzone"]<=1):
            raise GodotRequestError("input action deadzone must be finite and in [0, 1]")
    if request["capability_id"].startswith("godot.resource_preloader."):
        for name in ("resource_name","old_name","new_name"):
            if name in arguments and (not arguments[name] or any(char in arguments[name] for char in "/\\\r\n")):
                raise GodotRequestError(f"ResourcePreloader {name} is invalid")
    if request["capability_id"].startswith("godot.project.autoload."):
        if not arguments["autoload_name"].isidentifier() or not arguments["autoload_name"][0].isupper():
            raise GodotRequestError("autoload_name must be a PascalCase identifier")
        path=arguments.get("source_path",arguments.get("scene_path",""))
        if not _safe_res_path(path,(".gd",".cs",".tscn",".scn")):
            raise GodotRequestError("autoload source must be a project-scoped script or scene")
        if "root_type" in arguments and not arguments["root_type"]:
            raise GodotRequestError("autoload scene root_type is empty")
    if request["capability_id"]=="godot.project.shader_global.add":
        if not arguments["parameter_name"].isidentifier():raise GodotRequestError("shader global parameter_name must be an identifier")
        if arguments["parameter_type"] not in {"bool","int","float","vec2","vec3","vec4","color"}:raise GodotRequestError("shader global parameter_type is unsupported")
    if request["capability_id"].startswith(("godot.gradient.","godot.gradient_texture_2d.")) and not arguments["resource_path"].endswith((".tres",".res")):
        raise GodotRequestError("gradient resource_path must identify a Godot resource")
    if request["capability_id"]=="godot.curve.load_preset" and arguments["preset"] not in {"constant","linear","ease_in","ease_out","smoothstep"}:
        raise GodotRequestError("curve preset is unsupported")
    if request["capability_id"]=="godot.replication.add_property" and ":" not in arguments["property_path"]:
        raise GodotRequestError("replication property_path must include a node/property boundary")
    if request["capability_id"] == "godot.animation.blend_space.set_point_position" and arguments["typed_value"].get("type") not in {"float", "Vector2"}:
        raise GodotRequestError("BlendSpace point position must be float or Vector2")
    if request["capability_id"] in {"godot.animation.blend_space.add_point","godot.animation.blend_tree.add_node","godot.animation.state_machine.add_node_transition"}:
        position=arguments["position"]
        if len(position) not in {1,2} or not all(isinstance(value,(int,float)) and not isinstance(value,bool) and math.isfinite(float(value)) for value in position):
            raise GodotRequestError("animation graph position must be finite")
    if "track_type" in arguments and arguments["track_type"] not in set(range(9)):
        raise GodotRequestError("track_type is outside the official enum")
    if "interpolation_type" in arguments and arguments["interpolation_type"] not in {0, 1, 2, 3, 4}:
        raise GodotRequestError("interpolation_type is outside the official enum")
    if "update_mode" in arguments and arguments["update_mode"] not in {0, 1, 2}:
        raise GodotRequestError("update_mode is outside the official enum")
    if request["capability_id"] == "godot.animation.track.add" and (
        (arguments["track_type"] == 0) != ("update_mode" in arguments)
    ):
        raise GodotRequestError("update_mode is required exactly for value tracks")
    if request["capability_id"] in {"godot.animation.reset.add_keys", "godot.animation.track.delete_keys", "godot.animation.track.duplicate_keys"}:
        selections = arguments["selections"]
        if not selections:
            raise GodotRequestError("animation key selections must not be empty")
        identities = set()
        for selection in selections:
            if not isinstance(selection, dict) or set(selection) != {"track_index", "key_index"}:
                raise GodotRequestError("animation key selection contract is not exact")
            if any(not isinstance(selection[name], int) or isinstance(selection[name], bool) or selection[name] < 0 for name in selection):
                raise GodotRequestError("animation key indices must be non-negative integers")
            identity = (selection["track_index"], selection["key_index"])
            if identity in identities:
                raise GodotRequestError("animation key selections must be unique")
            identities.add(identity)
    if "insert_time" in arguments and (
        isinstance(arguments["insert_time"], bool)
        or not math.isfinite(float(arguments["insert_time"]))
        or float(arguments["insert_time"]) < 0
    ):
        raise GodotRequestError("animation insert_time must be finite and non-negative")
    if request["capability_id"] == "godot.animation.properties.insert_keys":
        properties = arguments["properties"]
        if not properties:
            raise GodotRequestError("animation properties must not be empty")
        paths = set()
        for record in properties:
            required = {"track_path", "typed_value", "interpolation_type", "loop_wrap", "update_mode"}
            if not isinstance(record, dict) or set(record) != required:
                raise GodotRequestError("animation property key contract is not exact")
            if not isinstance(record["track_path"], str) or not record["track_path"] or record["track_path"] in paths:
                raise GodotRequestError("animation property paths must be non-empty and unique")
            paths.add(record["track_path"])
            validate_godot_request({"schema_version": "godot_semantic_request_v1", "capability_id": "godot.scene.node.set_property", "arguments": {"node_path": ".", "property_name": "value", "typed_value": record["typed_value"]}, "fixture_setup": []})
            if record["interpolation_type"] not in {0, 1, 2, 3, 4} or record["update_mode"] not in {0, 1, 2} or not isinstance(record["loop_wrap"], bool):
                raise GodotRequestError("animation property track modes are invalid")
    if "length" in arguments and (
        isinstance(arguments["length"], bool)
        or not math.isfinite(float(arguments["length"]))
        or float(arguments["length"]) < 0.001
    ):
        raise GodotRequestError("animation length must be finite and at least 0.001")
    if "step" in arguments and (
        isinstance(arguments["step"], bool)
        or not math.isfinite(float(arguments["step"]))
        or float(arguments["step"]) < 0
    ):
        raise GodotRequestError("animation step must be finite and non-negative")
    if "typed_value" in arguments:
        typed_value = arguments["typed_value"]
        if set(typed_value) != {"type", "value"}:
            raise GodotRequestError("typed_value contract is not exact")
        value_type = typed_value["type"]
        value = typed_value["value"]
        if value_type not in {"bool", "int", "float", "String", "Vector2", "Vector3", "Color"}:
            raise GodotRequestError("unsupported typed_value type")
        expected_lengths = {"Vector2": 2, "Vector3": 3, "Color": 4}
        if value_type in expected_lengths:
            if not isinstance(value, list) or len(value) != expected_lengths[value_type] or not all(isinstance(item, (int, float)) and not isinstance(item, bool) for item in value):
                raise GodotRequestError("typed_value vector payload is invalid")
        elif value_type == "bool" and not isinstance(value, bool):
            raise GodotRequestError("typed_value scalar payload is invalid")
        elif value_type == "int" and (not isinstance(value, int) or isinstance(value, bool)):
            raise GodotRequestError("typed_value scalar payload is invalid")
        elif value_type == "float" and (not isinstance(value, (int, float)) or isinstance(value, bool)):
            raise GodotRequestError("typed_value scalar payload is invalid")
        elif value_type == "String" and not isinstance(value, str):
            raise GodotRequestError("typed_value scalar payload is invalid")
    if request["capability_id"] == "godot.animation.blend_space_1d.set_property":
        property_types = {
            "min_space": "float",
            "max_space": "float",
            "snap": "float",
            "value_label": "String",
            "blend_mode": "int",
            "sync_mode": "int",
            "cyclic_length": "float",
        }
        property_name = arguments["property_name"]
        typed_value = arguments["typed_value"]
        if property_name not in property_types:
            raise GodotRequestError("unsupported BlendSpace1D property")
        if typed_value["type"] != property_types[property_name]:
            raise GodotRequestError("BlendSpace1D property type mismatch")
        if property_name in {"min_space", "max_space", "snap", "cyclic_length"} and not math.isfinite(float(typed_value["value"])):
            raise GodotRequestError("BlendSpace1D numeric property must be finite")
        if property_name == "snap" and float(typed_value["value"]) <= 0:
            raise GodotRequestError("BlendSpace1D snap must be positive")
        if property_name == "cyclic_length" and float(typed_value["value"]) < 0:
            raise GodotRequestError("BlendSpace1D cyclic length must be non-negative")
        if property_name == "blend_mode" and typed_value["value"] not in {0, 1, 2}:
            raise GodotRequestError("BlendSpace1D blend mode is outside the official enum")
        if property_name == "sync_mode" and typed_value["value"] not in {0, 1, 2, 3}:
            raise GodotRequestError("BlendSpace1D sync mode is outside the official enum")
    if request["capability_id"] == "godot.animation.blend_space_2d.set_property":
        property_types = {
            "min_space": "Vector2",
            "max_space": "Vector2",
            "snap": "Vector2",
            "x_label": "String",
            "y_label": "String",
            "blend_mode": "int",
            "sync_mode": "int",
            "cyclic_length": "float",
            "auto_triangles": "bool",
        }
        property_name = arguments["property_name"]
        typed_value = arguments["typed_value"]
        if property_name not in property_types:
            raise GodotRequestError("unsupported BlendSpace2D property")
        if typed_value["type"] != property_types[property_name]:
            raise GodotRequestError("BlendSpace2D property type mismatch")
        if property_name in {"min_space", "max_space", "snap"} and not all(
            math.isfinite(float(value)) for value in typed_value["value"]
        ):
            raise GodotRequestError("BlendSpace2D vector property must be finite")
        if property_name == "snap" and any(float(value) <= 0 for value in typed_value["value"]):
            raise GodotRequestError("BlendSpace2D snap components must be positive")
        if property_name == "cyclic_length" and (
            not math.isfinite(float(typed_value["value"]))
            or float(typed_value["value"]) < 0
        ):
            raise GodotRequestError("BlendSpace2D cyclic length must be finite and non-negative")
        if property_name == "blend_mode" and typed_value["value"] not in {0, 1, 2}:
            raise GodotRequestError("BlendSpace2D blend mode is outside the official enum")
        if property_name == "sync_mode" and typed_value["value"] not in {0, 1, 2, 3}:
            raise GodotRequestError("BlendSpace2D sync mode is outside the official enum")
    setup = request["fixture_setup"]
    if not isinstance(setup, list):
        raise GodotRequestError("fixture_setup must be a list")
    for item in setup:
        if not isinstance(item, dict) or set(item) != {
            "operation",
            "node_path",
            "key",
            "value",
        }:
            raise GodotRequestError("fixture setup contract is not exact")
        if item["operation"] != "set_node_meta":
            raise GodotRequestError("unsupported fixture setup operation")
        if not all(isinstance(item[key], str) and item[key] for key in ("node_path", "key")):
            raise GodotRequestError("fixture setup binding is incomplete")
    return request


def godot_request_json(request: dict[str, Any]) -> str:
    validate_godot_request(request)
    return json.dumps(request, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
