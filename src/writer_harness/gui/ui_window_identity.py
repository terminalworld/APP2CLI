from __future__ import annotations

from typing import Any


IDENTITY_STATE_KEYS = (
    "ID",
    "WindowType",
    "Title",
    "Text",
    "DisplayText",
)


def _state(target: Any) -> dict[str, str]:
    values = {}
    for item in target.getState() or ():
        name = getattr(item, "Name", None)
        if name in IDENTITY_STATE_KEYS:
            value = getattr(item, "Value", None)
            if value is not None:
                values[str(name)] = str(value)
    return values


def public_window_identity(target: Any) -> dict[str, Any]:
    return {
        "type": str(target.getType()),
        "state": _state(target),
        "children": sorted(str(item) for item in target.getChildren()),
    }


def public_window_identity_matches(
    expected: dict[str, Any], observed: dict[str, Any]
) -> bool:
    expected_children = expected.get("children")
    if not isinstance(expected_children, list) or not expected_children:
        return False
    if observed.get("children") != expected_children:
        return False
    expected_state = expected.get("state", {})
    observed_state = observed.get("state", {})
    if not isinstance(expected_state, dict) or not isinstance(observed_state, dict):
        return False
    for key in ("ID", "Title", "Text", "DisplayText"):
        left = expected_state.get(key)
        right = observed_state.get(key)
        if left and right and left != right:
            return False
    return True
