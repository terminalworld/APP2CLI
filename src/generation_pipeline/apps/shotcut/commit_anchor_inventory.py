from __future__ import annotations

from pathlib import Path
import re
from typing import Any

from generation_pipeline.apps.shotcut.source_model import extract_functions, function_calls, stable_id


_PRIMARY_RE = re.compile(
    r"^(?:setProfile|setProducer|setPlayerProfile|push|append|insert|remove|move|"
    r"addClip|removeClip|overwrite|lift|rippleDelete|addFilter|removeFilter|"
    r"setKeyframe|setProperty|saveXML|writeXML|newProject)$",
    re.IGNORECASE,
)
_TRANSACTION_RE = re.compile(r"^(?:beginMacro|endMacro|undo|redo)$", re.IGNORECASE)


def inventory_shotcut_commit_anchors(source_root: str | Path) -> dict[str, Any]:
    records = []
    for function in extract_functions(source_root):
        for call in function_calls(function):
            method = str(call["method"])
            if _PRIMARY_RE.match(method):
                role = "primary_mutation"
            elif _TRANSACTION_RE.match(method):
                role = "undo_or_transaction"
            else:
                continue
            records.append(
                {
                    "anchor_id": stable_id(
                        "shotcut.commit",
                        function.path,
                        call["line"],
                        function.symbol,
                        call["token"],
                        call["expression"],
                    ),
                    "call": method,
                    "token": call["token"],
                    "expression": call["expression"],
                    "control_role": role,
                    "function": function.symbol,
                    "function_method": function.method,
                    "function_start_line": function.start_line,
                    "function_end_line": function.end_line,
                    "path": function.path,
                    "line": call["line"],
                }
            )
    return {
        "schema_version": "shotcut_commit_anchor_inventory_v1",
        "anchor_count": len(records),
        "primary_anchor_count": sum(record["control_role"] == "primary_mutation" for record in records),
        "records": records,
        "controls": {"target_inputs": 0, "case_specific_rules": 0},
    }
