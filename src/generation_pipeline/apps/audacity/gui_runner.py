#!/usr/bin/env python3

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from typing import Any
import wave


PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))

from generation_pipeline.apps.audacity.environment_check import (
    process_exists,
    run,
    runtime_environment,
    window_ids,
    window_records,
)
from generation_pipeline.apps.audacity.script_pipe_environment_check import (
    cleanup_owned_fifos,
    configure_profile,
    pipe_metadata,
    safe_pipe_request,
)
from generation_pipeline.apps.audacity.accessibility_probe import (
    find_audacity_application,
)
from generation_pipeline.apps.audacity.dialog_probe import (
    accessible_name,
    accessible_role,
    click_accessible,
    find_named,
    iter_accessibles,
    wait_for_dialog,
)
from generation_pipeline.apps.audacity.persistence_probe import (
    dismiss_welcome,
    largest_canvas_panel,
    main_window_ready,
    parse_observer_json,
)


OBSERVER_COMMAND = "GetInfo: Type=Tracks Format=JSON"


def read_json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"expected JSON object: {path}")
    return value


def resolve_project_path(value: str) -> Path:
    path = Path(value)
    return path.resolve() if path.is_absolute() else (PROJECT / path).resolve()


def profile_config_snapshot(profile_root: Path) -> dict[str, str]:
    config = profile_root / "xdg-config/audacity/audacity.cfg"
    section = ""
    values: dict[str, str] = {}
    for raw_line in config.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1]
            continue
        key, separator, value = line.partition("=")
        if separator and key:
            values[f"{section}.{key}"] = value
    return dict(sorted(values.items()))


def profile_preference_observation(
    profile_root: Path, snapshot_key: str | None
) -> dict[str, Any]:
    snapshot = profile_config_snapshot(profile_root)
    if snapshot_key is None:
        return snapshot
    return {
        "key": snapshot_key,
        "present": snapshot_key in snapshot,
        "value": snapshot.get(snapshot_key),
    }


def accessibility_environment(build_root: Path, profile_root: Path) -> dict[str, str]:
    environment = runtime_environment(build_root=build_root, profile_root=profile_root)
    environment["NO_AT_BRIDGE"] = "0"
    environment["GTK_MODULES"] = "gail:atk-bridge"
    return environment


def quit_gui(
    process: subprocess.Popen[str],
    environment: dict[str, str],
    application: Any | None = None,
) -> dict[str, Any]:
    ids = window_ids(process.pid, environment)
    windows = window_records(ids, environment)
    sent = False
    exit_menu_sent = False
    save_prompt_sent = False
    if application is not None:
        exit_node = next(
            (
                node
                for label in ("Quit Audacity", "Exit")
                if (node := find_named(application, label, "menu item")) is not None
            ),
            None,
        )
        exit_menu_sent = click_accessible(exit_node) if exit_node is not None else False
        sent = sent or exit_menu_sent
        if exit_menu_sent:
            time.sleep(0.5)
    returncode = None
    for _ in range(3):
        if process.poll() is not None:
            returncode = process.returncode
            break
        if application is not None:
            save_button = next(
                (
                    node
                    for label in ("Save", "Yes")
                    if (node := find_named(application, label, "push button"))
                    is not None
                ),
                None,
            )
            if save_button is not None:
                save_prompt_sent = click_accessible(save_button) or save_prompt_sent
                time.sleep(0.5)
        for window_id in window_ids(process.pid, environment):
            try:
                result = run(
                    ["xdotool", "key", "--window", window_id, "ctrl+q"],
                    env=environment,
                    timeout=5,
                )
                sent = sent or result.returncode == 0
            except subprocess.TimeoutExpired:
                continue
        try:
            returncode = process.wait(timeout=5)
            break
        except subprocess.TimeoutExpired:
            continue
    if returncode is None:
        process.terminate()
        fallback = "sigterm"
        returncode = process.wait(timeout=5)
    else:
        fallback = None
    return {
        "input_sent": sent,
        "exit_menu_sent": exit_menu_sent,
        "save_prompt_sent": save_prompt_sent,
        "returncode": returncode,
        "fallback": fallback,
        "remaining": process_exists(process.pid),
        "windows": windows,
    }


def wait_main(process: subprocess.Popen[str], environment: dict[str, str], timeout: float = 30) -> list[dict[str, str]]:
    deadline = time.monotonic() + timeout
    records: list[dict[str, str]] = []
    while process.poll() is None and time.monotonic() < deadline:
        records = window_records(window_ids(process.pid, environment), environment)
        if main_window_ready(records):
            return records
        time.sleep(0.1)
    return records


