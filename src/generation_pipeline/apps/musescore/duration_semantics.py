from __future__ import annotations

import re
from typing import Any


PAD_DURATION_REGISTRY = {
    "NOTE00": {"musicxml_type": "long", "fraction": [4, 1]},
    "NOTE0": {"musicxml_type": "breve", "fraction": [2, 1]},
    "NOTE1": {"musicxml_type": "whole", "fraction": [1, 1]},
    "NOTE2": {"musicxml_type": "half", "fraction": [1, 2]},
    "NOTE4": {"musicxml_type": "quarter", "fraction": [1, 4]},
    "NOTE8": {"musicxml_type": "eighth", "fraction": [1, 8]},
    "NOTE16": {"musicxml_type": "16th", "fraction": [1, 16]},
    "NOTE32": {"musicxml_type": "32nd", "fraction": [1, 32]},
    "NOTE64": {"musicxml_type": "64th", "fraction": [1, 64]},
    "NOTE128": {"musicxml_type": "128th", "fraction": [1, 128]},
    "NOTE256": {"musicxml_type": "256th", "fraction": [1, 256]},
    "NOTE512": {"musicxml_type": "512th", "fraction": [1, 512]},
    "NOTE1024": {"musicxml_type": "1024th", "fraction": [1, 1024]},
}


def duration_semantics_from_source_packet(packet: dict[str, Any]) -> dict[str, Any]:
    tokens = {
        match.group(1)
        for expression in packet["input_variants"]
        for match in [re.search(r"Pad::(NOTE(?:00|0|1|2|4|8|16|32|64|128|256|512|1024))\b", expression)]
        if match
    }
    if len(tokens) != 1:
        raise ValueError(f"source packet must resolve one duration Pad enum, resolved={sorted(tokens)}")
    token = next(iter(tokens))
    return {"pad_enum": token, **PAD_DURATION_REGISTRY[token]}
