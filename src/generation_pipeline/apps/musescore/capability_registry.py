from __future__ import annotations

from typing import Any

from generation_pipeline.apps.musescore.duration_semantics import PAD_DURATION_REGISTRY


PAD_COMMAND_REGISTRY = {
    "NOTE00": "note-longa",
    "NOTE0": "note-breve",
    "NOTE1": "pad-note-1",
    "NOTE2": "pad-note-2",
    "NOTE4": "pad-note-4",
    "NOTE8": "pad-note-8",
    "NOTE16": "pad-note-16",
    "NOTE32": "pad-note-32",
    "NOTE64": "pad-note-64",
    "NOTE128": "pad-note-128",
    "NOTE256": "pad-note-256",
    "NOTE512": "pad-note-512",
    "NOTE1024": "pad-note-1024",
}

SCALE_COMMAND_REGISTRY = {
    code: code
    for code in (
        "acciaccatura", "add-8va", "add-8vb", "add-parentheses", "chord-text",
        "auto-beam", "beam-start", "beam-mid", "beam32", "beam64", "no-beam",
        "appoggiatura", "grace4", "grace16", "grace32", "grace8after",
        "grace16after", "grace32after",
        "cut", "dec-duration-dotted", "delete", "double-duration", "expression-text",
        "flip", "half-duration", "inc-duration-dotted", "mirror-note", "pad-dot", "pad-note-4",
        "pad-note-32", "pad-note-64", "pad-note-8", "pad-note-decrease",
        "pad-note-256", "pad-note-512", "pad-note-increase", "pad-dotdot", "pad-dot3",
        "pad-dot4", "pad-rest", "page-break", "paste", "paste-half", "pitch-down",
        "pitch-down-octave", "pitch-up", "pitch-up-octave", "rehearsalmark-text",
        "pitch-up-diatonic-alterations", "pitch-down-diatonic-alterations",
        "section-break", "set-visible", "unset-visible", "autoplace-enabled",
        "staff-text", "stretch+", "swap", "system-break", "system-text", "time-delete",
        "toggle-autoplace", "toggle-visible",
        "reset-beammode",
        "voice-x12",
    )
}

TEXT_ACTION_KIND_REGISTRY = {
    "title-text": "title",
    "subtitle-text": "subtitle",
    "composer-text": "composer",
    "poet-text": "lyricist",
}

SELECTED_TEXT_ACTION_REGISTRY = {
    code: code
    for code in (
        "system-text",
        "staff-text",
        "expression-text",
        "chord-text",
        "rehearsalmark-text",
        "instrument-change-text",
        "fingering-text",
        "sticking-text",
        "roman-numeral-text",
        "nashville-number-text",
    )
}

GLOBAL_ACTION_REGISTRY = {
    code: code
    for code in (
        "del-empty-measures",
        "resequence-rehearsal-marks",
        "reset-stretch",
    )
}

SELECT_ALL_ACTION_REGISTRY = {
    code: code
    for code in (
        "slash-fill",
        "slash-rhythm",
        "delete",
        "stretch+",
        "reset-beammode",
        "voice-x12",
    )
}

CLIPBOARD_ACTION_REGISTRY = {
    code: code
    for code in (
        "paste",
        "swap",
    )
}

RANGE_CLIPBOARD_ACTION_REGISTRY = {
    code: code
    for code in (
        "paste-half",
        "paste-double",
    )
}