def save_project(process: subprocess.Popen[str], environment: dict[str, str], project: Path) -> bool:
    def database_state() -> tuple[tuple[bool, int, int], ...]:
        paths = [project, Path(str(project) + "-wal"), Path(str(project) + "-shm")]
        return tuple(
            (path.is_file(), path.stat().st_size, path.stat().st_mtime_ns)
            if path.is_file()
            else (False, 0, 0)
            for path in paths
        )

    before = database_state()
    records = window_records(window_ids(process.pid, environment), environment)
    window_id = unique_document_window_id(records)
    if window_id is None:
        return False
    try:
        activated = run(
            ["xdotool", "windowactivate", "--sync", window_id],
            env=environment,
            timeout=5,
        )
    except subprocess.TimeoutExpired:
        return False
    if activated.returncode != 0:
        return False
    try:
        result = run(
            ["xdotool", "key", "--clearmodifiers", "ctrl+s"],
            env=environment,
            timeout=5,
        )
    except subprocess.TimeoutExpired:
        return False
    sent = result.returncode == 0
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        if project.is_file() and database_state() != before:
            return sent
        time.sleep(0.1)
    return sent and project.is_file()


def apply_menu_action(
    application: Any,
    selector: dict[str, str],
    parent_menu_names: list[str] | None = None,
) -> bool:
    for name in parent_menu_names or []:
        parent = find_named(application, name, "menu")
        if parent is not None:
            click_accessible(parent)
            time.sleep(0.2)
    node = find_named(application, selector["name"], selector.get("role"))
    return click_accessible(node) if node is not None else False


def apply_canvas_drag(
    application: Any,
    environment: dict[str, str],
    start_fraction: float,
    end_fraction: float,
    y_fraction: float = 0.5,
) -> bool:
    if not 0.0 < start_fraction < end_fraction < 1.0 or not 0.0 < y_fraction < 1.0:
        return False
    bounds = largest_canvas_panel(application)
    if bounds is None:
        return False
    start_x = bounds["x"] + round(bounds["width"] * start_fraction)
    end_x = bounds["x"] + round(bounds["width"] * end_fraction)
    y = bounds["y"] + round(bounds["height"] * y_fraction)
    commands = [
        ["xdotool", "mousemove", "--sync", str(start_x), str(y)],
        ["xdotool", "mousedown", "1"],
        ["xdotool", "mousemove", "--sync", str(end_x), str(y)],
        ["xdotool", "mouseup", "1"],
    ]
    return all(
        run(command, env=environment, timeout=5).returncode == 0
        for command in commands
    )


def apply_canvas_click(
    application: Any,
    environment: dict[str, str],
    x_fraction: float,
    y_fraction: float,
) -> bool:
    if not 0.0 < x_fraction < 1.0 or not 0.0 < y_fraction < 1.0:
        return False
    bounds = largest_canvas_panel(application)
    if bounds is None:
        return False
    x = bounds["x"] + round(bounds["width"] * x_fraction)
    y = bounds["y"] + round(bounds["height"] * y_fraction)
    try:
        return all(
            run(command, env=environment, timeout=5).returncode == 0
            for command in (
                ["xdotool", "mousemove", str(x), str(y)],
                ["xdotool", "click", "1"],
            )
        )
    except subprocess.TimeoutExpired:
        return False


def apply_context_menu_action(
    application: Any,
    environment: dict[str, str],
    selector: dict[str, str],
    *,
    x_fraction: float = 0.5,
    y_fractions: list[float] | None = None,
) -> bool:
    if not 0.0 < x_fraction < 1.0:
        return False
    bounds = largest_canvas_panel(application)
    if bounds is None:
        return False
    candidates = y_fractions or [index / 20 for index in range(1, 11)]
    if not candidates or any(not 0.0 < value < 1.0 for value in candidates):
        return False
    x = bounds["x"] + round(bounds["width"] * x_fraction)
    for y_fraction in candidates:
        y = bounds["y"] + round(bounds["height"] * y_fraction)
        try:
            opened = all(
                run(command, env=environment, timeout=5).returncode == 0
                for command in (
                    ["xdotool", "mousemove", "--sync", str(x), str(y)],
                    ["xdotool", "click", "3"],
                )
            )
            time.sleep(0.25)
            node = find_named(application, selector["name"], selector.get("role"))
            if opened and node is not None and click_accessible(node):
                return True
            run(["xdotool", "key", "Escape"], env=environment, timeout=5)
            time.sleep(0.1)
        except subprocess.TimeoutExpired:
            continue
    return False


