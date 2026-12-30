from __future__ import annotations

from typing import Any, Mapping


def object_identity(value: Any) -> dict[str, str] | None:
    name = getattr(value, "Name", None)
    if not isinstance(name, str):
        return None
    return {
        "name": name,
        "label": str(getattr(value, "Label", name)),
        "type_id": str(getattr(value, "TypeId", type(value).__name__)),
    }


def shape_projection(shape: Any) -> dict[str, Any] | None:
    is_null = getattr(shape, "isNull", None)
    if shape is None or not callable(is_null) or bool(is_null()):
        return None
    return {
        "shape_type": str(getattr(shape, "ShapeType", "")),
        "solids": len(getattr(shape, "Solids", [])),
        "faces": len(getattr(shape, "Faces", [])),
        "edges": len(getattr(shape, "Edges", [])),
        "vertices": len(getattr(shape, "Vertexes", [])),
        "area": float(getattr(shape, "Area", 0.0)),
        "volume": float(getattr(shape, "Volume", 0.0)),
    }


def observe_space(document: Any) -> dict[str, Any]:
    spaces = []
    for obj in document.Objects:
        proxy_type = str(getattr(getattr(obj, "Proxy", None), "Type", ""))
        if proxy_type != "Space" and str(getattr(obj, "IfcType", "")) != "Space":
            continue
        identity = object_identity(obj)
        if identity is None:
            continue
        spaces.append(
            {
                **identity,
                "area": float(getattr(obj, "Area", 0.0)),
                "shape": shape_projection(getattr(obj, "Shape", None)),
            }
        )
    return {"spaces": spaces, "count": len(spaces)}


def observe_mirrors(document: Any) -> dict[str, Any]:
    mirrors = []
    for obj in document.Objects:
        if not obj.isDerivedFrom("Part::Mirroring"):
            continue
        identity = object_identity(obj)
        if identity is None:
            continue
        source = object_identity(getattr(obj, "Source", None))
        mirrors.append(
            {
                **identity,
                "source": source,
                "shape": shape_projection(getattr(obj, "Shape", None)),
            }
        )
    return {"mirrors": mirrors, "count": len(mirrors)}


def _get_object(document: Any, name: str) -> Any:
    obj = document.getObject(name)
    if obj is None:
        raise ValueError(f"FreeCAD object does not exist: {name}")
    return obj


def _first_linked_object(value: Any) -> Any | None:
    if value is None:
        return None
    if hasattr(value, "Name"):
        return value
    if isinstance(value, (list, tuple)):
        for item in value:
            linked = _first_linked_object(item)
            if linked is not None:
                return linked
    return None


def observe_partdesign_move(
    document: Any, arguments: Mapping[str, Any]
) -> dict[str, Any]:
    source = _get_object(document, str(arguments["source_body_name"]))
    target = _get_object(document, str(arguments["target_body_name"]))
    feature = _get_object(document, str(arguments["feature_name"]))
    profile = _first_linked_object(getattr(feature, "Profile", None))
    support = None
    if profile is not None:
        attachment = list(getattr(profile, "AttachmentSupport", []))
        if attachment and attachment[0]:
            support = object_identity(attachment[0][0])
    target_origin = getattr(getattr(target, "Origin", None), "OriginFeatures", [])
    source_origin = getattr(getattr(source, "Origin", None), "OriginFeatures", [])
    support_object = (
        _get_object(document, support["name"]) if isinstance(support, Mapping) else None
    )
    return {
        "source_body": object_identity(source),
        "target_body": object_identity(target),
        "feature": object_identity(feature),
        "profile": object_identity(profile),
        "source_group": [obj.Name for obj in getattr(source, "Group", [])],
        "target_group": [obj.Name for obj in getattr(target, "Group", [])],
        "profile_support": support,
        "support_in_source_origin": support_object in source_origin,
        "support_in_target_origin": support_object in target_origin,
    }


def observe_document_event(
    document: Any, observer: Any
) -> dict[str, Any]:
    events = list(getattr(observer, "events", []))
    return {
        "document": object_identity(document),
        "event_count": len(events),
        "last_event": events[-1] if events else None,
    }


__all__ = [
    "object_identity",
    "observe_document_event",
    "observe_mirrors",
    "observe_partdesign_move",
    "observe_space",
    "shape_projection",
]