CAPABILITY_REGISTRY: dict[str, dict[str, Any]] = {
    "score.set_note_duration": {
        "surface": "official_musescore3_qml_plugin_api",
        "api_calls": [
            "Score.newCursor",
            "Cursor.rewind",
            "Cursor.element",
            "Cursor.inputStateMode",
            "Cursor.setDuration",
            "ChordRest.duration",
            "Chord.notes",
            "Selection.select",
            "MuseScore.cmd",
            "MuseScore.writeScore",
        ],
        "locator_kind": "track_event_index",
        "allowed_pad_enums": sorted(PAD_DURATION_REGISTRY),
        "fixed_command_registry": PAD_COMMAND_REGISTRY,
        "raw_command_passthrough": False,
        "private_native_hooks": False,
    },
    "score.execute_registered_action": {
        "surface": "official_musescore3_qml_plugin_api",
        "api_calls": [
            "Score.newCursor",
            "Cursor.rewind",
            "Cursor.inputStateMode",
            "Cursor.setDuration",
            "ChordRest.duration",
            "Selection.select",
            "MuseScore.cmd",
            "MuseScore.writeScore",
        ],
        "locator_kind": "track_event_index",
        "allowed_action_codes": sorted(SCALE_COMMAND_REGISTRY),
        "fixed_command_registry": SCALE_COMMAND_REGISTRY,
        "raw_command_passthrough": False,
        "private_native_hooks": False,
    },
    "score.add_header_text": {
        "surface": "official_musescore3_qml_plugin_api",
        "api_calls": ["Score.addText", "MuseScore.writeScore"],
        "locator_kind": "score_header",
        "allowed_action_codes": sorted(TEXT_ACTION_KIND_REGISTRY),
        "fixed_text_kind_registry": TEXT_ACTION_KIND_REGISTRY,
        "raw_command_passthrough": False,
        "private_native_hooks": False,
    },
    "score.add_selected_text": {
        "surface": "official_musescore3_qml_plugin_api",
        "api_calls": [
            "Score.newCursor",
            "Cursor.rewind",
            "Cursor.inputStateMode",
            "Cursor.setDuration",
            "Selection.select",
            "MuseScore.cmd",
            "Selection.elements",
            "Element.text",
            "MuseScore.writeScore",
        ],
        "locator_kind": "track_event_index",
        "allowed_action_codes": sorted(SELECTED_TEXT_ACTION_REGISTRY),
        "fixed_command_registry": SELECTED_TEXT_ACTION_REGISTRY,
        "raw_command_passthrough": False,
        "private_native_hooks": False,
    },
    "score.execute_global_action": {
        "surface": "official_musescore3_qml_plugin_api",
        "api_calls": ["Selection.clear", "MuseScore.cmd", "MuseScore.writeScore"],
        "locator_kind": "entire_score",
        "allowed_action_codes": sorted(GLOBAL_ACTION_REGISTRY),
        "fixed_command_registry": GLOBAL_ACTION_REGISTRY,
        "raw_command_passthrough": False,
        "private_native_hooks": False,
    },
    "score.execute_select_all_action": {
        "surface": "official_musescore3_qml_plugin_api",
        "api_calls": ["MuseScore.cmd(select-all)", "MuseScore.cmd", "MuseScore.writeScore"],
        "locator_kind": "entire_score",
        "allowed_action_codes": sorted(SELECT_ALL_ACTION_REGISTRY),
        "fixed_command_registry": SELECT_ALL_ACTION_REGISTRY,
        "raw_command_passthrough": False,
        "private_native_hooks": False,
    },
    "score.execute_clipboard_action": {
        "surface": "official_musescore3_qml_plugin_api",
        "api_calls": [
            "Score.newCursor",
            "Cursor.rewind",
            "Cursor.element",
            "Selection.select",
            "MuseScore.cmd(copy)",
            "MuseScore.cmd",
            "MuseScore.writeScore",
        ],
        "locator_kind": "source_and_destination_track_event_index",
        "allowed_action_codes": sorted(CLIPBOARD_ACTION_REGISTRY),
        "fixed_command_registry": CLIPBOARD_ACTION_REGISTRY,
        "raw_command_passthrough": False,
        "private_native_hooks": False,
    },
    "score.execute_range_clipboard_action": {
        "surface": "official_musescore3_qml_plugin_api",
        "api_calls": [
            "Score.newCursor",
            "Selection.select",
            "MuseScore.cmd(select-next-chord)",
            "MuseScore.cmd(copy)",
            "MuseScore.cmd(next-chord)",
            "MuseScore.cmd",
            "MuseScore.writeScore",
        ],
        "locator_kind": "source_track_event_index_plus_fixed_navigation",
        "allowed_action_codes": sorted(RANGE_CLIPBOARD_ACTION_REGISTRY),
        "fixed_command_registry": RANGE_CLIPBOARD_ACTION_REGISTRY,
        "raw_command_passthrough": False,
        "private_native_hooks": False,
    },
}
