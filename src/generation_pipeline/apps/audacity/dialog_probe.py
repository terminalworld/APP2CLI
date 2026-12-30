#!/usr/bin/env python3

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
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
    window_ids,
    window_records,
)
from generation_pipeline.apps.audacity.accessibility_probe import (
    accessible_tree,
    find_audacity_application,
    usable_window_ids,
)


def iter_accessibles(root: Any, max_nodes: int = 5000) -> list[Any]:
    result = []
    queue = [root]
    while queue and len(result) < max_nodes:
        node = queue.pop(0)
        result.append(node)
        try:
            children = [node.getChildAtIndex(index) for index in range(node.childCount)]
        except Exception:
            children = []
        queue.extend(children)
    return result


def accessible_name(node: Any) -> str:
    try:
        return str(getattr(node, "name", "") or "")
    except Exception:
        return ""


def accessible_role(node: Any) -> str:
    try:
        return str(node.getRoleName())
    except Exception:
        return "unknown"


def find_named(root: Any, name: str, role_contains: str | None = None) -> Any | None:
    for node in iter_accessibles(root):
        if accessible_name(node) != name:
            continue
        if role_contains and role_contains.lower() not in accessible_role(node).lower():
            continue
        return node
    return None


def click_accessible(node: Any) -> bool:
    try:
        actions = node.queryAction()
        for index in range(actions.nActions):
            if actions.getName(index).lower() in {"click", "press", "activate"}:
                return bool(actions.doAction(index))
        return bool(actions.doAction(0)) if actions.nActions else False
    except Exception:
        return False


def wait_for_dialog(application: Any, name_fragment: str, timeout: float) -> Any | None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for node in iter_accessibles(application):
            if name_fragment.lower() not in accessible_name(node).lower():
                continue
            if accessible_role(node).lower() in {"dialog", "frame", "window"}:
                return node
        time.sleep(0.1)
    return None


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--build-root", type=Path, required=True)
    parser.add_argument("--seed-profile", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--menu-name", required=True)
    parser.add_argument("--dialog-name", required=True)
    parser.add_argument("--project", type=Path)
    args = parser.parse_args()

    build_root = args.build_root.resolve()
    output_root = args.output_root.resolve()
    output_root.mkdir(parents=True, exist_ok=False)
    profile_root = output_root / "isolated-runtime"
    shutil.copytree(args.seed_profile.resolve(), profile_root)
    environment = runtime_environment(build_root=build_root, profile_root=profile_root)
    environment["NO_AT_BRIDGE"] = "0"
    environment["GTK_MODULES"] = "gail:atk-bridge"
    binary = build_root / "RelWithDebInfo/bin/audacity"
    stdout_path = output_root / "audacity.stdout.log"
    stderr_path = output_root / "audacity.stderr.log"
    started = time.monotonic()
    with stdout_path.open("w", encoding="utf-8") as stdout, stderr_path.open(
        "w", encoding="utf-8"
    ) as stderr:
        command = [str(binary)]
        if args.project is not None:
            command.append(str(args.project.resolve()))
        process = subprocess.Popen(
            command, env=environment, stdout=stdout, stderr=stderr, text=True
        )
        application = find_audacity_application(process.pid, 30)
        startup_dismissed = []
        for startup_name in ("Welcome to Audacity",):
            search = run(
                ["xdotool", "search", "--name", startup_name],
                env=environment,
                timeout=5,
            )
            for window_id in search.stdout.splitlines():
                if not window_id.strip():
                    continue
                dismissed = run(
                    ["xdotool", "key", "--window", window_id.strip(), "Escape"],
                    env=environment,
                    timeout=5,
                )
                if dismissed.returncode == 0:
                    startup_dismissed.append(startup_name)
        time.sleep(0.5)
        menu = (
            find_named(application, args.menu_name, "menu item")
            if application is not None
            else None
        )
        menu_action_sent = click_accessible(menu) if menu is not None else False
        dialog = (
            wait_for_dialog(application, args.dialog_name, 20)
            if application is not None and menu_action_sent
            else None
        )
        dialog_records = accessible_tree(dialog, 1000, 10) if dialog is not None else []
        dialog_actionable = [record for record in dialog_records if record["actions"]]
        dialog_bounded = [
            record
            for record in dialog_records
            if record["bounds"]
            and record["bounds"]["width"] > 0
            and record["bounds"]["height"] > 0
        ]
        dialog_windows = run(
            ["xdotool", "search", "--name", args.dialog_name],
            env=environment,
            timeout=5,
        )
        dismiss_sent = False
        for window_id in dialog_windows.stdout.splitlines():
            if not window_id.strip():
                continue
            result = run(
                ["xdotool", "key", "--window", window_id.strip(), "Escape"],
                env=environment,
                timeout=5,
            )
            dismiss_sent = dismiss_sent or result.returncode == 0
        time.sleep(0.5)
        ids = window_ids(process.pid, environment)
        windows = window_records(ids, environment)
        quit_sent = False
        for window_id in usable_window_ids(windows):
            try:
                result = run(
                    ["xdotool", "key", "--window", window_id, "ctrl+q"],
                    env=environment,
                    timeout=5,
                )
                quit_sent = quit_sent or result.returncode == 0
            except subprocess.TimeoutExpired:
                continue
        try:
            returncode = process.wait(timeout=20)
            fallback = None
        except subprocess.TimeoutExpired:
            process.terminate()
            fallback = "sigterm"
            returncode = process.wait(timeout=5)
    result = {
        "schema_version": 1,
        "step": "audacity_qualification_dialog_probe",
        "recorded_at": datetime.now(timezone.utc).isoformat(),
        "build_root": str(build_root),
        "profile_root": str(profile_root),
        "menu_name": args.menu_name,
        "dialog_name": args.dialog_name,
        "menu_action_sent": menu_action_sent,
        "startup_dialogs_dismissed": startup_dismissed,
        "dialog_found": dialog is not None,
        "dialog_node_count": len(dialog_records),
        "dialog_actionable_count": len(dialog_actionable),
        "dialog_bounded_count": len(dialog_bounded),
        "dialog_nodes": dialog_records,
        "dismiss_input_sent": dismiss_sent,
        "quit_input_sent": quit_sent,
        "returncode": returncode,
        "fallback_cleanup": fallback,
        "process_remaining": process_exists(process.pid),
        "duration_seconds": round(time.monotonic() - started, 3),
    }
    checks = {
        "application_accessible": application is not None,
        "menu_identity_reached": menu is not None,
        "real_menu_action_sent": menu_action_sent,
        "dialog_reached": dialog is not None,
        "dialog_actions_exposed": len(dialog_actionable) > 0,
        "dialog_bounds_exposed": len(dialog_bounded) > 0,
        "real_dialog_dismiss_sent": dismiss_sent,
        "normal_shutdown": returncode == 0 and fallback is None,
        "no_residual_process": not result["process_remaining"],
    }
    result["checks"] = checks
    result["passed"] = all(checks.values())
    (output_root / "DIALOG_PROBE.json").write_text(
        json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(json.dumps({"passed": result["passed"], "checks": checks, "counts": {"nodes": len(dialog_records), "actionable": len(dialog_actionable), "bounded": len(dialog_bounded)}}, indent=2, sort_keys=True))
    if not result["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
