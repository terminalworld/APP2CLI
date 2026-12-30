from __future__ import annotations

from typing import Any


FORBIDDEN_KEYS = {
    "absolute_x", "absolute_y", "action_id", "case_id", "expected", "index",
    "occurrence", "ocr", "screenshot", "template_image", "x", "y",
}
ALLOWED = {
    "accessible_role_name": {"kind", "role", "name"},
    "accessible_role_name_description": {"kind", "role", "name", "description"},
    "named_relationship": {"kind", "ancestor_role", "ancestor_name", "role", "name"},
    "source_shortcut": {"kind", "sequence", "source"},
    "bounds_relative": {"kind", "anchor", "point", "source"},
}


def _source(value: Any) -> None:
    if not isinstance(value, dict) or set(value) != {"path", "line"}:
        raise ValueError("source evidence requires relative path and line")
    if not isinstance(value["path"], str) or not value["path"] or value["path"].startswith("/"):
        raise ValueError("source path must be relative")
    if not isinstance(value["line"], int) or value["line"] < 1:
        raise ValueError("source line must be positive")


def validate_gimp_selector(selector: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(selector, dict):
        raise ValueError("GIMP selector must be an object")
    forbidden = sorted(set(selector) & FORBIDDEN_KEYS)
    if forbidden:
        raise ValueError(f"forbidden GIMP selector keys: {forbidden}")
    kind = selector.get("kind")
    if kind not in ALLOWED or set(selector) != ALLOWED[kind]:
        raise ValueError(f"invalid keys for GIMP selector kind: {kind}")
    if kind == "accessible_role_name":
        if not all(isinstance(selector[key], str) and selector[key] for key in ("role", "name")):
            raise ValueError("accessible role and name must be non-empty")
    elif kind == "accessible_role_name_description":
        if not all(isinstance(selector[key], str) and selector[key] for key in ("role", "name", "description")):
            raise ValueError("accessible role, name, and description must be non-empty")
    elif kind == "named_relationship":
        if not all(isinstance(selector[key], str) and selector[key] for key in ("ancestor_role", "ancestor_name", "role", "name")):
            raise ValueError("named relationship fields must be non-empty")
    elif kind == "source_shortcut":
        if not isinstance(selector["sequence"], str) or not selector["sequence"]:
            raise ValueError("shortcut must be non-empty")
        _source(selector["source"])
    else:
        validate_gimp_selector(selector["anchor"])
        point = selector["point"]
        if not isinstance(point, list) or len(point) != 2 or not all(isinstance(value, (int, float)) and 0 <= value <= 1 for value in point):
            raise ValueError("bounds-relative point must contain two values in [0,1]")
        _source(selector["source"])
    return selector
