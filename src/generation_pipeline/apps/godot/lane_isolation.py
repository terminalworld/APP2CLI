from __future__ import annotations

from pathlib import PurePosixPath
from typing import Any, Iterable, Sequence


SOURCE_INPUT_KINDS = {
    "action_queue",
    "action_slice",
    "canonical_action_card",
    "coverage_holes",
    "coverage_gate",
    "driver_contract",
    "godot_source",
    "gui_plan",
    "gui_qualification",
    "observer_contract",
    "seed_contract",
    "selector_contract",
    "source_packet",
    "source_support_manifest",
}

SOURCE_FORBIDDEN_KEYS = {
    "approved_request",
    "certificate_result",
    "cli_capability",
    "cli_command",
    "cli_result",
    "equivalence_result",
    "generated_command",
    "heldout_answer",
    "mutation_result",
    "target_outcome",
    "verifier_payload",
}

SOURCE_FORBIDDEN_PATH_FRAGMENTS = {
    "interface_cli_runs",
    "scale_mutation_certificates",
    "validation_request_shadow",
    "qualification_mutation_generation",
    "gui_execution_mutation_runs",
    "heldout",
    "certificate",
    "verifier",
}

TARGET_FORBIDDEN_KEYS = {
    "certificate_result",
    "equivalence_result",
    "expected",
    "gui_post_state",
    "mutation_result",
    "observer_result",
    "source_assertion",
    "source_assertions",
    "verifier_payload",
}


class GodotLaneIsolationError(ValueError):
    pass


def walk_keys(value: Any) -> Iterable[str]:
    if isinstance(value, dict):
        for key, child in value.items():
            yield str(key)
            yield from walk_keys(child)
    elif isinstance(value, list):
        for child in value:
            yield from walk_keys(child)


def walk_strings(value: Any) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for child in value.values():
            yield from walk_strings(child)
    elif isinstance(value, list):
        for child in value:
            yield from walk_strings(child)


def _normalized(path: str) -> str:
    return PurePosixPath(path.replace("\\", "/")).as_posix()


def _under(path: str, roots: Sequence[str]) -> bool:
    normalized = _normalized(path)
    for root in roots:
        clean_root = _normalized(root).rstrip("/")
        if normalized == clean_root or normalized.startswith(f"{clean_root}/"):
            return True
    return False


def validate_source_input_manifest(
    manifest: dict[str, Any],
    *,
    allowed_roots: Sequence[str],
    expected_revision: str,
) -> dict[str, Any]:
    required = {
        "schema_version",
        "source_revision",
        "target_lane_opened",
        "forbidden_input_count",
        "inputs",
    }
    if set(manifest) != required:
        raise GodotLaneIsolationError("source input manifest top-level contract is not exact")
    if manifest["schema_version"] != "godot_source_input_manifest_v1":
        raise GodotLaneIsolationError("unknown source input manifest schema")
    if manifest["source_revision"] != expected_revision:
        raise GodotLaneIsolationError("source revision mismatch")
    if manifest["target_lane_opened"] is not False:
        raise GodotLaneIsolationError("Target Lane is open in a source-only manifest")
    if manifest["forbidden_input_count"] != 0:
        raise GodotLaneIsolationError("manifest declares forbidden inputs")
    if not isinstance(manifest["inputs"], list) or not manifest["inputs"]:
        raise GodotLaneIsolationError("source input manifest is empty")

    identities = set()
    for record in manifest["inputs"]:
        if set(record) != {"input_id", "kind", "path"}:
            raise GodotLaneIsolationError("source input record contract is not exact")
        if record["kind"] not in SOURCE_INPUT_KINDS:
            raise GodotLaneIsolationError(f"unknown source input kind: {record['kind']}")
        if not all(isinstance(record[key], str) and record[key] for key in record):
            raise GodotLaneIsolationError("source input values must be non-empty strings")
        if record["input_id"] in identities:
            raise GodotLaneIsolationError("source input IDs are not unique")
        identities.add(record["input_id"])
        path = _normalized(record["path"])
        if not _under(path, allowed_roots):
            raise GodotLaneIsolationError(f"source input path is outside allowlist: {path}")
        if any(fragment in path.lower() for fragment in SOURCE_FORBIDDEN_PATH_FRAGMENTS):
            raise GodotLaneIsolationError(f"source input path enters a forbidden lane: {path}")

    forbidden_keys = SOURCE_FORBIDDEN_KEYS & set(walk_keys(manifest))
    if forbidden_keys:
        raise GodotLaneIsolationError(
            f"source input manifest contains Target keys: {sorted(forbidden_keys)}"
        )
    return manifest


def validate_source_packet_payload(payload: dict[str, Any]) -> dict[str, Any]:
    forbidden_keys = SOURCE_FORBIDDEN_KEYS & set(walk_keys(payload))
    if forbidden_keys:
        raise GodotLaneIsolationError(
            f"source packet contains Target keys: {sorted(forbidden_keys)}"
        )
    forbidden_strings = sorted(
        {
            value
            for value in walk_strings(payload)
            if ("/" in value or "\\" in value)
            and any(
                fragment in value.lower().replace("\\", "/")
                for fragment in SOURCE_FORBIDDEN_PATH_FRAGMENTS
            )
        }
    )
    if forbidden_strings:
        raise GodotLaneIsolationError("source packet embeds a forbidden-lane path")
    if payload.get("target_lane_opened") is not False:
        raise GodotLaneIsolationError("source packet does not close Target Lane")
    if payload.get("forbidden_input_count") != 0:
        raise GodotLaneIsolationError("source packet declares forbidden inputs")
    return payload


def validate_target_compiler_payload(payload: dict[str, Any]) -> dict[str, Any]:
    forbidden = TARGET_FORBIDDEN_KEYS & set(walk_keys(payload))
    if forbidden:
        raise GodotLaneIsolationError(
            f"Target compiler payload contains GUI/verifier keys: {sorted(forbidden)}"
        )
    return payload