def unique_document_window_id(records: list[dict[str, str]]) -> str | None:
    candidates = []
    for record in records:
        name = record.get("name", "").strip().lower()
        if not name or name == "audacity" or "welcome" in name or "starting" in name:
            continue
        values = {}
        for line in record.get("geometry", "").splitlines():
            key, separator, value = line.partition("=")
            if separator:
                values[key] = value
        try:
            area = int(values.get("WIDTH", "0")) * int(values.get("HEIGHT", "0"))
        except ValueError:
            continue
        if area >= 200 * 150:
            candidates.append((area, record["id"]))
    if not candidates:
        return None
    largest_area = max(area for area, _ in candidates)
    largest = [window_id for area, window_id in candidates if area == largest_area]
    if len(largest) != 1:
        return None
    return largest[0]


def apply_keyboard_shortcut(
    process: subprocess.Popen[str],
    environment: dict[str, str],
    shortcut: str,
    delivery_mode: str = "active_window",
) -> bool:
    if not shortcut or any(character.isspace() for character in shortcut):
        return False
    records = window_records(window_ids(process.pid, environment), environment)
    window_id = unique_document_window_id(records)
    if window_id is None:
        return False
    if delivery_mode == "direct_window":
        try:
            result = run(
                ["xdotool", "key", "--window", window_id, shortcut],
                env=environment,
                timeout=5,
            )
        except subprocess.TimeoutExpired:
            return False
        return result.returncode == 0
    if delivery_mode != "active_window":
        return False
    try:
        activated = run(
            ["xdotool", "windowactivate", "--sync", window_id],
            env=environment,
            timeout=5,
        )
        if activated.returncode != 0:
            return False
        result = run(
            ["xdotool", "key", "--clearmodifiers", shortcut],
            env=environment,
            timeout=5,
        )
    except subprocess.TimeoutExpired:
        return False
    return result.returncode == 0


def accessible_bounds(node: Any) -> dict[str, int] | None:
    try:
        import pyatspi

        value = node.queryComponent().getExtents(pyatspi.XY_SCREEN)
        return {"x": int(value.x), "y": int(value.y), "width": int(value.width), "height": int(value.height)}
    except Exception:
        return None


def resolve_dialog_node(dialog: Any, selector: dict[str, Any]) -> Any | None:
    candidates = [
        node
        for node in iter_accessibles(dialog)
        if (not selector.get("role") or selector["role"].lower() in accessible_role(node).lower())
        and (selector.get("name") is None or accessible_name(node) == selector["name"])
    ]
    relation = selector.get("same_row_as")
    if relation:
        references = [
            node
            for node in iter_accessibles(dialog)
            if (not relation.get("role") or relation["role"].lower() in accessible_role(node).lower())
            and (relation.get("name") is None or accessible_name(node) == relation["name"])
        ]
        if len(references) != 1:
            return None
        reference = accessible_bounds(references[0])
        if reference is None:
            return None
        top, bottom = reference["y"], reference["y"] + reference["height"]
        candidates = [
            node
            for node in candidates
            if (bounds := accessible_bounds(node)) is not None
            and bounds["height"] > 0
            and bounds["y"] < bottom
            and bounds["y"] + bounds["height"] > top
        ]
    return candidates[0] if len(candidates) == 1 else None


def set_dialog_value(dialog: Any, setter: dict[str, Any], output_root: Path) -> bool:
    selector = setter["selector"]
    node = resolve_dialog_node(dialog, selector)
    if node is None:
        return False
    operation = setter.get("operation", "activate")
    if operation == "activate":
        return click_accessible(node)
    if operation == "replace_text":
        value = str(setter.get("value", ""))
        if setter.get("value_from") == "output_root":
            value = str(output_root)
        try:
            editable = node.queryEditableText()
            result = editable.setTextContents(value)
            return result is not False and node.queryText().getText(0, -1) == value
        except Exception:
            return False
    return False


def undo_labels(application: Any) -> list[str]:
    return sorted(
        {
            accessible_name(node)
            for node in iter_accessibles(application)
            if accessible_name(node).lower().startswith("undo")
        }
    )


