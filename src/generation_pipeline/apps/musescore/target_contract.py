from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from generation_pipeline.apps.musescore.capability_registry import (
    CAPABILITY_REGISTRY,
    CLIPBOARD_ACTION_REGISTRY,
    GLOBAL_ACTION_REGISTRY,
    RANGE_CLIPBOARD_ACTION_REGISTRY,
    SELECT_ALL_ACTION_REGISTRY,
    SELECTED_TEXT_ACTION_REGISTRY,
    TEXT_ACTION_KIND_REGISTRY,
)
from generation_pipeline.apps.musescore.duration_semantics import duration_semantics_from_source_packet


FORBIDDEN_TARGET_KEYS = {
    "action_id", "assertion", "assertions", "coverage", "coverage_holes", "expected",
    "gui_plan", "gui_post_state", "mutation", "observer", "source_assertions", "trigger",
    "verifier", "certificate", "command", "command_string",
}


def forbidden_target_paths(value: Any, path: str = "$") -> list[str]:
    result = []
    if isinstance(value, dict):
        for key, item in value.items():
            child = f"{path}.{key}"
            if str(key).lower() in FORBIDDEN_TARGET_KEYS:
                result.append(child)
            result.extend(forbidden_target_paths(item, child))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            result.extend(forbidden_target_paths(item, f"{path}[{index}]"))
    return result


def validate_musescore_target_request(request: dict[str, Any]) -> dict[str, Any]:
    forbidden = forbidden_target_paths(request)
    if forbidden:
        raise ValueError(f"forbidden Target request fields: {forbidden}")
    if request.get("capability") not in CAPABILITY_REGISTRY:
        raise ValueError("unregistered MuseScore capability")
    if request["capability"] in {"score.add_header_text", "score.add_selected_text"}:
        if request["capability"] == "score.add_header_text" and request.get("locator") != {"scope": "score_header"}:
            raise ValueError("header text locator must identify score_header scope")
        if request["capability"] == "score.add_selected_text" and set(request.get("locator", {})) != {"track", "event_index", "element_kind"}:
            raise ValueError("selected text locator requires track_event_index")
        arguments = request.get("arguments", {})
        if set(arguments) != {"action_code", "text"}:
            raise ValueError("text request requires action_code and text")
        if arguments["action_code"] not in CAPABILITY_REGISTRY[request["capability"]]["allowed_action_codes"]:
            raise ValueError("text action code is outside the official allowlist")
        if not isinstance(arguments["text"], str) or not arguments["text"] or len(arguments["text"]) > 256:
            raise ValueError("text must be a non-empty bounded string")
    elif request["capability"] in {
        "score.execute_global_action",
        "score.execute_select_all_action",
    }:
        if request.get("locator") != {"scope": "entire_score"}:
            raise ValueError("score-wide action locator must identify entire_score scope")
        arguments = request.get("arguments", {})
        if set(arguments) != {"action_code"}:
            raise ValueError("score-wide action request requires only action_code")
        if arguments["action_code"] not in CAPABILITY_REGISTRY[request["capability"]]["allowed_action_codes"]:
            raise ValueError("score-wide action code is outside the official allowlist")
    elif request["capability"] == "score.execute_clipboard_action":
        locator = request.get("locator", {})
        if set(locator) != {"source", "destination"}:
            raise ValueError("clipboard action requires source and destination locators")
        for name in ("source", "destination"):
            item = locator[name]
            if set(item) != {"track", "event_index", "element_kind"}:
                raise ValueError("clipboard locators require track_event_index")
            if not isinstance(item["track"], int) or item["track"] < 0:
                raise ValueError("clipboard locator track must be non-negative")
            if not isinstance(item["event_index"], int) or item["event_index"] < 0:
                raise ValueError("clipboard event_index must be non-negative")
            if item["element_kind"] != "chord_or_rest":
                raise ValueError("unsupported clipboard locator element kind")
        arguments = request.get("arguments", {})
        if set(arguments) != {"action_code"} or arguments["action_code"] not in CLIPBOARD_ACTION_REGISTRY:
            raise ValueError("clipboard action code is outside the official allowlist")
    elif request["capability"] == "score.execute_range_clipboard_action":
        locator = request.get("locator", {})
        if set(locator) != {"source"}:
            raise ValueError("range clipboard action requires one source locator")
        source = locator["source"]
        if set(source) != {"track", "event_index", "element_kind"}:
            raise ValueError("range clipboard source requires track_event_index")
        if not isinstance(source["track"], int) or source["track"] < 0:
            raise ValueError("range clipboard source track must be non-negative")
        if not isinstance(source["event_index"], int) or source["event_index"] < 0:
            raise ValueError("range clipboard source event_index must be non-negative")
        if source["element_kind"] != "chord_or_rest":
            raise ValueError("unsupported range clipboard element kind")
        arguments = request.get("arguments", {})
        if set(arguments) != {"action_code"} or arguments["action_code"] not in RANGE_CLIPBOARD_ACTION_REGISTRY:
            raise ValueError("range clipboard action code is outside the official allowlist")
    elif set(request.get("locator", {})) != {"track", "event_index", "element_kind"}:
        raise ValueError("locator must contain track, event_index, and element_kind")
    if request["capability"] not in {
        "score.add_header_text",
        "score.execute_global_action",
        "score.execute_select_all_action",
        "score.execute_clipboard_action",
        "score.execute_range_clipboard_action",
    }:
        locator = request["locator"]
        if not isinstance(locator["track"], int) or locator["track"] < 0:
            raise ValueError("track must be a non-negative integer")
        if not isinstance(locator["event_index"], int) or locator["event_index"] < 0:
            raise ValueError("event_index must be a non-negative integer")
        if locator["element_kind"] != "chord_or_rest":
            raise ValueError("unsupported element_kind")
    if request["capability"] == "score.set_note_duration":
        pad_enum = request.get("arguments", {}).get("pad_enum")
        if pad_enum not in CAPABILITY_REGISTRY[request["capability"]]["allowed_pad_enums"]:
            raise ValueError("pad_enum is not allowed by the capability registry")
    elif request["capability"] == "score.execute_registered_action":
        action_code = request.get("arguments", {}).get("action_code")
        if action_code not in CAPABILITY_REGISTRY[request["capability"]]["allowed_action_codes"]:
            raise ValueError("action_code is not allowed by the fixed capability registry")
    for key in ("input_path", "output_path"):
        path = Path(str(request.get(key, "")))
        if not path.is_absolute() or path.suffix.lower() not in {".mscx", ".mscz"}:
            raise ValueError(f"{key} must be an absolute MuseScore path")
    canonical = {key: value for key, value in request.items() if key != "request_id"}
    expected_id = "musescore.request." + hashlib.sha256(
        json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:16]
    if request.get("request_id") != expected_id:
        raise ValueError("request_id does not match canonical Target request")
    return request


