#!/usr/bin/env python3

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import subprocess
import threading
import time
from typing import Any, Iterable


BANNED_PLAN_KEYS = {
    "cli_result",
    "expected",
    "gui_post_state",
    "mutation_result",
    "target_result",
    "verifier",
}

DEFAULT_SELECTOR_TIMEOUT_SECONDS = 60.0


def _audit_plan(value: Any, path: tuple[str, ...] = ()) -> None:
    if isinstance(value, dict):
        for key, child in value.items():
            if key.casefold() in BANNED_PLAN_KEYS:
                raise ValueError(f"forbidden plan key at {'.'.join((*path, key))}")
            _audit_plan(child, (*path, key))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            _audit_plan(child, (*path, str(index)))


def _record_matches(record: dict[str, Any], selector: dict[str, Any]) -> bool:
    for key in ("role", "name", "description"):
        if key in selector and record.get(key) != selector[key]:
            return False
    if "name_prefix" in selector and not record.get("name", "").startswith(
        selector["name_prefix"]
    ):
        return False
    table_position = record.get("table_position")
    if "table_row" in selector:
        if table_position is None or table_position[0] != selector["table_row"]:
            return False
    if "table_column" in selector:
        if table_position is None or table_position[1] != selector["table_column"]:
            return False
    states = set(record.get("states", []))
    if not set(selector.get("required_states", [])).issubset(states):
        return False
    actions = set(record.get("actions", []))
    if not set(selector.get("required_actions", [])).issubset(actions):
        return False
    extents = record.get("extents")
    if selector.get("min_width", 0) or selector.get("min_height", 0):
        if extents is None:
            return False
        if extents[2] < selector.get("min_width", 0):
            return False
        if extents[3] < selector.get("min_height", 0):
            return False
    if "max_width" in selector:
        if extents is None or extents[2] > selector["max_width"]:
            return False
    if "max_height" in selector:
        if extents is None or extents[3] > selector["max_height"]:
            return False
    attributes = record.get("attributes", {})
    for key, value in selector.get("required_attributes", {}).items():
        if attributes.get(key) != value:
            return False
    return True


def _state_names(accessible: Any) -> list[str]:
    import pyatspi

    try:
        state_set = accessible.getState()
    except Exception:
        return []
    result = []
    for name in (
        "ACTIVE",
        "CHECKED",
        "EDITABLE",
        "ENABLED",
        "EXPANDED",
        "FOCUSABLE",
        "FOCUSED",
        "SELECTABLE",
        "SELECTED",
        "SENSITIVE",
        "SHOWING",
        "VISIBLE",
    ):
        if state_set.contains(getattr(pyatspi, f"STATE_{name}")):
            result.append(name.lower())
    return result


def _action_names(accessible: Any) -> list[str]:
    try:
        interface = accessible.queryAction()
    except Exception:
        return []
    return [interface.getName(index) for index in range(interface.nActions)]


def _extents(accessible: Any) -> list[int] | None:
    import pyatspi

    try:
        value = accessible.queryComponent().getExtents(pyatspi.DESKTOP_COORDS)
        return [value.x, value.y, value.width, value.height]
    except Exception:
        return None


def _record(accessible: Any) -> dict[str, Any]:
    try:
        role = accessible.getRoleName()
    except Exception:
        role = "unknown"
    table_position = None
    try:
        import gi

        gi.require_version("Atspi", "2.0")
        from gi.repository import Atspi

        table_cell = Atspi.Accessible.get_table_cell(accessible)
        value = tuple(Atspi.TableCell.get_position(table_cell))
        if len(value) == 3 and isinstance(value[0], bool):
            table_position = [int(value[1]), int(value[2])]
        elif len(value) == 2:
            table_position = [int(value[0]), int(value[1])]
    except Exception:
        pass
    attributes = {}
    try:
        raw_attributes = accessible.getAttributes()
        if isinstance(raw_attributes, dict):
            attributes = dict(raw_attributes)
        else:
            for item in raw_attributes:
                if ":" in item:
                    key, value = item.split(":", 1)
                    attributes[key] = value
    except Exception:
        pass
    numeric_value = None
    try:
        interface = accessible.queryValue()
        numeric_value = {
            "current": float(interface.currentValue),
            "minimum": float(interface.minimumValue),
            "maximum": float(interface.maximumValue),
            "increment": float(interface.minimumIncrement),
        }
    except Exception:
        pass
    return {
        "role": role,
        "name": getattr(accessible, "name", "") or "",
        "description": getattr(accessible, "description", "") or "",
        "states": _state_names(accessible),
        "actions": _action_names(accessible),
        "extents": _extents(accessible),
        "table_position": table_position,
        "attributes": attributes,
        "numeric_value": numeric_value,
    }


