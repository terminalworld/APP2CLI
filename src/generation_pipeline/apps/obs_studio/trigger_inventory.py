from __future__ import annotations

from pathlib import Path
import re
from typing import Any, Iterable
import xml.etree.ElementTree as ET

from generation_pipeline.apps.obs_studio.source_model import (
    ObsSourceFunction,
    extract_functions,
    matching_parenthesis,
    stable_id,
)


_CONNECT_RE = re.compile(r"\bconnect\s*\((?P<body>[^;]{1,1600})\)\s*;", re.S)
_CALLBACK_RE = re.compile(r"&(?P<symbol>[A-Za-z_]\w*(?:::[A-Za-z_]\w*)+)")
_SIGNAL_RE = re.compile(r"&(?P<signal>[A-Za-z_]\w*::(?:triggered|clicked|activated|toggled|accepted|rejected|currentIndexChanged|itemActivated|itemDoubleClicked|editingFinished|textChanged))")
_LABEL_RE = re.compile(r"(?:QTStr|QT_UTF8|tr|T|obs_module_text)\s*\(\s*\"(?P<label>[^\"]+)\"")
_ADD_ACTION_RE = re.compile(r"\b(?:addAction|addMenu|addButton|addItem)\s*\((?P<body>[^;]{1,1200})\)\s*;", re.S)
_AUTO_SLOT_RE = re.compile(r"^on_.+_(?:clicked|triggered|activated|toggled|accepted|rejected)$")
_LAMBDA_RE = re.compile(r"\[[^\]]*\]\s*(?:\([^)]*\))?\s*\{(?P<body>.*)\}\s*$", re.S)
_BODY_CALL_RE = re.compile(r"(?<![\w])(?P<token>[A-Za-z_]\w*(?:(?:::|->|\.)[A-Za-z_]\w*)*)\s*\(")
_BODY_NONCALLS = {"if", "for", "while", "switch", "return", "emit", "connect"}


def _call_statements(text: str, name: str):
    pattern = re.compile(rf"\b{re.escape(name)}\s*\(")
    for match in pattern.finditer(text):
        opening = text.find("(", match.start(), match.end())
        closing = matching_parenthesis(text, opening)
        if closing <= opening or closing - match.start() > 4000:
            continue
        end = closing + 1
        while end < len(text) and text[end].isspace():
            end += 1
        if end >= len(text) or text[end] != ";":
            continue
        yield match.start(), end + 1, text[match.start() : end + 1], text[opening + 1 : closing]


