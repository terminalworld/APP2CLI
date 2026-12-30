from __future__ import annotations

from copy import deepcopy
import json
from typing import Any, Mapping

from generation_pipeline.app_connectors import ConnectorError
from generation_pipeline.apps.freecad.command_inputs import forbidden_key_paths, sha256_value
from generation_pipeline.apps.freecad.python_connector import (
    FREECAD_APP,
    FREECAD_PYTHON_BACKEND,
    FreeCADPythonAPIConnector,
)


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


def _resolve_reference(value: Any, bindings: Mapping[str, Any]) -> Any:
    if not isinstance(value, str):
        return value
    binding = bindings.get(value)
    if not isinstance(binding, Mapping) or binding.get("available") is not True:
        return value
    bound = binding.get("value")
    if isinstance(bound, Mapping) and isinstance(bound.get("name"), str):
        return bound["name"]
    return deepcopy(bound)


def build_freecad_request(command_record: Mapping[str, Any]) -> dict[str, Any]:
    if command_record.get("app") != FREECAD_APP:
        raise ConnectorError("FreeCAD router received another app")
    request_input = command_record.get("request_input")
    if not isinstance(request_input, Mapping):
        raise ConnectorError("FreeCAD command record has no request input")
    capability = request_input.get("capability")
    catalog = FreeCADPythonAPIConnector.capability_catalog
    if capability not in catalog:
        raise ConnectorError(f"unsupported FreeCAD capability: {capability}")
    catalog_record = catalog[str(capability)]
    source_arguments = {
        str(argument["name"]): _typed(argument)
        for argument in request_input.get("bound_arguments", [])
    }
    bindings = request_input.get("pre_source_reference_bindings", {})
    if not isinstance(bindings, Mapping):
        raise ConnectorError("FreeCAD pre reference bindings are invalid")
    arguments: dict[str, Any] = {}
    argument_sources = catalog_record.get("argument_sources", {})
    for target_name in catalog_record["arguments"]:
        source_name = argument_sources.get(target_name)
        if source_name not in source_arguments:
            raise ConnectorError(
                f"FreeCAD capability {capability} is missing {source_name}"
            )
        arguments[target_name] = _resolve_reference(
            source_arguments[source_name], bindings
        )
    observer_arguments = {
        observer_name: arguments[argument_name]
        for observer_name, argument_name in catalog_record.get(
            "observer_argument_sources", {}
        ).items()
    }
    request = {
        "schema_version": 2,
        "app": FREECAD_APP,
        "backend": FREECAD_PYTHON_BACKEND,
        "intent_id": command_record["intent_id"],
        "capability": capability,
        "command": catalog_record["command"],
        "arguments": arguments,
        "observer": catalog_record["observer"],
        "observer_arguments": observer_arguments,
    }
    if forbidden_key_paths(request):
        raise ConnectorError("FreeCAD request contains forbidden command-plane keys")
    request["request_sha256"] = sha256_value(request)
    return request


def build_probe_request(
    capability: str, *, intent_id: str, arguments: Mapping[str, Any]
) -> dict[str, Any]:
    catalog = FreeCADPythonAPIConnector.capability_catalog
    if capability not in catalog:
        raise ConnectorError(f"unsupported FreeCAD probe capability: {capability}")
    record = catalog[capability]
    if set(arguments) != set(record["arguments"]):
        raise ConnectorError("FreeCAD probe argument set differs from family contract")
    observer_arguments = {
        observer_name: arguments[argument_name]
        for observer_name, argument_name in record.get(
            "observer_argument_sources", {}
        ).items()
    }
    request = {
        "schema_version": 2,
        "app": FREECAD_APP,
        "backend": FREECAD_PYTHON_BACKEND,
        "intent_id": intent_id,
        "capability": capability,
        "command": record["command"],
        "arguments": dict(arguments),
        "observer": record["observer"],
        "observer_arguments": observer_arguments,
    }
    request["request_sha256"] = sha256_value(request)
    validate_freecad_request(request)
    return request


def validate_freecad_request(request: Mapping[str, Any]) -> None:
    required = {
        "schema_version",
        "app",
        "backend",
        "intent_id",
        "capability",
        "command",
        "arguments",
        "observer",
        "observer_arguments",
        "request_sha256",
    }
    if set(request) != required:
        raise ConnectorError("FreeCAD request shape mismatch")
    if request.get("schema_version") != 2 or request.get("app") != FREECAD_APP:
        raise ConnectorError("FreeCAD request app identity mismatch")
    if request.get("backend") != FREECAD_PYTHON_BACKEND:
        raise ConnectorError("FreeCAD request backend mismatch")
    capability = request.get("capability")
    catalog = FreeCADPythonAPIConnector.capability_catalog
    if capability not in catalog:
        raise ConnectorError("FreeCAD request capability is not allowlisted")
    record = catalog[str(capability)]
    if request.get("command") != record["command"]:
        raise ConnectorError("FreeCAD request command token mismatch")
    if set(request.get("arguments", {})) != set(record["arguments"]):
        raise ConnectorError("FreeCAD request argument set mismatch")
    unsigned = dict(request)
    digest = unsigned.pop("request_sha256")
    if digest != sha256_value(unsigned):
        raise ConnectorError("FreeCAD request hash mismatch")
    if forbidden_key_paths(request):
        raise ConnectorError("FreeCAD request contains forbidden keys")


__all__ = [
    "build_freecad_request",
    "build_probe_request",
    "validate_freecad_request",
]