def _walk(root: Any) -> Iterable[Any]:
    stack = [root]
    while stack:
        current = stack.pop()
        yield current
        try:
            children = list(current)
        except Exception:
            children = []
        stack.extend(reversed(children))


def _walk_visible(root: Any) -> Iterable[Any]:
    stack = [(root, True)]
    while stack:
        current, forced = stack.pop()
        if not forced:
            states = set(_state_names(current))
            try:
                role = current.getRoleName()
            except Exception:
                role = "unknown"
            if not ({"showing", "visible"} & states) and role not in {
                "application",
                "dialog",
                "frame",
            }:
                continue
        yield current
        try:
            children = list(current)
        except Exception:
            children = []
        stack.extend((child, False) for child in reversed(children))


def _basic_identity(accessible: Any) -> tuple[str, str, str]:
    try:
        role = accessible.getRoleName()
    except Exception:
        role = "unknown"
    return (
        role,
        getattr(accessible, "name", "") or "",
        getattr(accessible, "description", "") or "",
    )


class _NodeIndex:
    def __init__(self, root: Any, dynamic_nodes: list[Any] | None = None) -> None:
        self.root = root
        self.dynamic_nodes = dynamic_nodes if dynamic_nodes is not None else []
        self.by_role_name: dict[tuple[str, str], list[Any]] = {}
        self.by_role: dict[str, list[Any]] = {}
        self.all_nodes: list[Any] = []
        self.rebuild()

    def rebuild(self) -> None:
        by_role_name: dict[tuple[str, str], list[Any]] = {}
        by_role: dict[str, list[Any]] = {}
        all_nodes = []
        for node in _walk(self.root):
            role, name, _description = _basic_identity(node)
            all_nodes.append(node)
            by_role_name.setdefault((role, name), []).append(node)
            by_role.setdefault(role, []).append(node)
        self.by_role_name = by_role_name
        self.by_role = by_role
        self.all_nodes = all_nodes

    def candidates(self, selector: dict[str, Any]) -> list[Any]:
        dynamic_candidates = []
        for node in self.dynamic_nodes:
            role, name, _description = _basic_identity(node)
            if "role" in selector and role != selector["role"]:
                continue
            if "name" in selector and name != selector["name"]:
                continue
            dynamic_candidates.append(node)
        if "role" in selector and "name" in selector:
            return dynamic_candidates + list(
                self.by_role_name.get((selector["role"], selector["name"]), [])
            )
        if "role" in selector:
            return dynamic_candidates + list(self.by_role.get(selector["role"], []))
        return dynamic_candidates + list(self.all_nodes)


def _find_application(name: str, timeout: float) -> Any:
    import pyatspi

    desktop = pyatspi.Registry.getDesktop(0)
    deadline = time.monotonic() + timeout
    expected = name.casefold()
    while True:
        matches = [
            app
            for app in list(desktop)
            if expected in (getattr(app, "name", "") or "").casefold()
        ]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise RuntimeError(f"application selector is ambiguous: {len(matches)}")
        if time.monotonic() >= deadline:
            raise TimeoutError(f"application {name!r} did not appear")
        time.sleep(0.25)


