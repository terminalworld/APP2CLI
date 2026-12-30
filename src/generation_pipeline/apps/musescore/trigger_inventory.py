from __future__ import annotations

from pathlib import Path
import re
from typing import Any
import xml.etree.ElementTree as ET

from generation_pipeline.apps.musescore.source_model import (
    iter_direct_braces,
    line_number,
    matching_brace,
    stable_id,
)


_STRING_RE = re.compile(r'"((?:\\.|[^"\\])*)"')


def _default_shortcuts(root: Path) -> dict[str, list[str]]:
    path = root / "mscore/data/shortcuts.xml"
    if not path.is_file():
        return {}
    document = ET.parse(path)
    result: dict[str, list[str]] = {}
    for record in document.getroot().findall("SC"):
        key = record.findtext("key")
        sequences = [
            str(node.text).strip()
            for node in record.findall("seq")
            if node.text and str(node.text).strip()
        ]
        if key:
            result[str(key)] = sequences
    return result


def inventory_musescore_triggers(source_root: str | Path) -> dict[str, Any]:
    root = Path(source_root).resolve()
    path = root / "mscore/shortcut.cpp"
    text = path.read_text(encoding="utf-8")
    marker = "Shortcut Shortcut::_sc[]"
    marker_offset = text.index(marker)
    opening = text.index("{", marker_offset)
    closing = matching_brace(text, opening)
    shortcuts = _default_shortcuts(root)
    records = []
    for child_opening, child_closing in iter_direct_braces(text, opening, closing):
        entry = text[child_opening : child_closing + 1]
        strings = _STRING_RE.findall(entry)
        if not strings:
            continue
        action = strings[0]
        labels = [value for value in strings[1:] if value != "action"]
        prefix = entry[1 : entry.find(f'"{action}"')]
        prefix_fields = [item.strip() for item in prefix.split(",") if item.strip()]
        line = line_number(text, child_opening)
        records.append(
            {
                "trigger_id": stable_id("musescore.trigger", "mscore/shortcut.cpp", line, action),
                "action_code": action,
                "trigger_kind": "central_shortcut_qaction_registry",
                "widget_scope": prefix_fields[0] if prefix_fields else None,
                "state_expression": ",".join(prefix_fields[1:]) if len(prefix_fields) > 1 else None,
                "labels": labels[:3],
                "default_shortcuts": shortcuts.get(action, []),
                "path": "mscore/shortcut.cpp",
                "line": line,
                "source_order": len(records) + 1,
            }
        )
    duplicate_codes = sorted(
        code for code in {record["action_code"] for record in records}
        if sum(item["action_code"] == code for item in records) > 1
    )
    return {
        "schema_version": "musescore_raw_gui_trigger_inventory_v1",
        "source_root": str(root),
        "trigger_count": len(records),
        "unique_action_code_count": len({record["action_code"] for record in records}),
        "duplicate_action_codes": duplicate_codes,
        "records": records,
        "controls": {"target_inputs": 0, "case_specific_rules": 0},
    }
