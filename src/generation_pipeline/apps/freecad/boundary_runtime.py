from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import sys
import unittest
from typing import Any, Mapping


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _argument_map(arguments: list[Mapping[str, Any]]) -> dict[str, Any]:
    values: dict[str, Any] = {}
    for item in arguments:
        value = item.get("value")
        kind = item.get("value_type")
        if kind == "integer":
            value = int(value)
        elif kind == "number":
            value = float(value)
        elif kind == "boolean":
            value = str(value).lower() == "true"
        elif kind == "json":
            value = json.loads(str(value))
        values[str(item["name"])] = value
    return values


def _name(value: Any) -> str | None:
    try:
        result = getattr(value, "Name", None)
    except ReferenceError:
        return None
    return str(result) if isinstance(result, str) else None


def _normalize(value: Any) -> Any:
    try:
        if value is None or isinstance(value, (bool, int, float, str)):
            return value
        if isinstance(value, (list, tuple)):
            return [_normalize(item) for item in value]
        name = _name(value)
        if name is not None:
            return {
                "name": name,
                "label": str(getattr(value, "Label", name)),
                "type_id": str(getattr(value, "TypeId", type(value).__name__)),
            }
        quantity = getattr(value, "Value", None)
        if isinstance(quantity, (int, float)):
            return {"value": float(quantity), "unit": str(getattr(value, "Unit", ""))}
        return {"type": type(value).__name__}
    except ReferenceError:
        return {"type": type(value).__name__, "deleted_object": True}


def _object_projection(obj: Any) -> dict[str, Any]:
    record: dict[str, Any] = {
        "name": str(getattr(obj, "Name", "")),
        "label": str(getattr(obj, "Label", "")),
        "type_id": str(getattr(obj, "TypeId", "")),
    }
    group = getattr(obj, "Group", None)
    if isinstance(group, (list, tuple)):
        record["group"] = [_name(item) for item in group]
    support = getattr(obj, "AttachmentSupport", None)
    if isinstance(support, (list, tuple)):
        record["attachment_support"] = _normalize(support)
    placement = getattr(obj, "Placement", None)
    if placement is not None:
        base = getattr(placement, "Base", None)
        rotation = getattr(placement, "Rotation", None)
        if base is not None:
            record["placement_base"] = [
                float(getattr(base, axis, 0.0)) for axis in ("x", "y", "z")
            ]
        quaternion = getattr(rotation, "Q", None)
        if isinstance(quaternion, (list, tuple)):
            record["placement_rotation_quaternion"] = [
                float(item) for item in quaternion
            ]
    shape = getattr(obj, "Shape", None)
    is_null = getattr(shape, "isNull", None) if shape is not None else None
    if shape is not None and callable(is_null) and not bool(is_null()):
        record["shape"] = {
            "shape_type": str(getattr(shape, "ShapeType", "")),
            "solids": len(getattr(shape, "Solids", [])),
            "faces": len(getattr(shape, "Faces", [])),
            "edges": len(getattr(shape, "Edges", [])),
            "vertices": len(getattr(shape, "Vertexes", [])),
            "area": float(getattr(shape, "Area", 0.0)),
            "volume": float(getattr(shape, "Volume", 0.0)),
        }
    return record


def document_projection(freecad: Any) -> dict[str, Any]:
    documents = freecad.listDocuments()
    if not isinstance(documents, Mapping):
        documents = {}
    return {
        "documents": [
            {
                "name": str(doc.Name),
                "label": str(doc.Label),
                "objects": [_object_projection(obj) for obj in doc.Objects],
            }
            for _, doc in sorted(documents.items())
        ]
    }


def _document(frame: Any, freecad: Any) -> Any:
    local_self = frame.f_locals.get("self")
    for name in ("Doc", "Doc1", "doc"):
        value = frame.f_locals.get(name)
        if value is None and local_self is not None:
            value = getattr(local_self, name, None)
        if value is not None and hasattr(value, "Objects"):
            return value
    return freecad.ActiveDocument


def _find_object(document: Any, name: str, frame: Any | None = None) -> Any:
    if frame is not None:
        bound = _resolve_reference(frame, name)
        if bound is not None and hasattr(bound, "Name"):
            return bound
    result = document.getObject(name)
    if result is not None:
        return result
    matches = [obj for obj in document.Objects if str(getattr(obj, "Label", "")) == name]
    return matches[0] if len(matches) == 1 else None