def _named_inventory(application: Any, maximum_records: int) -> list[dict[str, Any]]:
    if not 1 <= maximum_records <= 20000:
        raise ValueError("inventory maximum_records must be in [1, 20000]")
    records = []
    for node in _walk(application):
        record = _record(node)
        if not record["name"] and not record["description"]:
            continue
        records.append(record)
        if len(records) > maximum_records:
            raise RuntimeError(
                f"named accessibility inventory exceeded {maximum_records} records"
            )
    return records


def _find_unique(index: _NodeIndex, selector: dict[str, Any], timeout: float) -> Any:
    deadline = time.monotonic() + timeout
    last_records: list[dict[str, Any]] = []
    last_rebuild = 0.0
    while True:
        candidates = []
        for node in index.candidates(selector):
            record = _record(node)
            if _record_matches(record, selector):
                candidates.append((node, record))
        if len(candidates) == 1:
            return candidates[0][0]
        last_records = [item[1] for item in candidates[:8]]
        if len(candidates) > 1:
            raise RuntimeError(
                f"selector is ambiguous ({len(candidates)}): {selector!r}; candidates={last_records!r}"
            )
        if time.monotonic() >= deadline:
            raise TimeoutError(
                f"selector did not appear: {selector!r}; candidates={last_records!r}"
            )
        if time.monotonic() - last_rebuild >= 1.0:
            index.rebuild()
            last_rebuild = time.monotonic()
        time.sleep(0.25)


def _find_unique_visible(
    application: Any, selector: dict[str, Any], timeout: float
) -> Any:
    deadline = time.monotonic() + timeout
    last_records: list[dict[str, Any]] = []
    while True:
        candidates = []
        for node in _walk_visible(application):
            record = _record(node)
            if _record_matches(record, selector):
                candidates.append((node, record))
        if len(candidates) == 1:
            return candidates[0][0]
        last_records = [item[1] for item in candidates[:8]]
        if len(candidates) > 1:
            raise RuntimeError(
                f"visible selector is ambiguous ({len(candidates)}): "
                f"{selector!r}; candidates={last_records!r}"
            )
        if time.monotonic() >= deadline:
            raise TimeoutError(
                f"visible selector did not appear: {selector!r}; "
                f"candidates={last_records!r}"
            )
        time.sleep(0.25)


def _find_unique_collection(
    root: Any, selector: dict[str, Any], timeout: float
) -> Any:
    import gi

    gi.require_version("Atspi", "2.0")
    from gi.repository import Atspi

    role_map = {
        "list item": Atspi.Role.LIST_ITEM,
        "menu item": Atspi.Role.MENU_ITEM,
        "push button": Atspi.Role.PUSH_BUTTON,
        "radio button": Atspi.Role.RADIO_BUTTON,
        "table cell": Atspi.Role.TABLE_CELL,
        "table column header": Atspi.Role.TABLE_COLUMN_HEADER,
        "text": Atspi.Role.TEXT,
    }
    state_map = {
        "checked": Atspi.StateType.CHECKED,
        "editable": Atspi.StateType.EDITABLE,
        "enabled": Atspi.StateType.ENABLED,
        "focusable": Atspi.StateType.FOCUSABLE,
        "focused": Atspi.StateType.FOCUSED,
        "selected": Atspi.StateType.SELECTED,
        "sensitive": Atspi.StateType.SENSITIVE,
        "showing": Atspi.StateType.SHOWING,
        "visible": Atspi.StateType.VISIBLE,
    }
    role = role_map.get(selector.get("role"))
    if role is None:
        raise ValueError(f"collection selector has unsupported role: {selector.get('role')!r}")
    required_states = [
        state_map[state]
        for state in selector.get("required_states", [])
        if state in state_map
    ]
    state_set = Atspi.StateSet.new(required_states)
    rule = Atspi.MatchRule.new(
        state_set,
        Atspi.CollectionMatchType.ALL
        if required_states
        else Atspi.CollectionMatchType.EMPTY,
        {},
        Atspi.CollectionMatchType.EMPTY,
        [role],
        Atspi.CollectionMatchType.ALL,
        [],
        Atspi.CollectionMatchType.EMPTY,
        False,
    )
    collection = Atspi.Accessible.get_collection(root)
    if collection is None:
        raise RuntimeError("selector root does not expose the AT-SPI Collection interface")
    deadline = time.monotonic() + timeout
    last_records: list[dict[str, Any]] = []
    while True:
        matches = collection.get_matches(
            rule, Atspi.CollectionSortOrder.CANONICAL, 2000, True
        )
        candidates = []
        for node in matches:
            record = _record(node)
            if _record_matches(record, selector):
                candidates.append((node, record))
        if len(candidates) == 1:
            return candidates[0][0]
        last_records = [item[1] for item in candidates[:8]]
        if len(candidates) > 1:
            raise RuntimeError(
                f"collection selector is ambiguous ({len(candidates)}): "
                f"{selector!r}; candidates={last_records!r}"
            )
        if time.monotonic() >= deadline:
            raise TimeoutError(
                f"collection selector did not appear: {selector!r}; "
                f"candidates={last_records!r}"
            )
        time.sleep(0.25)


