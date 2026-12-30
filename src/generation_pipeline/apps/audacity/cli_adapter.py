from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping


class AudacityRequestError(ValueError):
    pass


def load_registry(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict) or value.get("status") != "fixed_audacity_capability_registry":
        raise AudacityRequestError("invalid Audacity capability registry")
    return value


def _entry_by_capability(registry: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    entries = registry.get("entries")
    if not isinstance(entries, list):
        raise AudacityRequestError("registry entries must be a list")
    result = {}
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("capability"), str):
            raise AudacityRequestError("invalid registry entry")
        result[entry["capability"]] = entry
    return result


def compile_request(
    registry: Mapping[str, Any], request: Mapping[str, Any]
) -> dict[str, Any]:
    if set(request) != {"capability", "arguments"}:
        raise AudacityRequestError("request must contain only capability and arguments")
    capability = request.get("capability")
    arguments = request.get("arguments")
    if not isinstance(capability, str) or not isinstance(arguments, Mapping):
        raise AudacityRequestError("invalid capability or arguments")
    entry = _entry_by_capability(registry).get(capability)
    if entry is None:
        raise AudacityRequestError(f"unsupported capability: {capability}")
    schema = entry.get("argument_schema")
    if not isinstance(schema, Mapping) or set(arguments) != set(schema):
        raise AudacityRequestError("arguments do not match the fixed schema")
    rendered = []
    for name in sorted(schema):
        specification = schema[name]
        value = arguments[name]
        expected_type = specification.get("type")
        if expected_type == "integer" and (
            not isinstance(value, int) or isinstance(value, bool)
        ):
            raise AudacityRequestError(f"{name} must be an integer")
        allowed = specification.get("allowed_values")
        if allowed is not None and value not in allowed:
            raise AudacityRequestError(f"{name} is outside the allowlist")
        rendered.append(f"{name}={value}")
    official_command = entry.get("official_command")
    if not isinstance(official_command, str) or not official_command:
        raise AudacityRequestError("registry entry has no official command")
    compiled = {
        "capability": capability,
        "surface": entry["surface"],
        "official_command": official_command,
        "command": official_command + ":" + " ".join(rendered),
        "preconditions": entry.get("preconditions", {}),
        "semantic_delta": entry["semantic_delta"],
        "semantic_relation": entry["semantic_relation"],
        "observer_contract": entry["observer_contract"],
        "source_identity": entry["source_identity"],
    }
    if entry["surface"] == "official_typed_preference_toggle":
        key = entry.get("preference_key")
        if not isinstance(key, str) or not key.startswith("/") or any(
            character in key for character in ('"', "\n")
        ):
            raise AudacityRequestError("invalid source-bound preference key")
        compiled["command"] = None
        compiled["preference_toggle"] = {
            "preference_key": key,
            "profile_snapshot_key": entry["observer_contract"]["profile_snapshot_key"],
        }
    return compiled