def run_setup(
    *,
    plan: dict[str, Any],
    project: Path,
    build_root: Path,
    seed_profile: Path,
    output_root: Path,
) -> dict[str, Any]:
    profile = output_root / "setup-profile"
    shutil.copytree(seed_profile, profile)
    environment = accessibility_environment(build_root, profile)
    environment["GCOV_PREFIX"] = str(output_root / "setup-gcda")
    environment["GCOV_PREFIX_STRIP"] = "0"
    binary = build_root / "RelWithDebInfo/bin/audacity"
    with (output_root / "setup.stdout.log").open("w", encoding="utf-8") as stdout, (
        output_root / "setup.stderr.log"
    ).open("w", encoding="utf-8") as stderr:
        process = subprocess.Popen(
            [str(binary), str(project)],
            env=environment,
            stdout=stdout,
            stderr=stderr,
            text=True,
        )
        application = find_audacity_application(process.pid, 30)
        wait_main(process, environment)
        dismiss_welcome(environment)
        actions = []
        for item in plan["seed_prelude"]:
            if item["kind"] == "menu_action":
                passed = apply_menu_action(
                    application,
                    item["selector"],
                    item.get("parent_menu_names"),
                )
            elif item["kind"] == "track_canvas_drag":
                passed = apply_canvas_drag(
                    application,
                    environment,
                    float(item["start_fraction"]),
                    float(item["end_fraction"]),
                )
            elif item["kind"] == "track_canvas_click":
                passed = apply_canvas_click(
                    application,
                    environment,
                    float(item["x_fraction"]),
                    float(item["y_fraction"]),
                )
            else:
                passed = False
            actions.append({"prelude": item, "passed": passed})
            time.sleep(0.5)
        saved = save_project(process, environment, project)
        cleanup = quit_gui(process, environment, application)
    return {
        "actions": actions,
        "saved": saved,
        "cleanup": cleanup,
        "passed": all(item["passed"] for item in actions)
        and saved
        and cleanup["returncode"] == 0
        and cleanup["fallback"] is None,
    }


def observe_project(
    *,
    project: Path,
    build_root: Path,
    seed_profile: Path,
    output_root: Path,
    label: str,
    command: str = OBSERVER_COMMAND,
) -> dict[str, Any]:
    profile = output_root / f"{label}-profile"
    shutil.copytree(seed_profile, profile)
    module = build_root / "RelWithDebInfo/lib/audacity/modules/mod-script-pipe.so"
    configure_profile(profile, module)
    environment = accessibility_environment(build_root, profile)
    environment["GCOV_PREFIX"] = str(output_root / f"{label}-gcda")
    environment["GCOV_PREFIX_STRIP"] = "0"
    binary = build_root / "RelWithDebInfo/bin/audacity"
    uid = os.getuid()
    pipes = [
        Path(f"/tmp/audacity_script_pipe.to.{uid}"),
        Path(f"/tmp/audacity_script_pipe.from.{uid}"),
    ]
    stale_before = [str(path) for path in pipes if path.exists()]
    with (output_root / f"{label}.stdout.log").open("w", encoding="utf-8") as stdout, (
        output_root / f"{label}.stderr.log"
    ).open("w", encoding="utf-8") as stderr:
        process = subprocess.Popen(
            [str(binary), str(project)],
            env=environment,
            stdout=stdout,
            stderr=stderr,
            text=True,
        )
        application = find_audacity_application(process.pid, 30)
        records = wait_main(process, environment)
        dismiss_welcome(environment)
        deadline = time.monotonic() + 30
        while not all(path.exists() for path in pipes) and time.monotonic() < deadline:
            time.sleep(0.1)
        metadata = pipe_metadata(pipes) if all(path.exists() for path in pipes) else []
        error = None
        response = ""
        try:
            response = safe_pipe_request(
                pipes[0], pipes[1], 15, command=command
            )
            value = parse_observer_json(response)
        except Exception as exception:
            error = f"{type(exception).__name__}: {exception}"
            value = None
        cleanup = quit_gui(process, environment, application)
    module_stale = [str(path) for path in pipes if path.exists()]
    fifo_cleanup = cleanup_owned_fifos(pipes, uid)
    stale_after = [str(path) for path in pipes if path.exists()]
    return {
        "command": command,
        "value": value,
        "response": response,
        "error": error,
        "application_found": application is not None,
        "main_window_ready": main_window_ready(records),
        "pipe_metadata": metadata,
        "stale_before": stale_before,
        "official_module_stale_after": module_stale,
        "official_module_cleanup_gap": bool(module_stale),
        "harness_cleanup": fifo_cleanup,
        "stale_after": stale_after,
        "cleanup": cleanup,
        "passed": error is None
        and value is not None
        and application is not None
        and main_window_ready(records)
        and not stale_before
        and not stale_after
        and cleanup["returncode"] == 0
        and cleanup["fallback"] is None,
    }


