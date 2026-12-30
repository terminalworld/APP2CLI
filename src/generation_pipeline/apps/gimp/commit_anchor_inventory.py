from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from generation_pipeline.apps.gimp.source_model import extract_functions, function_calls, stable_id


_MUTATION_RE = re.compile(
    r"^gimp_(?:image|item|drawable|layer|channel|selection|path|vectors|text_layer)_"
    r"(?:flip|rotate|resize|scale|crop|duplicate|remove|add|insert|reorder|merge|flatten|"
    r"set|convert|transform|stroke|fill|clear|offset|anchor|raise|lower)",
    re.IGNORECASE,
)
_UNDO = {"gimp_image_undo_group_start", "gimp_image_undo_group_end", "gimp_image_undo_push"}


def inventory_gimp_commit_anchors(source_root: str | Path) -> dict[str, Any]:
    records = []
    for function in extract_functions(source_root):
        for call in function_calls(function):
            token = str(call["token"])
            if token in _UNDO:
                role = "undo_or_transaction"
            elif _MUTATION_RE.match(token):
                role = "primary_mutation"
            else:
                continue
            records.append(
                {
                    "anchor_id": stable_id("gimp.commit", function.path, call["line"], function.symbol, token, call["expression"]),
                    "call": token,
                    "expression": call["expression"],
                    "control_role": role,
                    "function": function.symbol,
                    "function_start_line": function.start_line,
                    "function_end_line": function.end_line,
                    "path": function.path,
                    "line": call["line"],
                }
            )
    return {
        "schema_version": "gimp_commit_anchor_inventory_v1",
        "anchor_count": len(records),
        "primary_anchor_count": sum(record["control_role"] == "primary_mutation" for record in records),
        "undo_anchor_count": sum(record["control_role"] == "undo_or_transaction" for record in records),
        "records": records,
        "controls": {"target_inputs": 0, "case_specific_rules": 0},
    }
