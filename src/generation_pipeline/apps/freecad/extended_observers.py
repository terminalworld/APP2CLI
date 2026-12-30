from __future__ import annotations

from typing import Any, Mapping

from generation_pipeline.apps.freecad.observers import object_identity


def _get_object(document: Any, name: str) -> Any:
    obj = document.getObject(name)
    if obj is None:
        raise ValueError(f"FreeCAD object does not exist: {name}")
    return obj


def observe_visibility(document: Any, arguments: Mapping[str, Any]) -> dict[str, Any]:
    obj = _get_object(document, str(arguments["target_name"]))
    return {"object": object_identity(obj), "visibility": bool(obj.Visibility)}


def observe_move_rejection(document: Any, arguments: Mapping[str, Any]) -> dict[str, Any]:
    feature = _get_object(document, str(arguments["feature_name"]))
    bodies = [obj for obj in document.Objects if obj.isDerivedFrom("PartDesign::Body")]
    source = [body for body in bodies if feature in getattr(body, "Group", [])]
    others = [body for body in bodies if body not in source]
    return {
        "feature": object_identity(feature),
        "source_bodies": [
            {"identity": object_identity(body), "group": [obj.Name for obj in body.Group]}
            for body in source
        ],
        "other_bodies": [
            {"identity": object_identity(body), "group": [obj.Name for obj in body.Group]}
            for body in others
        ],
    }


def observe_document_event(document: Any, observer: Any) -> dict[str, Any]:
    events = list(getattr(observer, "events", []))
    return {
        "document": object_identity(document),
        "event_count": len(events),
        "events": events,
        "first_event": events[0] if events else None,
        "last_event": events[-1] if events else None,
    }


__all__ = ["observe_document_event", "observe_move_rejection", "observe_visibility"]
