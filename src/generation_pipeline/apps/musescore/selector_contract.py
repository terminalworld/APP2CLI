from __future__ import annotations

from typing import Any, Iterable


ALLOWED_KEYS = {
    "role", "name", "description", "object_name", "attributes", "ancestor",
    "normalized_point",
}
FORBIDDEN_KEYS = {
    "action_id", "case_id", "occurrence", "index", "x", "y", "absolute_x",
    "absolute_y", "screenshot", "template_image",
}


def validate_musescore_selector(selector: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(selector, dict):
        raise ValueError("MuseScore selector must be an object")
    forbidden = sorted(set(selector) & FORBIDDEN_KEYS)
    if forbidden:
        raise ValueError(f"forbidden MuseScore selector keys: {forbidden}")
    unknown = sorted(set(selector) - ALLOWED_KEYS)
    if unknown:
        raise ValueError(f"unknown MuseScore selector keys: {unknown}")
    if not any(
        selector.get(key)
        for key in ("role", "name", "description", "object_name", "attributes")
    ):
        raise ValueError("MuseScore selector requires stable accessibility identity")
    point = selector.get("normalized_point")
    if point is not None and (
        not isinstance(point, list)
        or len(point) != 2
        or not all(
            isinstance(value, (int, float)) and 0.0 <= value <= 1.0
            for value in point
        )
    ):
        raise ValueError("normalized_point must contain two values in [0,1]")
    ancestor = selector.get("ancestor")
    if ancestor is not None:
        validate_musescore_selector(ancestor)
    return selector


def _matches(node: dict[str, Any], selector: dict[str, Any]) -> bool:
    for key in ("role", "name", "description", "object_name"):
        expected = selector.get(key)
        if expected is not None and str(node.get(key, "")) != str(expected):
            return False
    expected_attributes = selector.get("attributes")
    if expected_attributes is not None:
        actual = node.get("attributes", {})
        if not all(str(actual.get(key, "")) == str(value) for key, value in expected_attributes.items()):
            return False
    ancestor_selector = selector.get("ancestor")
    if ancestor_selector is not None and not any(
        _matches(ancestor, ancestor_selector) for ancestor in node.get("ancestors", [])
    ):
        return False
    return True


def resolve_musescore_selector(
    nodes: Iterable[dict[str, Any]], selector: dict[str, Any]
) -> dict[str, Any]:
    validate_musescore_selector(selector)
    matches = [node for node in nodes if _matches(node, selector)]
    if len(matches) != 1:
        raise ValueError(
            f"MuseScore selector must resolve exactly once, resolved={len(matches)} selector={selector}"
        )
    return matches[0]
