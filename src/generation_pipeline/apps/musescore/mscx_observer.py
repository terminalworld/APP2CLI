from __future__ import annotations

from pathlib import Path
from typing import Any

from defusedxml import ElementTree as ET


def _text(parent: Any, name: str, default: str | None = None) -> str | None:
    value = parent.findtext(name)
    return default if value is None else value


def observe_musescore_mscx(path: str | Path) -> dict[str, Any]:
    root = ET.parse(str(path)).getroot()
    score = root.find("Score")
    if score is None:
        raise ValueError("MSCX document has no Score element")
    style = score.find("Style")
    global_autoplace_enabled = (
        _text(style, "autoplaceEnabled", "1") if style is not None else "1"
    )
    staves = []
    for staff_index, staff in enumerate(score.findall("Staff"), start=1):
        measures = []
        for measure_index, measure in enumerate(staff.findall("Measure"), start=1):
            annotations = [
                {
                    "kind": element.tag,
                    "text": _text(
                        element,
                        "text",
                        _text(element, "name", _text(element, "subtype", "")),
                    ),
                }
                for element in measure.iter()
                if element.tag
                in {
                    "RehearsalMark",
                    "StaffText",
                    "SystemText",
                    "Expression",
                    "Harmony",
                    "LayoutBreak",
                }
            ]
            events = []
            for voice_index, voice in enumerate(measure.findall("voice"), start=1):
                event_index = 0
                for element in voice:
                    if element.tag not in {"Chord", "Rest"}:
                        continue
                    event_index += 1
                    record: dict[str, Any] = {
                        "voice_index": voice_index,
                        "event_index": event_index,
                        "kind": element.tag,
                        "duration_type": _text(element, "durationType"),
                        "small": _text(element, "small", "0"),
                        "no_stem": _text(element, "noStem", "0"),
                        "stem_direction": _text(element, "StemDirection"),
                        "beam_mode": _text(element, "BeamMode"),
                        "autoplace": _text(element, "autoplace", "1"),
                        "dots": _text(element, "dots", "0"),
                        "note_type": _text(element, "noteType", "normal"),
                    }
                    if element.tag == "Chord":
                        grace_types = [
                            name
                            for name in (
                                "acciaccatura",
                                "appoggiatura",
                                "grace4",
                                "grace16",
                                "grace32",
                                "grace8after",
                                "grace16after",
                                "grace32after",
                            )
                            if element.find(name) is not None
                        ]
                        record["grace_type"] = grace_types[0] if grace_types else None
                        record["notes"] = [
                            {
                                "pitch": _text(note, "pitch"),
                                "tpc": _text(note, "tpc"),
                                "head": _text(note, "head", "normal"),
                                "fixed": _text(note, "fixed", "0"),
                                "fixed_line": _text(note, "fixedLine", "0"),
                                "play": _text(note, "play", "1"),
                                "visible": _text(note, "visible", "1"),
                                "mirror": _text(note, "mirror", "auto"),
                                "symbols": [
                                    {
                                        "name": _text(symbol, "name"),
                                        "sym": _text(symbol, "sym"),
                                    }
                                    for symbol in note.findall("Symbol")
                                ],
                                "autoplace": _text(note, "autoplace", "1"),
                            }
                            for note in element.findall("Note")
                        ]
                    events.append(record)
            beams = [
                {"stem_direction": _text(beam, "StemDirection")}
                for beam in measure.iter("Beam")
            ]
            spanners = []
            for spanner in measure.iter("Spanner"):
                semantic = next(
                    (
                        child
                        for child in spanner
                        if child.tag not in {"next", "prev", "Segment"}
                    ),
                    None,
                )
                spanners.append(
                    {
                        "type": str(spanner.get("type", semantic.tag if semantic is not None else "")),
                        "subtype": _text(semantic, "subtype") if semantic is not None else None,
                    }
                )
            measures.append(
                {
                    "measure_index": measure_index,
                    "user_stretch": _text(measure, "stretch", "1"),
                    "annotations": annotations,
                    "beams": beams,
                    "spanners": spanners,
                    "events": events,
                }
            )
        staves.append(
            {
                "staff_index": staff_index,
                "measure_count": len(measures),
                "measures": measures,
            }
        )
    return {
        "schema_version": "musescore_mscx_persistent_projection_v1",
        "staff_count": len(staves),
        "global_autoplace_enabled": global_autoplace_enabled,
        "staves": staves,
    }