def compile_musescore_duration_request(
    source_packet: dict[str, Any],
    *,
    input_path: str | Path,
    output_path: str | Path,
    track: int = 0,
    event_index: int = 0,
) -> dict[str, Any]:
    semantic = duration_semantics_from_source_packet(source_packet)
    body = {
        "schema_version": "musescore_sanitized_target_request_v1",
        "capability": "score.set_note_duration",
        "input_path": str(Path(input_path)),
        "output_path": str(Path(output_path)),
        "locator": {
            "track": track,
            "event_index": event_index,
            "element_kind": "chord_or_rest",
        },
        "arguments": {"pad_enum": semantic["pad_enum"]},
        "provenance": {
            "source_revision": source_packet["source_revision"],
            "request_compiler_revision": "musescore_target_request_v1",
        },
        "controls": {"source_lane_payloads": 0, "case_specific_rules": 0},
    }
    request_id = "musescore.request." + hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:16]
    return validate_musescore_target_request({"request_id": request_id, **body})


def compile_musescore_text_request(
    action_code: str,
    text: str,
    *,
    source_revision: str,
    input_path: str | Path,
    output_path: str | Path,
) -> dict[str, Any]:
    if action_code in TEXT_ACTION_KIND_REGISTRY:
        capability = "score.add_header_text"
        locator = {"scope": "score_header"}
    elif action_code in SELECTED_TEXT_ACTION_REGISTRY:
        capability = "score.add_selected_text"
        locator = {"track": 0, "event_index": 0, "element_kind": "chord_or_rest"}
    else:
        raise ValueError("text action code has no official typed capability")
    body = {
        "schema_version": "musescore_sanitized_target_request_v1",
        "capability": capability,
        "input_path": str(Path(input_path)),
        "output_path": str(Path(output_path)),
        "locator": locator,
        "arguments": {"action_code": action_code, "text": text},
        "provenance": {
            "source_revision": source_revision,
            "request_compiler_revision": "musescore_text_target_v1",
        },
        "controls": {"source_lane_payloads": 0, "case_specific_rules": 0},
    }
    request_id = "musescore.request." + hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:16]
    return validate_musescore_target_request({"request_id": request_id, **body})


