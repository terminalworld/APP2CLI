from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any


FORBIDDEN_KEYS = {
    "action_id",
    "coverage",
    "coverage_holes",
    "display_label",
    "expected",
    "expected_profile",
    "gui_plan",
    "gui_post_state",
    "observer",
    "selector",
    "source_assertions",
    "verifier",
    "cli_result",
}


def _stable_id(value: dict[str, Any]) -> str:
    digest = hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()[:16]
    return f"shotcut.request.{digest}"


def forbidden_target_paths(value: Any, prefix: str = "$") -> list[str]:
    result = []
    if isinstance(value, dict):
        for key, child in value.items():
            path = f"{prefix}.{key}"
            if key in FORBIDDEN_KEYS:
                result.append(path)
            result.extend(forbidden_target_paths(child, path))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            result.extend(forbidden_target_paths(child, f"{prefix}[{index}]"))
    return result


def validate_shotcut_target_request(request: dict[str, Any]) -> dict[str, Any]:
    expected_keys = {"schema_version", "request_id", "capability", "arguments", "output_path", "source_identity"}
    if set(request) != expected_keys:
        raise ValueError(f"Target request keys must be exactly {sorted(expected_keys)}")
    if request["schema_version"] != "shotcut_target_request_v1":
        raise ValueError("unsupported Shotcut Target request schema")
    if request["capability"] != "project.set_video_profile":
        raise ValueError("unsupported Shotcut capability")
    if set(request["arguments"]) != {"profile_name"}:
        raise ValueError("profile request requires exactly profile_name")
    profile_name = request["arguments"]["profile_name"]
    if not isinstance(profile_name, str) or not profile_name or Path(profile_name).name != profile_name:
        raise ValueError("profile_name must be one safe leaf name")
    if not isinstance(request["output_path"], str) or not request["output_path"]:
        raise ValueError("output_path must be non-empty")
    if set(request["source_identity"]) != {"shotcut_commit", "mlt_commit"}:
        raise ValueError("source_identity must contain fixed Shotcut and MLT commits")
    forbidden = forbidden_target_paths(request)
    if forbidden:
        raise ValueError(f"forbidden Target fields: {forbidden}")
    body = {key: value for key, value in request.items() if key != "request_id"}
    if request["request_id"] != _stable_id(body):
        raise ValueError("request_id does not match canonical request body")
    return request


def compile_shotcut_profile_request(
    *,
    profile_name: str,
    output_path: str,
    source_identity: dict[str, str],
) -> dict[str, Any]:
    body = {
        "schema_version": "shotcut_target_request_v1",
        "capability": "project.set_video_profile",
        "arguments": {"profile_name": profile_name},
        "output_path": output_path,
        "source_identity": source_identity,
    }
    request = {**body, "request_id": _stable_id(body)}
    return validate_shotcut_target_request(request)