def _line(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def _label(text: str) -> str | None:
    match = _LABEL_RE.search(text)
    return match.group("label") if match else None


def _function_for_offset(
    functions: Iterable[ObsSourceFunction], path: str, line: int
) -> ObsSourceFunction | None:
    candidates = [
        function
        for function in functions
        if function.path == path and function.start_line <= line <= function.end_line
    ]
    return min(candidates, key=lambda item: item.end_line - item.start_line) if candidates else None


def _ui_text(element: ET.Element) -> str | None:
    for property_element in element.findall("property"):
        if property_element.get("name") not in {"text", "title", "toolTip"}:
            continue
        string = property_element.find("string")
        if string is not None and string.text:
            return string.text.strip()
    return None


def inventory_obs_gui_triggers(source_root: str | Path) -> dict[str, Any]:
    root = Path(source_root).resolve()
    functions, texts = extract_functions(root)
    records: list[dict[str, Any]] = []

    for path, text in sorted(texts.items()):
        for start, end, statement, call_body in _call_statements(text, "connect"):
            line = _line(text, start)
            end_line = _line(text, end)
            callbacks = [item.group("symbol") for item in _CALLBACK_RE.finditer(statement)]
            signals = [item.group("signal") for item in _SIGNAL_RE.finditer(statement)]
            callback = callbacks[-1] if len(callbacks) >= 2 else None
            lambda_match = _LAMBDA_RE.search(call_body)
            lambda_calls = []
            if lambda_match:
                for call in _BODY_CALL_RE.finditer(lambda_match.group("body")):
                    method = re.split(r"::|->|\.", call.group("token"))[-1]
                    if method not in _BODY_NONCALLS:
                        lambda_calls.append(
                            {"token": call.group("token"), "method": method}
                        )
            if not callback and not signals:
                continue
            enclosing = _function_for_offset(functions, path, line)
            records.append(
                {
                    "trigger_id": stable_id("obs_trigger", "connect", path, line, statement),
                    "kind": "qt_signal_connection",
                    "path": path,
                    "line": line,
                    "end_line": end_line,
                    "public_label": _label(statement),
                    "signal": signals[0] if signals else None,
                    "callback_symbol": callback,
                    "callback_method": callback.rsplit("::", 1)[-1] if callback else None,
                    "callback_candidates": lambda_calls,
                    "enclosing_function": enclosing.symbol if enclosing else None,
                    "source": " ".join(statement.split()),
                }
            )
        for match in _ADD_ACTION_RE.finditer(text):
            statement = match.group(0)
            callback_match = list(_CALLBACK_RE.finditer(statement))
            label = _label(statement)
            if not callback_match and not label:
                continue
            line = _line(text, match.start())
            end_line = _line(text, match.end())
            callback = callback_match[-1].group("symbol") if callback_match else None
            enclosing = _function_for_offset(functions, path, line)
            records.append(
                {
                    "trigger_id": stable_id("obs_trigger", "action", path, line, statement),
                    "kind": "qt_action_registration",
                    "path": path,
                    "line": line,
                    "end_line": end_line,
                    "public_label": label,
                    "signal": None,
                    "callback_symbol": callback,
                    "callback_method": callback.rsplit("::", 1)[-1] if callback else None,
                    "callback_candidates": [],
                    "enclosing_function": enclosing.symbol if enclosing else None,
                    "source": " ".join(statement.split()),
                }
            )

    for function in functions:
        if _AUTO_SLOT_RE.match(function.method):
            records.append(
                {
                    "trigger_id": stable_id(
                        "obs_trigger", "auto_slot", function.path, function.start_line, function.symbol
                    ),
                    "kind": "qt_auto_slot",
                    "path": function.path,
                    "line": function.start_line,
                    "end_line": function.start_line,
                    "public_label": None,
                    "signal": function.method.rsplit("_", 1)[-1],
                    "callback_symbol": function.symbol,
                    "callback_method": function.method,
                    "callback_candidates": [],
                    "enclosing_function": function.symbol,
                    "source": function.symbol,
                }
            )

    for ui_path in sorted((root / "frontend").rglob("*.ui")):
        relative = ui_path.relative_to(root).as_posix()
        try:
            tree = ET.parse(ui_path)
        except ET.ParseError:
            continue
        ui_root = tree.getroot()
        connected_senders: set[str] = set()
        for connection in ui_root.findall(".//connection"):
            sender = (connection.findtext("sender") or "").strip()
            signal = (connection.findtext("signal") or "").strip()
            receiver = (connection.findtext("receiver") or "").strip()
            slot = (connection.findtext("slot") or "").strip()
            connected_senders.add(sender)
            records.append(
                {
                    "trigger_id": stable_id(
                        "obs_trigger", "ui_connection", relative, sender, signal, receiver, slot
                    ),
                    "kind": "qt_ui_connection",
                    "path": relative,
                    "line": None,
                    "end_line": None,
                    "public_label": None,
                    "signal": signal,
                    "sender": sender,
                    "receiver": receiver,
                    "callback_symbol": None,
                    "callback_method": slot.split("(", 1)[0] or None,
                    "callback_candidates": [],
                    "enclosing_function": None,
                    "source": f"{sender}.{signal} -> {receiver}.{slot}",
                }
            )
        for tag in ("action", "widget"):
            for element in ui_root.findall(f".//{tag}"):
                name = element.get("name") or ""
                class_name = element.get("class") or ""
                interactive = tag == "action" or class_name in {
                    "QPushButton", "QToolButton", "QComboBox", "QLineEdit", "QListWidget",
                    "QTreeView", "QTableView", "QCheckBox", "QRadioButton", "QSlider",
                }
                if not interactive or not name or name in connected_senders:
                    continue
                records.append(
                    {
                        "trigger_id": stable_id("obs_trigger", "ui_control", relative, tag, name),
                        "kind": "qt_ui_control",
                        "path": relative,
                        "line": None,
                        "end_line": None,
                        "public_label": _ui_text(element),
                        "signal": None,
                        "sender": name,
                        "receiver": None,
                        "callback_symbol": None,
                        "callback_method": None,
                        "callback_candidates": [],
                        "enclosing_function": None,
                        "source": f"<{tag} name={name!r} class={class_name!r}>",
                    }
                )

    deduplicated = {record["trigger_id"]: record for record in records}
    ordered = sorted(
        deduplicated.values(),
        key=lambda item: (item["path"], item["line"] or 0, item["trigger_id"]),
    )
    return {
        "schema_version": "obs_gui_trigger_inventory_v1",
        "source_root": ".",
        "trigger_count": len(ordered),
        "records": ordered,
        "controls": {
            "target_inputs": 0,
            "dynamic_results": 0,
            "case_specific_rules": 0,
        },
    }
