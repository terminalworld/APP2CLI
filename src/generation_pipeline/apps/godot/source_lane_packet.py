from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable

from generation_pipeline.apps.godot.lane_isolation import (
    validate_source_input_manifest,
    validate_source_packet_payload,
)
from generation_pipeline.apps.godot.source_model import SourceFunction, extract_functions


class GodotSourcePacketError(ValueError):
    pass


def _resolve_segment(
    segment: dict[str, Any],
    *,
    functions: Iterable[SourceFunction],
    source_texts: dict[str, str],
) -> dict[str, Any]:
    path = str(segment["path"])
    if path not in source_texts:
        raise GodotSourcePacketError(f"source file missing for slice: {path}")
    if segment["kind"] == "function":
        anchor = int(segment["anchor"])
        candidates = [
            function
            for function in functions
            if function.path == path and function.start_line <= anchor <= function.end_line
        ]
        if not candidates:
            raise GodotSourcePacketError(f"slice function anchor is unresolved: {segment}")
        function = min(candidates, key=lambda item: item.end_line - item.start_line)
        start, end, symbol = function.start_line, function.end_line, function.symbol
    else:
        start, end, symbol = int(segment["start"]), int(segment["end"]), None
    lines = source_texts[path].splitlines()
    if start < 1 or end < start or end > len(lines):
        raise GodotSourcePacketError(f"slice segment range is invalid: {segment}")
    return {
        **segment,
        "resolved_start": start,
        "resolved_end": end,
        "function": symbol,
        "source": "\n".join(lines[start - 1 : end]),
    }


def build_source_lane_packet(
    *,
    action_id: str,
    canonical_action: dict[str, Any],
    action_slice: dict[str, Any],
    coverage_holes: dict[str, Any],
    base_plan: dict[str, Any],
    source_root: str | Path,
    input_manifest: dict[str, Any],
    allowed_roots: list[str],
    source_revision: str,
    existing_attempt_index: int = 1,
    max_attempts: int = 3,
) -> dict[str, Any]:
    if canonical_action.get("canonical_action_id") is None:
        raise GodotSourcePacketError("canonical action ID is missing")
    if action_slice.get("action_id") != action_id:
        raise GodotSourcePacketError("action slice identity mismatch")
    if coverage_holes.get("action_id") != action_id:
        raise GodotSourcePacketError("coverage-hole identity mismatch")
    if base_plan.get("action_id") != action_id:
        raise GodotSourcePacketError("base GUI plan identity mismatch")
    if max_attempts != 3 or not 1 <= existing_attempt_index < max_attempts:
        raise GodotSourcePacketError("repair packet must precede attempt 2 or 3 of 3")
    validate_source_input_manifest(
        input_manifest,
        allowed_roots=allowed_roots,
        expected_revision=source_revision,
    )

    functions, texts = extract_functions(source_root)
    contexts = [
        _resolve_segment(segment, functions=functions, source_texts=texts)
        for segment in action_slice["segments"]
    ]
    packet = {
        "schema_version": "godot_source_lane_packet_v1",
        "source_revision": source_revision,
        "action_id": action_id,
        "canonical_action_id": canonical_action["canonical_action_id"],
        "target_lane_opened": False,
        "forbidden_input_count": 0,
        "attempt_policy": {
            "existing_attempt_index": existing_attempt_index,
            "max_generation_attempts": max_attempts,
            "remaining_revision_attempts": max_attempts - existing_attempt_index,
            "default_measurement_mode": "latest_standalone_revision",
        },
        "canonical_action": canonical_action,
        "action_slice": action_slice,
        "source_contexts": contexts,
        "coverage_holes": coverage_holes,
        "base_plan": base_plan,
        "input_manifest": input_manifest,
    }
    validate_source_packet_payload(packet)
    return packet
