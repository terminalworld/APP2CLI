#!/usr/bin/env python3

from __future__ import annotations

import json
from pathlib import Path
from typing import Sequence


def _parse_seed_args(arguments: Sequence[str]) -> tuple[Path, int, int]:
    if len(arguments) != 3:
        raise ValueError("expected: OUTPUT_KRA WIDTH HEIGHT")
    output = Path(arguments[0]).expanduser()
    if not output.is_absolute() or output.suffix.lower() != ".kra":
        raise ValueError("output must be an absolute .kra path")
    width = int(arguments[1])
    height = int(arguments[2])
    if not (32 <= width <= 512 and 32 <= height <= 512):
        raise ValueError("seed dimensions must be in [32, 512]")
    if output.exists():
        raise FileExistsError(output)
    if not output.parent.is_dir():
        raise FileNotFoundError(output.parent)
    return output, width, height


def _rgba_pattern(width: int, height: int, variant: int) -> bytes:
    pixels = bytearray(width * height * 4)
    for y in range(height):
        for x in range(width):
            index = (y * width + x) * 4
            if variant == 1:
                inside = width // 8 <= x < width * 5 // 8 and height // 8 <= y < height * 5 // 8
                color = (36, 96, 220, 255) if inside else (0, 0, 0, 0)
            else:
                inside = width * 3 // 8 <= x < width * 7 // 8 and height * 3 // 8 <= y < height * 7 // 8
                color = (220, 72, 48, 192) if inside else (0, 0, 0, 0)
            pixels[index : index + 4] = bytes(color)
    return bytes(pixels)


def create_seed(arguments: Sequence[str]) -> None:
    output, width, height = _parse_seed_args(arguments)
    from PyQt5.QtCore import QByteArray
    from krita import Krita, Selection

    app = Krita.instance()
    document = app.createDocument(
        width,
        height,
        "krita-reference-seed",
        "RGBA",
        "U8",
        "",
        120.0,
    )
    if document is None:
        raise RuntimeError("official API did not create a document")

    root = document.rootNode()
    for existing in list(document.topLevelNodes()):
        existing.remove()

    group = document.createGroupLayer("Group A")
    paint_a = document.createNode("Paint A", "paintlayer")
    paint_b = document.createNode("Paint B", "paintlayer")
    vector = document.createVectorLayer("Vector A")
    selection_mask = document.createSelectionMask("Selection Mask A")

    if not root.addChildNode(group, None):
        raise RuntimeError("could not add Group A")
    if not group.addChildNode(paint_a, None):
        raise RuntimeError("could not add Paint A")
    if not group.addChildNode(paint_b, paint_a):
        raise RuntimeError("could not add Paint B")
    if not paint_a.addChildNode(selection_mask, None):
        raise RuntimeError("could not add Selection Mask A")
    if not root.addChildNode(vector, group):
        raise RuntimeError("could not add Vector A")

    svg = (
        '<?xml version="1.0" standalone="no"?>'
        '<svg xmlns="http://www.w3.org/2000/svg" '
        'xmlns:krita="http://krita.org/namespaces/svg/krita" '
        f'width="{width}pt" height="{height}pt" viewBox="0 0 {width} {height}">'
        '<defs/>'
        f'<rect id="reference-rect" x="{width // 8}" y="{height // 8}" '
        f'width="{width // 3}" height="{height // 3}" '
        'fill="#35a7d8" stroke="#16324f" stroke-width="2"/>'
        '</svg>'
    )
    if len(vector.addShapesFromSvg(svg)) != 1:
        raise RuntimeError("official VectorLayer API did not create the expected shape")

    if not paint_a.setPixelData(QByteArray(_rgba_pattern(width, height, 1)), 0, 0, width, height):
        raise RuntimeError("could not write Paint A pixels")
    if not paint_b.setPixelData(QByteArray(_rgba_pattern(width, height, 2)), 0, 0, width, height):
        raise RuntimeError("could not write Paint B pixels")
    mask_selection = Selection()
    mask_selection.select(width // 4, height // 4, width // 2, height // 2, 255)
    selection_mask.setSelection(mask_selection)

    paint_a.setOpacity(224)
    paint_b.setOpacity(176)
    paint_b.setLocked(True)
    group.setCollapsed(False)
    document.setActiveNode(paint_a)
    selection = Selection()
    selection.select(width // 4, height // 4, width // 2, height // 2, 255)
    document.setSelection(selection)
    document.refreshProjection()
    document.waitForDone()
    if not document.saveAs(str(output)):
        raise RuntimeError("official API saveAs failed")
    document.waitForDone()
    if not document.close():
        raise RuntimeError("official API close failed")
    print(
        json.dumps(
            {
                "created": str(output),
                "width": width,
                "height": height,
                "top_level": ["Vector A", "Group A"],
                "group_children": ["Paint B", "Paint A"],
                "selection_mask": "Selection Mask A",
                "vector_shape": "reference-rect",
            },
            sort_keys=True,
        )
    )


def create_canvas_seed(arguments: Sequence[str]) -> None:
    output, width, height = _parse_seed_args(arguments)
    from PyQt5.QtCore import QByteArray
    from krita import Krita

    document = Krita.instance().createDocument(
        width,
        height,
        "krita-reference-canvas-seed",
        "RGBA",
        "U8",
        "",
        120.0,
    )
    if document is None:
        raise RuntimeError("official API did not create a canvas document")
    root = document.rootNode()
    for existing in list(document.topLevelNodes()):
        existing.remove()
    paint = document.createNode("Canvas Paint", "paintlayer")
    if not root.addChildNode(paint, None):
        raise RuntimeError("could not add Canvas Paint")
    if not paint.setPixelData(
        QByteArray(_rgba_pattern(width, height, 1)), 0, 0, width, height
    ):
        raise RuntimeError("could not initialize Canvas Paint")
    document.setActiveNode(paint)
    document.refreshProjection()
    document.waitForDone()
    if not document.saveAs(str(output)):
        raise RuntimeError("official API canvas saveAs failed")
    document.waitForDone()
    if not document.close():
        raise RuntimeError("official API canvas close failed")
    print(
        json.dumps(
            {
                "created": str(output),
                "width": width,
                "height": height,
                "paint_layer": "Canvas Paint",
            },
            sort_keys=True,
        )
    )


def __main__(arguments: Sequence[str]) -> None:
    create_seed(arguments)
