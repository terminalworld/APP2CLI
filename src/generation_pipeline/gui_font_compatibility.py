from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
import re
from typing import Any


def _font_token(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    tokens = re.findall(r"[a-z0-9]+", value.lower())
    return any("font" in token for token in tokens)


def checkpoints_require_font_identity(
    checkpoints: Iterable[Mapping[str, Any]],
) -> bool:
    for checkpoint in checkpoints:
        oracle = checkpoint.get("oracle")
        if not isinstance(oracle, Mapping):
            continue
        for field in ("kind", "observer", "projection"):
            if _font_token(oracle.get(field)):
                return True
        arguments = oracle.get("arguments", [])
        if isinstance(arguments, list):
            for argument in arguments:
                if isinstance(argument, Mapping) and _font_token(
                    argument.get("name")
                ):
                    return True
    return False


def select_font_for_codepoint(
    *,
    requested_family: str,
    codepoint: str,
    fallback_families: Iterable[str],
    font_identity_required: bool,
    apply_and_observe: Callable[[str, str], Mapping[str, Any]],
) -> dict[str, Any]:
    normalized_codepoint = codepoint.removeprefix("U+").upper()
    families = [requested_family]
    families.extend(
        family
        for family in fallback_families
        if family and family != requested_family
    )
    attempts: list[dict[str, Any]] = []
    for index, family in enumerate(dict.fromkeys(families)):
        observation = dict(apply_and_observe(family, normalized_codepoint))
        supported = observation.get("supported") is True
        attempts.append(
            {
                "family": family,
                "supported": supported,
                "observation": observation,
            }
        )
        if supported:
            return {
                "schema_version": 1,
                "status": "exact" if index == 0 else "adapted",
                "requested_family": requested_family,
                "selected_family": family,
                "codepoint": normalized_codepoint,
                "font_identity_required": font_identity_required,
                "attempts": attempts,
            }
        if index == 0 and font_identity_required:
            return {
                "schema_version": 1,
                "status": "blocked_font_identity_required",
                "requested_family": requested_family,
                "selected_family": None,
                "codepoint": normalized_codepoint,
                "font_identity_required": True,
                "attempts": attempts,
            }

    return {
        "schema_version": 1,
        "status": "unsupported",
        "requested_family": requested_family,
        "selected_family": None,
        "codepoint": normalized_codepoint,
        "font_identity_required": font_identity_required,
        "attempts": attempts,
    }
