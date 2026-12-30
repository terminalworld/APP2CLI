from __future__ import annotations
from typing import Any, Callable
class GodotSelectorError(ValueError): pass
SCOPE_KEYS={"window_title","ancestor_class","ancestor_name"}
TARGET_KEYS={"class","inherits_class","text","tooltip_contains","shortcut","placeholder","current_text","property_path","item_text","menu_item_text","option_item_text","tab_title","focusable","accessibility_name","graph_node_name"}
FORBIDDEN_KEYS={"occurrence","min_width","min_height","x","y","coordinates","generated_name"}
SELECTOR_OPERATIONS={"tree_item_activate_v2","tree_range_edit_v2","tree_checked_state_v2","tree_item_button_menu_v2","tree_item_button_activate_v2","tree_item_rename_v2","animation_marker_select_setup_v2","animation_marker_timeline_menu_v2","animation_track_menu_activate_v2","animation_track_hotspot_activate_v2","animation_bezier_menu_insert_v2","animation_bezier_timeline_menu_v2","animation_bezier_key_select_v2","animation_track_timeline_menu_v2","animation_timeline_seek_v2","animation_track_key_select_v2","animation_track_drop_v2","editor_spin_slider_commit_v2","editor_spin_slider_in_semantic_row_v2","color_picker_button_in_semantic_row_v2","theme_resource_picker_assign_v2","theme_item_button_activate_v2","blend_space_point_wheel_v2","blend_space_point_select_v2","blend_space_point_name_edit_v2","blend_space_add_point_v2","state_machine_add_connected_node_v2","state_machine_node_rename_v2","graph_node_select_v2","graph_node_drag_v2","graph_connection_request_v2","graph_disconnection_request_v2","state_machine_node_select_v2","editor_property_change_v2","editor_property_delete_v2","editor_property_pin_v2","inspector_section_unfold_v2","inspector_array_button_activate_v2","inspector_array_menu_activate_v2","audio_bus_button_activate_v2","audio_bus_menu_activate_v2","audio_bus_option_select_v2","audio_bus_range_set_v2","audio_bus_effect_menu_activate_v2","audio_bus_effect_checked_state_v2","audio_bus_move_before_v2","editor_file_dialog_submit_v2","filesystem_instantiate_v2","script_create_dialog_submit_existing_v2","button_activate_v2","menu_activate_v2","option_select_v2","tree_context_menu_activate_v2","focus_control_v2","line_edit_replace_v2","line_edit_submit_v2","range_edit_v2","tab_activate_v2","inspector_numeric_edit_v2","inspector_toggle_v2","ensure_toggle_state_v2","code_edit_append_v2"}
SELECTOR_OPERATIONS.update({"inspector_resource_open_v2","item_list_select_v2","item_list_context_menu_activate_v2","item_list_select_and_activate_enabled_button_v2","menu_activate_blocking_v2","tree_item_select_and_activate_v2"})
SELECTOR_OPERATIONS.update({"tileset_atlas_context_action_v2","tileset_alternative_add_v2","tree_cell_select_v2","sprite_sheet_frame_select_v2","tree_text_edit_v2","tree_item_button_by_column_v2","control_size_flag_change_v2","action_map_reorder_v2","action_map_mutate_v2","layer_grid_rename_v2"})
def _validate_dialog_title(step:dict[str,Any],index:int)->None:
 if not isinstance(step.get("dialog_title"),str) or not step.get("dialog_title"):raise GodotSelectorError(f"{step.get('operation')} requires dialog_title at step {index}")
def _validate_directory_dialog(step:dict[str,Any],index:int)->None:
 _validate_dialog_title(step,index)
 if not isinstance(step.get("resource_path"),str) or not step.get("resource_path","").startswith("res://"):raise GodotSelectorError(f"editor_directory_dialog_submit_existing_v2 requires a project-scoped resource_path at step {index}")
def _validate_existing_file_dialog(step:dict[str,Any],index:int)->None:
 _validate_dialog_title(step,index)
 if not isinstance(step.get("resource_path"),str) or not step.get("resource_path","").startswith("res://"):raise GodotSelectorError(f"editor_file_dialog_submit_existing_v2 requires project-scoped resource_path at step {index}")
