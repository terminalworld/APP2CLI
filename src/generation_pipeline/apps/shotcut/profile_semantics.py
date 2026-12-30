from __future__ import annotations

from pathlib import Path
from typing import Any


INTEGER_FIELDS = {
    "width",
    "height",
    "progressive",
    "sample_aspect_num",
    "sample_aspect_den",
    "display_aspect_num",
    "display_aspect_den",
    "frame_rate_num",
    "frame_rate_den",
    "colorspace",
}


def read_mlt_profile(profile_root: str | Path, name: str) -> dict[str, Any]:
    if not name or "/" in name or "\\" in name or name in {".", ".."}:
        raise ValueError("profile name must be one safe leaf name")
    path = Path(profile_root) / name
    if not path.is_file():
        raise FileNotFoundError(f"MLT profile does not exist: {name}")
    values: dict[str, Any] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise ValueError(f"invalid MLT profile line: {line!r}")
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        values[key] = int(value) if key in INTEGER_FIELDS else value
    required = {"width", "height", "progressive", "frame_rate_num", "frame_rate_den"}
    if not required.issubset(values):
        raise ValueError(f"MLT profile missing required fields: {sorted(required - set(values))}")
    return {"profile_name": name, "profile_path": str(path), "values": values}


def projection_matches_profile(projection: dict[str, Any], profile: dict[str, Any]) -> bool:
    observed = projection.get("profile") or {}
    expected = profile["values"]
    aliases = {
        "width": "width",
        "height": "height",
        "progressive": "progressive",
        "sample_aspect_num": "sample_aspect_num",
        "sample_aspect_den": "sample_aspect_den",
        "display_aspect_num": "display_aspect_num",
        "display_aspect_den": "display_aspect_den",
        "frame_rate_num": "frame_rate_num",
        "frame_rate_den": "frame_rate_den",
        "colorspace": "colorspace",
    }
    return all(str(observed.get(attribute)) == str(expected[field]) for field, attribute in aliases.items() if field in expected)