def _invoke(accessible: Any, action_name: str) -> None:
    interface = accessible.queryAction()
    matches = [
        index
        for index in range(interface.nActions)
        if interface.getName(index) == action_name
    ]
    if len(matches) != 1:
        raise RuntimeError(
            f"expected one action {action_name!r}, got {len(matches)} on {_record(accessible)!r}"
        )
    if not interface.doAction(matches[0]):
        raise RuntimeError(f"AT-SPI action {action_name!r} returned false")


def _set_text(accessible: Any, value: str) -> None:
    if len(value) > 4096:
        raise ValueError("text value exceeds 4096 characters")
    interface = accessible.queryEditableText()
    if not interface.setTextContents(value):
        raise RuntimeError("AT-SPI editable-text operation returned false")


def _allowed_modal_timeout(error: Exception) -> bool:
    return "Did not receive a reply" in str(error)


def _relative_point(extents: list[int], ratios: list[float]) -> tuple[int, int]:
    if len(extents) != 4 or len(ratios) != 2:
        raise ValueError("extents and ratios have invalid shape")
    if extents[2] <= 0 or extents[3] <= 0:
        raise ValueError("selector has non-positive extents")
    if not all(0.05 <= float(value) <= 0.95 for value in ratios):
        raise ValueError("pointer ratios must be in [0.05, 0.95]")
    return (
        round(extents[0] + extents[2] * float(ratios[0])),
        round(extents[1] + extents[3] * float(ratios[1])),
    )


def _relation_point(
    x_extents: list[int], y_extents: list[int], x_ratio: float, y_ratio: float
) -> tuple[int, int]:
    if len(x_extents) != 4 or len(y_extents) != 4:
        raise ValueError("relation extents have invalid shape")
    if x_extents[2] <= 0 or y_extents[3] <= 0:
        raise ValueError("relation selectors have non-positive extents")
    if not 0.05 <= x_ratio <= 0.95 or not 0.05 <= y_ratio <= 0.95:
        raise ValueError("relation ratios must be in [0.05, 0.95]")
    return (
        round(x_extents[0] + x_extents[2] * x_ratio),
        round(y_extents[1] + y_extents[3] * y_ratio),
    )


