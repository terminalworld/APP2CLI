from __future__ import annotations

from copy import deepcopy
import re
from typing import Any, Mapping, Sequence


_PROPERTY_SEGMENT = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")
_COLLECTION_PROPERTY_ROOTS = {
    "draw_page": frozenset({"BarCodeProperties"}),
}
_COLLECTION_DIRECT_PROPERTIES = {
    "draw_page": frozenset(
        {
            "SignatureLineCanAddComment",
            "SignatureLineShowSignDate",
            "SignatureLineSigningInstructions",
            "SignatureLineSuggestedSignerEmail",
            "SignatureLineSuggestedSignerName",
            "SignatureLineSuggestedSignerTitle",
        }
    ),
}


class DocumentObjectObservationError(ValueError):
    def __init__(self, kind: str, message: str) -> None:
        super().__init__(message)
        self.kind = kind


def _collection(document: Any, name: str) -> Any:
    if name == "draw_page":
        collection = getattr(document, "DrawPage", None)
        if collection is None:
            raise DocumentObjectObservationError(
                "snapshot_failed", "Writer document has no DrawPage collection"
            )
        return collection
    raise DocumentObjectObservationError(
        "projection_unsupported", f"unsupported document collection: {name}"
    )


def _collection_count(collection: Any) -> int:
    get_count = getattr(collection, "getCount", None)
    if callable(get_count):
        return int(get_count())
    try:
        return len(collection)
    except TypeError as error:
        raise DocumentObjectObservationError(
            "snapshot_failed", "document collection has no deterministic count"
        ) from error


def _collection_item(collection: Any, index: int) -> Any:
    get_by_index = getattr(collection, "getByIndex", None)
    if callable(get_by_index):
        return get_by_index(index)
    try:
        return collection[index]
    except (IndexError, KeyError, TypeError) as error:
        raise DocumentObjectObservationError(
            "snapshot_failed", f"document collection cannot read index {index}"
        ) from error


def _validate_property_path(collection: str, path: str) -> tuple[str, ...]:
    if not isinstance(path, str) or not path:
        raise DocumentObjectObservationError(
            "projection_unsupported", "property path must be a non-empty string"
        )
    segments = tuple(path.split("."))
    if len(segments) > 4 or any(
        _PROPERTY_SEGMENT.fullmatch(segment) is None for segment in segments
    ):
        raise DocumentObjectObservationError(
            "projection_unsupported", f"invalid property path: {path}"
        )
    if len(segments) == 1:
        allowed = _COLLECTION_DIRECT_PROPERTIES.get(collection, frozenset())
        if path not in allowed:
            raise DocumentObjectObservationError(
                "projection_unsupported",
                f"direct property is not registered for {collection}: {path}",
            )
        return segments
    allowed_roots = _COLLECTION_PROPERTY_ROOTS.get(collection)
    if allowed_roots is None or segments[0] not in allowed_roots:
        raise DocumentObjectObservationError(
            "projection_unsupported",
            f"property root is not registered for {collection}: {segments[0]}",
        )
    return segments


def validate_document_object_request(
    *,
    collection: str,
    object_index: int,
    property_paths: Sequence[str],
) -> tuple[str, ...]:
    if collection not in _COLLECTION_PROPERTY_ROOTS:
        raise DocumentObjectObservationError(
            "projection_unsupported", f"unsupported document collection: {collection}"
        )
    if (
        isinstance(object_index, bool)
        or not isinstance(object_index, int)
        or object_index < 0
    ):
        raise DocumentObjectObservationError(
            "projection_unsupported", "object_index must be a non-negative integer"
        )
    if isinstance(property_paths, (str, bytes)) or not isinstance(
        property_paths, Sequence
    ):
        raise DocumentObjectObservationError(
            "projection_unsupported", "property_paths must be an ordered sequence"
        )
    canonical = tuple(property_paths)
    if not canonical or len(set(canonical)) != len(canonical):
        raise DocumentObjectObservationError(
            "projection_unsupported",
            "property_paths must be non-empty and contain no duplicates",
        )
    for path in canonical:
        _validate_property_path(collection, path)
    return canonical


def _json_scalar(value: Any, path: str) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    raise DocumentObjectObservationError(
        "snapshot_failed",
        f"property is not a deterministic JSON scalar: {path}",
    )


def _read_property_path(value: Any, path: str) -> Any:
    current = value
    for segment in path.split("."):
        try:
            current = getattr(current, segment)
        except Exception as error:
            raise DocumentObjectObservationError(
                "projection_unsupported", f"property is unavailable: {path}"
            ) from error
        if callable(current):
            raise DocumentObjectObservationError(
                "projection_unsupported",
                f"method-valued property is not observable: {path}",
            )
    return _json_scalar(current, path)


def observe_document_object_properties(
    document: Any,
    *,
    collection: str,
    object_index: int,
    property_paths: Sequence[str],
) -> dict[str, Any]:
    canonical_paths = validate_document_object_request(
        collection=collection,
        object_index=object_index,
        property_paths=property_paths,
    )
    objects = _collection(document, collection)
    count = _collection_count(objects)
    present = object_index < count
    properties: dict[str, Any] = {}
    if present:
        item = _collection_item(objects, object_index)
        properties = {
            path: _read_property_path(item, path) for path in canonical_paths
        }
    else:
        properties = {path: None for path in canonical_paths}
    return {
        "collection": collection,
        "collection_count": count,
        "object_present": present,
        "object_index": object_index,
        "properties": properties,
        **properties,
    }


def is_document_object_state(value: Any) -> bool:
    return (
        isinstance(value, Mapping)
        and value.get("collection") in _COLLECTION_PROPERTY_ROOTS
        and isinstance(value.get("collection_count"), int)
        and isinstance(value.get("object_present"), bool)
        and isinstance(value.get("object_index"), int)
        and isinstance(value.get("properties"), Mapping)
    )


def document_object_state_delta(
    before: Mapping[str, Any], after: Mapping[str, Any]
) -> dict[str, Any]:
    if not is_document_object_state(before) or not is_document_object_state(after):
        raise DocumentObjectObservationError(
            "snapshot_failed", "document-object delta requires canonical states"
        )
    if (
        before["collection"] != after["collection"]
        or before["object_index"] != after["object_index"]
    ):
        raise DocumentObjectObservationError(
            "snapshot_failed", "document-object identity changed across snapshots"
        )
    old_present = bool(before["object_present"])
    new_present = bool(after["object_present"])
    if not old_present and new_present:
        transition = "added"
    elif old_present and not new_present:
        transition = "removed"
    elif not old_present and not new_present:
        transition = "unchanged"
    else:
        transition = (
            "modified"
            if before["properties"] != after["properties"]
            else "unchanged"
        )
    keys = sorted(set(before["properties"]) | set(after["properties"]))
    property_changes = {
        key: {
            "before": deepcopy(before["properties"].get(key)),
            "after": deepcopy(after["properties"].get(key)),
            "changed": (
                before["properties"].get(key) != after["properties"].get(key)
            ),
        }
        for key in keys
    }
    return {
        "transition": transition,
        "collection_count_before": int(before["collection_count"]),
        "collection_count_after": int(after["collection_count"]),
        "collection_count_change": (
            int(after["collection_count"]) - int(before["collection_count"])
        ),
        "object_present_before": old_present,
        "object_present_after": new_present,
        "property_changes": property_changes,
    }


__all__ = [
    "DocumentObjectObservationError",
    "document_object_state_delta",
    "is_document_object_state",
    "observe_document_object_properties",
    "validate_document_object_request",
]