def _resolve_reference(frame: Any, reference: str) -> Any:
    parts = reference.split(".")
    value = frame.f_locals.get(parts[0])
    if value is None:
        local_self = frame.f_locals.get("self")
        value = getattr(local_self, parts[0], None) if local_self is not None else None
    for part in parts[1:]:
        if value is None:
            break
        try:
            value = getattr(value, part, None)
        except ReferenceError:
            return None
    if value is None:
        def tokens(name: str) -> frozenset[str]:
            expanded = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name)
            return frozenset(
                item.lower() for item in re.split(r"[^A-Za-z0-9]+", expanded) if item
            )

        wanted = tokens(reference)
        candidates = dict(frame.f_locals)
        local_self = frame.f_locals.get("self")
        if local_self is not None and hasattr(local_self, "__dict__"):
            candidates.update(vars(local_self))
        matches = [candidate for name, candidate in candidates.items() if tokens(name) == wanted]
        if len(matches) == 1:
            value = matches[0]
    return value


def _normalize_parameter(value: Any, frame: Any) -> Any:
    normalized = _normalize(value)
    if isinstance(normalized, Mapping) and normalized.get("deleted_object") is True:
        candidates = dict(frame.f_locals)
        local_self = frame.f_locals.get("self")
        if local_self is not None and hasattr(local_self, "__dict__"):
            candidates.update(vars(local_self))
        identities = [name for name, candidate in candidates.items() if candidate is value]
        if len(identities) == 1:
            normalized = {**normalized, "source_reference": identities[0]}
    return normalized


def observe_channel(channel: Mapping[str, Any], frame: Any, freecad: Any) -> dict[str, Any]:
    observer = str(channel["observer"])
    projection = str(channel["projection"])
    arguments = _argument_map(list(channel.get("arguments", [])))
    document = _document(frame, freecad)
    available = True
    details: dict[str, Any] = {}
    value: Any = None
    if observer in {"document_objects", "active_document_objects"}:
        derived_type = str(arguments["derived_type"])
        objects = [obj for obj in document.Objects if obj.isDerivedFrom(derived_type)]
        details["object_names"] = [_name(obj) for obj in objects]
        if projection == "count":
            value = len(objects)
        elif projection == "label":
            index = int(arguments.get("index", arguments.get("object_index", 0)))
            available = index < len(objects)
            value = str(objects[index].Label) if available else None
        else:
            available = False
    elif observer in {"inspect_body_group", "document_body_group"}:
        body = _find_object(document, str(arguments["body"]), frame)
        available = body is not None and hasattr(body, "Group")
        value = (
            len(body.Group)
            if available and projection in {"feature_count", "member_count"}
            else None
        )
    elif observer == "inspect_object_property":
        reference = str(arguments["object"])
        obj = _resolve_reference(frame, reference)
        if obj is None:
            obj = _find_object(document, reference, frame)
        property_name = str(arguments["property"])
        available = obj is not None and hasattr(obj, property_name)
        value = _normalize(getattr(obj, property_name)) if available else None
    elif observer == "inspect_sketch_attachment_support":
        sketch = _find_object(document, str(arguments["sketch"]), frame)
        body = _find_object(document, str(arguments["body"]), frame)
        support = list(getattr(sketch, "AttachmentSupport", [])) if sketch is not None else []
        support_object = support[0][0] if support and support[0] else None
        origin_features = (
            list(getattr(getattr(body, "Origin", None), "OriginFeatures", []))
            if body is not None
            else []
        )
        available = sketch is not None and body is not None
        value = support_object in origin_features if available else None
        details["support_object"] = _name(support_object)
    elif observer == "compare_quantities":
        expected = _resolve_reference(frame, str(arguments["expected_quantity"]))
        actual = _resolve_reference(frame, str(arguments["actual_quantity"]))
        expected_value = getattr(expected, "Value", expected)
        actual_value = getattr(actual, "Value", actual)
        available = isinstance(expected_value, (int, float)) and isinstance(
            actual_value, (int, float)
        )
        if available:
            details = {
                "expected": float(expected_value),
                "actual": float(actual_value),
            }
            value = round(float(expected_value) - float(actual_value), 7) == 0.0
    elif observer == "application_document_observer":
        local_self = frame.f_locals.get("self")
        source_observer = getattr(local_self, "Obs", None)
        signals = list(getattr(source_observer, "signal", []))
        parameters = list(getattr(source_observer, "parameter", []))
        if projection in {"last_signal", "first_signal"}:
            available = bool(signals)
            value = (
                signals[-1]
                if available and projection == "last_signal"
                else signals[0]
                if available
                else None
            )
        elif projection in {"last_parameter", "first_parameter"}:
            available = bool(parameters)
            selected = (
                parameters[-1]
                if available and projection == "last_parameter"
                else parameters[0]
                if available
                else None
            )
            value = _normalize_parameter(selected, frame) if available else None
        elif projection == "all_empty":
            parameter2 = list(getattr(source_observer, "parameter2", []))
            available = True
            value = not signals and not parameters and not parameter2
        else:
            available = False
    else:
        available = False
    return {
        "checkpoint_id": str(channel["checkpoint_id"]),
        "observer": observer,
        "projection": projection,
        "available": available,
        "value": value,
        "details": details,
    }


