from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any


def _tokens(data: bytes):
    index = 0
    while index < len(data):
        while index < len(data) and chr(data[index]).isspace():
            index += 1
        if index < len(data) and data[index] == ord("#"):
            newline = data.find(b"\n", index)
            index = len(data) if newline < 0 else newline + 1
            continue
        start = index
        while index < len(data) and not chr(data[index]).isspace():
            index += 1
        if start < index:
            yield data[start:index], index


def observe_ppm(path: str | Path) -> dict[str, Any]:
    source = Path(path)
    data = source.read_bytes()
    iterator = iter(_tokens(data))
    magic, _ = next(iterator)
    width_token, _ = next(iterator)
    height_token, _ = next(iterator)
    max_token, header_end = next(iterator)
    width, height, maximum = int(width_token), int(height_token), int(max_token)
    if magic not in {b"P3", b"P6"} or maximum != 255:
        raise ValueError("observer supports only 8-bit P3/P6 PPM")
    if magic == b"P3":
        values = [int(token) for token, _ in iterator]
    else:
        cursor = header_end
        while cursor < len(data) and chr(data[cursor]).isspace():
            cursor += 1
        values = list(data[cursor:])
    if len(values) != width * height * 3:
        raise ValueError(f"PPM pixel payload size mismatch: {len(values)}")
    pixels = [tuple(values[index:index + 3]) for index in range(0, len(values), 3)]
    rows = [pixels[index * width:(index + 1) * width] for index in range(height)]
    canonical = bytes(value for pixel in pixels for value in pixel)
    return {
        "schema_version": "gimp_ppm_pixel_grid_observation_v1",
        "width": width,
        "height": height,
        "pixel_sha256": hashlib.sha256(canonical).hexdigest(),
        "rows": [[list(pixel) for pixel in row] for row in rows],
    }
