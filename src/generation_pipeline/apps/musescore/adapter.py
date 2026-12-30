from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
from typing import Any

from generation_pipeline.apps.musescore.capability_registry import CAPABILITY_REGISTRY
from generation_pipeline.apps.musescore.target_contract import validate_musescore_target_request


def _qml_string(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def compile_musescore_adapter_plugin(request: dict[str, Any]) -> str:
    validate_musescore_target_request(request)
    registry = CAPABILITY_REGISTRY[request["capability"]]
    if request["capability"] == "score.execute_range_clipboard_action":
        command = registry["fixed_command_registry"][request["arguments"]["action_code"]]
        source = request["locator"]["source"]
        output = request["output_path"]
        return f'''import QtQuick 2.0
import MuseScore 3.0

MuseScore {{
      version: "3.0"
      description: "Typed score range clipboard action adapter"
      requiresScore: true

      onRun: {{
            var cursor = curScore.newCursor();
            cursor.inputStateMode = Cursor.INPUT_STATE_SYNC_WITH_SCORE;
            cursor.track = {source['track']};
            cursor.rewind(0);
            var remaining = {source['event_index']};
            var target = null;
            while (cursor.segment) {{
                  var element = cursor.element;
                  if (element && (element.type === Element.CHORD || element.type === Element.REST)) {{
                        if (remaining === 0) {{ target = element; break; }}
                        remaining -= 1;
                        }}
                  cursor.next();
                  }}
            var source = target && target.type === Element.CHORD && target.notes.length > 0
                  ? target.notes[0] : target;
            if (!source || !curScore.selection.select(source, false)) {{
                  console.log("MIGRATION_STATUS locator_not_found");
                  Qt.quit();
                  return;
                  }}
            cmd("select-next-chord");
            cmd("copy");
            cmd("next-chord");
            cmd({_qml_string(command)});
            if (!writeScore(curScore, {_qml_string(output)}, "mscx")) {{
                  console.log("MIGRATION_STATUS write_failed");
                  Qt.quit();
                  return;
                  }}
            console.log("MIGRATION_STATUS ok");
            Qt.quit();
            }}
      }}
'''
    if request["capability"] == "score.execute_clipboard_action":
        command = registry["fixed_command_registry"][request["arguments"]["action_code"]]
        source = request["locator"]["source"]
        destination = request["locator"]["destination"]
        output = request["output_path"]
        return f'''import QtQuick 2.0
import MuseScore 3.0

MuseScore {{
      version: "3.0"
      description: "Typed score clipboard action adapter"
      requiresScore: true

      function locate(track, eventIndex) {{
            var cursor = curScore.newCursor();
            cursor.inputStateMode = Cursor.INPUT_STATE_SYNC_WITH_SCORE;
            cursor.track = track;
            cursor.rewind(0);
            var remaining = eventIndex;
            while (cursor.segment) {{
                  var element = cursor.element;
                  if (element && (element.type === Element.CHORD || element.type === Element.REST)) {{
                        if (remaining === 0)
                              return element.type === Element.CHORD && element.notes.length > 0
                                    ? element.notes[0] : element;
                        remaining -= 1;
                        }}
                  cursor.next();
                  }}
            return null;
            }}

      onRun: {{
            var source = locate({source['track']}, {source['event_index']});
            var destination = locate({destination['track']}, {destination['event_index']});
            if (!source || !destination || !curScore.selection.select(source, false)) {{
                  console.log("MIGRATION_STATUS locator_not_found");
                  Qt.quit();
                  return;
                  }}
            cmd("copy");
            if (!curScore.selection.select(destination, false)) {{
                  console.log("MIGRATION_STATUS destination_not_selected");
                  Qt.quit();
                  return;
                  }}
            cmd({_qml_string(command)});
            if (!writeScore(curScore, {_qml_string(output)}, "mscx")) {{
                  console.log("MIGRATION_STATUS write_failed");
                  Qt.quit();
                  return;
                  }}
            console.log("MIGRATION_STATUS ok");
            Qt.quit();
            }}
      }}
'''
    if request["capability"] in {
        "score.execute_global_action",
        "score.execute_select_all_action",
    }:
        command = registry["fixed_command_registry"][request["arguments"]["action_code"]]
        output = request["output_path"]
        prepare_selection = (
            '            curScore.selection.clear();\n'
            if request["capability"] == "score.execute_global_action"
            else '            cmd("select-all");\n'
        )
        return f'''import QtQuick 2.0
import MuseScore 3.0

MuseScore {{
      version: "3.0"
      description: "Typed score-wide action adapter"
      requiresScore: true

      onRun: {{
{prepare_selection}            cmd({_qml_string(command)});
            if (!writeScore(curScore, {_qml_string(output)}, "mscx")) {{
                  console.log("MIGRATION_STATUS write_failed");
                  Qt.quit();
                  return;
                  }}
            console.log("MIGRATION_STATUS ok");
            Qt.quit();
            }}
      }}
'''
    if request["capability"] == "score.add_header_text":
        action_code = request["arguments"]["action_code"]
        text_kind = registry["fixed_text_kind_registry"][action_code]
        text = request["arguments"]["text"]
        output = request["output_path"]
        return f'''import QtQuick 2.0
import MuseScore 3.0

MuseScore {{
      version: "3.0"
      description: "Typed score header text adapter"
      requiresScore: true

      onRun: {{
            curScore.addText({_qml_string(text_kind)}, {_qml_string(text)});
            if (!writeScore(curScore, {_qml_string(output)}, "mscx")) {{
                  console.log("MIGRATION_STATUS write_failed");
                  Qt.quit();
                  return;
                  }}
            console.log("MIGRATION_STATUS ok");
            Qt.quit();
            }}
      }}
'''
    if request["capability"] == "score.add_selected_text":
        command = registry["fixed_command_registry"][request["arguments"]["action_code"]]
        text = request["arguments"]["text"]
        locator = request["locator"]
        output = request["output_path"]
        return f'''import QtQuick 2.0
import MuseScore 3.0

MuseScore {{
      version: "3.0"
      description: "Typed selected-score text adapter"
      requiresScore: true

      onRun: {{
            var cursor = curScore.newCursor();
            cursor.inputStateMode = Cursor.INPUT_STATE_SYNC_WITH_SCORE;
            cursor.track = {locator['track']};
            cursor.rewind(0);
            var remaining = {locator['event_index']};
            var target = null;
            while (cursor.segment) {{
                  var element = cursor.element;
                  if (element && (element.type === Element.CHORD || element.type === Element.REST)) {{
                        if (remaining === 0) {{ target = element; break; }}
                        remaining -= 1;
                        }}
                  cursor.next();
                  }}
            var selectionTarget = target;
            if (target && target.type === Element.CHORD)
                  selectionTarget = target.notes.length > 0 ? target.notes[0] : null;
            if (!selectionTarget || !curScore.selection.select(selectionTarget, false)) {{
                  console.log("MIGRATION_STATUS locator_not_found");
                  Qt.quit();
                  return;
                  }}
            if (target && target.duration)
                  cursor.setDuration(target.duration.numerator, target.duration.denominator);
            cmd({_qml_string(command)});
            var created = curScore.selection.elements.length > 0 ? curScore.selection.elements[0] : null;
            if (!created) {{
                  console.log("MIGRATION_STATUS created_text_not_selected");
                  Qt.quit();
                  return;
                  }}
            created.text = {_qml_string(text)};
            if (!writeScore(curScore, {_qml_string(output)}, "mscx")) {{
                  console.log("MIGRATION_STATUS write_failed");
                  Qt.quit();
                  return;
                  }}
            console.log("MIGRATION_STATUS ok");
            Qt.quit();
            }}
      }}
'''
    argument_key = "pad_enum" if request["capability"] == "score.set_note_duration" else "action_code"
    command = registry["fixed_command_registry"][request["arguments"][argument_key]]
    locator = request["locator"]
    output = request["output_path"]
    return f'''import QtQuick 2.0
import MuseScore 3.0

MuseScore {{
      version: "3.0"
      description: "Typed GUI-to-CLI registered action adapter"
      requiresScore: true

      onRun: {{
            var cursor = curScore.newCursor();
            cursor.inputStateMode = Cursor.INPUT_STATE_SYNC_WITH_SCORE;
            cursor.track = {locator['track']};
            cursor.rewind(0);
            var remaining = {locator['event_index']};
            var target = null;
            while (cursor.segment) {{
                  var element = cursor.element;
                  if (element && (element.type === Element.CHORD || element.type === Element.REST)) {{
                        if (remaining === 0) {{
                              target = element;
                              break;
                              }}
                        remaining -= 1;
                        }}
                  cursor.next();
                  }}
            var selectionTarget = target;
            var targetDuration = target ? target.duration : null;
            if (targetDuration)
                  cursor.setDuration(targetDuration.numerator, targetDuration.denominator);
            if (target && target.type === Element.CHORD)
                  selectionTarget = target.notes.length > 0 ? target.notes[0] : null;
            if (!selectionTarget || !curScore.selection.select(selectionTarget, false)) {{
                  console.log("MIGRATION_STATUS locator_not_found");
                  Qt.quit();
                  return;
                  }}
            cmd({_qml_string(command)});
            if (!writeScore(curScore, {_qml_string(output)}, "mscx")) {{
                  console.log("MIGRATION_STATUS write_failed");
                  Qt.quit();
                  return;
                  }}
            console.log("MIGRATION_STATUS ok");
            Qt.quit();
            }}
      }}
'''


def execute_musescore_request(
    request: dict[str, Any],
    *,
    binary: str | Path,
    run_root: str | Path,
    profile_template: str | Path | None = None,
    timeout_seconds: int = 60,
) -> dict[str, Any]:
    validate_musescore_target_request(request)
    root = Path(run_root)
    root.mkdir(parents=True, exist_ok=False)
    plugin = root / "adapter.qml"
    plugin.write_text(compile_musescore_adapter_plugin(request), encoding="utf-8")
    config = root / "config"
    config.mkdir()
    if profile_template is not None:
        shutil.copytree(Path(profile_template), config, dirs_exist_ok=True)
    command = [
        "xvfb-run", "-a", "-s", "-screen 0 1440x900x24",
        str(binary), "-c", str(config), "-s", "-m", "-w",
        str(request["input_path"]), "-p", str(plugin),
    ]
    completed = subprocess.run(
        command,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=timeout_seconds,
        check=False,
    )
    output_path = Path(request["output_path"])
    status = (
        "pass"
        if completed.returncode == 0
        and output_path.is_file()
        and output_path.stat().st_size > 0
        and "MIGRATION_STATUS ok" in completed.stdout
        else "fail"
    )
    result = {
        "schema_version": "musescore_adapter_execution_v1",
        "request_id": request["request_id"],
        "status": status,
        "returncode": completed.returncode,
        "output_exists": output_path.is_file(),
        "stdout": completed.stdout,
        "command_shape": ["xvfb-run", "mscore", "-c", "<profile>", "<input>", "-p", "<fixed-plugin>"],
    }
    (root / "ADAPTER_RESULT.json").write_text(
        json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return result
