from __future__ import annotations

import math
from pathlib import Path
import re
from typing import Any, Callable


FORBIDDEN_TARGET_KEYS = {
    "expected",
    "assertion",
    "source_assertions",
    "gui_plan",
    "gui_steps",
    "gui_post_state",
    "verifier",
    "cli_result",
    "mutation_result",
    "certificate_result",
}


def _forbidden_paths(value: Any, path: str = "$") -> list[str]:
    result = []
    if isinstance(value, dict):
        for key, item in value.items():
            child = f"{path}.{key}"
            if str(key).lower() in FORBIDDEN_TARGET_KEYS:
                result.append(child)
            result.extend(_forbidden_paths(item, child))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            result.extend(_forbidden_paths(item, f"{path}[{index}]"))
    return result


def resolve_capability(
    registry: dict[str, Any], signature: dict[str, Any]
) -> dict[str, Any]:
    matches = [
        record
        for record in registry["records"]
        if all(signature.get(key) == value for key, value in record["match"].items())
    ]
    if len(matches) != 1:
        raise ValueError(
            f"OBS capability must resolve exactly once: signature={signature} resolved={len(matches)}"
        )
    return matches[0]


def _require_name(inputs: dict[str, Any]) -> str:
    value = inputs.get("source_name")
    if not isinstance(value, str) or not value.strip():
        raise ValueError("OBS source_name must be a non-empty string")
    return value


def _require_string(inputs: dict[str, Any], key: str) -> str:
    value = inputs.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"OBS {key} must be a non-empty string")
    return value


def _require_nonnegative_integer(inputs: dict[str, Any], key: str) -> int:
    value = inputs.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"OBS {key} must be a non-negative integer")
    return value


