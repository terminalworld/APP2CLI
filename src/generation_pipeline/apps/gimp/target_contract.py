from __future__ import annotations

import hashlib
import json
from typing import Any

from generation_pipeline.apps.gimp.transform_semantics import TRANSFORM_REGISTRY


FORBIDDEN_KEYS = {
    "action_id", "coverage", "coverage_holes", "display_label", "expected",
    "gui_plan", "gui_post_state", "observer", "selector", "source_assertions",
    "verifier", "cli_result", "mutation", "certificate",
}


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


def _id(body: dict[str, Any]) -> str:
    return "gimp.request." + hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:16]


def validate_gimp_target_request(request: dict[str, Any]) -> dict[str, Any]:
    keys = {"schema_version", "request_id", "capability", "arguments", "input_xcf", "output_xcf", "source_identity"}
    if set(request) != keys or request["schema_version"] != "gimp_target_request_v1":
        raise ValueError("invalid GIMP Target request schema")
    if request["capability"] != "image.transform.orthogonal":
        raise ValueError("unsupported GIMP capability")
    if set(request["arguments"]) != {"transform_enum"} or request["arguments"]["transform_enum"] not in TRANSFORM_REGISTRY:
        raise ValueError("unsupported typed GIMP transform enum")
    if not all(isinstance(request[key], str) and request[key] for key in ("input_xcf", "output_xcf")):
        raise ValueError("GIMP Target paths must be non-empty strings")
    identity_keys = {"gimp_commit", "gegl_commit", "babl_commit"}
    if set(request["source_identity"]) != identity_keys:
        raise ValueError("GIMP Target identity is incomplete")
    forbidden = forbidden_target_paths(request)
    if forbidden:
        raise ValueError(f"forbidden GIMP Target fields: {forbidden}")
    body = {key: value for key, value in request.items() if key != "request_id"}
    if request["request_id"] != _id(body):
        raise ValueError("GIMP request ID does not match body")
    return request


def compile_gimp_transform_request(
    *, transform_enum: str, input_xcf: str, output_xcf: str, source_identity: dict[str, str]
) -> dict[str, Any]:
    body = {
        "schema_version": "gimp_target_request_v1",
        "capability": "image.transform.orthogonal",
        "arguments": {"transform_enum": transform_enum},
        "input_xcf": input_xcf,
        "output_xcf": output_xcf,
        "source_identity": source_identity,
    }
    return validate_gimp_target_request({**body, "request_id": _id(body)})
