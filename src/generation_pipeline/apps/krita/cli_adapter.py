#!/usr/bin/env python3

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping, Sequence


FORBIDDEN_KEYS = {
    "expected",
    "gui_post_state",
    "source_assertions",
    "verifier",
    "mutation",
    "certificate",
}
SUPPORTED_OPERATIONS = {
    "duplicate_node",
    "group_nodes",
    "toggle_node_boolean_property",
    "toggle_colorize_boolean_property",
    "import_animation_frames",
}
SUPPORTED_BOOLEAN_PROPERTIES = {
    "visible": ("visible", "setVisible"),
    "locked": ("locked", "setLocked"),
    "inherit_alpha": ("inheritAlpha", "setInheritAlpha"),
    "alpha_locked": ("alphaLocked", "setAlphaLocked"),
}
SUPPORTED_COLORIZE_PROPERTIES = {
    "show_output": ("showOutput", "setShowOutput"),
    "edit_key_strokes": ("editKeyStrokes", "setEditKeyStrokes"),
}
GUI_CONTEXT_OPERATIONS = {"import_animation_frames"}


class KritaRequestError(ValueError):
    pass


def _reject_forbidden(value: Any) -> None:
    if isinstance(value, Mapping):
        for key, child in value.items():
            if str(key).casefold() in FORBIDDEN_KEYS:
                raise KritaRequestError(f"forbidden Target input: {key}")
            _reject_forbidden(child)
    elif isinstance(value, list):
        for child in value:
            _reject_forbidden(child)


def load_registry(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict) or value.get("status") != "fixed_krita_capability_registry":
        raise KritaRequestError("invalid Krita capability registry")
    entries = value.get("entries")
    if not isinstance(entries, list) or not entries:
        raise KritaRequestError("Krita registry must contain entries")
    _reject_forbidden(value)
    _entry_by_capability(value)
    return value