def _save_documents(freecad: Any, root: Path, phase: str) -> list[dict[str, str]]:
    artifacts: list[dict[str, str]] = []
    phase_root = root / "artifacts" / phase
    phase_root.mkdir(parents=True, exist_ok=True)
    for _, document in sorted(freecad.listDocuments().items()):
        path = phase_root / f"{document.Name}.FCStd"
        document.saveCopy(str(path))
        artifacts.append(
            {
                "path": str(path.relative_to(root)),
                "sha256": _sha256(path),
            }
        )
    return artifacts


class BoundaryCapture:
    def __init__(self, spec: Mapping[str, Any], output_root: Path, freecad: Any):
        self.spec = spec
        self.output_root = output_root
        self.freecad = freecad
        self.captures: dict[str, dict[str, Any]] = {}
        self.checkpoint_captures: dict[str, dict[str, Any]] = {}
        self._capturing = False
        self.source_path = Path(str(spec["source_path"])).resolve()
        self.execution_source_path: Path | None = None

    def _execution_source_exact(self, filename: str) -> bool:
        path = Path(filename).resolve()
        expected_suffix = Path(str(self.spec["relative_path"])).parts[2:]
        if tuple(path.parts[-len(expected_suffix) :]) != tuple(expected_suffix):
            return False
        if not path.is_file() or _sha256(path) != self.spec["source_sha256"]:
            return False
        self.execution_source_path = path
        return True

    def _matches(self, frame: Any, phase: str) -> bool:
        anchor = self.spec["observation_plan"][f"{phase}_anchor"]
        line = int(anchor.get("capture_line", anchor["start_line"]))
        return (
            frame.f_code.co_qualname == anchor["symbol"]
            and frame.f_lineno == line
            and self._execution_source_exact(frame.f_code.co_filename)
        )

    def _capture(self, frame: Any, phase: str) -> None:
        channels = list(self.spec["observation_plan"]["observer_channels"])
        observer_sensitive = any(
            channel.get("observer") == "application_document_observer"
            for channel in channels
        )
        state = {
            "phase": phase,
            "source_line": frame.f_lineno,
            "source_symbol": frame.f_code.co_qualname,
            "channels": [
                observe_channel(channel, frame, self.freecad) for channel in channels
            ],
            "document_projection": document_projection(self.freecad),
            "source_reference_bindings": self._reference_bindings(frame),
            "artifact_capture": (
                {
                    "status": "skipped_observer_interference",
                    "artifacts": [],
                }
                if observer_sensitive
                else {
                    "status": "complete",
                    "artifacts": _save_documents(
                        self.freecad, self.output_root, phase
                    ),
                }
            ),
        }
        self.captures[phase] = state

    def _capture_checkpoint(self, frame: Any, item: Mapping[str, Any]) -> None:
        channel = item["channel"]
        self.checkpoint_captures[str(item["checkpoint_id"])] = {
            "source_line": frame.f_lineno,
            "source_symbol": frame.f_code.co_qualname,
            "channel": observe_channel(channel, frame, self.freecad),
        }

    def _reference_bindings(self, frame: Any) -> dict[str, Any]:
        document = _document(frame, self.freecad)
        bindings: dict[str, Any] = {}
        for reference in self.spec.get("source_reference_candidates", []):
            value = _resolve_reference(frame, str(reference))
            active_document_tokens = {
                "current_test_document",
                "active_document",
                "App.ActiveDocument",
                "FreeCAD.ActiveDocument",
            }
            if value is None and (
                reference in active_document_tokens
                or reference == getattr(document, "Name", None)
                or reference == getattr(document, "Label", None)
            ):
                value = document
            if value is None:
                value = _find_object(document, str(reference), frame)
            bindings[str(reference)] = {
                "available": value is not None,
                "value": _normalize(value) if value is not None else None,
            }
        return bindings

    def trace(self, frame: Any, event: str, arg: Any) -> Any:
        if event != "line" or self._capturing:
            return self.trace
        for phase in ("pre", "post"):
            if phase not in self.captures and self._matches(frame, phase):
                self._capturing = True
                try:
                    self._capture(frame, phase)
                finally:
                    self._capturing = False
        for item in self.spec["observation_plan"].get("channel_anchors", []):
            checkpoint_id = str(item["checkpoint_id"])
            if checkpoint_id in self.checkpoint_captures:
                continue
            if (
                frame.f_code.co_qualname == item["symbol"]
                and frame.f_lineno == int(item["line"])
                and self._execution_source_exact(frame.f_code.co_filename)
            ):
                self._capturing = True
                try:
                    self._capture_checkpoint(frame, item)
                finally:
                    self._capturing = False
        return self.trace