def compile_musescore_registered_action_request(
    action_code: str,
    *,
    source_revision: str,
    input_path: str | Path,
    output_path: str | Path,
    track: int = 0,
    event_index: int = 0,
) -> dict[str, Any]:
    body = {
        "schema_version": "musescore_sanitized_target_request_v1",
        "capability": "score.execute_registered_action",
        "input_path": str(Path(input_path)),
        "output_path": str(Path(output_path)),
        "locator": {"track": track, "event_index": event_index, "element_kind": "chord_or_rest"},
        "arguments": {"action_code": action_code},
        "provenance": {"source_revision": source_revision, "request_compiler_revision": "musescore_registered_action_target_v1"},
        "controls": {"source_lane_payloads": 0, "case_specific_rules": 0},
    }
    request_id = "musescore.request." + hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:16]
    return validate_musescore_target_request({"request_id": request_id, **body})


def compile_musescore_measure_action_request(
    action_code: str,
    *,
    source_revision: str,
    input_path: str | Path,
    output_path: str | Path,
) -> dict[str, Any]:
    if action_code in GLOBAL_ACTION_REGISTRY:
        capability = "score.execute_global_action"
    elif action_code in SELECT_ALL_ACTION_REGISTRY:
        capability = "score.execute_select_all_action"
    else:
        raise ValueError("measure action code has no official typed capability")
    body = {
        "schema_version": "musescore_sanitized_target_request_v1",
        "capability": capability,
        "input_path": str(Path(input_path)),
        "output_path": str(Path(output_path)),
        "locator": {"scope": "entire_score"},
        "arguments": {"action_code": action_code},
        "provenance": {
            "source_revision": source_revision,
            "request_compiler_revision": "musescore_measure_action_target_v1",
        },
        "controls": {"source_lane_payloads": 0, "case_specific_rules": 0},
    }
    request_id = "musescore.request." + hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:16]
    return validate_musescore_target_request({"request_id": request_id, **body})


def compile_musescore_clipboard_action_request(
    action_code: str,
    *,
    source_revision: str,
    input_path: str | Path,
    output_path: str | Path,
    source_track: int = 0,
    source_event_index: int = 0,
    destination_track: int = 0,
    destination_event_index: int = 1,
) -> dict[str, Any]:
    body = {
        "schema_version": "musescore_sanitized_target_request_v1",
        "capability": "score.execute_clipboard_action",
        "input_path": str(Path(input_path)),
        "output_path": str(Path(output_path)),
        "locator": {
            "source": {
                "track": source_track,
                "event_index": source_event_index,
                "element_kind": "chord_or_rest",
            },
            "destination": {
                "track": destination_track,
                "event_index": destination_event_index,
                "element_kind": "chord_or_rest",
            },
        },
        "arguments": {"action_code": action_code},
        "provenance": {
            "source_revision": source_revision,
            "request_compiler_revision": "musescore_clipboard_action_target_v1",
        },
        "controls": {"source_lane_payloads": 0, "case_specific_rules": 0},
    }
    request_id = "musescore.request." + hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:16]
    return validate_musescore_target_request({"request_id": request_id, **body})


def compile_musescore_range_clipboard_action_request(
    action_code: str,
    *,
    source_revision: str,
    input_path: str | Path,
    output_path: str | Path,
    source_track: int = 0,
    source_event_index: int = 0,
) -> dict[str, Any]:
    body = {
        "schema_version": "musescore_sanitized_target_request_v1",
        "capability": "score.execute_range_clipboard_action",
        "input_path": str(Path(input_path)),
        "output_path": str(Path(output_path)),
        "locator": {
            "source": {
                "track": source_track,
                "event_index": source_event_index,
                "element_kind": "chord_or_rest",
            }
        },
        "arguments": {"action_code": action_code},
        "provenance": {
            "source_revision": source_revision,
            "request_compiler_revision": "musescore_range_clipboard_action_target_v1",
        },
        "controls": {"source_lane_payloads": 0, "case_specific_rules": 0},
    }
    request_id = "musescore.request." + hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:16]
    return validate_musescore_target_request({"request_id": request_id, **body})
