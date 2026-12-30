from __future__ import annotations

from pathlib import Path
import re
from typing import Any


SHORTCUT = re.compile(r'wxT\("(?P<shortcut>(?:Ctrl|Alt|Shift)(?:\+(?:Ctrl|Alt|Shift))*\+[A-Za-z0-9.]+)"\)')


def source_declared_shortcut(source_root: str | Path, action: dict[str, Any]) -> str:
    names = action.get("source_action_names")
    if not isinstance(names, list) or len(names) != 1:
        raise ValueError("shortcut repair requires one source action name")
    trigger_anchors = [
        anchor for anchor in action["source_slice"]["anchors"]
        if anchor.get("role") == "trigger"
    ]
    if len(trigger_anchors) != 1:
        raise ValueError("shortcut repair requires one trigger anchor")
    anchor = trigger_anchors[0]
    source = (Path(source_root) / anchor["path"]).read_text(encoding="utf-8")
    command = re.search(
        rf'Command\s*\(\s*wxT\("{re.escape(names[0])}"\)',
        source,
    )
    if command is None:
        raise ValueError(f"source command registration not found: {names[0]}")
    block = source[command.start() : command.start() + 900]
    next_command = re.search(r'\n\s*Command\s*\(', block[1:])
    if next_command is not None:
        block = block[: next_command.start() + 1]
    matches = SHORTCUT.findall(block)
    if len(matches) != 1:
        raise ValueError(
            f"source shortcut must resolve exactly once: action={names[0]} resolved={matches}"
        )
    return matches[0]


def xdotool_shortcut(shortcut: str) -> str:
    tokens = shortcut.split("+")
    if len(tokens) < 2 or any(not token for token in tokens):
        raise ValueError(f"invalid source shortcut: {shortcut}")
    aliases = {
        "Ctrl": "ctrl",
        "Alt": "alt",
        "Shift": "shift",
        ".": "period",
        ",": "comma",
    }
    normalized = [aliases.get(token, token.lower()) for token in tokens]
    return "+".join(normalized)
