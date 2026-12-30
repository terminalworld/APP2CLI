from __future__ import annotations

from pathlib import Path
from typing import Any

from defusedxml import ElementTree as ET


def observe_musescore_musicxml(path: str | Path) -> dict[str, Any]:
    root = ET.parse(str(path)).getroot()
    records = []
    for part_index, part in enumerate(root.findall("part"), start=1):
        part_id = str(part.get("id", ""))
        for measure_index, measure in enumerate(part.findall("measure"), start=1):
            measure_number = str(measure.get("number", measure_index))
            note_index = 0
            for note in measure.findall("note"):
                note_index += 1
                pitch = note.find("pitch")
                records.append(
                    {
                        "part_index": part_index,
                        "part_id": part_id,
                        "measure_index": measure_index,
                        "measure_number": measure_number,
                        "note_index": note_index,
                        "rest": note.find("rest") is not None,
                        "step": pitch.findtext("step") if pitch is not None else None,
                        "alter": pitch.findtext("alter") if pitch is not None else None,
                        "octave": pitch.findtext("octave") if pitch is not None else None,
                        "duration": note.findtext("duration"),
                        "type": note.findtext("type"),
                        "voice": note.findtext("voice"),
                        "staff": note.findtext("staff"),
                        "print_object": note.get("print-object", "yes"),
                        "print_spacing": note.get("print-spacing", "yes"),
                    }
                )
    texts = []
    for credit_index, credit in enumerate(root.findall("credit"), start=1):
        for word_index, words in enumerate(credit.findall("credit-words"), start=1):
            texts.append(
                {
                    "kind": "credit_words",
                    "credit_index": credit_index,
                    "word_index": word_index,
                    "credit_type": credit.findtext("credit-type"),
                    "justify": words.get("justify"),
                    "valign": words.get("valign"),
                    "font_size": words.get("font-size"),
                    "value": "".join(words.itertext()),
                }
            )
    for part_index, part in enumerate(root.findall("part"), start=1):
        for measure_index, measure in enumerate(part.findall("measure"), start=1):
            for words in measure.findall("./direction/direction-type/words"):
                texts.append(
                    {
                        "kind": "direction_words",
                        "part_index": part_index,
                        "measure_index": measure_index,
                        "value": "".join(words.itertext()),
                    }
                )
            for rehearsal in measure.findall("./direction/direction-type/rehearsal"):
                texts.append(
                    {
                        "kind": "rehearsal",
                        "part_index": part_index,
                        "measure_index": measure_index,
                        "value": "".join(rehearsal.itertext()),
                    }
                )
            for note_index, note in enumerate(measure.findall("note"), start=1):
                for fingering in note.findall("./notations/technical/fingering"):
                    texts.append(
                        {
                            "kind": "fingering",
                            "part_index": part_index,
                            "measure_index": measure_index,
                            "note_index": note_index,
                            "value": "".join(fingering.itertext()),
                        }
                    )
            for harmony_index, harmony in enumerate(measure.findall("harmony"), start=1):
                harmony_nodes = []
                for node in harmony.iter():
                    value = (node.text or "").strip()
                    if node is harmony or not value:
                        continue
                    harmony_nodes.append(
                        {
                            "tag": node.tag,
                            "value": value,
                            "attributes": dict(sorted(node.attrib.items())),
                        }
                    )
                    texts.append(
                        {
                            "kind": "harmony_" + node.tag,
                            "part_index": part_index,
                            "measure_index": measure_index,
                            "harmony_index": harmony_index,
                            "value": value,
                        }
                    )
    return {
        "schema_version": "musescore_musicxml_structural_projection_v6",
        "part_count": len(root.findall("part")),
        "event_count": len(records),
        "events": records,
        "text_count": len(texts),
        "texts": texts,
    }