def execute_target(
    *,
    plan: dict[str, Any],
    project: Path,
    build_root: Path,
    seed_profile: Path,
    output_root: Path,
) -> dict[str, Any]:
    profile = output_root / "formal-profile"
    shutil.copytree(seed_profile, profile)
    live_observer = plan["observer_obligation"].get("scope") == "same_session"
    observer_provider = plan["observer_obligation"].get(
        "provider", "official_script_pipe"
    )
    script_pipe_live_observer = (
        live_observer and observer_provider == "official_script_pipe"
    )
    if script_pipe_live_observer:
        module = build_root / "RelWithDebInfo/lib/audacity/modules/mod-script-pipe.so"
        configure_profile(profile, module)
    environment = accessibility_environment(build_root, profile)
    coverage_root = output_root / "formal-gcda"
    environment["GCOV_PREFIX"] = str(coverage_root)
    environment["GCOV_PREFIX_STRIP"] = "0"
    binary = build_root / "RelWithDebInfo/bin/audacity"
    uid = os.getuid()
    pipes = [
        Path(f"/tmp/audacity_script_pipe.to.{uid}"),
        Path(f"/tmp/audacity_script_pipe.from.{uid}"),
    ]
    stale_before = [str(path) for path in pipes if path.exists()]
    with (output_root / "formal.stdout.log").open("w", encoding="utf-8") as stdout, (
        output_root / "formal.stderr.log"
    ).open("w", encoding="utf-8") as stderr:
        process = subprocess.Popen(
            [str(binary), str(project)],
            env=environment,
            stdout=stdout,
            stderr=stderr,
            text=True,
        )
        application = find_audacity_application(process.pid, 30)
        records = wait_main(process, environment)
        dismiss_welcome(environment)
        formal_prelude = []
        for item in plan.get("seed_prelude", []):
            if not item.get("repeat_in_formal"):
                continue
            if item["kind"] == "track_canvas_click":
                passed = apply_canvas_click(
                    application,
                    environment,
                    float(item["x_fraction"]),
                    float(item["y_fraction"]),
                )
            elif item["kind"] == "track_canvas_drag":
                passed = apply_canvas_drag(
                    application,
                    environment,
                    float(item["start_fraction"]),
                    float(item["end_fraction"]),
                )
            elif item["kind"] == "menu_action":
                passed = apply_menu_action(
                    application,
                    item["selector"],
                    item.get("parent_menu_names"),
                )
            else:
                passed = False
            formal_prelude.append({"prelude": item, "passed": passed})
            time.sleep(0.5)
        live_pre_response = ""
        live_post_response = ""
        live_pre_value = None
        live_post_value = None
        live_observer_error = None
        post_probe_results = []
        if script_pipe_live_observer:
            deadline = time.monotonic() + 30
            while not all(path.exists() for path in pipes) and time.monotonic() < deadline:
                time.sleep(0.1)
            try:
                live_pre_response = safe_pipe_request(
                    pipes[0],
                    pipes[1],
                    15,
                    command=plan["observer_obligation"]["command"],
                )
                live_pre_value = parse_observer_json(live_pre_response)
            except Exception as exception:
                live_observer_error = f"{type(exception).__name__}: {exception}"
        elif live_observer and observer_provider == "profile_config":
            try:
                live_pre_value = profile_preference_observation(
                    profile,
                    plan["observer_obligation"].get("profile_snapshot_key"),
                )
            except Exception as exception:
                live_observer_error = f"{type(exception).__name__}: {exception}"
        target_kind = plan["target"]["kind"]
        if target_kind == "menu_action":
            target_sent = apply_menu_action(
                application,
                plan["target"]["selector"],
                plan["target"].get("parent_menu_names"),
            )
        elif target_kind == "keyboard_shortcut":
            target_sent = apply_keyboard_shortcut(
                process,
                environment,
                plan["target"]["shortcut"],
                plan["target"].get("delivery_mode", "active_window"),
            )
        elif target_kind == "context_menu_action":
            target_sent = apply_context_menu_action(
                application,
                environment,
                plan["target"]["selector"],
                x_fraction=float(plan["target"].get("x_fraction", 0.5)),
                y_fractions=[
                    float(value)
                    for value in plan["target"].get("y_fractions", [])
                ]
                or None,
            )
        else:
            raise ValueError(f"unsupported Audacity GUI target primitive: {target_kind}")
        dialog_result = None
        dialog_plan = plan["target"].get("dialog")
        if target_sent and dialog_plan:
            dialog = wait_for_dialog(application, dialog_plan["name"], 20)
            setter_results = [
                {
                    "selector": setter["selector"],
                    "passed": set_dialog_value(dialog, setter, output_root),
                }
                for setter in dialog_plan["setters"]
            ] if dialog is not None else []
            commit = (
                apply_menu_action(dialog, dialog_plan["commit_selector"])
                if dialog is not None
                else False
            )
            followups = []
            for followup in dialog_plan.get("followups", []):
                followup_dialog = wait_for_dialog(application, followup["dialog_name"], 5)
                followup_sent = (
                    apply_menu_action(followup_dialog, followup["commit_selector"])
                    if followup_dialog is not None
                    else False
                )
                followups.append(
                    {"dialog_name": followup["dialog_name"], "found": followup_dialog is not None, "commit_sent": followup_sent}
                )
            dialog_result = {
                "found": dialog is not None,
                "setters": setter_results,
                "commit_sent": commit,
                "followups": followups,
                "passed": dialog is not None
                and all(item["passed"] for item in setter_results)
                and commit
                and all(item["commit_sent"] for item in followups),
            }
        time.sleep(1.0)
        if script_pipe_live_observer and live_observer_error is None:
            try:
                for command in plan["observer_obligation"].get(
                    "post_probe_commands", []
                ):
                    response = safe_pipe_request(
                        pipes[0], pipes[1], 15, command=command
                    )
                    post_probe_results.append(
                        {
                            "command": command,
                            "response": response,
                            "passed": "BatchCommand finished: OK" in response,
                        }
                    )
                live_post_response = safe_pipe_request(
                    pipes[0],
                    pipes[1],
                    15,
                    command=plan["observer_obligation"]["command"],
                )
                live_post_value = parse_observer_json(live_post_response)
            except Exception as exception:
                live_observer_error = f"{type(exception).__name__}: {exception}"
        elif (
            live_observer
            and observer_provider == "profile_config"
            and live_observer_error is None
        ):
            try:
                live_post_value = profile_preference_observation(
                    profile,
                    plan["observer_obligation"].get("profile_snapshot_key"),
                )
            except Exception as exception:
                live_observer_error = f"{type(exception).__name__}: {exception}"
        undo = undo_labels(application) if application is not None else []
        save_required = observer_provider not in {"profile_config", "audio_artifact"}
        saved = save_project(process, environment, project) if save_required else True
        cleanup = quit_gui(process, environment, application)
    module_stale = [str(path) for path in pipes if path.exists()]
    fifo_cleanup = cleanup_owned_fifos(pipes, uid)
    stale_after = [str(path) for path in pipes if path.exists()]
    return {
        "application_found": application is not None,
        "main_window_ready": main_window_ready(records),
        "target_sent": target_sent,
        "formal_prelude": formal_prelude,
        "dialog": dialog_result,
        "undo_labels": undo,
        "saved": saved,
        "save_required": save_required,
        "cleanup": cleanup,
        "live_observation": {
            "enabled": live_observer,
            "provider": observer_provider,
            "command": plan["observer_obligation"]["command"]
            if live_observer
            else None,
            "pre_value": live_pre_value,
            "pre_response": live_pre_response,
            "post_value": live_post_value,
            "post_response": live_post_response,
            "error": live_observer_error,
            "stale_before": stale_before,
            "official_module_cleanup_gap": bool(module_stale),
            "harness_cleanup": fifo_cleanup,
            "stale_after": stale_after,
            "passed": not live_observer
            or (
                live_observer_error is None
                and live_pre_value is not None
                and live_post_value is not None
                and all(item["passed"] for item in post_probe_results)
                and not stale_before
                and not stale_after
            ),
        },
        "post_probe_results": post_probe_results,
        "coverage_root": str(coverage_root),
        "passed": application is not None
        and main_window_ready(records)
        and all(item["passed"] for item in formal_prelude)
        and target_sent
        and (dialog_result is None or dialog_result["passed"])
        and saved
        and (
            not live_observer
            or (
                live_observer_error is None
                and live_pre_value is not None
                and live_post_value is not None
                and all(item["passed"] for item in post_probe_results)
                and not stale_before
                and not stale_after
            )
        )
        and cleanup["returncode"] == 0
        and cleanup["fallback"] is None
        and not cleanup["remaining"],
    }