def _validate_existing_files_dialog(step:dict[str,Any],index:int)->None:
 _validate_dialog_title(step,index);paths=step.get("resource_paths")
 if not isinstance(paths,list) or not paths or len(paths)!=len(set(paths)) or any(not isinstance(path,str) or not path.startswith("res://") for path in paths):raise GodotSelectorError(f"editor_files_dialog_submit_existing_v2 requires unique project-scoped resource_paths at step {index}")
def _validate_triggered_file_dialog(step:dict[str,Any],index:int)->None:
 _validate_existing_file_dialog(step,index)
def _validate_transform_dialog(step:dict[str,Any],index:int)->None:
 _validate_dialog_title(step,index);vectors=[step.get(name) for name in ("translate","rotate_degrees","scale")]
 if not all(isinstance(vector,list) and len(vector)==3 and all(isinstance(value,(int,float)) and not isinstance(value,bool) for value in vector) for vector in vectors) or not isinstance(step.get("post"),bool):raise GodotSelectorError(f"transform_dialog_submit_v2 requires typed transform vectors and post mode at step {index}")
def _validate_button_activation(step:dict[str,Any],index:int)->None:
 if step.get("activation","mouse") not in {"mouse","keyboard","keyboard_space","signal"}:raise GodotSelectorError(f"button_activate_v2 activation must be mouse, keyboard, keyboard_space, or signal at step {index}")
def _validate_toggle_activation(step:dict[str,Any],index:int)->None:
 if not isinstance(step.get("pressed"),bool):raise GodotSelectorError(f"ensure_toggle_state_v2 requires boolean pressed at step {index}")
 if step.get("activation","mouse") not in {"mouse","keyboard","keyboard_space","signal"}:raise GodotSelectorError(f"ensure_toggle_state_v2 activation is invalid at step {index}")
def _validate_window_show(step:dict[str,Any],index:int)->None:
 if not all(isinstance(step.get(name),str) and step.get(name) for name in ("window_class","expected_title")):raise GodotSelectorError(f"window_show_by_class_v2 requires semantic class and title at step {index}")
def _validate_wait_seconds(step:dict[str,Any],index:int)->None:
 if not isinstance(step.get("seconds"),(int,float)) or isinstance(step.get("seconds"),bool) or not 0<float(step["seconds"])<=30:raise GodotSelectorError(f"wait_seconds requires a positive bounded duration at step {index}")
def _validate_locale_filter_code(step:dict[str,Any],index:int)->None:
 if not isinstance(step.get("dialog_title"),str) or not step.get("dialog_title") or not isinstance(step.get("code"),str) or not step.get("code") or not isinstance(step.get("checked"),bool):raise GodotSelectorError(f"locale_filter_code_set_v2 requires dialog, code, and checked state at step {index}")
def _validate_tile_map_cell_select(step:dict[str,Any],index:int)->None:
 coordinates=step.get("cell_coordinates")
 if not isinstance(step.get("node_path"),str) or not step.get("node_path") or not isinstance(coordinates,list) or len(coordinates)!=2 or any(not isinstance(value,int) or isinstance(value,bool) for value in coordinates):raise GodotSelectorError(f"tile_map_cell_select_v2 requires node_path and integer cell_coordinates at step {index}")
OPERATION_STEP_VALIDATORS:dict[str,Callable[[dict[str,Any],int],None]]={
 "button_activate_v2":_validate_button_activation,
 "confirmation_dialog_confirm_v2":_validate_dialog_title,
 "editor_directory_dialog_submit_existing_v2":_validate_directory_dialog,
 "editor_file_dialog_submit_existing_v2":_validate_existing_file_dialog,
 "editor_files_dialog_submit_existing_v2":_validate_existing_files_dialog,
 "editor_file_dialog_submit_v2":_validate_triggered_file_dialog,
 "ensure_toggle_state_v2":_validate_toggle_activation,
 "transform_dialog_submit_v2":_validate_transform_dialog,
 "window_show_by_class_v2":_validate_window_show,
 "wait_seconds":_validate_wait_seconds,
 "locale_filter_code_set_v2":_validate_locale_filter_code,
 "project_settings_flush_v2":_validate_window_show,
 "tile_map_cell_select_v2":_validate_tile_map_cell_select,
}
def _walk_keys(value:Any)->set[str]:
 out=set()
 if isinstance(value,dict):
  for key,child in value.items(): out.add(str(key)); out.update(_walk_keys(child))
 elif isinstance(value,list):
  for child in value: out.update(_walk_keys(child))
 return out
