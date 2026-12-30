from __future__ import annotations

from pathlib import Path
import re
from typing import Any

from generation_pipeline.apps.musescore.source_model import (
    calls_in_text,
    iter_direct_braces,
    line_number,
    matching_brace,
    stable_id,
)


_STRING_RE = re.compile(r'"((?:\\.|[^"\\])*)"')


def _vector_slices(root: Path, relative: str) -> list[dict[str, Any]]:
    text = (root / relative).read_text(encoding="utf-8")
    records = []
    cursor = 0
    while True:
        marker = text.find("cmdList {", cursor)
        if marker < 0:
            break
        opening = text.find("{", marker)
        closing = matching_brace(text, opening)
        for child_opening, child_closing in iter_direct_braces(text, opening, closing):
            entry = text[child_opening : child_closing + 1]
            lambda_marker = entry.find("[](")
            if lambda_marker < 0:
                continue
            action_codes = _STRING_RE.findall(entry[:lambda_marker])
            lambda_opening = entry.find("{", lambda_marker)
            if not action_codes or lambda_opening < 0:
                continue
            lambda_closing = matching_brace(entry, lambda_opening)
            body = entry[lambda_opening + 1 : lambda_closing]
            start_line = line_number(text, child_opening)
            calls = calls_in_text(body, base_line=start_line)
            records.append(
                {
                    "dispatch_id": stable_id("musescore.dispatch", relative, start_line, ",".join(action_codes)),
                    "action_codes": action_codes,
                    "path": relative,
                    "start_line": start_line,
                    "end_line": line_number(text, child_closing),
                    "calls": calls,
                    "body": body,
                }
            )
        cursor = closing + 1
    return records


def inventory_musescore_dispatch(source_root: str | Path) -> dict[str, Any]:
    root = Path(source_root).resolve()
    records = []
    for relative in ("mscore/scoreview.cpp", "libmscore/cmd.cpp"):
        records.extend(_vector_slices(root, relative))
    by_action = {}
    for record in records:
        for action_code in record["action_codes"]:
            by_action.setdefault(action_code, []).append(record["dispatch_id"])
    return {
        "schema_version": "musescore_dispatch_slice_inventory_v1",
        "dispatch_slice_count": len(records),
        "bound_action_code_count": len(by_action),
        "ambiguous_action_codes": sorted(code for code, ids in by_action.items() if len(ids) != 1),
        "records": records,
        "controls": {"target_inputs": 0, "case_specific_rules": 0},
    }
