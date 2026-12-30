#!/usr/bin/env python3

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Sequence


def _parse_observer_args(arguments: Sequence[str]) -> tuple[Path, Path]:
    if len(arguments) != 2:
        raise ValueError("expected: INPUT_KRA OUTPUT_JSON")
    source = Path(arguments[0]).expanduser()
    output = Path(arguments[1]).expanduser()
    if not source.is_absolute() or source.suffix.lower() != ".kra" or not source.is_file():
        raise ValueError("input must be an existing absolute .kra path")
    if not output.is_absolute() or output.suffix.lower() != ".json":
        raise ValueError("output must be an absolute .json path")
    if output.exists():
        raise FileExistsError(output)
    if not output.parent.is_dir():
        raise FileNotFoundError(output.parent)
    return source, output


def _node_snapshot(node: Any) -> dict[str, Any]:
    snapshot = {
        "name": node.name(),
        "type": node.type(),
        "opacity": node.opacity(),
        "visible": node.visible(),
        "locked": node.locked(),
        "inherit_alpha": node.inheritAlpha(),
        "alpha_locked": node.alphaLocked(),
        "blending_mode": node.blendingMode(),
        "animated": bool(node.animated()),
        "bounds": [
            node.bounds().x(),
            node.bounds().y(),
            node.bounds().width(),
            node.bounds().height(),
        ],
        "children": [_node_snapshot(child) for child in node.childNodes()],
    }
    if node.type() == "vectorlayer" and hasattr(node, "toSvg"):
        svg = node.toSvg()
        snapshot["vector"] = {
            "shape_count": len(node.shapes()),
            "svg_sha256": hashlib.sha256(svg.encode("utf-8")).hexdigest(),
            "svg_nonempty": bool(svg.strip()),
        }
    if node.type() == "colorizemask":
        snapshot["colorize"] = {
            "show_output": bool(node.showOutput()),
            "edit_key_strokes": bool(node.editKeyStrokes()),
        }
    return snapshot


def observe(arguments: Sequence[str]) -> None:
    source, output = _parse_observer_args(arguments)
    from krita import Krita

    document = Krita.instance().openDocument(str(source))
    if document is None:
        raise RuntimeError("official API openDocument failed")
    document.waitForDone()
    width = document.width()
    height = document.height()
    projection = bytes(document.pixelData(0, 0, width, height))
    selection = document.selection()
    selection_data = b""
    selection_bounds = [0, 0, 0, 0]
    if selection is not None:
        selection_bounds = [selection.x(), selection.y(), selection.width(), selection.height()]
        selection_data = bytes(selection.pixelData(0, 0, width, height))
    report = {
        "schema_version": "krita_read_only_observer_v1",
        "input": str(source),
        "document": {
            "name": document.name(),
            "width": width,
            "height": height,
            "resolution": document.resolution(),
            "color_model": document.colorModel(),
            "color_depth": document.colorDepth(),
            "color_profile": document.colorProfile(),
            "modified": document.modified(),
        },
        "active_node": None if document.activeNode() is None else document.activeNode().name(),
        "layer_tree": [_node_snapshot(node) for node in document.topLevelNodes()],
        "selection": {
            "bounds": selection_bounds,
            "nonzero_bytes": sum(1 for value in selection_data if value),
            "sha256": hashlib.sha256(selection_data).hexdigest(),
        },
        "projection": {
            "byte_count": len(projection),
            "nonzero_bytes": sum(1 for value in projection if value),
            "sha256": hashlib.sha256(projection).hexdigest(),
        },
        "animation": {
            "frames_per_second": document.framesPerSecond(),
            "full_clip_start": document.fullClipRangeStartTime(),
            "full_clip_end": document.fullClipRangeEndTime(),
            "playback_start": document.playBackStartTime(),
            "playback_end": document.playBackEndTime(),
            "animation_length": document.animationLength(),
        },
    }
    if not document.close():
        raise RuntimeError("official API close failed")
    output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({"observed": str(source), "output": str(output)}, sort_keys=True))


def __main__(arguments: Sequence[str]) -> None:
    observe(arguments)