def validate_selector(selector:dict[str,Any])->dict[str,Any]:
 if set(selector)!={"scope","target"}: raise GodotSelectorError("selector top-level contract is not exact")
 scope=selector["scope"]; target=selector["target"]
 if not isinstance(scope,dict) or not scope or set(scope)-SCOPE_KEYS: raise GodotSelectorError("selector scope is empty or contains unknown keys")
 if not isinstance(target,dict) or not target or set(target)-TARGET_KEYS: raise GodotSelectorError("selector target is empty or contains unknown keys")
 forbidden=FORBIDDEN_KEYS&_walk_keys(selector)
 if forbidden: raise GodotSelectorError(f"selector contains forbidden identity fields: {sorted(forbidden)}")
 for mapping in (scope,target):
  if not all(isinstance(value,str) and value for value in mapping.values()): raise GodotSelectorError("selector values must be non-empty strings")
 if "item_text" in target and target.get("class")!="Tree": raise GodotSelectorError("item_text requires a Tree target")
 if "tab_title" in target and target.get("class")!="TabBar": raise GodotSelectorError("tab_title requires a TabBar target")
 if "focusable" in target and target["focusable"] not in {"true","false"}: raise GodotSelectorError("focusable must be true or false")
 if "graph_node_name" in target and target.get("class")!="GraphNode": raise GodotSelectorError("graph_node_name requires a GraphNode target")
 if "option_item_text" in target and target.get("class")!="OptionButton": raise GodotSelectorError("option_item_text requires an OptionButton target")
 return selector