def _require_settings(inputs: dict[str, Any], key: str = "settings") -> dict[str, Any]:
    value = inputs.get(key)
    if not isinstance(value, dict) or not value:
        raise ValueError(f"OBS {key} must be a non-empty object")
    if any(not isinstance(name, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]*", name) for name in value):
        raise ValueError(f"OBS {key} contains an invalid setting name")
    return value


def _render_color(inputs: dict[str, Any]) -> dict[str, Any]:
    source_name = _require_name(inputs)
    value = inputs.get("html_color")
    if not isinstance(value, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}([0-9a-fA-F]{2})?", value):
        raise ValueError("OBS HTML color must use #RRGGBB or #RRGGBBAA")
    red = int(value[1:3], 16)
    green = int(value[3:5], 16)
    blue = int(value[5:7], 16)
    alpha = int(value[7:9], 16) if len(value) == 9 else 255
    packed = red | (green << 8) | (blue << 16) | (alpha << 24)
    return {
        "inputName": source_name,
        "inputSettings": {"color": packed},
        "overlay": True,
    }


def _render_image(inputs: dict[str, Any]) -> dict[str, Any]:
    source_name = _require_name(inputs)
    value = inputs.get("asset_path")
    if not isinstance(value, str) or not value:
        raise ValueError("OBS image asset_path must be a non-empty string")
    if not Path(value).is_absolute():
        raise ValueError("OBS image asset_path must be absolute")
    return {
        "inputName": source_name,
        "inputSettings": {"file": value},
        "overlay": True,
    }


def _render_volume(inputs: dict[str, Any]) -> dict[str, Any]:
    source_name = _require_name(inputs)
    provided = [key for key in ("multiplier", "db", "percent") if key in inputs]
    if len(provided) != 1:
        raise ValueError("OBS volume requires exactly one of multiplier, db, or percent")
    key = provided[0]
    value = float(inputs[key])
    if not math.isfinite(value):
        raise ValueError("OBS volume must be finite")
    if key == "db":
        if not -100.0 <= value <= 26.0:
            raise ValueError("OBS volume dB is outside [-100,26]")
        payload = {"inputVolumeDb": value}
    else:
        multiplier = value / 100.0 if key == "percent" else value
        if not 0.0 <= multiplier <= 20.0:
            raise ValueError("OBS volume multiplier is outside [0,20]")
        payload = {"inputVolumeMul": multiplier}
    return {"inputName": source_name, **payload}


def _render_sync_offset(inputs: dict[str, Any]) -> dict[str, Any]:
    source_name = _require_name(inputs)
    value = inputs.get("milliseconds")
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("OBS sync offset must be an integer number of milliseconds")
    if not -950 <= value <= 20000:
        raise ValueError("OBS sync offset is outside [-950,20000]")
    return {"inputName": source_name, "inputAudioSyncOffset": value}


MONITOR_TYPES = {
    "Monitor Off": "OBS_MONITORING_TYPE_NONE",
    "Monitoring Disabled": "OBS_MONITORING_TYPE_NONE",
    "Monitor Only": "OBS_MONITORING_TYPE_MONITOR_ONLY",
    "Monitoring Enabled": "OBS_MONITORING_TYPE_MONITOR_AND_OUTPUT",
    "Monitor and Output": "OBS_MONITORING_TYPE_MONITOR_AND_OUTPUT",
}


def _render_monitor_type(inputs: dict[str, Any]) -> dict[str, Any]:
    source_name = _require_name(inputs)
    option = inputs.get("option")
    if option not in MONITOR_TYPES:
        raise ValueError(f"unknown OBS monitoring option: {option!r}")
    return {"inputName": source_name, "monitorType": MONITOR_TYPES[option]}


def _render_scene_remove(inputs: dict[str, Any]) -> dict[str, Any]:
    return {"sceneName": _require_string(inputs, "scene_name")}


def _render_scene_rename(inputs: dict[str, Any]) -> dict[str, Any]:
    return {
        "sceneName": _require_string(inputs, "scene_name"),
        "newSceneName": _require_string(inputs, "new_scene_name"),
    }


BLEND_MODES = {
    "normal": "OBS_BLEND_NORMAL",
    "additive": "OBS_BLEND_ADDITIVE",
    "subtract": "OBS_BLEND_SUBTRACT",
    "screen": "OBS_BLEND_SCREEN",
    "multiply": "OBS_BLEND_MULTIPLY",
    "lighten": "OBS_BLEND_LIGHTEN",
    "darken": "OBS_BLEND_DARKEN",
}


def _scene_item_identity(inputs: dict[str, Any]) -> dict[str, Any]:
    return {
        "sceneName": _require_string(inputs, "scene_name"),
        "sceneItemId": _require_nonnegative_integer(inputs, "scene_item_id"),
    }


def _render_scene_item_blend_mode(inputs: dict[str, Any]) -> dict[str, Any]:
    mode = inputs.get("blend_mode")
    if mode not in BLEND_MODES:
        raise ValueError(f"unknown OBS scene-item blend mode: {mode!r}")
    return {**_scene_item_identity(inputs), "sceneItemBlendMode": BLEND_MODES[mode]}


def _render_scene_item_index(inputs: dict[str, Any]) -> dict[str, Any]:
    return {**_scene_item_identity(inputs), "sceneItemIndex": _require_nonnegative_integer(inputs, "scene_item_index")}


def _render_scene_item_position(inputs: dict[str, Any]) -> dict[str, Any]:
    coordinates = {}
    for input_key, request_key in (("position_x", "positionX"), ("position_y", "positionY")):
        value = inputs.get(input_key)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
            raise ValueError(f"OBS {input_key} must be finite")
        coordinates[request_key] = float(value)
    return {**_scene_item_identity(inputs), "sceneItemTransform": coordinates}


def _render_input_rename(inputs: dict[str, Any]) -> dict[str, Any]:
    return {"inputName": _require_name(inputs), "newInputName": _require_string(inputs, "new_source_name")}


def _render_input_settings_typed(inputs: dict[str, Any]) -> dict[str, Any]:
    settings = _require_settings(inputs)
    if not set(settings) <= {"color", "color1", "color2", "font", "text"}:
        raise ValueError("OBS typed text-source settings contain unsupported keys")
    return {"inputName": _require_name(inputs), "inputSettings": settings, "overlay": True}


def _filter_identity(inputs: dict[str, Any]) -> dict[str, Any]:
    return {
        "sourceName": _require_string(inputs, "source_name"),
        "filterName": _require_string(inputs, "filter_name"),
    }


def _render_filter_remove(inputs: dict[str, Any]) -> dict[str, Any]:
    return _filter_identity(inputs)


def _render_filter_index(inputs: dict[str, Any]) -> dict[str, Any]:
    return {**_filter_identity(inputs), "filterIndex": _require_nonnegative_integer(inputs, "filter_index")}


def _render_filter_settings(inputs: dict[str, Any]) -> dict[str, Any]:
    return {**_filter_identity(inputs), "filterSettings": _require_settings(inputs), "overlay": True}


def _render_filter_enabled(inputs: dict[str, Any]) -> dict[str, Any]:
    enabled = inputs.get("enabled")
    if not isinstance(enabled, bool):
        raise ValueError("OBS filter enabled state must be boolean")
    return {**_filter_identity(inputs), "filterEnabled": enabled}


RENDERERS: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
    "input_settings_color": _render_color,
    "input_settings_image": _render_image,
    "input_volume": _render_volume,
    "input_audio_sync_offset": _render_sync_offset,
    "input_audio_monitor_type": _render_monitor_type,
    "scene_remove": _render_scene_remove,
    "scene_rename": _render_scene_rename,
    "scene_item_blend_mode": _render_scene_item_blend_mode,
    "scene_item_index": _render_scene_item_index,
    "scene_item_position": _render_scene_item_position,
    "input_rename": _render_input_rename,
    "input_settings_typed": _render_input_settings_typed,
    "source_filter_remove": _render_filter_remove,
    "source_filter_index": _render_filter_index,
    "source_filter_settings": _render_filter_settings,
    "source_filter_enabled": _render_filter_enabled,
}


