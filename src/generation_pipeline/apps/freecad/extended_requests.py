from __future__ import annotations

from copy import deepcopy
import json
from typing import Any, Mapping

from generation_pipeline.app_connectors import ConnectorError
from generation_pipeline.apps.freecad.command_inputs import forbidden_key_paths, sha256_value
from generation_pipeline.apps.freecad.extended_connector import FREECAD_INTERFACE_BACKEND, FreeCADExtendedConnector


def _typed(argument: Mapping[str, Any]) -> Any:
    value = argument.get("value")
    kind = argument.get("value_type")
    if kind == "integer":
        return int(value)
    if kind == "number":
        return float(value)
    if kind == "boolean":
        return str(value).lower() == "true"
    if kind == "json":
        return json.loads(str(value))
    return value


def _resolve(value: Any, bindings: Mapping[str, Any]) -> Any:
    if not isinstance(value, str):
        return value
    binding = bindings.get(value)
    if not isinstance(binding, Mapping) or binding.get("available") is not True:
        return value
    bound = binding.get("value")
    if isinstance(bound, Mapping) and isinstance(bound.get("name"), str):
        return bound["name"]
    return deepcopy(bound)


def build_interface_request(command_record: Mapping[str, Any]) -> dict[str, Any]:
    request_input = command_record["request_input"]
    capability = str(request_input["capability"])
    catalog = FreeCADExtendedConnector.capability_catalog
    if capability not in catalog:
        raise ConnectorError(f"Interface capability is not allowlisted: {capability}")
    record = catalog[capability]
    bound_records = list(request_input["bound_arguments"])
    by_name = {str(item["name"]): item for item in bound_records}
    by_origin: dict[str, list[Mapping[str, Any]]] = {}
    for item in bound_records:
        by_origin.setdefault(str(item["source_argument_name"]), []).append(item)
    bindings = request_input["pre_source_reference_bindings"]
    arguments = {}
    for target_name in record["arguments"]:
        source = record["argument_sources"][target_name]
        if source.startswith("$source_argument:"):
            origin = source.split(":", 1)[1]
            matches = by_origin.get(origin, [])
            if len(matches) != 1:
                raise ConnectorError(f"Interface source argument is not unique: {origin}")
            item = matches[0]
        else:
            item = by_name.get(source)
            if item is None:
                raise ConnectorError(f"Interface command input is missing: {source}")
        arguments[target_name] = _resolve(_typed(item), bindings)
    observer_arguments = {
        observer_name: arguments[argument_name]
        for observer_name, argument_name in record.get("observer_argument_sources", {}).items()
    }
    request = {
        "schema_version": 3,
        "app": "freecad",
        "backend": FREECAD_INTERFACE_BACKEND,
        "intent_id": command_record["intent_id"],
        "capability": capability,
        "command": record["command"],
        "arguments": arguments,
        "observer": record["observer"],
        "observer_arguments": observer_arguments,
    }
    if forbidden_key_paths(request):
        raise ConnectorError("Interface request contains forbidden keys")
    request["request_sha256"] = sha256_value(request)
    return request


def validate_interface_request(request: Mapping[str, Any]) -> None:
    unsigned = dict(request)
    digest = unsigned.pop("request_sha256", None)
    if request.get("schema_version") != 3 or request.get("backend") != FREECAD_INTERFACE_BACKEND:
        raise ConnectorError("Interface request identity mismatch")
    capability = request.get("capability")
    record = FreeCADExtendedConnector.capability_catalog.get(capability)
    if record is None or request.get("command") != record["command"]:
        raise ConnectorError("Interface request capability/command mismatch")
    if set(request.get("arguments", {})) != set(record["arguments"]):
        raise ConnectorError("Interface request argument set mismatch")
    if digest != sha256_value(unsigned):
        raise ConnectorError("Interface request hash mismatch")
    if forbidden_key_paths(request):
        raise ConnectorError("Interface request contains forbidden keys")


def build_interface_probe_request(
    capability: str, *, intent_id: str, arguments: Mapping[str, Any]
) -> dict[str, Any]:
    record = FreeCADExtendedConnector.capability_catalog.get(capability)
    if record is None or set(arguments) != set(record["arguments"]):
        raise ConnectorError("Interface probe differs from family argument contract")
    request = {
        "schema_version": 3,
        "app": "freecad",
        "backend": FREECAD_INTERFACE_BACKEND,
        "intent_id": intent_id,
        "capability": capability,
        "command": record["command"],
        "arguments": dict(arguments),
        "observer": record["observer"],
        "observer_arguments": {
            observer_name: arguments[argument_name]
            for observer_name, argument_name in record.get("observer_argument_sources", {}).items()
        },
    }
    request["request_sha256"] = sha256_value(request)
    validate_interface_request(request)
    return request


__all__ = [
    "build_interface_probe_request",
    "build_interface_request",
    "validate_interface_request",
]