def _pointer_drag(
    accessible: Any,
    start_ratios: list[float],
    end_ratios: list[float],
    duration_ms: int,
    backend: str = "atspi",
) -> None:
    if not 50 <= duration_ms <= 3000:
        raise ValueError("pointer duration must be in [50, 3000] ms")
    extents = _extents(accessible)
    if extents is None:
        raise RuntimeError("pointer selector has no component extents")
    start = _relative_point(extents, start_ratios)
    end = _relative_point(extents, end_ratios)
    component = accessible.queryComponent()
    component.grabFocus()
    steps = max(4, min(30, duration_ms // 40))
    delay = duration_ms / steps / 1000.0
    points = []
    for index in range(1, steps + 1):
        fraction = index / steps
        x = round(start[0] + (end[0] - start[0]) * fraction)
        y = round(start[1] + (end[1] - start[1]) * fraction)
        points.append((x, y))
    if backend == "atspi":
        import pyatspi

        pyatspi.Registry.generateMouseEvent(start[0], start[1], "abs")
        pyatspi.Registry.generateMouseEvent(start[0], start[1], "b1p")
        for x, y in points:
            pyatspi.Registry.generateMouseEvent(x, y, "abs")
            time.sleep(delay)
        pyatspi.Registry.generateMouseEvent(end[0], end[1], "b1r")
    elif backend == "xdotool":
        subprocess.run(
            ["xdotool", "mousemove", "--sync", str(start[0]), str(start[1])],
            check=True,
        )
        subprocess.run(["xdotool", "mousedown", "1"], check=True)
        try:
            for x, y in points:
                subprocess.run(
                    ["xdotool", "mousemove", "--sync", str(x), str(y)],
                    check=True,
                )
                time.sleep(delay)
        finally:
            subprocess.run(["xdotool", "mouseup", "1"], check=True)
    else:
        raise ValueError(f"unsupported pointer backend: {backend!r}")


def _pointer_click(
    accessible: Any,
    ratios: list[float],
    backend: str = "atspi",
    button: int = 1,
) -> None:
    if button not in {1, 3}:
        raise ValueError("pointer click button must be 1 or 3")
    extents = _extents(accessible)
    if extents is None:
        raise RuntimeError("pointer selector has no component extents")
    point = _relative_point(extents, ratios)
    accessible.queryComponent().grabFocus()
    if backend == "atspi":
        import pyatspi

        pyatspi.Registry.generateMouseEvent(point[0], point[1], "abs")
        pyatspi.Registry.generateMouseEvent(point[0], point[1], f"b{button}p")
        time.sleep(0.08)
        pyatspi.Registry.generateMouseEvent(point[0], point[1], f"b{button}r")
    elif backend == "xdotool":
        subprocess.run(
            ["xdotool", "mousemove", "--sync", str(point[0]), str(point[1])],
            check=True,
        )
        subprocess.run(["xdotool", "click", str(button)], check=True)
    else:
        raise ValueError(f"unsupported pointer backend: {backend!r}")


def _select_accessible(accessible: Any) -> None:
    current = accessible
    for _depth in range(8):
        try:
            parent = current.parent
        except Exception:
            parent = None
        if parent is None:
            break
        try:
            selection = parent.querySelection()
            index = current.getIndexInParent()
            if selection.selectChild(index):
                return
        except Exception:
            pass
        current = parent
    raise RuntimeError("no ancestor AT-SPI Selection provider accepted the selector")


def _application_process_id(application: Any) -> int:
    try:
        import gi

        gi.require_version("Atspi", "2.0")
        from gi.repository import Atspi

        process_id = int(Atspi.Accessible.get_process_id(application))
    except Exception:
        process_id = int(application.get_process_id())
    if process_id <= 0:
        raise RuntimeError(f"invalid accessibility application pid: {process_id}")
    return process_id


def _focus_application_window(application: Any) -> str:
    process_id = _application_process_id(application)
    try:
        focused = subprocess.run(
            ["xdotool", "getwindowfocus"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        focused_process = subprocess.run(
            ["xdotool", "getwindowpid", focused],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        if focused.isdigit() and int(focused_process) == process_id:
            return focused
    except (subprocess.CalledProcessError, ValueError):
        pass
    completed = subprocess.run(
        [
            "xdotool",
            "search",
            "--onlyvisible",
            "--pid",
            str(process_id),
            "--class",
            "krita",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    window_ids = [line.strip() for line in completed.stdout.splitlines() if line.strip()]
    if len(window_ids) != 1 or not window_ids[0].isdigit():
        raise RuntimeError(
            f"expected one visible Krita window for pid {process_id}, got {window_ids!r}"
        )
    subprocess.run(
        ["xdotool", "windowfocus", "--sync", window_ids[0]],
        check=True,
    )
    return window_ids[0]


def _key_sequence(value: str, application: Any | None = None) -> None:
    if not value or len(value) > 64 or re.fullmatch(r"[A-Za-z0-9_+\-]+", value) is None:
        raise ValueError("invalid bounded key sequence")
    command = ["xdotool", "key"]
    if application is not None:
        command.extend(["--window", _focus_application_window(application)])
    command.extend(["--clearmodifiers", value])
    subprocess.run(
        command,
        check=True,
    )


def execute_plan(
    application: Any,
    plan: dict[str, Any],
    dynamic_nodes: list[Any] | None = None,
    dynamic_events: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    steps = plan.get("steps")
    if not isinstance(steps, list) or not 1 <= len(steps) <= 50:
        raise ValueError("plan must contain 1..50 steps")
    node_index = _NodeIndex(application, dynamic_nodes)
    results = []
    async_actions: list[dict[str, Any]] = []
    dynamic_events = dynamic_events if dynamic_events is not None else []

    def resolve(selector: dict[str, Any], timeout: float) -> Any:
        if selector.get("search_scope") == "visible_application":
            return _find_unique_visible(application, selector, timeout)
        if selector.get("search_scope") == "collection":
            collection_root_selector = selector.get("collection_root")
            collection_root = application
            if isinstance(collection_root_selector, dict):
                collection_root = _find_unique(
                    node_index, collection_root_selector, timeout
                )
            return _find_unique_collection(collection_root, selector, timeout)
        return _find_unique(node_index, selector, timeout)

    for step_index, step in enumerate(steps, start=1):
        operation = step.get("op")
        print(
            json.dumps(
                {"step": step_index, "op": operation, "phase": "before"},
                sort_keys=True,
            ),
            flush=True,
        )
        if operation == "sleep":
            seconds = float(step.get("seconds", 0))
            if not 0 <= seconds <= 5:
                raise ValueError("sleep must be in [0, 5]")
            time.sleep(seconds)
            results.append({"index": step_index, "op": operation, "seconds": seconds})
            print(
                json.dumps(
                    {"step": step_index, "op": operation, "phase": "after"},
                    sort_keys=True,
                ),
                flush=True,
            )
            continue
        if operation == "key":
            event_start = len(dynamic_events)
            _key_sequence(step["sequence"], application)
            time.sleep(0.1)
            results.append(
                {
                    "index": step_index,
                    "op": operation,
                    "sequence": step["sequence"],
                    "focus_events": dynamic_events[event_start:],
                }
            )
            print(
                json.dumps(
                    {"step": step_index, "op": operation, "phase": "after"},
                    sort_keys=True,
                ),
                flush=True,
            )
            continue
        if operation == "inventory":
            records = _named_inventory(
                application, int(step.get("maximum_records", 10000))
            )
            results.append(
                {
                    "index": step_index,
                    "op": operation,
                    "record_count": len(records),
                    "records": records,
                }
            )
            print(
                json.dumps(
                    {
                        "step": step_index,
                        "op": operation,
                        "phase": "after",
                        "record_count": len(records),
                    },
                    sort_keys=True,
                ),
                flush=True,
            )
            continue
        if operation == "numeric_inventory":
            records = []
            for node in _walk_visible(application):
                role, _name, _description = _basic_identity(node)
                if role in {"spin button", "slider"}:
                    records.append(_record(node))
            results.append({"index": step_index, "op": operation, "record_count": len(records), "records": records})
            print(json.dumps({"step": step_index, "op": operation, "phase": "after", "record_count": len(records)}, sort_keys=True), flush=True)
            continue
        if operation == "control_inventory":
            records = []
            for node in _walk_visible(application):
                role, _name, _description = _basic_identity(node)
                if role in {"check box", "push button", "spin button", "text", "label"}:
                    record = _record(node)
                    if record["name"] or record["description"]:
                        records.append(record)
            results.append({"index": step_index, "op": operation, "record_count": len(records), "records": records})
            print(json.dumps({"step": step_index, "op": operation, "phase": "after", "record_count": len(records)}, sort_keys=True), flush=True)
            continue
        if operation == "relation_click":
            if step.get("coordinate_basis") != "named_relation_extents":
                raise ValueError("relation click requires named_relation_extents basis")
            x_selector = step.get("x_selector")
            y_selector = step.get("y_selector")
            if not isinstance(x_selector, dict) or not isinstance(y_selector, dict):
                raise ValueError("relation click requires x_selector and y_selector")
            timeout = float(step.get("timeout_seconds", DEFAULT_SELECTOR_TIMEOUT_SECONDS))
            if not 0.1 <= timeout <= 90:
                raise ValueError("selector timeout must be in [0.1, 90]")
            x_accessible = resolve(x_selector, timeout)
            y_accessible = resolve(y_selector, timeout)
            x_before = _record(x_accessible)
            y_before = _record(y_accessible)
            if x_before["extents"] is None or y_before["extents"] is None:
                raise RuntimeError("relation selector has no component extents")
            point = _relation_point(
                x_before["extents"],
                y_before["extents"],
                float(step.get("x_ratio", 0.5)),
                float(step.get("y_ratio", 0.5)),
            )
            if step.get("pointer_backend", "xdotool") != "xdotool":
                raise ValueError("relation click currently requires xdotool backend")
            button = int(step.get("button", 1))
            if button not in {1, 3}:
                raise ValueError("pointer click button must be 1 or 3")
            subprocess.run(
                ["xdotool", "mousemove", "--sync", str(point[0]), str(point[1])],
                check=True,
            )
            subprocess.run(["xdotool", "click", str(button)], check=True)
            results.append(
                {
                    "index": step_index,
                    "op": operation,
                    "coordinate_basis": "named_relation_extents",
                    "x_selector": x_selector,
                    "y_selector": y_selector,
                    "x_before": x_before,
                    "y_before": y_before,
                    "point": list(point),
                }
            )
            print(
                json.dumps(
                    {"step": step_index, "op": operation, "phase": "after"},
                    sort_keys=True,
                ),
                flush=True,
            )
            continue
        if operation == "await_async":
            timeout = float(step.get("timeout_seconds", 15))
            if not 0.1 <= timeout <= 30:
                raise ValueError("async timeout must be in [0.1, 30]")
            deadline = time.monotonic() + timeout
            for pending in async_actions:
                pending["thread"].join(max(0.0, deadline - time.monotonic()))
                if pending["thread"].is_alive():
                    raise TimeoutError(
                        f"async action from step {pending['step']} did not complete"
                    )
                if pending["errors"]:
                    error = pending["errors"][0]
                    if not (
                        pending["allow_modal_timeout"]
                        and _allowed_modal_timeout(error)
                    ):
                        raise RuntimeError(
                            f"async action from step {pending['step']} failed: "
                            f"{error}"
                        )
            async_actions.clear()
            results.append(
                {"index": step_index, "op": operation, "completed": True}
            )
            print(
                json.dumps(
                    {"step": step_index, "op": operation, "phase": "after"},
                    sort_keys=True,
                ),
                flush=True,
            )
            continue
        selector = step.get("selector")
        if not isinstance(selector, dict):
            raise ValueError(f"step {step_index} requires selector")
        timeout = float(step.get("timeout_seconds", DEFAULT_SELECTOR_TIMEOUT_SECONDS))
        if not 0.1 <= timeout <= 90:
            raise ValueError("selector timeout must be in [0.1, 90]")
        accessible = resolve(selector, timeout)
        before = _record(accessible)
        if operation == "invoke":
            try:
                _invoke(accessible, step["action"])
            except Exception as error:
                raise RuntimeError(
                    f"step {step_index} action failed for {selector!r}: {error}"
                ) from error
        elif operation == "invoke_async":
            errors: list[Exception] = []

            def _run_action() -> None:
                try:
                    _invoke(accessible, step["action"])
                except Exception as error:
                    errors.append(error)

            thread = threading.Thread(target=_run_action, daemon=True)
            thread.start()
            async_actions.append(
                {
                    "step": step_index,
                    "thread": thread,
                    "errors": errors,
                    "allow_modal_timeout": bool(
                        step.get("allow_modal_timeout", False)
                    ),
                }
            )
        elif operation == "set_text":
            _set_text(accessible, step["value"])
        elif operation == "pointer_drag":
            if step.get("coordinate_basis") != "selector_extents":
                raise ValueError("pointer drag requires selector_extents basis")
            _pointer_drag(
                accessible,
                step["start_ratios"],
                step["end_ratios"],
                int(step.get("duration_ms", 400)),
                step.get("pointer_backend", "atspi"),
            )
        elif operation == "pointer_click":
            if step.get("coordinate_basis") != "selector_extents":
                raise ValueError("pointer click requires selector_extents basis")
            _pointer_click(
                accessible,
                step["ratios"],
                step.get("pointer_backend", "atspi"),
                int(step.get("button", 1)),
            )
        elif operation == "select":
            _select_accessible(accessible)
        elif operation == "assert_state":
            required = set(step.get("states", []))
            if not required.issubset(set(before["states"])):
                raise AssertionError(
                    f"missing states {sorted(required - set(before['states']))}: {before!r}"
                )
        elif operation != "snapshot":
            raise ValueError(f"unsupported operation: {operation!r}")
        results.append(
            {
                "index": step_index,
                "op": operation,
                "selector": selector,
                "action": step.get("action"),
                "before": before,
            }
        )
        print(
            json.dumps(
                {"step": step_index, "op": operation, "phase": "after"},
                sort_keys=True,
            ),
            flush=True,
        )
    if async_actions and not plan.get("allow_pending_async", False):
        raise RuntimeError("plan ended with pending async actions; add await_async")
    return results


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--application-name", default="Krita")
    parser.add_argument("--wait-seconds", type=float, default=60)
    parser.add_argument("--settle-seconds", type=float, default=0)
    args = parser.parse_args()
    if not args.plan.is_file():
        parser.error("plan does not exist")
    if not args.output.is_absolute() or args.output.suffix.lower() != ".json":
        parser.error("output must be an absolute fresh .json path")
    if args.output.exists() or not args.output.parent.is_dir():
        parser.error("output must be fresh and its parent must exist")
    if not 1 <= args.wait_seconds <= 120:
        parser.error("wait seconds must be in [1, 120]")
    if not 0 <= args.settle_seconds <= 30:
        parser.error("settle seconds must be in [0, 30]")
    plan = json.loads(args.plan.read_text(encoding="utf-8"))
    _audit_plan(plan)

    import pyatspi

    dynamic_nodes: list[Any] = []
    dynamic_events: list[dict[str, Any]] = []

    def _listener(event: Any) -> None:
        event_type = str(getattr(event, "type", ""))
        if event_type.endswith("state-changed:focused") and bool(
            getattr(event, "detail1", False)
        ):
            source = getattr(event, "source", None)
            if source is not None:
                role, name, description = _basic_identity(source)
                dynamic_events.append(
                    {
                        "type": event_type,
                        "role": role,
                        "name": name,
                        "description": description,
                    }
                )
        if len(dynamic_nodes) >= 20000:
            return
        candidate = getattr(event, "any_data", None)
        if candidate is None or not hasattr(candidate, "getRoleName"):
            return
        dynamic_nodes.append(candidate)

    pyatspi.Registry.registerEventListener(_listener, "object:children-changed")
    pyatspi.Registry.registerEventListener(_listener, "object:state-changed:focused")
    try:
        application = _find_application(args.application_name, args.wait_seconds)
        time.sleep(args.settle_seconds)
        results = execute_plan(application, plan, dynamic_nodes, dynamic_events)
    finally:
        pyatspi.Registry.deregisterEventListener(_listener, "object:children-changed")
        pyatspi.Registry.deregisterEventListener(
            _listener, "object:state-changed:focused"
        )
    report = {
        "schema_version": "krita_gui_driver_result_v1",
        "recorded_at": datetime.now(timezone.utc).isoformat(),
        "application": args.application_name,
        "plan_id": plan.get("plan_id", "unnamed"),
        "step_count": len(results),
        "results": results,
    }
    args.output.write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(json.dumps({"plan_id": report["plan_id"], "step_count": len(results)}))


if __name__ == "__main__":
    main()