def _validate_request_data(renderer_name: str, data: dict[str, Any]) -> None:
    if renderer_name.startswith("input_") and (
        not isinstance(data.get("inputName"), str) or not data["inputName"].strip()
    ):
        raise ValueError("OBS request inputName must be a non-empty string")
    if renderer_name in {"input_settings_color", "input_settings_image", "input_settings_typed"}:
        settings = data.get("inputSettings")
        if not isinstance(settings, dict) or not settings:
            raise ValueError("OBS input-settings request requires a non-empty object")
        if renderer_name == "input_settings_color":
            value = settings.get("color")
            if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 0xFFFFFFFF:
                raise ValueError("OBS color request requires an unsigned 32-bit integer")
        elif renderer_name == "input_settings_image":
            value = settings.get("file")
            if not isinstance(value, str) or not Path(value).is_absolute():
                raise ValueError("OBS image request requires an absolute file path")
        elif not set(settings) <= {"color", "color1", "color2", "font", "text"}:
            raise ValueError("OBS typed input settings contain unsupported keys")
        elif renderer_name == "input_settings_typed":
            for key in set(settings) & {"color", "color1", "color2"}:
                value = settings[key]
                if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 0xFFFFFFFF:
                    raise ValueError(f"OBS {key} requires an unsigned 32-bit integer")
            if "font" in settings:
                font = settings["font"]
                if not isinstance(font, dict) or set(font) != {"face", "style", "size", "flags"}:
                    raise ValueError("OBS font requires face/style/size/flags")
                if not isinstance(font["face"], str) or not font["face"].strip() or not isinstance(font["style"], str):
                    raise ValueError("OBS font face/style must be strings")
                if isinstance(font["size"], bool) or not isinstance(font["size"], int) or font["size"] <= 0:
                    raise ValueError("OBS font size must be a positive integer")
                if isinstance(font["flags"], bool) or not isinstance(font["flags"], int) or font["flags"] < 0:
                    raise ValueError("OBS font flags must be a non-negative integer")
    elif renderer_name == "input_volume":
        provided = [key for key in ("inputVolumeMul", "inputVolumeDb") if key in data]
        if len(provided) != 1:
            raise ValueError("OBS volume request requires exactly one volume field")
        value = data[provided[0]]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
            raise ValueError("OBS volume request requires a finite number")
        lower, upper = (0.0, 20.0) if provided[0] == "inputVolumeMul" else (-100.0, 26.0)
        if not lower <= float(value) <= upper:
            raise ValueError("OBS volume request is outside the official range")
    elif renderer_name == "input_audio_sync_offset":
        value = data.get("inputAudioSyncOffset")
        if isinstance(value, bool) or not isinstance(value, int) or not -950 <= value <= 20000:
            raise ValueError("OBS sync-offset request is outside the official range")
    elif renderer_name == "input_audio_monitor_type":
        if data.get("monitorType") not in set(MONITOR_TYPES.values()):
            raise ValueError("OBS monitoring request uses an unknown official enum")
    elif renderer_name == "scene_remove":
        _validate_nonempty_request_string(data, "sceneName")
    elif renderer_name == "scene_rename":
        _validate_nonempty_request_string(data, "sceneName")
        _validate_nonempty_request_string(data, "newSceneName")
    elif renderer_name in {"scene_item_blend_mode", "scene_item_index", "scene_item_position"}:
        _validate_nonempty_request_string(data, "sceneName")
        _validate_nonnegative_request_integer(data, "sceneItemId")
        if renderer_name == "scene_item_blend_mode" and data.get("sceneItemBlendMode") not in set(BLEND_MODES.values()):
            raise ValueError("OBS scene-item blend mode is invalid")
        if renderer_name == "scene_item_index":
            _validate_nonnegative_request_integer(data, "sceneItemIndex")
        if renderer_name == "scene_item_position":
            transform = data.get("sceneItemTransform")
            if not isinstance(transform, dict) or set(transform) != {"positionX", "positionY"} or not all(
                isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))
                for value in transform.values()
            ):
                raise ValueError("OBS scene-item transform requires finite positionX/positionY")
    elif renderer_name == "input_rename":
        _validate_nonempty_request_string(data, "newInputName")
    elif renderer_name in {
        "source_filter_remove", "source_filter_index", "source_filter_settings",
        "source_filter_enabled",
    }:
        _validate_nonempty_request_string(data, "sourceName")
        _validate_nonempty_request_string(data, "filterName")
        if renderer_name == "source_filter_index":
            _validate_nonnegative_request_integer(data, "filterIndex")
        if renderer_name == "source_filter_settings":
            settings = data.get("filterSettings")
            if not isinstance(settings, dict) or not settings:
                raise ValueError("OBS filter settings must be a non-empty object")
        if renderer_name == "source_filter_enabled" and not isinstance(data.get("filterEnabled"), bool):
            raise ValueError("OBS filterEnabled must be boolean")
    else:
        raise ValueError(f"unknown OBS request validator: {renderer_name}")


