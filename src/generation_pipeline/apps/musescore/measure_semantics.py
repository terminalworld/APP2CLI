from __future__ import annotations

from typing import Any


def _primary_measures(observation: dict[str, Any]) -> list[dict[str, Any]]:
    staves = observation.get("staves", [])
    return staves[0].get("measures", []) if staves else []


def _rehearsal_sequence(observation: dict[str, Any]) -> list[str]:
    return [
        item["text"]
        for measure in _primary_measures(observation)
        for item in measure["annotations"]
        if item["kind"] == "RehearsalMark"
    ]


def _event_projection(observation: dict[str, Any]) -> list[dict[str, Any]]:
    return [event for measure in _primary_measures(observation) for event in measure["events"]]


def _all_events(observation: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        event
        for staff in observation.get("staves", [])
        for measure in staff.get("measures", [])
        for event in measure.get("events", [])
    ]


def _note_projection(observation: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        note
        for event in _event_projection(observation)
        for note in event.get("notes", [])
    ]


def _annotations(observation: dict[str, Any], kind: str) -> list[str]:
    return [
        item["text"]
        for measure in _primary_measures(observation)
        for item in measure["annotations"]
        if item["kind"] == kind
    ]


def _is_semantically_empty_measure(measure: dict[str, Any]) -> bool:
    return (
        not measure["annotations"]
        and all(
            event["kind"] == "Rest" and event["duration_type"] == "measure"
            for event in measure["events"]
        )
    )