def run_boundary_test(spec_path: Path, output_root: Path) -> dict[str, Any]:
    import FreeCAD

    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    source_path = Path(str(spec["source_path"]))
    source_before = _sha256(source_path)
    capture = BoundaryCapture(spec, output_root, FreeCAD)
    suite = unittest.defaultTestLoader.loadTestsFromName(str(spec["runner_selector"]))
    result = unittest.TestResult()
    sys.settrace(capture.trace)
    try:
        suite.run(result)
    finally:
        sys.settrace(None)
    source_after = _sha256(source_path)
    if capture.checkpoint_captures and "post" in capture.captures:
        post_by_id = {
            item["checkpoint_id"]: item
            for item in capture.captures["post"].get("channels", [])
        }
        for checkpoint_id, captured in capture.checkpoint_captures.items():
            fallback = post_by_id.get(checkpoint_id)
            if (
                captured["channel"].get("available") is not True
                and isinstance(fallback, Mapping)
                and fallback.get("available") is True
            ):
                captured["channel"] = fallback
                captured["fallback_from_intent_post_anchor"] = True
    test_passed = (
        result.testsRun == 1
        and not result.failures
        and not result.errors
        and not result.skipped
    )
    captures_complete = set(capture.captures) == {"pre", "post"}
    channel_anchors = list(spec["observation_plan"].get("channel_anchors", []))
    if channel_anchors:
        post_channels_complete = (
            set(capture.checkpoint_captures)
            == {str(item["checkpoint_id"]) for item in channel_anchors}
            and all(
                item["channel"].get("available") is True
                for item in capture.checkpoint_captures.values()
            )
        )
    else:
        post_channels_complete = captures_complete and all(
            channel.get("available") is True
            for channel in capture.captures["post"].get("channels", [])
        )
    evidence = {
        "schema_version": 1,
        "step": "freecad_gui_intent_boundary_evidence",
        "app": "freecad",
        "member_id": spec["member_id"],
        "source_id": spec["source_id"],
        "intent_id": spec["intent_id"],
        "runner_selector": spec["runner_selector"],
        "status": (
            "pass"
            if test_passed and captures_complete and post_channels_complete
            else "fail"
        ),
        "source_identity": {
            "expected_sha256": spec["source_sha256"],
            "before_sha256": source_before,
            "after_sha256": source_after,
            "execution_source_path": (
                str(capture.execution_source_path)
                if capture.execution_source_path is not None
                else None
            ),
            "exact_and_unchanged": source_before
            == source_after
            == spec["source_sha256"],
        },
        "source_test": {
            "tests_run": result.testsRun,
            "failures": len(result.failures),
            "errors": len(result.errors),
            "skipped": len(result.skipped),
            "failure_text": [text for _, text in result.failures],
            "error_text": [text for _, text in result.errors],
        },
        "captures": capture.captures,
        "checkpoint_captures": capture.checkpoint_captures,
        "controls": {
            "gui_runs": 1,
            "cli_runs": 0,
            "expected_values_exposed_to_command_generation": 0,
            "source_test_edits": 0,
            "case_specific_repairs": 0,
        },
    }
    output_root.mkdir(parents=True, exist_ok=True)
    (output_root / "BOUNDARY_EVIDENCE.json").write_text(
        json.dumps(evidence, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return evidence


__all__ = [
    "BoundaryCapture",
    "document_projection",
    "observe_channel",
    "run_boundary_test",
]