def _validate_nonempty_request_string(data: dict[str, Any], key: str) -> None:
    if not isinstance(data.get(key), str) or not data[key].strip():
        raise ValueError(f"OBS request {key} must be a non-empty string")


def _validate_nonnegative_request_integer(data: dict[str, Any], key: str) -> None:
    value = data.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"OBS request {key} must be a non-negative integer")


def render_capability_request(
    capability: dict[str, Any], semantic_inputs: dict[str, Any]
) -> dict[str, Any]:
    forbidden = _forbidden_paths(semantic_inputs)
    if forbidden:
        raise ValueError(f"forbidden OBS Target input fields: {forbidden}")
    renderer_name = capability["renderer"]
    if renderer_name not in RENDERERS:
        raise ValueError(f"unknown OBS capability renderer: {renderer_name}")
    request_data = RENDERERS[renderer_name](semantic_inputs)
    request = {
        "schema_version": "obs_adapter_request_v1",
        "capability_id": capability["capability_id"],
        "request_type": capability["protocol_request"],
        "request_data": request_data,
    }
    forbidden = _forbidden_paths(request)
    if forbidden:
        raise ValueError(f"forbidden rendered OBS request fields: {forbidden}")
    return request


def validate_adapter_request(
    request: dict[str, Any], registry: dict[str, Any]
) -> dict[str, Any]:
    forbidden = _forbidden_paths(request)
    if forbidden:
        raise ValueError(f"forbidden OBS adapter request fields: {forbidden}")
    capability_id = request.get("capability_id")
    matches = [
        record for record in registry["records"] if record["capability_id"] == capability_id
    ]
    if len(matches) != 1:
        raise ValueError(f"unknown/ambiguous OBS capability_id: {capability_id!r}")
    capability = matches[0]
    if request.get("request_type") != capability["protocol_request"]:
        raise ValueError("OBS request_type does not match capability registry")
    if not isinstance(request.get("request_data"), dict):
        raise ValueError("OBS request_data must be an object")
    _validate_request_data(capability["renderer"], request["request_data"])
    return request
