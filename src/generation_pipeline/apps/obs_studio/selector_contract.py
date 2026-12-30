from __future__ import annotations

import math
from typing import Any, Iterable


ALLOWED_KEYS = {
    "role", "name", "name_prefix", "description", "object_name", "attributes", "value", "ancestor",
    "same_row_as", "nearest_row_as", "nearest_column_as", "normalized_point", "visible",
    "search_scope",
}
FORBIDDEN_KEYS = {
    "action_id", "case_id", "occurrence", "index", "x", "y", "absolute_x",
    "absolute_y", "screenshot", "template_image",
}


def validate_obs_selector(selector: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(selector, dict):
        raise ValueError("OBS selector must be an object")
    forbidden = sorted(set(selector) & FORBIDDEN_KEYS)
    if forbidden:
        raise ValueError(f"forbidden OBS selector keys: {forbidden}")
    unknown = sorted(set(selector) - ALLOWED_KEYS)
    if unknown:
        raise ValueError(f"unknown OBS selector keys: {unknown}")
    if not any(selector.get(key) for key in ("role", "name", "name_prefix", "description", "object_name", "attributes")):
        raise ValueError("OBS selector requires stable accessibility identity")
    point = selector.get("normalized_point")
    if point is not None:
        if (
            not isinstance(point, list)
            or len(point) != 2
            or not all(isinstance(value, (int, float)) and 0.0 <= value <= 1.0 for value in point)
        ):
            raise ValueError("normalized_point must contain two values in [0,1]")
    ancestor = selector.get("ancestor")
    if ancestor is not None:
        validate_obs_selector(ancestor)
    same_row_as = selector.get("same_row_as")
    if same_row_as is not None:
        validate_obs_selector(same_row_as)
    nearest_row_as = selector.get("nearest_row_as")
    if nearest_row_as is not None:
        validate_obs_selector(nearest_row_as)
    nearest_column_as = selector.get("nearest_column_as")
    if nearest_column_as is not None:
        validate_obs_selector(nearest_column_as)
    if selector.get("search_scope") not in {None, "application", "desktop"}:
        raise ValueError("search_scope must be application or desktop")
    return selector


def _matches(node: dict[str, Any], selector: dict[str, Any]) -> bool:
    for key in ("role", "name", "description", "object_name"):
        expected = selector.get(key)
        if expected is not None and str(node.get(key, "")) != str(expected):
            return False
    if selector.get("name_prefix") is not None and not str(node.get("name", "")).startswith(
        str(selector["name_prefix"])
    ):
        return False
    expected_attributes = selector.get("attributes")
    if expected_attributes is not None:
        actual_attributes = node.get("attributes", {})
        if not all(str(actual_attributes.get(key, "")) == str(value) for key, value in expected_attributes.items()):
            return False
    expected_value = selector.get("value")
    if expected_value is not None:
        actual_value = node.get("value", {})
        try:
            matched = all(
                float(actual_value.get(key)) == float(value)
                for key, value in expected_value.items()
            )
        except (TypeError, ValueError):
            matched = False
        if not matched:
            return False
    expected_visible = selector.get("visible")
    if expected_visible is not None:
        extents = node.get("extents") or {}
        actual_visible = float(extents.get("width", 0)) > 0 and float(extents.get("height", 0)) > 0
        if bool(expected_visible) != actual_visible:
            return False
    ancestor_selector = selector.get("ancestor")
    if ancestor_selector is not None:
        ancestors = node.get("ancestors", [])
        if not any(_matches(ancestor, ancestor_selector) for ancestor in ancestors):
            return False
    return True


def resolve_obs_selector(
    nodes: Iterable[dict[str, Any]], selector: dict[str, Any]
) -> dict[str, Any]:
    validate_obs_selector(selector)
    node_list = list(nodes)
    matches = [node for node in node_list if _matches(node, selector)]
    same_row_as = selector.get("same_row_as")
    if same_row_as is not None:
        references = [node for node in node_list if _matches(node, same_row_as)]
        if len(references) != 1:
            raise ValueError(
                f"OBS same-row reference must resolve exactly once, resolved={len(references)} selector={same_row_as}"
            )
        reference = references[0].get("extents") or {}
        ref_top = float(reference.get("y", 0))
        ref_bottom = ref_top + float(reference.get("height", 0))
        matches = [
            node
            for node in matches
            if (node.get("extents") or {}).get("height", 0) > 0
            and float((node.get("extents") or {}).get("y", 0)) < ref_bottom
            and float((node.get("extents") or {}).get("y", 0))
            + float((node.get("extents") or {}).get("height", 0))
            > ref_top
        ]
    nearest_row_as = selector.get("nearest_row_as")
    if nearest_row_as is not None:
        references = [node for node in node_list if _matches(node, nearest_row_as)]
        if len(references) != 1 or not matches:
            raise ValueError(
                "OBS nearest-row relation must have one reference and at least one candidate"
            )
        reference = references[0].get("extents") or {}
        reference_center = float(reference.get("y", 0)) + float(reference.get("height", 0)) / 2.0

        def distance(node: dict[str, Any]) -> float:
            extents = node.get("extents") or {}
            center = float(extents.get("y", 0)) + float(extents.get("height", 0)) / 2.0
            return abs(center - reference_center)

        matches = sorted(matches, key=distance)
        if len(matches) > 1 and math.isclose(distance(matches[0]), distance(matches[1])):
            raise ValueError("OBS nearest-row relation is tied")
        matches = matches[:1]
    nearest_column_as = selector.get("nearest_column_as")
    if nearest_column_as is not None:
        references = [node for node in node_list if _matches(node, nearest_column_as)]
        if len(references) != 1 or not matches:
            raise ValueError(
                "OBS nearest-column relation must have one reference and at least one candidate"
            )
        reference = references[0].get("extents") or {}
        reference_center = float(reference.get("x", 0)) + float(reference.get("width", 0)) / 2.0

        def horizontal_distance(node: dict[str, Any]) -> float:
            extents = node.get("extents") or {}
            center = float(extents.get("x", 0)) + float(extents.get("width", 0)) / 2.0
            return abs(center - reference_center)

        matches = sorted(matches, key=horizontal_distance)
        if len(matches) > 1 and math.isclose(
            horizontal_distance(matches[0]), horizontal_distance(matches[1])
        ):
            raise ValueError("OBS nearest-column relation is tied")
        matches = matches[:1]
    if len(matches) != 1:
        raise ValueError(
            f"OBS selector must resolve exactly once, resolved={len(matches)} selector={selector}"
        )
    return matches[0]
