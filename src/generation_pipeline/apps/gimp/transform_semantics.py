from __future__ import annotations

from typing import Any


TRANSFORM_REGISTRY = {
    "GIMP_ORIENTATION_HORIZONTAL": "flip_horizontal",
    "GIMP_ORIENTATION_VERTICAL": "flip_vertical",
    "GIMP_ROTATE_DEGREES90": "rotate_clockwise_90",
    "GIMP_ROTATE_DEGREES180": "rotate_180",
    "GIMP_ROTATE_DEGREES270": "rotate_counterclockwise_90",
}


def alternate_transform_enum(transform_enum: str) -> str:
    values = list(TRANSFORM_REGISTRY)
    if transform_enum not in values:
        raise ValueError(f"unsupported transform enum: {transform_enum}")
    return values[(values.index(transform_enum) + 1) % len(values)]


def transform_pixel_grid(rows: list[list[Any]], transform_enum: str) -> list[list[Any]]:
    if not rows or not all(isinstance(row, list) and len(row) == len(rows[0]) and row for row in rows):
        raise ValueError("pixel grid must be a non-empty rectangle")
    if transform_enum not in TRANSFORM_REGISTRY:
        raise ValueError(f"unsupported transform enum: {transform_enum}")
    if transform_enum == "GIMP_ORIENTATION_HORIZONTAL":
        return [list(reversed(row)) for row in rows]
    if transform_enum == "GIMP_ORIENTATION_VERTICAL":
        return list(reversed([list(row) for row in rows]))
    if transform_enum == "GIMP_ROTATE_DEGREES90":
        return [list(row) for row in zip(*reversed(rows))]
    if transform_enum == "GIMP_ROTATE_DEGREES180":
        return [list(reversed(row)) for row in reversed(rows)]
    return [list(row) for row in reversed(list(zip(*rows)))]