def parse_lcov(path: Path) -> dict[str, dict[int, int]]:
    result: dict[str, dict[int, int]] = {}
    current = None
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("SF:"):
            current = line[3:]
            result.setdefault(current, {})
        elif current is not None and line.startswith("DA:"):
            fields = line[3:].split(",")
            result[current][int(fields[0])] = int(fields[1])
    return result


def capture_coverage(
    *,
    plan: dict[str, Any],
    build_root: Path,
    source_root: Path,
    coverage_root: Path,
    output_root: Path,
) -> dict[str, Any]:
    mirrored_build = coverage_root / str(build_root).lstrip("/")
    traces = []
    missing = []
    for index, span in enumerate(plan["source_slice"]["coverage_spans"]):
        source_path = (source_root / span["path"]).resolve()
        candidates = sorted(build_root.rglob(source_path.name + ".gcno"))
        if len(candidates) != 1:
            missing.append({"span": span, "gcno_candidates": [str(path) for path in candidates]})
            continue
        gcno = candidates[0]
        gcda = (mirrored_build / gcno.relative_to(build_root)).with_suffix(".gcda")
        if not gcda.is_file():
            missing.append({"span": span, "gcda": str(gcda)})
            continue
        trace = output_root / f"span_{index:02d}.info"
        completed = run(
            [
                "lcov",
                "--capture",
                "--directory",
                str(gcda.parent),
                "--build-directory",
                str(gcno.parent),
                "--base-directory",
                str(source_root),
                "--ignore-errors",
                "mismatch",
                "--rc",
                "geninfo_unexecuted_blocks=1",
                "--output-file",
                str(trace),
            ],
            timeout=120,
        )
        (output_root / f"span_{index:02d}.log").write_text(
            completed.stdout + completed.stderr, encoding="utf-8"
        )
        if completed.returncode == 0:
            traces.append((span, trace))
        else:
            missing.append({"span": span, "lcov_returncode": completed.returncode})
    found_lines = set()
    hit_lines = set()
    for span, trace in traces:
        parsed = parse_lcov(trace)
        expected_source = str((source_root / span["path"]).resolve())
        for line, count in parsed.get(expected_source, {}).items():
            if span["start_line"] <= line <= span["end_line"]:
                key = (span["path"], line)
                found_lines.add(key)
                if count > 0:
                    hit_lines.add(key)
    rate = len(hit_lines) / len(found_lines) if found_lines else 0.0
    return {
        "spans_requested": len(plan["source_slice"]["coverage_spans"]),
        "spans_captured": len(traces),
        "missing": missing,
        "lines_found": len(found_lines),
        "lines_hit": len(hit_lines),
        "line_rate": round(rate, 6),
        "minimum_required": plan["coverage_policy"]["minimum_action_slice_line_rate"],
        "passed": bool(found_lines)
        and rate >= plan["coverage_policy"]["minimum_action_slice_line_rate"],
    }


