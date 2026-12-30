from __future__ import annotations

from pathlib import Path
import re
from typing import Any

from generation_pipeline.apps.musescore.source_model import extract_functions, function_calls, stable_id


_COMMIT_METHOD_RE = re.compile(
    r"^(?:undo\w+|addElement|removeElement|addPitch|setPitch|setTpc\w*|"
    r"insertMeasure|deleteMeasures|insertTime|removeTime|changeProperty|"
    r"addLyrics|addArticulation|transpose\w*|cmdAdd\w+|cmdDelete\w+|"
    r"cmdInsert\w+|cmdRemove\w+|cmdChange\w+|cmdToggle\w+|cmdSet\w+|"
    r"cmdReset\w+|cmdExchange\w+|cmdExplode|cmdImplode)$",
    re.IGNORECASE,
)

_UNDO_CONTROL_METHODS = {
    "undo",
    "redo",
    "undoredo",
    "undostack",
    "undoaction",
    "redoaction",
}


def inventory_musescore_commit_anchors(source_root: str | Path) -> dict[str, Any]:
    functions = extract_functions(source_root)
    records = []
    for function in functions:
        for call in function_calls(function):
            method = str(call["method"])
            token = str(call["token"])
            if not _COMMIT_METHOD_RE.match(method):
                continue
            control_role = (
                "undo_or_transaction"
                if method.lower() in _UNDO_CONTROL_METHODS
                else "primary_mutation"
            )
            records.append(
                {
                    "anchor_id": stable_id(
                        "musescore.commit",
                        function.path,
                        call["line"],
                        function.symbol,
                        method,
                    ),
                    "call": method,
                    "token": token,
                    "expression": call["expression"],
                    "control_role": control_role,
                    "function": function.symbol,
                    "function_method": function.method,
                    "function_start_line": function.start_line,
                    "function_end_line": function.end_line,
                    "path": function.path,
                    "line": call["line"],
                }
            )
    return {
        "schema_version": "musescore_commit_anchor_inventory_v1",
        "anchor_count": len(records),
        "primary_anchor_count": sum(record["control_role"] == "primary_mutation" for record in records),
        "records": records,
        "controls": {"target_inputs": 0, "case_specific_rules": 0},
    }
