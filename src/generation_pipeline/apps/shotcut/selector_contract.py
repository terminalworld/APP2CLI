from __future__ import annotations

from typing import Any, Iterable


FORBIDDEN_KEYS = {
    "absolute_x",
    "absolute_y",
    "action_id",
    "case_id",
    "expected",
    "index",
    "occurrence",
    "ocr",
    "screenshot",
    "template_image",
    "x",
    "y",
}

ALLOWED_KEYS = {
    "accessible_role_name": {"kind", "role", "name"},
    "window_title": {"kind", "title"},
    "source_shortcut": {"kind", "sequence", "source"},
    "object_name": {"kind", "object_name", "source", "ancestor"},
    "named_panel_relationship": {"kind", "panel_name", "relation", "target_name", "source"},
    "normalized_bounds": {"kind", "anchor", "point", "source"},
}


def _validate_source(source: Any) -> dict[str, Any]:
    if not isinstance(source, dict) or set(source) != {"path", "line"}:
        raise ValueError("source evidence must contain path and line")
    if not isinstance(source["path"], str) or not source["path"] or source["path"].startswith("/"):
        raise ValueError("source evidence path must be a non-empty relative path")
    if not isinstance(source["line"], int) or source["line"] < 1:
        raise ValueError("source evidence line must be positive")
    return source


def validate_shotcut_selector(selector: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(selector, dict):
        raise ValueError("Shotcut selector must be an object")
    forbidden = sorted(set(selector) & FORBIDDEN_KEYS)
    if forbidden:
        raise ValueError(f"forbidden Shotcut selector keys: {forbidden}")
    kind = selector.get("kind")
    if kind not in ALLOWED_KEYS:
        raise ValueError(f"unsupported Shotcut selector kind: {kind}")
    unknown = sorted(set(selector) - ALLOWED_KEYS[kind])
    if unknown:
        raise ValueError(f"unknown keys for Shotcut selector {kind}: {unknown}")
    missing = sorted(ALLOWED_KEYS[kind] - set(selector))
    if missing:
        raise ValueError(f"missing keys for Shotcut selector {kind}: {missing}")
    if kind == "accessible_role_name":
        if not all(isinstance(selector[key], str) and selector[key] for key in ("role", "name")):
            raise ValueError("accessible role and name must be non-empty")
    elif kind == "window_title":
        if not isinstance(selector["title"], str) or not selector["title"]:
            raise ValueError("window title must be non-empty")
    elif kind == "source_shortcut":
        if not isinstance(selector["sequence"], str) or not selector["sequence"]:
            raise ValueError("source shortcut sequence must be non-empty")
        _validate_source(selector["source"])
    elif kind == "object_name":
        if not isinstance(selector["object_name"], str) or not selector["object_name"]:
            raise ValueError("object_name must be non-empty")
        _validate_source(selector["source"])
        validate_shotcut_selector(selector["ancestor"])
    elif kind == "named_panel_relationship":
        if selector["relation"] not in {"within", "adjacent", "toolbar_for"}:
            raise ValueError("unsupported named-panel relationship")
        if not all(isinstance(selector[key], str) and selector[key] for key in ("panel_name", "target_name")):
            raise ValueError("named-panel identities must be non-empty")
        _validate_source(selector["source"])
    elif kind == "normalized_bounds":
        validate_shotcut_selector(selector["anchor"])
        if selector["anchor"].get("kind") == "normalized_bounds":
            raise ValueError("normalized bounds cannot recursively anchor normalized bounds")
        point = selector["point"]
        if (
            not isinstance(point, list)
            or len(point) != 2
            or not all(isinstance(value, (int, float)) and 0.0 <= value <= 1.0 for value in point)
        ):
            raise ValueError("normalized bounds point must contain two values in [0,1]")
        _validate_source(selector["source"])
    return selector


def resolve_exact_window(
    windows: Iterable[dict[str, Any]], selector: dict[str, Any]
) -> dict[str, Any]:
    validate_shotcut_selector(selector)
    if selector["kind"] != "window_title":
        raise ValueError("runtime X11 window resolution requires a window_title selector")
    matches = [record for record in windows if record.get("title") == selector["title"]]
    if len(matches) != 1:
        raise ValueError(
            f"Shotcut window selector must resolve exactly once, resolved={len(matches)} title={selector['title']!r}"
        )
    return matches[0]


def resolve_normalized_point(
    windows: Iterable[dict[str, Any]], selector: dict[str, Any]
) -> tuple[int, int]:
    validate_shotcut_selector(selector)
    if selector["kind"] != "normalized_bounds":
        raise ValueError("normalized point resolution requires normalized_bounds")
    anchor = resolve_exact_window(windows, selector["anchor"])
    geometry = anchor.get("geometry", {})
    required = {"x", "y", "width", "height"}
    if set(geometry) != required or not all(isinstance(geometry[key], int) for key in required):
        raise ValueError("window geometry must contain integer x, y, width, and height")
    if geometry["width"] <= 0 or geometry["height"] <= 0:
        raise ValueError("window geometry must be positive")
    return (
        int(geometry["x"] + geometry["width"] * selector["point"][0]),
        int(geometry["y"] + geometry["height"] * selector["point"][1]),
    )


_KEY_MAP = {
    "return": "Return",
    "enter": "Return",
    "esc": "Escape",
    "escape": "Escape",
    "space": "space",
    "tab": "Tab",
    "home": "Home",
    "end": "End",
    "left": "Left",
    "right": "Right",
    "up": "Up",
    "down": "Down",
}
_MODIFIER_MAP = {"ctrl": "ctrl", "control": "ctrl", "shift": "shift", "alt": "alt", "meta": "super"}


def qt_to_xdotool_sequence(sequence: str) -> str:
    parts = [part.strip() for part in sequence.split("+") if part.strip()]
    if not parts:
        raise ValueError("empty shortcut sequence")
    modifiers = []
    key = None
    for part in parts:
        lowered = part.lower()
        if lowered in _MODIFIER_MAP:
            modifiers.append(_MODIFIER_MAP[lowered])
        elif key is None:
            key = _KEY_MAP.get(lowered, part)
        else:
            raise ValueError("shortcut contains multiple non-modifier keys")
    if key is None:
        raise ValueError("shortcut contains no key")
    if len(key) == 1 and key.isalpha() and "shift" not in modifiers:
        key = key.lower()
    return "+".join(modifiers + [key])