def relation_passed(relation: str, pre: Any, post: Any, formal: dict[str, Any]) -> bool:
    def boolean(value: Any) -> bool | None:
        if isinstance(value, bool):
            return value
        if value in {0, 1}:
            return bool(value)
        return None

    if relation == "observer_value_changes":
        return pre is not None and post is not None and pre != post
    if relation == "audio_artifact_created":
        return (
            isinstance(pre, dict)
            and isinstance(post, dict)
            and pre.get("exists") is False
            and post.get("exists") is True
            and int(post.get("frames", 0)) > 0
            and int(post.get("channels", 0)) > 0
        )
    if not isinstance(pre, list) or not isinstance(post, list):
        return False
    if relation == "track_count_decreases":
        return len(post) < len(pre)
    if relation == "all_tracks_mute_true":
        return bool(post) and all(boolean(item.get("mute")) is True for item in post)
    if relation == "all_tracks_mute_false":
        return bool(pre) and all(boolean(item.get("mute")) is True for item in pre) and all(
            boolean(item.get("mute")) is False for item in post
        )
    if relation == "selected_tracks_mute_true":
        selected = [item for item in post if boolean(item.get("selected")) is True]
        return bool(selected) and all(
            boolean(item.get("mute")) is True for item in selected
        )
    if relation == "project_changed_with_resample_history_commit":
        return any("resampl" in value.lower() for value in formal["undo_labels"])
    return False


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--build-root", type=Path, required=True)
    parser.add_argument("--seed-profile", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    args = parser.parse_args()
    plan = read_json(args.plan)
    source_root = args.source_root.resolve()
    build_root = args.build_root.resolve()
    seed_profile = args.seed_profile.resolve()
    output_root = args.output_root.resolve()
    output_root.mkdir(parents=True, exist_ok=False)
    seed = resolve_project_path(plan["seed"]["path"])
    project = output_root / "working_project.aup3"
    shutil.copy2(seed, project)
    started = time.monotonic()

    setup = None
    if plan["seed_prelude"]:
        setup = run_setup(
            plan=plan,
            project=project,
            build_root=build_root,
            seed_profile=seed_profile,
            output_root=output_root,
        )
    same_session_observer = (
        plan["observer_obligation"].get("scope") == "same_session"
    )
    audio_artifact_observer = plan["observer_obligation"].get("provider") == "audio_artifact"
    artifact_path = output_root / plan["observer_obligation"].get("artifact_relative_path", "exported.wav")

    def observe_audio_artifact(path: Path) -> dict[str, Any]:
        if not path.is_file():
            return {"passed": True, "value": {"exists": False}}
        try:
            with wave.open(str(path), "rb") as stream:
                value = {
                    "exists": True,
                    "size": path.stat().st_size,
                    "channels": stream.getnchannels(),
                    "sample_rate": stream.getframerate(),
                    "frames": stream.getnframes(),
                }
            return {"passed": value["size"] > 0 and value["frames"] > 0, "value": value}
        except (wave.Error, OSError) as error:
            return {"passed": False, "value": None, "error": f"{type(error).__name__}: {error}"}

    pre = (
        {
            "skipped": True,
            "reason": "observer contract is same-session",
            "passed": True,
            "value": None,
        }
        if same_session_observer
        else observe_audio_artifact(artifact_path)
        if audio_artifact_observer
        else observe_project(
            project=project,
            build_root=build_root,
            seed_profile=seed_profile,
            output_root=output_root,
            label="pre-observer",
            command=plan["observer_obligation"].get("command", "GetInfo: Type=Tracks Format=JSON"),
        )
    )
    formal = execute_target(
        plan=plan,
        project=project,
        build_root=build_root,
        seed_profile=seed_profile,
        output_root=output_root,
    )
    post = (
        {
            "skipped": True,
            "reason": "observer contract is same-session",
            "passed": True,
            "value": None,
        }
        if same_session_observer
        else observe_audio_artifact(artifact_path)
        if audio_artifact_observer
        else observe_project(
            project=project,
            build_root=build_root,
            seed_profile=seed_profile,
            output_root=output_root,
            label="post-observer",
            command=plan["observer_obligation"].get("command", "GetInfo: Type=Tracks Format=JSON"),
        )
    )
    coverage_output = output_root / "coverage"
    coverage_output.mkdir()
    coverage = capture_coverage(
        plan=plan,
        build_root=build_root,
        source_root=source_root,
        coverage_root=Path(formal["coverage_root"]),
        output_root=coverage_output,
    )
    relation = plan["observer_obligation"]["relation"]
    if plan["observer_obligation"].get("scope") == "same_session":
        relation_pre = formal["live_observation"]["pre_value"]
        relation_post = formal["live_observation"]["post_value"]
    else:
        relation_pre = pre.get("value")
        relation_post = post.get("value")
    semantic_relation = relation_passed(relation, relation_pre, relation_post, formal)
    checks = {
        "setup_passed": setup is None or setup["passed"],
        "pre_observer_passed": pre["passed"],
        "formal_gui_execution_passed": formal["passed"],
        "post_observer_passed": post["passed"],
        "semantic_relation_passed": semantic_relation,
        "coverage_threshold_passed": coverage["passed"],
        "no_target_inputs": all(
            plan["provenance"][key] == 0
            for key in (
                "target_capability_inputs",
                "cli_result_inputs",
                "verifier_inputs",
                "gui_post_state_inputs",
            )
        ),
    }
    result = {
        "schema_version": 1,
        "step": "audacity_gui_execution_gui_formal",
        "recorded_at": datetime.now(timezone.utc).isoformat(),
        "action_id": plan["action_id"],
        "plan": str(args.plan.resolve()),
        "working_project": str(project),
        "setup": setup,
        "pre_observation": pre,
        "formal": formal,
        "post_observation": post,
        "semantic_relation": relation,
        "semantic_relation_passed": semantic_relation,
        "coverage": coverage,
        "checks": checks,
        "passed": all(checks.values()),
        "duration_seconds": round(time.monotonic() - started, 3),
    }
    (output_root / "GUI_FORMAL_RESULT.json").write_text(
        json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(
        json.dumps(
            {
                "action_id": result["action_id"],
                "passed": result["passed"],
                "checks": checks,
                "coverage": coverage,
            },
            indent=2,
            sort_keys=True,
        )
    )
    if not result["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
