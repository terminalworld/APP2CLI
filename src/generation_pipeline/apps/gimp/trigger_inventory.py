from __future__ import annotations

from pathlib import Path
import re
from typing import Any

from generation_pipeline.apps.gimp.source_model import (
    iter_direct_braces,
    line_number,
    matching_delimiter,
    split_arguments,
    stable_id,
)


_ARRAY_RE = re.compile(
    r"static\s+const\s+(?P<entry_type>Gimp[A-Za-z]+ActionEntry)\s+"
    r"(?P<array>[A-Za-z_]\w*)\s*\[\s*\]\s*=\s*\{"
)
_ADD_RE = re.compile(r"gimp_action_group_add_[A-Za-z_]+_actions\s*\(")
_STRING_RE = re.compile(r'"((?:\\.|[^"\\])*)"')
_CALLBACK_RE = re.compile(r"\b([A-Za-z_]\w*_cmd_callback)\b")
_ENUM_RE = re.compile(r"\b(GIMP_(?!(?:ICON|HELP)_)[A-Z0-9_]+)\b")


def _array_callbacks(text: str) -> dict[str, dict[str, Any]]:
    result = {}
    for match in _ADD_RE.finditer(text):
        opening = text.find("(", match.start(), match.end())
        closing = matching_delimiter(text, opening, "(", ")")
        arguments = split_arguments(text[opening + 1 : closing])
        arrays = [value for value in arguments if re.fullmatch(r"[A-Za-z_]\w*_actions", value)]
        callbacks = [value for value in arguments if re.fullmatch(r"[A-Za-z_]\w*_cmd_callback", value)]
        if len(arrays) == 1 and len(callbacks) == 1:
            result[arrays[0]] = {
                "callback": callbacks[0],
                "start_line": line_number(text, match.start()),
                "end_line": line_number(text, closing),
            }
    return result


def _semantic_strings(entry: str, action_name: str) -> list[str]:
    strings = _STRING_RE.findall(entry)
    candidates = [
        value
        for value in strings[1:]
        if value
        and value != action_name
        and not value.startswith(("GIMP_", "<"))
        and not value.endswith("-action")
    ]
    return [value.replace("_", "") for value in candidates]


def inventory_gimp_triggers(source_root: str | Path) -> dict[str, Any]:
    root = Path(source_root).resolve()
    records = []
    for path in sorted((root / "app/actions").glob("*-actions.c")):
        relative = path.relative_to(root).as_posix()
        text = path.read_text(encoding="utf-8", errors="replace")
        array_callbacks = _array_callbacks(text)
        for match in _ARRAY_RE.finditer(text):
            opening = text.find("{", match.start(), match.end())
            closing = matching_delimiter(text, opening)
            for entry_open, entry_close in iter_direct_braces(text, opening, closing):
                entry = text[entry_open : entry_close + 1]
                strings = _STRING_RE.findall(entry)
                if not strings or not re.fullmatch(r"[a-z0-9][a-z0-9_.-]+", strings[0]):
                    continue
                action_name = strings[0]
                direct_callbacks = _CALLBACK_RE.findall(entry)
                registration = array_callbacks.get(match.group("array"))
                callback = direct_callbacks[0] if len(set(direct_callbacks)) == 1 else (
                    registration["callback"] if registration else None
                )
                enum_values = _ENUM_RE.findall(entry)
                semantic_strings = _semantic_strings(entry, action_name)
                line = line_number(text, entry_open)
                menu_refs = []
                needle = f"app.{action_name}"
                for menu in sorted((root / "menus").glob("*.ui*")):
                    menu_text = menu.read_text(encoding="utf-8", errors="replace")
                    offset = menu_text.find(needle)
                    if offset >= 0:
                        menu_refs.append(
                            {
                                "path": menu.relative_to(root).as_posix(),
                                "line": line_number(menu_text, offset),
                            }
                        )
                records.append(
                    {
                        "trigger_id": stable_id("gimp.trigger", relative, line, action_name),
                        "trigger_kind": "gimp_action_registry_entry",
                        "entry_type": match.group("entry_type"),
                        "array_name": match.group("array"),
                        "action_name": action_name,
                        "display_label": semantic_strings[0] if semantic_strings else action_name,
                        "accessible_description": semantic_strings[1] if len(semantic_strings) > 1 else "",
                        "callback": callback,
                        "dispatch_registration": (
                            {"path": relative, **registration} if registration else None
                        ),
                        "typed_enum": enum_values[0] if enum_values else None,
                        "path": relative,
                        "start_line": line,
                        "end_line": line_number(text, entry_close),
                        "menu_references": menu_refs,
                        "source_order": len(records) + 1,
                    }
                )
    return {
        "schema_version": "gimp_raw_gui_trigger_inventory_v1",
        "source_root": str(root),
        "trigger_count": len(records),
        "menu_bound_count": sum(bool(record["menu_references"]) for record in records),
        "callback_bound_count": sum(bool(record["callback"]) for record in records),
        "records": records,
        "controls": {"target_inputs": 0, "expected_values": 0, "case_specific_rules": 0},
    }