def _entry_by_capability(registry: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for entry in registry.get("entries", []):
        if not isinstance(entry, dict) or not isinstance(entry.get("capability"), str):
            raise KritaRequestError("invalid Krita registry entry")
        capability = entry["capability"]
        if capability in result:
            raise KritaRequestError(f"duplicate capability: {capability}")
        operation = entry.get("operation")
        if operation not in SUPPORTED_OPERATIONS:
            raise KritaRequestError(f"unsupported registry operation: {operation}")
        result[capability] = entry
    return result


def _node_path(value: Any) -> list[str]:
    if (
        not isinstance(value, list)
        or not 1 <= len(value) <= 16
        or any(not isinstance(item, str) or not item or len(item) > 256 for item in value)
    ):
        raise KritaRequestError("node_path must contain 1..16 non-empty names")
    return list(value)


def _validate_arguments(schema: Mapping[str, Any], arguments: Mapping[str, Any]) -> dict[str, Any]:
    if set(arguments) != set(schema):
        raise KritaRequestError("arguments do not match the fixed schema")
    result: dict[str, Any] = {}
    for name, specification in schema.items():
        value = arguments[name]
        kind = specification.get("type")
        if kind == "node_path":
            result[name] = _node_path(value)
        elif kind == "node_paths":
            if not isinstance(value, list) or not 1 <= len(value) <= 32:
                raise KritaRequestError("node_paths must contain 1..32 paths")
            paths = [_node_path(path) for path in value]
            if len({tuple(path) for path in paths}) != len(paths):
                raise KritaRequestError("node_paths must be unique")
            result[name] = paths
        elif kind == "file_paths":
            if not isinstance(value, list) or not 1 <= len(value) <= 64:
                raise KritaRequestError("file_paths must contain 1..64 files")
            paths = [Path(str(path)) for path in value]
            if any(not path.is_absolute() or path.suffix.lower() != ".png" or not path.is_file() for path in paths):
                raise KritaRequestError("file_paths must be existing absolute PNG files")
            result[name] = [str(path) for path in paths]
        elif kind == "bounded_integer":
            if not isinstance(value, int) or not specification.get("minimum", 0) <= value <= specification.get("maximum", 10000):
                raise KritaRequestError("integer is outside its bounded schema")
            result[name] = value
        else:
            raise KritaRequestError(f"unsupported schema type: {kind}")
    return result


def compile_request(registry: Mapping[str, Any], request: Mapping[str, Any]) -> dict[str, Any]:
    _reject_forbidden(request)
    if set(request) != {"capability", "input_document", "output_document", "arguments"}:
        raise KritaRequestError("request has unexpected fields")
    capability = request.get("capability")
    if not isinstance(capability, str):
        raise KritaRequestError("capability must be a string")
    entry = _entry_by_capability(registry).get(capability)
    if entry is None:
        raise KritaRequestError(f"unsupported capability: {capability}")
    input_document = Path(str(request.get("input_document", "")))
    output_document = Path(str(request.get("output_document", "")))
    if (
        not input_document.is_absolute()
        or input_document.suffix.lower() != ".kra"
        or not input_document.is_file()
    ):
        raise KritaRequestError("input_document must be an existing absolute .kra file")
    if not output_document.is_absolute() or output_document.suffix.lower() != ".kra":
        raise KritaRequestError("output_document must be an absolute .kra path")
    if output_document.exists() or not output_document.parent.is_dir():
        raise KritaRequestError("output_document must be fresh with an existing parent")
    if input_document == output_document:
        raise KritaRequestError("input and output documents must differ")
    arguments = request.get("arguments")
    if not isinstance(arguments, Mapping):
        raise KritaRequestError("arguments must be an object")
    schema = entry.get("argument_schema")
    if not isinstance(schema, Mapping):
        raise KritaRequestError("registry entry has no argument schema")
    compiled_arguments = _validate_arguments(schema, arguments)
    fixed_parameters = entry.get("fixed_parameters", {})
    if not isinstance(fixed_parameters, Mapping):
        raise KritaRequestError("fixed_parameters must be an object")
    return {
        "capability": capability,
        "surface": "official_pykrita_api",
        "operation": entry["operation"],
        "arguments": compiled_arguments,
        "fixed_parameters": dict(fixed_parameters),
        "input_document": str(input_document),
        "output_document": str(output_document),
        "source_identity": entry["source_identity"],
    }


def _children(node: Any) -> list[Any]:
    return list(node.childNodes())


def _find_node(document: Any, path: Sequence[str]) -> Any:
    candidates = list(document.topLevelNodes())
    current = None
    for name in path:
        matches = [node for node in candidates if node.name() == name]
        if len(matches) != 1:
            raise KritaRequestError(f"node path is not unique: {list(path)!r}")
        current = matches[0]
        candidates = _children(current)
    return current


def _all_names(node: Any) -> set[str]:
    names = {child.name() for child in _children(node)}
    for child in _children(node):
        names.update(_all_names(child))
    return names


def _next_numbered_name(base: str, existing: set[str]) -> str:
    for number in range(1, 100000):
        candidate = f"{base} {number}"
        if candidate not in existing:
            return candidate
    raise KritaRequestError("could not allocate a bounded group name")


def _copy_name(name: str, prefix: str) -> str:
    return name if name.startswith(prefix) else f"{prefix} {name}"


def _execute_operation(document: Any, compiled: Mapping[str, Any]) -> None:
    operation = compiled["operation"]
    arguments = compiled["arguments"]
    fixed = compiled["fixed_parameters"]
    if operation == "duplicate_node":
        node = _find_node(document, arguments["node_path"])
        parent = node.parentNode()
        if parent is None:
            raise KritaRequestError("root node cannot be duplicated")
        duplicate = node.duplicate()
        if duplicate is None:
            raise RuntimeError("official Node.duplicate failed")
        duplicate.setName(_copy_name(node.name(), str(fixed["copy_name_prefix"])))
        if not parent.addChildNode(duplicate, node):
            raise RuntimeError("official Node.addChildNode failed for duplicate")
    elif operation == "group_nodes":
        nodes = [_find_node(document, path) for path in arguments["node_paths"]]
        parents = [node.parentNode() for node in nodes]
        if any(parent is None for parent in parents) or any(parent != parents[0] for parent in parents):
            raise KritaRequestError("grouped nodes must share one non-root parent")
        parent = parents[0]
        base = str(fixed["group_name_base"])
        group = document.createGroupLayer(_next_numbered_name(base, _all_names(document.rootNode())))
        if group is None or not parent.addChildNode(group, nodes[-1]):
            raise RuntimeError("official group creation/insertion failed")
        for node in nodes:
            moved = node.duplicate()
            if moved is None:
                raise RuntimeError("official subtree duplication failed during move")
            moved.setName(node.name())
            if not group.addChildNode(moved, None):
                raise RuntimeError("official subtree insertion failed during move")
            if not parent.removeChildNode(node):
                raise RuntimeError("official source-node removal failed during move")
    elif operation == "toggle_node_boolean_property":
        node = _find_node(document, arguments["node_path"])
        property_name = fixed.get("property")
        accessors = SUPPORTED_BOOLEAN_PROPERTIES.get(property_name)
        if accessors is None:
            raise KritaRequestError(f"unsupported node boolean property: {property_name}")
        getter_name, setter_name = accessors
        getter = getattr(node, getter_name)
        setter = getattr(node, setter_name)
        setter(not bool(getter()))
    elif operation == "toggle_colorize_boolean_property":
        node = _find_node(document, arguments["node_path"])
        accessors = SUPPORTED_COLORIZE_PROPERTIES.get(fixed.get("property"))
        if accessors is None or node.type() != "colorizemask":
            raise KritaRequestError("unsupported ColorizeMask boolean property")
        getter = getattr(node, accessors[0])
        setter = getattr(node, accessors[1])
        setter(not bool(getter()))
    elif operation == "import_animation_frames":
        if not document.importAnimation(arguments["file_paths"], arguments["first_frame"], arguments["step"]):
            raise RuntimeError("official Document.importAnimation failed")
    else:
        raise KritaRequestError(f"unsupported operation: {operation}")
    document.refreshProjection()
    document.waitForDone()


def execute(registry_path: Path, request_path: Path, result_path: Path) -> dict[str, Any]:
    if result_path.exists() or not result_path.parent.is_dir():
        raise KritaRequestError("result path must be fresh with an existing parent")
    registry = load_registry(registry_path)
    request = json.loads(request_path.read_text(encoding="utf-8"))
    if not isinstance(request, Mapping):
        raise KritaRequestError("request must be a JSON object")
    compiled = compile_request(registry, request)
    from krita import Krita

    document = Krita.instance().openDocument(compiled["input_document"])
    if document is None:
        raise RuntimeError("official Krita.openDocument failed")
    runtime_window = None
    try:
        document.waitForDone()
        if compiled["operation"] in GUI_CONTEXT_OPERATIONS:
            runtime_window = Krita.instance().openWindow()
            view = runtime_window.addView(document)
            runtime_window.showView(view)
            runtime_window.activate()
            from PyQt5.QtWidgets import QApplication
            QApplication.processEvents()
        _execute_operation(document, compiled)
        if not document.saveAs(compiled["output_document"]):
            raise RuntimeError("official Document.saveAs failed")
        document.waitForDone()
    finally:
        if runtime_window is not None:
            runtime_window.close()
        if not document.close():
            raise RuntimeError("official Document.close failed")
    result = {
        "schema_version": "krita_typed_cli_result_v1",
        "capability": compiled["capability"],
        "surface": compiled["surface"],
        "operation": compiled["operation"],
        "input_document": compiled["input_document"],
        "output_document": compiled["output_document"],
        "target_inputs": ["typed_request", "fixed_registry", "official_api"],
        "gui_plan_inputs_used": 0,
        "gui_post_state_inputs_used": 0,
        "expected_inputs_used": 0,
        "verifier_inputs_used": 0,
        "passed": True,
    }
    result_path.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return result


def __main__(arguments: Sequence[str]) -> None:
    if len(arguments) != 3:
        raise KritaRequestError("expected: REGISTRY_JSON REQUEST_JSON RESULT_JSON")
    result = execute(*(Path(argument).expanduser() for argument in arguments))
    print(json.dumps(result, sort_keys=True))