def validate_plan_selectors(plan:dict[str,Any])->dict[str,Any]:
 for index,step in enumerate(plan.get("steps",[])):
  operation=step.get("operation")
  validator=OPERATION_STEP_VALIDATORS.get(operation)
  if validator is not None:validator(step,index)
  if operation in SELECTOR_OPERATIONS:
   if "selector" not in step: raise GodotSelectorError(f"selector missing at step {index}")
   validate_selector(step["selector"])
   if operation=="inspector_resource_open_v2" and (not isinstance(step.get("expected_editor_class"),str) or not step.get("expected_editor_class")):
    raise GodotSelectorError(f"inspector_resource_open_v2 requires expected_editor_class at step {index}")
   if operation=="item_list_select_and_activate_enabled_button_v2" and (not isinstance(step.get("item_metadata"),int) or isinstance(step.get("item_metadata"),bool)):
    raise GodotSelectorError(f"item_list_select_and_activate_enabled_button_v2 requires integer item_metadata at step {index}")
   if operation=="item_list_select_v2":
    has_metadata=isinstance(step.get("item_metadata"),int) and not isinstance(step.get("item_metadata"),bool)
    has_index=isinstance(step.get("item_index"),int) and not isinstance(step.get("item_index"),bool) and step.get("item_index")>=0
    if has_metadata==has_index:raise GodotSelectorError(f"item_list_select_v2 requires exactly one integer item_metadata or non-negative item_index at step {index}")
    if "additive" in step and not isinstance(step.get("additive"),bool):raise GodotSelectorError(f"item_list_select_v2 additive must be boolean at step {index}")
   if operation=="item_list_context_menu_activate_v2" and (not isinstance(step.get("item_metadata"),int) or isinstance(step.get("item_metadata"),bool) or not isinstance(step.get("menu_item_text"),str) or not step.get("menu_item_text")):
    raise GodotSelectorError(f"item_list_context_menu_activate_v2 requires integer item_metadata and menu item text at step {index}")
   if operation=="layer_grid_rename_v2" and (not isinstance(step.get("layer_index"),int) or isinstance(step.get("layer_index"),bool) or step.get("layer_index")<0 or not isinstance(step.get("layer_group_size"),int) or isinstance(step.get("layer_group_size"),bool) or step.get("layer_group_size")<=0 or not isinstance(step.get("new_name"),str) or not step.get("new_name")):
    raise GodotSelectorError(f"layer_grid_rename_v2 requires a non-negative layer_index, positive layer_group_size, and new_name at step {index}")
   if operation in {"tileset_atlas_context_action_v2","tileset_alternative_add_v2"}:
    coords=step.get("atlas_coords")
    if not isinstance(coords,list) or len(coords)!=2 or any(not isinstance(value,int) or isinstance(value,bool) or value<0 for value in coords):raise GodotSelectorError(f"{operation} requires non-negative atlas_coords at step {index}")
   if operation=="tileset_atlas_context_action_v2":
    region=step.get("texture_region_size");pixels=step.get("atlas_pixel_size")
    if not isinstance(step.get("menu_item_text"),str) or not step.get("menu_item_text") or not isinstance(region,list) or len(region)!=2 or any(not isinstance(value,int) or isinstance(value,bool) or value<=0 for value in region) or not isinstance(pixels,list) or len(pixels)!=2 or any(not isinstance(value,int) or isinstance(value,bool) or value<=0 for value in pixels):raise GodotSelectorError(f"tileset_atlas_context_action_v2 requires menu text, positive texture_region_size, and atlas_pixel_size at step {index}")
   if operation in {"tree_range_edit_v2","tree_checked_state_v2"} and not isinstance(step.get("column"),int):
    raise GodotSelectorError(f"{operation} requires integer column at step {index}")
   if operation=="tree_cell_select_v2":
    if not all(isinstance(step.get(name),str) and step.get(name) for name in ("row_text","column_header_text")) or not isinstance(step.get("additive",False),bool):
     raise GodotSelectorError(f"tree_cell_select_v2 requires semantic row/header text and boolean additive at step {index}")
   if operation=="sprite_sheet_frame_select_v2":
    if any(not isinstance(step.get(name),int) or isinstance(step.get(name),bool) for name in ("frame_index","columns","rows")) or step["frame_index"]<0 or step["columns"]<=0 or step["rows"]<=0 or step["frame_index"]>=step["columns"]*step["rows"]:
     raise GodotSelectorError(f"sprite_sheet_frame_select_v2 requires a valid typed frame index and positive grid dimensions at step {index}")
   if operation=="tree_text_edit_v2" and (not isinstance(step.get("column"),int) or isinstance(step.get("column"),bool) or step["column"]<0 or not isinstance(step.get("new_text"),str)):
    raise GodotSelectorError(f"tree_text_edit_v2 requires a non-negative column and string new_text at step {index}")
   if operation=="tree_item_button_by_column_v2" and (not isinstance(step.get("column"),int) or isinstance(step.get("column"),bool) or step["column"]<0):
    raise GodotSelectorError(f"tree_item_button_by_column_v2 requires a non-negative column at step {index}")
   if operation=="control_size_flag_change_v2":
    has_preset=isinstance(step.get("preset_text"),str) and bool(step.get("preset_text"));has_expand=isinstance(step.get("expand"),bool)
    if step.get("axis") not in {"horizontal","vertical"} or has_preset==has_expand:raise GodotSelectorError(f"control_size_flag_change_v2 requires an axis and exactly one preset_text or expand state at step {index}")
   if operation=="action_map_reorder_v2" and (not all(isinstance(step.get(name),str) and step.get(name) for name in ("action_name","relative_to")) or not isinstance(step.get("before"),bool)):
    raise GodotSelectorError(f"action_map_reorder_v2 requires semantic action names and boolean before at step {index}")
   if operation=="action_map_mutate_v2":
    mode=step.get("mode");has_new=isinstance(step.get("new_name"),str) and bool(step.get("new_name"))
    if mode not in {"remove","rename"} or not isinstance(step.get("action_name"),str) or not step.get("action_name") or (mode=="rename")!=has_new:raise GodotSelectorError(f"action_map_mutate_v2 requires remove/rename semantics with typed names at step {index}")
   if operation=="tree_range_edit_v2" and not isinstance(step.get("value"),(int,float)):
    raise GodotSelectorError(f"tree_range_edit_v2 requires numeric value at step {index}")
   if operation=="range_edit_v2" and not isinstance(step.get("value"),(int,float)):
    raise GodotSelectorError(f"range_edit_v2 requires numeric value at step {index}")
   if operation=="graph_node_select_v2" and not isinstance(step.get("additive",False),bool):
    raise GodotSelectorError(f"graph_node_select_v2 additive must be boolean at step {index}")
   if operation=="graph_node_drag_v2":
    vector_fields=[name for name in ("delta","destination") if name in step]
    if len(vector_fields)!=1:
     raise GodotSelectorError(f"graph_node_drag_v2 requires exactly one of delta or destination at step {index}")
    vector=step[vector_fields[0]]
    if not isinstance(vector,list) or len(vector)!=2 or not all(isinstance(value,(int,float)) and not isinstance(value,bool) for value in vector):
     raise GodotSelectorError(f"graph_node_drag_v2 requires a numeric two-component vector at step {index}")
   if operation=="state_machine_node_select_v2":
    position=step.get("node_position")
    if not isinstance(step.get("state_node_name"),str) or not step.get("state_node_name") or not isinstance(position,list) or len(position)!=2 or not all(isinstance(value,(int,float)) and not isinstance(value,bool) for value in position):
     raise GodotSelectorError(f"state_machine_node_select_v2 requires a semantic name and numeric node position at step {index}")
   if operation=="state_machine_node_rename_v2":
    position=step.get("node_position")
    if not all(isinstance(step.get(name),str) and step.get(name) for name in ("state_node_name","new_name")) or not isinstance(position,list) or len(position)!=2 or not all(isinstance(value,(int,float)) and not isinstance(value,bool) for value in position):
     raise GodotSelectorError(f"state_machine_node_rename_v2 requires old/new semantic names and numeric node position at step {index}")
   if operation in {"graph_connection_request_v2","graph_disconnection_request_v2"}:
    if not all(isinstance(step.get(name),str) and step.get(name) for name in ("from_node","to_node")) or not all(isinstance(step.get(name),int) and not isinstance(step.get(name),bool) and step.get(name)>=0 for name in ("from_port","to_port")):
     raise GodotSelectorError(f"{operation} requires semantic node names and non-negative ports at step {index}")
   if operation=="editor_property_change_v2":
    has_scalar=isinstance(step.get("value"),(int,float,bool,str));has_typed=isinstance(step.get("typed_value"),dict) and set(step["typed_value"])=={"type","value"}
    if not isinstance(step.get("property_path"),str) or not step.get("property_path") or has_scalar==has_typed:
     raise GodotSelectorError(f"editor_property_change_v2 requires a semantic property path and scalar value at step {index}")
   if operation in {"editor_property_delete_v2","editor_property_pin_v2"} and (not isinstance(step.get("property_path"),str) or not step.get("property_path")):
    raise GodotSelectorError(f"{operation} requires a semantic property path at step {index}")
   if operation=="inspector_section_unfold_v2" and (not isinstance(step.get("property_path"),str) or not step.get("property_path")):
    raise GodotSelectorError(f"inspector_section_unfold_v2 requires a descendant property_path at step {index}")
   if operation=="editor_property_pin_v2" and not isinstance(step.get("pinned"),bool):
    raise GodotSelectorError(f"editor_property_pin_v2 requires a boolean pinned state at step {index}")
   if operation in {"inspector_array_button_activate_v2","inspector_array_menu_activate_v2"} and (not isinstance(step.get("element_index"),int) or isinstance(step.get("element_index"),bool) or step.get("element_index")<0):
    raise GodotSelectorError(f"{operation} requires a non-negative element_index at step {index}")
   if operation=="inspector_array_menu_activate_v2" and (not isinstance(step.get("menu_item_text"),str) or not step.get("menu_item_text")):
    raise GodotSelectorError(f"inspector_array_menu_activate_v2 requires menu_item_text at step {index}")
   if operation in {"audio_bus_button_activate_v2","audio_bus_menu_activate_v2","audio_bus_option_select_v2","audio_bus_range_set_v2","audio_bus_effect_menu_activate_v2","audio_bus_effect_checked_state_v2"} and (not isinstance(step.get("bus_name"),str) or not step.get("bus_name")):
    raise GodotSelectorError(f"{operation} requires bus_name at step {index}")
   if operation=="audio_bus_button_activate_v2" and "pressed" in step and not isinstance(step.get("pressed"),bool):
    raise GodotSelectorError(f"audio_bus_button_activate_v2 pressed must be boolean at step {index}")
   if operation=="audio_bus_menu_activate_v2" and (not isinstance(step.get("menu_item_text"),str) or not step.get("menu_item_text")):
    raise GodotSelectorError(f"audio_bus_menu_activate_v2 requires menu_item_text at step {index}")
   if operation=="audio_bus_option_select_v2" and (not isinstance(step.get("option_item_text"),str) or not step.get("option_item_text")):
    raise GodotSelectorError(f"audio_bus_option_select_v2 requires option_item_text at step {index}")
   if operation=="audio_bus_range_set_v2" and (not isinstance(step.get("value"),(int,float)) or isinstance(step.get("value"),bool)):
    raise GodotSelectorError(f"audio_bus_range_set_v2 requires numeric value at step {index}")
   if operation=="audio_bus_effect_menu_activate_v2":
    if not isinstance(step.get("effect_index"),int) or isinstance(step.get("effect_index"),bool) or step.get("effect_index")<0 or not isinstance(step.get("menu_item_text"),str) or not step.get("menu_item_text"):
     raise GodotSelectorError(f"audio_bus_effect_menu_activate_v2 requires a non-negative effect_index and menu_item_text at step {index}")
   if operation=="audio_bus_effect_checked_state_v2" and (not isinstance(step.get("effect_index"),int) or isinstance(step.get("effect_index"),bool) or step.get("effect_index")<0 or not isinstance(step.get("checked"),bool)):
    raise GodotSelectorError(f"audio_bus_effect_checked_state_v2 requires a non-negative effect_index and checked state at step {index}")
   if operation=="audio_bus_move_before_v2" and not all(isinstance(step.get(name),str) and step.get(name) for name in ("bus_name","before_bus_name")):
    raise GodotSelectorError(f"audio_bus_move_before_v2 requires bus_name and before_bus_name at step {index}")
   if operation=="filesystem_instantiate_v2":
    paths=step.get("scene_paths")
    if not isinstance(paths,list) or not paths or len(paths)!=len(set(paths)) or any(not isinstance(path,str) or not path.startswith("res://") or not path.endswith((".tscn",".scn")) for path in paths):
     raise GodotSelectorError(f"filesystem_instantiate_v2 requires unique project-scoped scene_paths at step {index}")
   if operation=="script_create_dialog_submit_existing_v2" and (not isinstance(step.get("script_path"),str) or not step.get("script_path","").startswith("res://") or not step.get("script_path","").endswith(".gd")):
    raise GodotSelectorError(f"script_create_dialog_submit_existing_v2 requires a project-scoped script_path at step {index}")
   if operation=="theme_resource_picker_assign_v2" and (not all(isinstance(step.get(name),str) and step.get(name) for name in ("theme_type","item_name","resource_path")) or not step.get("resource_path","").startswith("res://")):
    raise GodotSelectorError(f"theme_resource_picker_assign_v2 requires theme_type, item_name, and project-scoped resource_path at step {index}")
   if operation=="theme_item_button_activate_v2" and not all(isinstance(step.get(name),str) and step.get(name) for name in ("theme_type","item_name","button_tooltip")):
    raise GodotSelectorError(f"theme_item_button_activate_v2 requires theme_type, item_name, and button_tooltip at step {index}")
   if operation=="animation_track_drop_v2" and not all(isinstance(step.get(name),int) and not isinstance(step.get(name),bool) and step.get(name)>=0 for name in ("from_track","to_track")):
    raise GodotSelectorError(f"animation_track_drop_v2 requires non-negative semantic track indices at step {index}")
   if operation=="animation_timeline_seek_v2" and (not isinstance(step.get("time"),(int,float)) or isinstance(step.get("time"),bool)):
    raise GodotSelectorError(f"animation_timeline_seek_v2 requires semantic time at step {index}")
   if operation=="editor_spin_slider_commit_v2" and (not isinstance(step.get("value"),(int,float)) or isinstance(step.get("value"),bool)):
    raise GodotSelectorError(f"editor_spin_slider_commit_v2 requires numeric value at step {index}")
   if operation=="editor_spin_slider_in_semantic_row_v2":
    if not isinstance(step.get("value"),(int,float)) or isinstance(step.get("value"),bool) or not isinstance(step.get("row_button_tooltip"),str) or not step.get("row_button_tooltip"):
     raise GodotSelectorError(f"editor_spin_slider_in_semantic_row_v2 requires a numeric value and semantic row anchor at step {index}")
   if operation=="color_picker_button_in_semantic_row_v2":
    color=step.get("color")
    if not isinstance(step.get("row_button_tooltip"),str) or not step.get("row_button_tooltip") or not isinstance(color,list) or len(color)!=4 or not all(isinstance(value,(int,float)) and not isinstance(value,bool) for value in color):
     raise GodotSelectorError(f"color_picker_button_in_semantic_row_v2 requires a color and semantic row anchor at step {index}")
   if operation=="tab_activate_v2":
    has_title="tab_title" in step["selector"]["target"]
    has_index=isinstance(step.get("tab_index"),int) and not isinstance(step.get("tab_index"),bool) and step.get("tab_index")>=0
    if has_title==has_index:
     raise GodotSelectorError(f"tab_activate_v2 requires exactly one semantic title or non-negative tab index at step {index}")
   if operation=="blend_space_point_wheel_v2":
    dimension=step.get("dimension"); vectors=[step.get(name) for name in ("point_position","min_space","max_space")]
    if dimension not in {1,2} or step.get("direction") not in {"up","down"} or not all(isinstance(vector,list) and len(vector)==dimension and all(isinstance(value,(int,float)) and not isinstance(value,bool) for value in vector) for vector in vectors):
     raise GodotSelectorError(f"blend_space_point_wheel_v2 requires a typed dimension, direction, and coordinate domain at step {index}")
   if operation=="blend_space_point_select_v2":
    dimension=step.get("dimension"); vectors=[step.get(name) for name in ("point_position","min_space","max_space")]
    if dimension not in {1,2} or not all(isinstance(vector,list) and len(vector)==dimension and all(isinstance(value,(int,float)) and not isinstance(value,bool) for value in vector) for vector in vectors):
     raise GodotSelectorError(f"blend_space_point_select_v2 requires a typed dimension and coordinate domain at step {index}")
   if operation=="blend_space_point_name_edit_v2":
    dimension=step.get("dimension"); vectors=[step.get(name) for name in ("point_position","min_space","max_space")]
    if dimension not in {1,2} or not isinstance(step.get("new_name"),str) or not step.get("new_name") or not all(isinstance(vector,list) and len(vector)==dimension and all(isinstance(value,(int,float)) and not isinstance(value,bool) for value in vector) for vector in vectors):
     raise GodotSelectorError(f"blend_space_point_name_edit_v2 requires a typed coordinate domain and new_name at step {index}")
   if operation=="tree_item_button_menu_v2" and not all(isinstance(step.get(name),str) and step.get(name) for name in ("item_text","button_tooltip","menu_item_text")):
    raise GodotSelectorError(f"tree_item_button_menu_v2 requires item, button tooltip, and menu item semantics at step {index}")
   if operation=="tree_item_button_activate_v2" and not all(isinstance(step.get(name),str) and step.get(name) for name in ("item_text","button_tooltip")):
    raise GodotSelectorError(f"tree_item_button_activate_v2 requires item and button semantics at step {index}")
   if operation=="tree_item_button_activate_v2" and (not isinstance(step.get("column",0),int) or isinstance(step.get("column",0),bool) or step.get("column",0)<0):
    raise GodotSelectorError(f"tree_item_button_activate_v2 column must be non-negative at step {index}")
   if operation=="blend_space_add_point_v2" and (step.get("dimension") not in {1,2} or not isinstance(step.get("menu_item_text"),str)):
    raise GodotSelectorError(f"blend_space_add_point_v2 requires dimension and menu item at step {index}")
   if operation=="state_machine_add_connected_node_v2" and not all(isinstance(step.get(name),list) and len(step.get(name))==2 for name in ("from_position","to_position")):
    raise GodotSelectorError(f"state_machine_add_connected_node_v2 requires source and target positions at step {index}")
   if operation=="tree_item_rename_v2" and not isinstance(step.get("new_text"),str):
    raise GodotSelectorError(f"tree_item_rename_v2 requires new_text at step {index}")
   if operation=="tree_checked_state_v2" and not isinstance(step.get("checked"),bool):
    raise GodotSelectorError(f"tree_checked_state_v2 requires boolean checked at step {index}")
   if operation=="tree_checked_state_v2" and step.get("activation","keyboard") not in {"keyboard","mouse"}:
    raise GodotSelectorError(f"tree_checked_state_v2 activation must be keyboard or mouse at step {index}")
   if operation=="animation_marker_select_setup_v2" and not isinstance(step.get("marker_name"),str):
    raise GodotSelectorError(f"animation_marker_select_setup_v2 requires marker_name at step {index}")
   if operation=="animation_marker_timeline_menu_v2":
    if not isinstance(step.get("time"),(int,float)) or isinstance(step.get("time"),bool) or not isinstance(step.get("menu_item_text"),str) or not step.get("menu_item_text"):
     raise GodotSelectorError(f"animation_marker_timeline_menu_v2 requires semantic time and menu item at step {index}")
    if not isinstance(step.get("timeline_selector"),dict) or not isinstance(step.get("zoom_selector"),dict):
     raise GodotSelectorError(f"animation_marker_timeline_menu_v2 requires timeline and zoom selectors at step {index}")
    validate_selector(step["timeline_selector"]); validate_selector(step["zoom_selector"])
   if operation=="animation_track_menu_activate_v2" and not all(isinstance(step.get(name),str) and step.get(name) for name in ("hotspot_tooltip","menu_item_text")):
    raise GodotSelectorError(f"animation_track_menu_activate_v2 requires semantic tooltip and menu item at step {index}")
   if operation=="animation_track_hotspot_activate_v2":
    if not isinstance(step.get("hotspot_tooltip"),str) or not step.get("hotspot_tooltip"):
     raise GodotSelectorError(f"animation_track_hotspot_activate_v2 requires semantic tooltip at step {index}")
    if not isinstance(step.get("result_selector"),dict):
     raise GodotSelectorError(f"animation_track_hotspot_activate_v2 requires result selector at step {index}")
    validate_selector(step["result_selector"])
   if operation in {"animation_bezier_menu_insert_v2","animation_bezier_timeline_menu_v2"}:
    required_numeric=("time","value","vertical_center_value","vertical_zoom")
    if not all(isinstance(step.get(name),(int,float)) and not isinstance(step.get(name),bool) for name in required_numeric):
     raise GodotSelectorError(f"animation_bezier_menu_insert_v2 requires numeric semantic calibration at step {index}")
    if float(step["vertical_zoom"])<=0:
     raise GodotSelectorError(f"animation_bezier_menu_insert_v2 vertical_zoom must be positive at step {index}")
    if not isinstance(step.get("menu_item_text"),str) or not step.get("menu_item_text"):
     raise GodotSelectorError(f"animation_bezier_menu_insert_v2 requires menu item at step {index}")
    if not isinstance(step.get("timeline_selector"),dict) or not isinstance(step.get("zoom_selector"),dict):
     raise GodotSelectorError(f"animation_bezier_menu_insert_v2 requires timeline and zoom selectors at step {index}")
    validate_selector(step["timeline_selector"]); validate_selector(step["zoom_selector"])
   if operation=="animation_bezier_key_select_v2":
    required_numeric=("time","value","vertical_center_value","vertical_zoom")
    if not all(isinstance(step.get(name),(int,float)) and not isinstance(step.get(name),bool) for name in required_numeric) or float(step["vertical_zoom"])<=0:
     raise GodotSelectorError(f"animation_bezier_key_select_v2 requires numeric semantic calibration at step {index}")
    if not isinstance(step.get("timeline_selector"),dict) or not isinstance(step.get("zoom_selector"),dict):
     raise GodotSelectorError(f"animation_bezier_key_select_v2 requires timeline and zoom selectors at step {index}")
    validate_selector(step["timeline_selector"]); validate_selector(step["zoom_selector"])
   if operation=="animation_track_timeline_menu_v2":
    if not isinstance(step.get("time"),(int,float)) or isinstance(step.get("time"),bool):
     raise GodotSelectorError(f"animation_track_timeline_menu_v2 requires semantic time at step {index}")
    if not isinstance(step.get("menu_item_text"),str) or not step.get("menu_item_text"):
     raise GodotSelectorError(f"animation_track_timeline_menu_v2 requires menu item at step {index}")
    if not isinstance(step.get("timeline_selector"),dict) or not isinstance(step.get("zoom_selector"),dict):
     raise GodotSelectorError(f"animation_track_timeline_menu_v2 requires timeline and zoom selectors at step {index}")
    validate_selector(step["timeline_selector"]); validate_selector(step["zoom_selector"])
   if operation=="animation_track_key_select_v2":
    if not isinstance(step.get("time"),(int,float)) or isinstance(step.get("time"),bool):
     raise GodotSelectorError(f"animation_track_key_select_v2 requires semantic time at step {index}")
    if not isinstance(step.get("timeline_selector"),dict) or not isinstance(step.get("zoom_selector"),dict):
     raise GodotSelectorError(f"animation_track_key_select_v2 requires timeline and zoom selectors at step {index}")
    validate_selector(step["timeline_selector"]); validate_selector(step["zoom_selector"])
  elif operation in {"tree_click_item_occurrence","tree_select_item_state","focus_control"}:
   raise GodotSelectorError(f"legacy weak selector operation at step {index}: {operation}")
  if FORBIDDEN_KEYS&_walk_keys(step): raise GodotSelectorError(f"forbidden selector field at step {index}")
 return plan