def validate_measure_semantic_delta(
    projection: str,
    baseline: dict[str, Any],
    observed: dict[str, Any],
) -> dict[str, bool]:
    before = _primary_measures(baseline)
    after = _primary_measures(observed)
    common = {
        "canonical_observation_changed": baseline != observed,
        "staff_count_preserved": baseline.get("staff_count") == observed.get("staff_count"),
    }
    if projection == "measure_user_stretch":
        return {
            **common,
            "measure_count_preserved": len(before) == len(after),
            "nondefault_stretch_present_before": any(
                measure["user_stretch"] != "1" for measure in before
            ),
            "all_stretches_reset_after": bool(after)
            and all(measure["user_stretch"] == "1" for measure in after),
        }
    if projection == "rehearsal_mark_text_sequence":
        before_marks = _rehearsal_sequence(baseline)
        after_marks = _rehearsal_sequence(observed)
        return {
            **common,
            "measure_count_preserved": len(before) == len(after),
            "multiple_marks_present": len(before_marks) >= 2,
            "mark_count_preserved": len(before_marks) == len(after_marks),
            "first_mark_preserved": bool(before_marks) and before_marks[0] == after_marks[0],
            "later_mark_resequenced": before_marks[1:] != after_marks[1:],
        }
    if projection == "measure_count_and_events":
        return {
            **common,
            "measure_count_reduced": 0 < len(after) < len(before),
            "retained_prefix_preserved": after == before[: len(after)],
            "removed_suffix_was_empty": all(
                _is_semantically_empty_measure(measure) for measure in before[len(after) :]
            ),
        }
    if projection == "measure_event_slash_properties":
        before_events = _event_projection(baseline)
        after_events = _event_projection(observed)
        return {
            **common,
            "measure_count_preserved": len(before) == len(after),
            "events_present_before": bool(before_events),
            "event_projection_changed": before_events != after_events,
        }
    if projection == "selected_event_deleted":
        before_events = _event_projection(baseline)
        after_events = _event_projection(observed)
        return {
            **common,
            "measure_count_preserved": len(before) == len(after),
            "events_present_before": bool(before_events),
            "selected_event_structure_changed": before_events != after_events,
        }
    if projection == "note_stem_direction":
        before_chords = [item for item in _event_projection(baseline) if item["kind"] == "Chord"]
        after_chords = [item for item in _event_projection(observed) if item["kind"] == "Chord"]
        before_directions = [item["stem_direction"] for item in before_chords] + [
            beam["stem_direction"] for measure in before for beam in measure.get("beams", [])
        ]
        after_directions = [item["stem_direction"] for item in after_chords] + [
            beam["stem_direction"] for measure in after for beam in measure.get("beams", [])
        ]
        return {
            **common,
            "chord_count_preserved": len(before_chords) == len(after_chords) and bool(before_chords),
            "stem_direction_changed": before_directions != after_directions,
        }
    if projection == "note_mirror":
        before_notes = _note_projection(baseline)
        after_notes = _note_projection(observed)
        return {
            **common,
            "note_count_preserved": len(before_notes) == len(after_notes) and bool(before_notes),
            "note_mirror_changed": [item["mirror"] for item in before_notes]
            != [item["mirror"] for item in after_notes],
        }
    if projection == "note_parenthesis_symbols":
        before_notes = _note_projection(baseline)
        after_notes = _note_projection(observed)
        before_symbols = [symbol for note in before_notes for symbol in note["symbols"]]
        after_symbols = [symbol for note in after_notes for symbol in note["symbols"]]
        return {
            **common,
            "note_count_preserved": len(before_notes) == len(after_notes) and bool(before_notes),
            "note_symbols_added": len(after_symbols) > len(before_symbols),
        }
    if projection == "harmony_text":
        before_harmonies = _annotations(baseline, "Harmony")
        after_harmonies = _annotations(observed, "Harmony")
        return {
            **common,
            "measure_count_preserved": len(before) == len(after),
            "harmony_added": len(after_harmonies) > len(before_harmonies),
            "nonempty_harmony_persisted": any(value for value in after_harmonies),
        }
    if projection == "clipboard_score_events":
        before_events = _event_projection(baseline)
        after_events = _event_projection(observed)
        return {
            **common,
            "measure_count_preserved": len(before) == len(after),
            "events_present_before": bool(before_events),
            "clipboard_commit_changed_events": before_events != after_events,
        }
    if projection == "clipboard_half_duration":
        before_events = _event_projection(baseline)
        after_events = _event_projection(observed)
        before_sixteenths = sum(
            item["kind"] == "Chord" and item["duration_type"] == "16th"
            for item in before_events
        )
        after_sixteenths = sum(
            item["kind"] == "Chord" and item["duration_type"] == "16th"
            for item in after_events
        )
        return {
            **common,
            "measure_count_preserved": len(before) == len(after),
            "events_present_before": bool(before_events),
            "clipboard_commit_changed_events": before_events != after_events,
            "half_duration_notes_added": after_sixteenths > before_sixteenths,
        }
    if projection in {"tab_duration_increase", "tab_duration_decrease"}:
        before_events = _all_events(baseline)
        after_events = _all_events(observed)
        target_duration = "half" if projection == "tab_duration_increase" else "eighth"
        before_target = sum(
            item["kind"] == "Chord" and item["duration_type"] == target_duration
            for item in before_events
        )
        after_target = sum(
            item["kind"] == "Chord" and item["duration_type"] == target_duration
            for item in after_events
        )
        return {
            **common,
            "staff_count_preserved": baseline.get("staff_count") == observed.get("staff_count"),
            "tab_score_events_changed": before_events != after_events,
            "target_duration_chord_added": after_target > before_target,
        }
    if projection == "measure_stretch_delta":
        return {
            **common,
            "measure_count_preserved": len(before) == len(after),
            "measure_stretch_changed": [item["user_stretch"] for item in before]
            != [item["user_stretch"] for item in after],
        }
    if projection in {"ottava_8va_added", "ottava_8vb_added"}:
        subtype = "8va" if projection == "ottava_8va_added" else "8vb"
        before_spanners = [
            item
            for measure in before
            for item in measure.get("spanners", [])
            if item["type"] == "Ottava" and item["subtype"] == subtype
        ]
        after_spanners = [
            item
            for measure in after
            for item in measure.get("spanners", [])
            if item["type"] == "Ottava" and item["subtype"] == subtype
        ]
        return {
            **common,
            "measure_count_preserved": len(before) == len(after),
            "typed_ottava_added": len(after_spanners) > len(before_spanners),
        }
    if projection == "augmentation_dot_added":
        before_dots = [item["dots"] for item in _event_projection(baseline)]
        after_dots = [item["dots"] for item in _event_projection(observed)]
        return {
            **common,
            "event_count_preserved": len(before_dots) == len(after_dots) and bool(before_dots),
            "dot_state_changed": before_dots != after_dots,
        }
    if projection == "acciaccatura_added":
        before_grace = [
            item.get("grace_type")
            for item in _event_projection(baseline)
            if item.get("grace_type") == "acciaccatura"
        ]
        after_grace = [
            item.get("grace_type")
            for item in _event_projection(observed)
            if item.get("grace_type") == "acciaccatura"
        ]
        return {
            **common,
            "measure_count_preserved": len(before) == len(after),
            "acciaccatura_count_increased": len(after_grace) > len(before_grace),
        }
    if projection in {"system_break_added", "page_break_added"}:
        subtype = "line" if projection == "system_break_added" else "page"
        before_breaks = [
            item
            for measure in before
            for item in measure["annotations"]
            if item["kind"] == "LayoutBreak" and item["text"] == subtype
        ]
        after_breaks = [
            item
            for measure in after
            for item in measure["annotations"]
            if item["kind"] == "LayoutBreak" and item["text"] == subtype
        ]
        return {
            **common,
            "measure_count_preserved": len(before) == len(after),
            "typed_layout_break_added": len(after_breaks) > len(before_breaks),
        }
    if projection == "autoplace_toggled":
        before_values = [
            (item["autoplace"], tuple(note["autoplace"] for note in item.get("notes", [])))
            for item in _event_projection(baseline)
        ]
        after_values = [
            (item["autoplace"], tuple(note["autoplace"] for note in item.get("notes", [])))
            for item in _event_projection(observed)
        ]
        return {
            **common,
            "event_count_preserved": len(before_values) == len(after_values) and bool(before_values),
            "autoplace_state_changed": before_values != after_values,
        }
    if projection.startswith("beam_mode_"):
        expected = projection.removeprefix("beam_mode_")
        aliases = {
            "begin": {"begin", "start"},
            "mid": {"mid", "middle"},
            "begin32": {"begin32", "begin16"},
            "begin64": {"begin64", "begin32"},
            "auto": {"auto", None},
            "none": {"no", "none"},
        }
        before_modes = [item["beam_mode"] for item in _event_projection(baseline)]
        after_modes = [item["beam_mode"] for item in _event_projection(observed)]
        return {
            **common,
            "event_count_preserved": len(before_modes) == len(after_modes) and bool(before_modes),
            "beam_mode_changed": before_modes != after_modes,
            "typed_beam_mode_present": any(value in aliases[expected] for value in after_modes),
        }
    if projection == "beam_modes_reset":
        before_events = _event_projection(baseline)
        after_events = _event_projection(observed)
        before_modes = [(item["kind"], item["beam_mode"]) for item in before_events]
        after_modes = [(item["kind"], item["beam_mode"]) for item in after_events]
        normalized = all(
            mode in ({None, "auto"} if kind == "Chord" else {None, "none", "no"})
            for kind, mode in after_modes
        )
        return {
            **common,
            "event_count_preserved": len(before_modes) == len(after_modes) and bool(before_modes),
            "beam_modes_changed": before_modes != after_modes,
            "beam_modes_normalized": normalized,
        }
    if projection.startswith("duration_type_"):
        expected = projection.removeprefix("duration_type_")
        before_types = [item["duration_type"] for item in _event_projection(baseline)]
        after_types = [item["duration_type"] for item in _event_projection(observed)]
        return {
            **common,
            "duration_structure_changed": before_types != after_types,
            "typed_duration_present": expected in after_types,
        }
    if projection.startswith("augmentation_dots_"):
        expected = projection.removeprefix("augmentation_dots_")
        before_dots = [item["dots"] for item in _event_projection(baseline)]
        after_dots = [item["dots"] for item in _event_projection(observed)]
        return {
            **common,
            "event_count_preserved": len(before_dots) == len(after_dots) and bool(before_dots),
            "dot_state_changed": before_dots != after_dots,
            "typed_dot_count_present": expected in after_dots,
        }
    if projection == "selected_note_to_rest":
        before_events = _event_projection(baseline)
        after_events = _event_projection(observed)
        before_rests = sum(item["kind"] == "Rest" for item in before_events)
        after_rests = sum(item["kind"] == "Rest" for item in after_events)
        return {
            **common,
            "event_structure_changed": before_events != after_events,
            "rest_count_increased": after_rests > before_rests,
        }
    if projection.startswith("grace_type_") and projection.endswith("_added"):
        expected = projection[len("grace_type_") : -len("_added")]
        before_grace = [
            item.get("grace_type")
            for item in _event_projection(baseline)
            if item.get("grace_type") == expected
        ]
        after_grace = [
            item.get("grace_type")
            for item in _event_projection(observed)
            if item.get("grace_type") == expected
        ]
        return {
            **common,
            "measure_count_preserved": len(before) == len(after),
            "typed_grace_count_increased": len(after_grace) > len(before_grace),
        }
    if projection in {"pitch_up", "pitch_down"}:
        before_pitches = [
            int(note["pitch"])
            for note in _note_projection(baseline)
            if note["pitch"] is not None
        ]
        after_pitches = [
            int(note["pitch"])
            for note in _note_projection(observed)
            if note["pitch"] is not None
        ]
        comparisons = list(zip(before_pitches, after_pitches))
        direction_ok = any(
            after > before if projection == "pitch_up" else after < before
            for before, after in comparisons
        )
        return {
            **common,
            "note_count_preserved": len(before_pitches) == len(after_pitches) and bool(before_pitches),
            "typed_pitch_direction_observed": direction_ok,
        }
    if projection == "section_break_added":
        before_breaks = [
            item
            for measure in before
            for item in measure["annotations"]
            if item["kind"] == "LayoutBreak" and item["text"] == "section"
        ]
        after_breaks = [
            item
            for measure in after
            for item in measure["annotations"]
            if item["kind"] == "LayoutBreak" and item["text"] == "section"
        ]
        return {
            **common,
            "measure_count_preserved": len(before) == len(after),
            "section_break_added": len(after_breaks) > len(before_breaks),
        }
    if projection in {"visible_true", "visible_false"}:
        expected = "1" if projection == "visible_true" else "0"
        before_values = [note["visible"] for note in _note_projection(baseline)]
        after_values = [note["visible"] for note in _note_projection(observed)]
        return {
            **common,
            "note_count_preserved": len(before_values) == len(after_values) and bool(before_values),
            "visibility_changed": before_values != after_values,
            "typed_visibility_present": expected in after_values,
        }
    if projection == "global_autoplace_toggled":
        return {
            **common,
            "global_autoplace_changed": baseline.get("global_autoplace_enabled")
            != observed.get("global_autoplace_enabled"),
        }
    if projection == "voice_exchange_1_to_2":
        before_events = _event_projection(baseline)
        after_events = _event_projection(observed)
        before_voices = [item["voice_index"] for item in before_events if item["kind"] == "Chord"]
        after_voices = [item["voice_index"] for item in after_events if item["kind"] == "Chord"]
        before_pitches = sorted(
            note["pitch"] for item in before_events for note in item.get("notes", [])
        )
        after_pitches = sorted(
            note["pitch"] for item in after_events for note in item.get("notes", [])
        )
        return {
            **common,
            "pitched_content_preserved": before_pitches == after_pitches and bool(before_pitches),
            "voice_assignment_changed": before_voices != after_voices,
            "destination_voice_present": 2 in after_voices,
        }
    raise ValueError(f"unsupported measure semantic projection: {projection}")
