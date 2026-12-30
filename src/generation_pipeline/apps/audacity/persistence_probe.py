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


PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))

from generation_pipeline.apps.audacity.environment_check import (
    process_exists,
    run,
    runtime_environment,
    snapshot_files,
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
    usable_window_ids,
)
from generation_pipeline.apps.audacity.dialog_probe import (
    accessible_role,
    click_accessible,
    find_named,
    iter_accessibles,
    wait_for_dialog,
)


OBSERVER_COMMAND = "GetInfo: Type=Clips Format=JSON"


def accessibility_environment(build_root: Path, profile_root: Path) -> dict[str, str]:
    environment = runtime_environment(build_root=build_root, profile_root=profile_root)
    environment["NO_AT_BRIDGE"] = "0"
    environment["GTK_MODULES"] = "gail:atk-bridge"
    return environment


def dismiss_welcome(environment: dict[str, str]) -> list[str]:
    dismissed = []
    search = run(
        ["xdotool", "search", "--name", "Welcome to Audacity"],
        env=environment,
        timeout=5,
    )
    for window_id in search.stdout.splitlines():
        if not window_id.strip():
            continue
        result = run(
            ["xdotool", "key", "--window", window_id.strip(), "Escape"],
            env=environment,
            timeout=5,
        )
        if result.returncode == 0:
            dismissed.append(window_id.strip())
    if dismissed:
        time.sleep(0.5)
    return dismissed


def quit_gui(process: subprocess.Popen[str], environment: dict[str, str]) -> dict[str, Any]:
    ids = window_ids(process.pid, environment)
    windows = window_records(ids, environment)
    sent = False
    for window_id in usable_window_ids(windows):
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
        returncode = process.wait(timeout=25)
        fallback = None
    except subprocess.TimeoutExpired:
        process.terminate()
        fallback = "sigterm"
        returncode = process.wait(timeout=5)
    return {
        "input_sent": sent,
        "returncode": returncode,
        "fallback": fallback,
        "remaining": process_exists(process.pid),
        "windows": windows,
    }


def find_button(dialog: Any, name: str) -> Any | None:
    return find_named(dialog, name, "button")


def set_first_editable_text(dialog: Any, value: str) -> bool:
    for node in iter_accessibles(dialog):
        if accessible_role(node).lower() != "text":
            continue
        try:
            node.queryEditableText().setTextContents(value)
            return True
        except Exception:
            continue
    return False


def largest_canvas_panel(application: Any) -> dict[str, int] | None:
    import pyatspi

    candidates = []
    for node in iter_accessibles(application):
        if accessible_role(node).lower() != "panel":
            continue
        try:
            extents = node.queryComponent().getExtents(pyatspi.XY_SCREEN)
            bounds = {
                "x": int(extents.x),
                "y": int(extents.y),
                "width": int(extents.width),
                "height": int(extents.height),
            }
        except Exception:
            continue
        if bounds["width"] >= 500 and bounds["height"] >= 100 and bounds["y"] >= 80:
            candidates.append(bounds)
    return max(candidates, key=lambda item: item["width"] * item["height"], default=None)


def main_window_ready(records: list[dict[str, str]]) -> bool:
    for record in records:
        name = record.get("name", "").lower()
        if "audacity" not in name or "welcome" in name or "starting" in name:
            continue
        values = {}
        for line in record.get("geometry", "").splitlines():
            key, separator, value = line.partition("=")
            if separator:
                values[key] = value
        try:
            if int(values.get("WIDTH", "0")) >= 500 and int(
                values.get("HEIGHT", "0")
            ) >= 300:
                return True
        except ValueError:
            continue
    return False


