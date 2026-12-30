from __future__ import annotations

from pathlib import Path
import re
from typing import Any
import xml.etree.ElementTree as ET

from generation_pipeline.apps.shotcut.source_model import line_number, stable_id


_QML_EVENT_RE = re.compile(
    r"\bon(?P<event>Clicked|Triggered|DoubleClicked|Pressed|Released|Accepted|EditingFinished|Toggled)\s*:"
)
_PROFILE_RE = re.compile(
    r"addProfile\(group,\s*(?:tr\()?\"(?P<label>[^\"]+)\"\)?\s*,\s*\"(?P<name>[^\"]+)\"\)"
)


def _property_text(action: ET.Element, name: str) -> str | None:
    prop = action.find(f"property[@name='{name}']")
    if prop is None:
        return None
    for child in list(prop):
        if child.text and child.text.strip():
            return child.text.strip().replace("&amp;", "&").replace("&", "")
    return None


def inventory_shotcut_triggers(source_root: str | Path) -> dict[str, Any]:
    root = Path(source_root).resolve()
    records: list[dict[str, Any]] = []
    for path in sorted((root / "src").rglob("*.ui")):
        relative = path.relative_to(root).as_posix()
        text = path.read_text(encoding="utf-8", errors="replace")
        document = ET.fromstring(text)
        cursor = 0
        for action in document.findall(".//action"):
            object_name = action.get("name")
            if not object_name:
                continue
            marker = f'<action name="{object_name}"'
            offset = text.find(marker, cursor)
            if offset < 0:
                offset = text.find(marker)
            cursor = max(cursor, offset + 1)
            line = line_number(text, max(offset, 0))
            records.append(
                {
                    "trigger_id": stable_id("shotcut.trigger", relative, line, object_name),
                    "trigger_kind": "qt_ui_qaction",
                    "object_name": object_name,
                    "label": _property_text(action, "text") or object_name,
                    "shortcut": _property_text(action, "shortcut"),
                    "path": relative,
                    "line": line,
                    "source_order": len(records) + 1,
                }
            )
    for path in sorted((root / "src").rglob("*.qml")):
        relative = path.relative_to(root).as_posix()
        text = path.read_text(encoding="utf-8", errors="replace")
        for ordinal, match in enumerate(_QML_EVENT_RE.finditer(text), start=1):
            line = line_number(text, match.start())
            records.append(
                {
                    "trigger_id": stable_id("shotcut.trigger", relative, line, match.group("event"), ordinal),
                    "trigger_kind": "qml_input_handler",
                    "event": match.group("event"),
                    "path": relative,
                    "line": line,
                    "source_order": len(records) + 1,
                }
            )
    mainwindow = root / "src/mainwindow.cpp"
    text = mainwindow.read_text(encoding="utf-8", errors="replace")
    for match in _PROFILE_RE.finditer(text):
        line = line_number(text, match.start())
        records.append(
            {
                "trigger_id": stable_id("shotcut.trigger", "src/mainwindow.cpp", line, match.group("name")),
                "trigger_kind": "dynamic_qaction_profile",
                "object_name": None,
                "label": match.group("label"),
                "profile_name": match.group("name"),
                "handler_class": "MainWindow",
                "path": "src/mainwindow.cpp",
                "line": line,
                "source_order": len(records) + 1,
            }
        )
    kind_counts = {
        kind: sum(record["trigger_kind"] == kind for record in records)
        for kind in sorted({record["trigger_kind"] for record in records})
    }
    return {
        "schema_version": "shotcut_raw_gui_trigger_inventory_v1",
        "source_root": str(root),
        "trigger_count": len(records),
        "trigger_kind_counts": kind_counts,
        "records": records,
        "controls": {"target_inputs": 0, "expected_values": 0, "case_specific_rules": 0},
    }