def parse_observer_json(response: str) -> Any:
    stripped = response.lstrip()
    value, _ = json.JSONDecoder().raw_decode(stripped)
    return value


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--build-root", type=Path, required=True)
    parser.add_argument("--seed-profile", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--project-name", default="reference_synthetic_tone.aup3")
    args = parser.parse_args()
    if Path(args.project_name).name != args.project_name or not args.project_name.endswith(".aup3"):
        parser.error("--project-name must be a simple .aup3 basename")

    build_root = args.build_root.resolve()
    output_root = args.output_root.resolve()
    output_root.mkdir(parents=True, exist_ok=False)
    binary = build_root / "RelWithDebInfo/bin/audacity"
    module = build_root / "RelWithDebInfo/lib/audacity/modules/mod-script-pipe.so"
    project_path = output_root / "artifacts" / args.project_name
    project_path.parent.mkdir(parents=True)
    gcda_before = snapshot_files(build_root, "*.gcda")
    started = time.monotonic()

    gui_profile = output_root / "gui-runtime"
    shutil.copytree(args.seed_profile.resolve(), gui_profile)
    gui_environment = accessibility_environment(build_root, gui_profile)
    gui_environment["HOME"] = str(project_path.parent)
    gui_stdout = (output_root / "gui.stdout.log").open("w", encoding="utf-8")
    gui_stderr = (output_root / "gui.stderr.log").open("w", encoding="utf-8")
    gui_process = subprocess.Popen(
        [str(binary)],
        env=gui_environment,
        cwd=project_path.parent,
        stdout=gui_stdout,
        stderr=gui_stderr,
        text=True,
    )
    application = find_audacity_application(gui_process.pid, 30)
    welcome = dismiss_welcome(gui_environment)
    tone_menu = find_named(application, "Tone...", "menu item") if application else None
    tone_menu_sent = click_accessible(tone_menu) if tone_menu is not None else False
    tone_dialog = wait_for_dialog(application, "Tone", 20) if tone_menu_sent else None
    generate_button = find_button(tone_dialog, "Generate") if tone_dialog is not None else None
    generate_sent = click_accessible(generate_button) if generate_button is not None else False
    if generate_sent:
        time.sleep(1.0)

    canvas = largest_canvas_panel(application) if application is not None else None
    canvas_click_sent = False
    normalized_click = {"x": 0.6, "y": 0.5}
    if canvas:
        click_x = canvas["x"] + round(canvas["width"] * normalized_click["x"])
        click_y = canvas["y"] + round(canvas["height"] * normalized_click["y"])
        result = run(
            ["xdotool", "mousemove", str(click_x), str(click_y), "click", "1"],
            env=gui_environment,
            timeout=5,
        )
        canvas_click_sent = result.returncode == 0

    save_menu = find_named(application, "Save Project As...", "menu item") if application else None
    save_menu_sent = click_accessible(save_menu) if save_menu is not None else False
    save_dialog = wait_for_dialog(application, "Save Project", 20) if save_menu_sent else None
    filename_set = set_first_editable_text(save_dialog, args.project_name) if save_dialog else False
    save_button = find_button(save_dialog, "Save") if save_dialog is not None else None
    save_sent = click_accessible(save_button) if save_button is not None and filename_set else False
    deadline = time.monotonic() + 30
    while not project_path.is_file() and time.monotonic() < deadline:
        time.sleep(0.1)
    gui_cleanup = quit_gui(gui_process, gui_environment)
    gui_stdout.close()
    gui_stderr.close()

    observer_profile = output_root / "observer-runtime"
    shutil.copytree(args.seed_profile.resolve(), observer_profile)
    configure_profile(observer_profile, module)
    observer_environment = accessibility_environment(build_root, observer_profile)
    uid = os.getuid()
    pipes = [
        Path(f"/tmp/audacity_script_pipe.to.{uid}"),
        Path(f"/tmp/audacity_script_pipe.from.{uid}"),
    ]
    stale_before = [str(path) for path in pipes if path.exists()]
    observer_stdout = (output_root / "observer.stdout.log").open("w", encoding="utf-8")
    observer_stderr = (output_root / "observer.stderr.log").open("w", encoding="utf-8")
    observer_process = subprocess.Popen(
        [str(binary), str(project_path)],
        env=observer_environment,
        cwd=output_root,
        stdout=observer_stdout,
        stderr=observer_stderr,
        text=True,
    )
    observer_application = find_audacity_application(observer_process.pid, 30)
    observer_deadline = time.monotonic() + 30
    observer_windows: list[dict[str, str]] = []
    while time.monotonic() < observer_deadline:
        observer_ids = window_ids(observer_process.pid, observer_environment)
        observer_windows = window_records(observer_ids, observer_environment)
        if all(path.exists() for path in pipes) and main_window_ready(observer_windows):
            break
        time.sleep(0.1)
    dismiss_welcome(observer_environment)
    metadata = pipe_metadata(pipes) if all(path.exists() for path in pipes) else []
    observer_response = ""
    observer_error = None
    try:
        observer_response = safe_pipe_request(
            pipes[0], pipes[1], 15, command=OBSERVER_COMMAND
        )
        observer_value = parse_observer_json(observer_response)
    except Exception as error:
        observer_error = f"{type(error).__name__}: {error}"
        observer_value = None
    observer_cleanup = quit_gui(observer_process, observer_environment)
    observer_stdout.close()
    observer_stderr.close()
    module_stale = [str(path) for path in pipes if path.exists()]
    fifo_cleanup = cleanup_owned_fifos(pipes, uid)
    stale_after = [str(path) for path in pipes if path.exists()]

    gcda_after = snapshot_files(build_root, "*.gcda")
    gcda_changed = sum(
        1 for path, mtime in gcda_after.items() if gcda_before.get(path) != mtime
    )
    result = {
        "schema_version": 1,
        "step": "audacity_qualification_persistence_probe",
        "recorded_at": datetime.now(timezone.utc).isoformat(),
        "build_root": str(build_root),
        "project_path": str(project_path),
        "project_size": project_path.stat().st_size if project_path.is_file() else None,
        "source_lane": {
            "startup_dialogs_dismissed": welcome,
            "tone_menu_sent": tone_menu_sent,
            "tone_generate_sent": generate_sent,
            "canvas_bounds": canvas,
            "normalized_canvas_click": normalized_click,
            "canvas_click_sent": canvas_click_sent,
            "save_menu_sent": save_menu_sent,
            "filename_set": filename_set,
            "save_sent": save_sent,
            "cleanup": gui_cleanup,
        },
        "observer_lane": {
            "command": OBSERVER_COMMAND,
            "response": observer_response,
            "parsed_value": observer_value,
            "error": observer_error,
            "pipe_metadata": metadata,
            "stale_before": stale_before,
            "official_module_stale_after": module_stale,
            "official_module_cleanup_gap": bool(module_stale),
            "harness_cleanup": fifo_cleanup,
            "stale_after": stale_after,
            "cleanup": observer_cleanup,
        },
        "gcda_changed_count": gcda_changed,
        "duration_seconds": round(time.monotonic() - started, 3),
        "separation": {
            "census_membership_read": False,
            "target_capability_results_read": False,
            "observer_used_for_generation": False,
        },
    }
    clip_count = len(observer_value) if isinstance(observer_value, list) else 0
    checks = {
        "real_gui_tone_path": tone_menu_sent and generate_sent,
        "bounds_relative_canvas_input": canvas is not None and canvas_click_sent,
        "real_gui_save_path": save_menu_sent and filename_set and save_sent,
        "project_persisted": project_path.is_file() and project_path.stat().st_size > 0,
        "fresh_process_reopen": observer_application is not None,
        "independent_clip_observer": observer_error is None and clip_count > 0,
        "private_owned_observer_pipes": len(metadata) == 2
        and all(item["mode"] == "0o700" and item["uid"] == uid for item in metadata),
        "normal_gui_cleanup": gui_cleanup["returncode"] == 0
        and gui_cleanup["fallback"] is None
        and not gui_cleanup["remaining"],
        "normal_observer_cleanup": observer_cleanup["returncode"] == 0
        and observer_cleanup["fallback"] is None
        and not observer_cleanup["remaining"],
        "no_stale_pipe_after": not stale_after,
        "coverage_written": gcda_changed > 0,
        "lane_separation": all(not value for value in result["separation"].values()),
    }
    result["checks"] = checks
    result["passed"] = all(checks.values())
    (output_root / "PERSISTENCE_PROBE.json").write_text(
        json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(
        json.dumps(
            {
                "passed": result["passed"],
                "checks": checks,
                "project_size": result["project_size"],
                "clip_count": clip_count,
                "gcda_changed_count": gcda_changed,
            },
            indent=2,
            sort_keys=True,
        )
    )
    if not result["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
